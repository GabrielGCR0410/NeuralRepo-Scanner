# ====================================================================
# app.py — montagem da aplicação FastAPI + runners de background legados.
# Após Sprints 22-23, endpoints HTTP vivem em backend/routers/*.
# Sprint 24 (Lote C): limpeza de imports órfãos pós-refactor.
# ====================================================================
import datetime
import json
import logging
import os
import uuid

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse

logger = logging.getLogger(__name__)

# Domínio: helpers/agentes/scanners usados pelos runners de background
from backend.config import PROJECTS_PATH
from backend.github_scanner import get_repo_details, get_latest_commit, get_commits_since
from backend.hf_scanner import get_hf_metadata
from backend.local_context import read_local_context
from backend.llm_analyzer import analyze_repository, analyze_skill, analyze_updates, analyze_hf_resource
from backend.database import init_db, RepositorioAnalisado, SkillAnalisada
from backend.project_scanner import list_local_projects, read_project_files
from backend.file_parser import find_repo_urls, find_skill_blocks
from backend.roadmap_broker import scan_and_process_roadmaps
from backend.radar_broker import scan_and_process_radars
from backend.update_broker import update_repos_and_skills
from backend.radar_integrator import update_project_radar, extract_projects_from_text


init_db()


# Sprint 22 — estado compartilhado mora em backend/state.py.
# Re-export aqui apenas dos símbolos usados pelos runners legados deste módulo.
from backend.state import active_tasks, atualizar_task, STARTUP_TASK_ID  # noqa: E402


def _iniciar_task(task_id: str, campos: dict) -> None:
    """Marca o início de um runner em `active_tasks[task_id]` SEM apagar o que o
    router já gravou na entrada.

    Os routers criam a entrada 'pending' com chaves que o runner precisa manter:
    `force_provider`/`force_model` (escolha do usuário no advisor, lida pela
    camada LLM via `current_task_id`), `kind` (marcador de idempotência do
    `require_idempotent`, Sprint 41.C) e `cancelled` (DELETE /api/status antes de
    o runner começar). Antes, cada runner fazia `active_tasks[task_id] = {...}`:
    `_PersistentTaskDict.__setitem__` troca o dict INTEIRO e essas chaves sumiam
    em silêncio — a escolha de provider/modelo era ignorada e o dedup por `kind`
    parava de funcionar assim que o runner começava. Agora é merge: os campos do
    runner sobrescrevem, os demais ficam. Sem entrada prévia (runner disparado
    direto, ex.: `_reversa_lista_runner`), cria a entrada normalmente.

    Task já cancelada continua 'cancelled' (Etapa 3): o 'running' do runner não
    desfaz o cancelamento — senão o dedup e o frontend a veriam como ativa.
    """
    info = active_tasks.get(task_id)
    if isinstance(info, dict):
        if (info.get("cancelled") or info.get("status") == "cancelled") and "status" in campos:
            campos = {**campos, "status": "cancelled"}
        info.update(campos)
    else:
        active_tasks[task_id] = dict(campos)


def _encerrar_cancelada(task_id: str, mensagem: str, result=None) -> None:
    """Desfecho de um cancelamento cooperativo (DELETE /api/status/{id}): status
    'cancelled' — nunca 'completed' nem 'error' — com o resultado parcial, se houver.
    (Etapa 3: app-core#9, xcut-contracts#5/#6, reversa-orch#5, data-routers#6.)"""
    campos = {"status": "cancelled", "message": mensagem}
    if result is not None:
        campos["result"] = result
    atualizar_task(task_id, campos)


def _cancelada_antes_de_iniciar(task_id: str) -> bool:
    """app-core#7: task cancelada ainda 'pending' (DELETE /api/status antes de o
    BackgroundTask começar) NÃO roda: fecha como 'cancelled' e o runner retorna.
    Antes o runner trocava o dict da task (o flag sumia) e ia até o fim."""
    from backend.state import is_cancelled
    if not is_cancelled(task_id):
        return False
    _encerrar_cancelada(task_id, "Cancelada pelo usuário antes de iniciar.")
    return True


def _erro_do_pipeline(result: dict) -> str:
    """Mensagem de erro de um desfecho do pipeline Reversa que não é sucesso.

    'Falha' (Blueprint principal ausente — D-4) não traz a chave 'error': antes a
    task saía com o opaco 'Falha nao especificada' (xcut-contracts#5). As fases que
    falharam (`phase_errors`) entram na mensagem — são o motivo real (app-core#15)."""
    if not isinstance(result, dict):
        return "Pipeline Reversa não devolveu resultado."
    if result.get("error"):
        return str(result["error"])
    status = result.get("status") or "desconhecido"
    fases = result.get("phase_errors")
    detalhe = ""
    if isinstance(fases, dict) and fases:
        detalhe = " Fases com erro: " + "; ".join(f"{fase}: {str(erro)[:160]}" for fase, erro in fases.items()) + "."
    if status == "Falha":
        return ("Pipeline Reversa concluído sem o Blueprint principal (status 'Falha' — "
                "o WriterAgent falhou ou gerou conteúdo vazio)." + detalhe + " Os demais artefatos "
                "foram gravados; rode novamente para gerar o Blueprint.")
    return f"Pipeline Reversa terminou com status '{status}'." + detalhe


# Sprint 23 (Onda 4) — helper de persistência centralizado em services/.
# Importado para que os runners legados continuem usando `_apply_repo_fields`.
from backend.services.repo_persistence import _apply_repo_fields, coerce_data_text_fields  # noqa: E402, F401
# app-core#13: `data` do LLM em lista/texto vira dict ou erro claro antes do uso.
from backend.services.repo_persistence import normalizar_resultado_analise  # noqa: E402

# vcs-sources#10: campos que o COLETOR (github_scanner / hf_scanner) produz de forma
# determinística e que a análise gravada deve carregar — o LLM não os gera.
# vcs-sources#15: a branch padrão real (antes a coluna ficava vazia e os links
# assumiam 'main').
_CAMPOS_DO_COLETOR = ("licenca_info_json", "default_branch")


def _copiar_campos_do_coletor(data, detalhes) -> None:
    """Copia para `data` (a análise que vai ao banco) os campos determinísticos dos
    detalhes do repo — hoje a licença classificada (`licenca_info_json`), que
    alimenta o badge de licença do histórico (antes nenhuma análise o tinha).
    Ausente/vazio nos detalhes: nada muda (a coluna é preserve_if_empty)."""
    if not isinstance(data, dict) or not isinstance(detalhes, dict):
        return
    for campo in _CAMPOS_DO_COLETOR:
        if detalhes.get(campo):
            data[campo] = detalhes[campo]


# Lifespan event handler substitui o antigo @app.on_event("startup") (deprecated).
# A varredura completa é disparada em thread daemon para não bloquear o boot.
from contextlib import asynccontextmanager  # noqa: E402


@asynccontextmanager
async def lifespan(_app: "FastAPI"):
    import threading
    from backend.config import (STARTUP_SCAN_ENABLED, LLM_WARMUP_ON_STARTUP,
                                LLM_LOCAL_ONLY, QUARANTINE_ALLOWED_PROVIDERS)

    # Deixa claro no terminal, ao subir, para onde a inferência pode ir. É print
    # e não logger porque os loggers do backend não têm handler sob o uvicorn.
    print(
        "INFO:     Inferência: "
        + ("somente local" if LLM_LOCAL_ONLY else "local e nuvem (LLM_LOCAL_ONLY=false)")
        + " | provedores permitidos: "
        + (", ".join(sorted(QUARANTINE_ALLOWED_PROVIDERS)) or "nenhum"),
        flush=True,
    )

    # Sprint 40.2 (perf): a varredura inicial pesada (`_run_startup_scan`)
    # virou opt-in. Default `false` evita que o servidor pareça "lento sem
    # motivo" no boot — antes ele varria Roadmaps + Radars + GitHub commits
    # de TODO o histórico antes da primeira interação do usuário.
    if STARTUP_SCAN_ENABLED:
        active_tasks[STARTUP_TASK_ID] = {
            "status": "running",
            "progress": 0,
            "message": "Iniciando varredura de projetos...",
            "result": None,
            "error": None,
        }
        # _run_startup_scan é definida mais abaixo no módulo; nesse ponto o módulo
        # já terminou de carregar, então a referência via globals() é segura.
        runner = globals().get("_run_startup_scan")
        if runner:
            threading.Thread(target=runner, daemon=True).start()
    else:
        # Marca como "completed" imediatamente para o frontend não ficar
        # esperando um spinner que nunca termina (o GET /api/status/startup
        # consulta esta entrada).
        active_tasks[STARTUP_TASK_ID] = {
            "status": "completed",
            "progress": 100,
            "message": "Varredura de startup desabilitada (STARTUP_SCAN_ENABLED=false). "
                       "Acione manualmente via POST /api/process_roadmaps ou /api/update_all.",
            "result": {"skipped": True},
            "error": None,
        }

    # Sprint 28 (perf 1/3) → Sprint 40.2 (perf fix): pre-warm do Ollama em
    # background. Dispara uma chamada HTTP DIRETA (sem `_llm_lock`) para que
    # o modelo principal entre em VRAM antes da primeira análise real.
    # Sem isto, o primeiro `/api/analyze` pagaria o cold start de 30-300s
    # com modelos 32B. Roda em thread separada → não bloqueia o startup
    # nem outros endpoints durante o aquecimento.
    if LLM_WARMUP_ON_STARTUP:
        warmup = globals().get("_warmup_llm_async")
        if warmup:
            threading.Thread(target=warmup, daemon=True).start()

    # Sprint 41.E — valida MODELO_ANALISE/MODELO_BUSCA contra hosts Ollama.
    # Emite WARN visível no log se houver modelo faltando ou fallback parcial.
    # Não bloqueia o boot — apenas alerta. Resultado fica disponível via cache
    # módulo para `/api/llm/providers` consultar.
    def _validate_async():
        try:
            from backend.services.model_validator import validate_models, log_validation_warnings
            report = validate_models()
            log_validation_warnings(report)
            globals()["_models_validation_report"] = report
        except Exception as e:
            logger.debug(f"[startup] validate_models falhou: {e}")
    threading.Thread(target=_validate_async, daemon=True).start()

    yield
    # shutdown: nada a fazer (banco SQLite fecha sozinho)


# /docs e /redoc padrão do FastAPI carregam JS e CSS de um CDN, que a CSP
# bloqueia e que não existe sem internet: as páginas abriam em branco. O /docs
# abaixo usa o Swagger UI de frontend/vendor; o /redoc fica desligado.
app = FastAPI(title="NeuralRepo Scanner API", lifespan=lifespan, docs_url=None, redoc_url=None)
_SWAGGER_UI = "/vendor/swagger-ui-dist-5.33.1"


@app.get("/docs", include_in_schema=False)
def documentacao_interativa():
    """Documentação interativa da API, servida só da própria origem."""
    return get_swagger_ui_html(
        openapi_url=app.openapi_url,
        title=f"{app.title} - documentação",
        swagger_js_url=f"{_SWAGGER_UI}/swagger-ui-bundle.js",
        swagger_css_url=f"{_SWAGGER_UI}/swagger-ui.css",
        swagger_favicon_url=f"{_SWAGGER_UI}/favicon-32x32.png",
        # Sem o selo do validador público (validator.swagger.io).
        swagger_ui_parameters={"validatorUrl": None},
    )


# Sistema air-gapped: só aceita origens locais (frontend servido pelo próprio FastAPI).
# A porta vem de config.APP_PORT (padrão 9000).
from backend.config import APP_PORT as _APP_PORT

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        f"http://127.0.0.1:{_APP_PORT}",
        f"http://localhost:{_APP_PORT}",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# M-1: TrustedHostMiddleware neutraliza DNS-rebinding. Mesmo air-gapped, um
# atacante na mesma rede poderia apontar um domínio para 127.0.0.1 e fazer o
# browser do usuário enviar requisições com Host arbitrário. Restringimos o
# header Host aos valores locais legítimos. "testserver" é o Host sintético do
# TestClient do Starlette — sem ele a suíte inteira de endpoints quebraria.
app.add_middleware(
    TrustedHostMiddleware,
    allowed_hosts=[
        "127.0.0.1",
        "localhost",
        f"127.0.0.1:{_APP_PORT}",
        f"localhost:{_APP_PORT}",
        "testserver",
    ],
)


# M-25: cabeçalhos de segurança em TODA resposta. Middleware leve — não toca o
# corpo, só injeta headers. A CSP é compatível com Mermaid.js + marked.js (ambos
# usam inline). M-26: as bibliotecas e a fonte passaram a ser servidas de
# frontend/vendor/, então a CSP não libera mais nenhum host externo: a página
# só carrega recursos do próprio servidor, também sem internet.
_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; "
    "font-src 'self' data:; "
    "img-src 'self' data:; "
    "connect-src 'self'"
)


def _apply_security_headers(resp):
    """Injeta os cabeçalhos de segurança (mesmos valores/CSP do middleware).

    Extraído para ser reutilizado tanto pelo middleware (caminho normal) quanto
    pelo handler global de exceção — a resposta 500 do ServerErrorMiddleware sai
    FORA do `_security_headers`, então sem isso o 500 vazaria sem os headers
    (M-25, item #3c)."""
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    resp.headers.setdefault("Content-Security-Policy", _CSP)
    return resp


@app.middleware("http")
async def _security_headers(request: Request, call_next):
    response = await call_next(request)
    return _apply_security_headers(response)


# M-14: handler global de exceções. Loga o traceback completo SERVER-SIDE e
# devolve um corpo genérico ({detail, error_id}) — NUNCA traceback, mensagem de
# exceção ou path no corpo da resposta (evita information disclosure). O usuário
# leva o error_id para correlacionar com o log do servidor.
@app.exception_handler(Exception)
async def _unhandled_exception_handler(request: Request, exc: Exception):
    error_id = str(uuid.uuid4())
    logger.exception(
        "[%s] Erro interno não tratado em %s %s",
        error_id, request.method, request.url.path,
    )
    return _apply_security_headers(JSONResponse(
        status_code=500,
        content={"detail": "Erro interno", "error_id": error_id},
    ))


# O 422 padrão do FastAPI devolve o valor recebido ("input") e o contexto da
# regra ("ctx"), o que repete na resposta o que foi digitado (uma chave longa,
# por exemplo). E um valor com meio caractere UTF-16 solto (\ud800, que o JSON
# aceita) nem pode ser escrito em UTF-8: o 422 virava 500. A resposta leva só
# onde está o erro, a mensagem e o tipo, com o JSON em ASCII.
@app.exception_handler(RequestValidationError)
async def _validation_exception_handler(request: Request, exc: RequestValidationError):
    erros = [{"loc": [p if isinstance(p, (int, str)) else str(p) for p in erro.get("loc", ())],
              "msg": str(erro.get("msg", "")), "type": str(erro.get("type", ""))}
             for erro in exc.errors()]
    return _apply_security_headers(Response(
        content=json.dumps({"detail": erros}, ensure_ascii=True),
        status_code=422, media_type="application/json",
    ))




# Sprint 24 (Lote C2): schemas pydantic órfãos removidos.
# Os schemas atuais vivem nos routers que os usam:
# - AnalyzeRequest → routers/analyze.py
# - ScanProjectRequest → routers/projects.py
# - ProactiveSearchRequest, DirectedSearchRequest → routers/search_proactive.py


@app.get("/")
@app.get("/index.html", include_in_schema=False)
def read_root():
    """Serve o frontend v1 original.

    O index.html sai com Cache-Control: no-cache (o navegador pode guardar a
    página, mas pergunta ao servidor antes de reusá-la). Sem isso, o navegador
    podia mostrar um index.html antigo, que pede o script_v4.js?v= antigo, e o
    servidor ignora o ?v=: chegava o script novo com a página antiga. O script
    e o CSS continuam em cache, porque a versão no ?v= muda a cada troca. A
    rota /index.html devolve a mesma resposta, e não a do mount estático.
    """
    frontend_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "frontend", "index.html")
    if os.path.exists(frontend_path):
        return FileResponse(frontend_path, headers={"Cache-Control": "no-cache"})
    return {"message": "Frontend v1 não encontrado."}


def analyze_task_runner(task_id: str, url: str, with_reversa: bool = False):
    """Executa a análise de um repositório em background.

    Args:
        task_id: ID da task
        url: URL do repositório
        with_reversa: quando True, dispara também o pipeline Reversa completo
            (7+ fases LLM, 15-30 min com modelo 3B). Default False — análise
            rápida (~1-2 min). O usuário pode disparar Reversa depois via
            POST /api/reversa/analyze_by_id/{id} quando quiser documentação completa.
    """
    from backend.database import SessionLocal
    from backend.config import AUTO_REVERSA
    from backend.state import current_task_id, campos_de_alvo, is_cancelled
    if _cancelada_antes_de_iniciar(task_id):
        return
    # Sprint 29: marca esta task no ContextVar para que chamadas LLM internas
    # registrem o provider/modelo usado em `active_tasks[task_id]["llm_info"]`.
    current_task_id.set(task_id)
    db = SessionLocal()
    is_hf = "huggingface.co" in url.lower()
    # Merge (não substitui): mantém force_provider/force_model gravados pelo router.
    # O alvo (`target`) é a chave de dedup de /api/analyze e /api/reversa/analyze:
    # fica na task durante TODA a execução (o `message` muda a cada fase).
    tipos = ("analyze", "reversa") if (with_reversa or AUTO_REVERSA) and not is_hf else ("analyze",)
    _iniciar_task(task_id, {"status": "running", "progress": 10, "message": "Iniciando a captura de dados do repositório...", "result": None, "error": None,
                            **campos_de_alvo(url, *tipos)})

    try:
        atualizar_task(task_id, {"progress": 20, "message": f"Analisando {'recurso HF' if is_hf else 'estrutura GitHub'}..."})

        if is_hf:
            repo_details = get_hf_metadata(url)
        else:
            repo_details = get_repo_details(url)

        if "error" in repo_details:
            atualizar_task(task_id, {"status": "error", "error": repo_details["error"]})
            return

        atualizar_task(task_id, {"progress": 40, "message": "Lendo contexto dos projetos locais..."})
        local_context = read_local_context(base_path=PROJECTS_PATH)

        atualizar_task(task_id, {"progress": 60, "message": "Análise neural em andamento... (o tempo varia conforme o modelo e o host; veja o ETA acima — há failover automático se um host travar)"})

        if is_hf:
            analysis_result = analyze_hf_resource(
                repo_details,
                local_context,
                progress_callback=lambda t: atualizar_task(task_id, {"message": f"Análise HF em andamento... ({t} tokens)"})
            )
        else:
            analysis_result = analyze_repository(
                repo_details,
                local_context,
                progress_callback=lambda t: atualizar_task(task_id, {"message": f"Análise neural em andamento... ({t} tokens gerados)"})
            )

        # data-routers#6: o cancel costuma chegar DURANTE a chamada LLM (o passo
        # longo). Nada é gravado depois dele: nem o repo, nem os Radars, e o status
        # continua 'cancelled' (antes voltava para 'completed').
        if is_cancelled(task_id):
            _encerrar_cancelada(task_id, "Análise cancelada pelo usuário — nada foi gravado.")
            return
        normalizar_resultado_analise(analysis_result)

        # --- INTEGRAÇÃO REVERSA COMPLETA PARA NOVOS REPOS ---
        # Opt-in (Sprint 23.1): só dispara quando `with_reversa=True` no request
        # OU quando `AUTO_REVERSA=true` no .env. Default False evita análises
        # >10 min quando o usuário só queria avaliação básica.
        if (with_reversa or AUTO_REVERSA) and not is_hf and "error" not in analysis_result:
            try:
                from backend.reversa_orchestrator import get_default_orchestrator

                def reversa_prog_single(msg):
                    atualizar_task(task_id, {"message": f"Engenharia Reversa: {msg}", "progress": 70})

                rev_orch = get_default_orchestrator()
                rev_data = rev_orch.execute_full_pipeline(url, on_progress=reversa_prog_single, doc_level="completo")

                if rev_data.get("status") in ("Sucesso", "Parcial"):
                    d = analysis_result["data"]
                    d["c4_mermaid_diagram"] = rev_data.get("c4_context", "")
                    d["erd_mermaid_diagram"] = rev_data.get("erd", "")
                    d["regras_negocio_json"] = json.dumps(rev_data.get("regras_negocio", {}), ensure_ascii=False)
                    d["reconstruction_plan_md"] = rev_data.get("reconstruction_plan_md", "")
                    d["confidence_report_md"] = rev_data.get("confidence_report_md", "")
                    d["sdd_spec_md"] = rev_data.get("sdd_md", "")
                    d["reversa_state_json"] = rev_data.get("reversa_state_json", "")
                    d["domain_md"] = rev_data.get("domain_md", "")
                    d["state_machines_md"] = rev_data.get("state_machines_md", "")
                    d["permissions_md"] = rev_data.get("permissions_md", "")
                    d["data_master_md"] = rev_data.get("data_master_md", "")
                    d["design_system_md"] = rev_data.get("design_system_md", "")
                    d["visor_md"] = rev_data.get("visor_md", "")
                    d["openapi_md"] = rev_data.get("openapi_md", "")
                    d["user_stories_md"] = rev_data.get("user_stories_md", "")
                    d["reversa_doc_level"] = rev_data.get("doc_level", "completo")
                    # app-core#17: status REAL do pipeline ('Parcial' não vira 'Sucesso'),
                    # como em aplicar_rev_data (usado pelos demais runners).
                    d["reversa_status"] = rev_data["status"]
                    d["reversa_artifacts_dir"] = rev_data.get("artifacts_dir", "")
                    # Sprint 26 (Bloco 1): persiste o DNA estratégico extraído
                    d["soul_md"] = rev_data.get("soul_md", "")
                elif rev_data.get("status") == "cancelled":
                    pass  # cancelamento do usuário não é erro de pipeline (tratado logo abaixo)
                else:
                    rev_error_msg = rev_data.get("error", "Erro desconhecido no pipeline Reversa")
                    logger.error(f"Pipeline Reversa retornou erro para {url}: {rev_error_msg}")
                    atualizar_task(task_id, {"message": f"Aviso Reversa: {rev_error_msg}"})
                    analysis_result["data"]["reversa_state_json"] = json.dumps({"status": "Erro", "error": rev_error_msg})
                    analysis_result["data"]["reversa_status"] = f"Erro: {rev_error_msg[:120]}"
            except Exception as rev_err:
                # M-14: traceback/detalhe só no LOG; corpo exposto fica genérico
                # com error_id para correlação (sem vazar str(e)/traceback/paths).
                error_id = str(uuid.uuid4())
                logger.exception(f"[{error_id}] Exceção na Reversa (Single) para análise")
                atualizar_task(task_id, {"message": f"Aviso Reversa: erro interno (error_id={error_id})"})
                analysis_result["data"]["reversa_state_json"] = json.dumps({"status": "Exceção", "error": "Erro interno", "error_id": error_id})
                analysis_result["data"]["reversa_status"] = f"Exceção: erro interno (error_id={error_id})"
        # ------------------------------------------

        # Cancelado durante a Reversa (o pipeline para na fronteira da fase seguinte).
        if is_cancelled(task_id):
            _encerrar_cancelada(task_id, "Análise cancelada pelo usuário — nada foi gravado.")
            return

        if "error" in analysis_result:
            atualizar_task(task_id, {"status": "error", "error": analysis_result["error"]})
            return

        atualizar_task(task_id, {"progress": 90, "message": "Salvando resultados no banco de dados local..."})
        data = analysis_result["data"]
        _copiar_campos_do_coletor(data, repo_details)  # vcs-sources#10: licença classificada

        # Sprint 29: captura o último provider/modelo usado nesta task para persistir
        llm_info = active_tasks[task_id].get("llm_info") if isinstance(active_tasks.get(task_id), dict) else None
        if isinstance(llm_info, dict):
            data["modelo_usado"] = llm_info.get("model", "")
            data["provider_usado"] = llm_info.get("provider", "")

        # Persistência via helper centralizado (_apply_repo_fields).
        # Os 3 outros runners (check_updates, analyze_file, update_all) ainda
        # usam o padrão manual; refactor completo planejado na Sprint 22.
        fonte_atual = "huggingface" if is_hf else "github"
        existing = db.query(RepositorioAnalisado).filter(RepositorioAnalisado.url == url).first()
        if existing:
            _apply_repo_fields(existing, data, fonte=fonte_atual)
            existing.atualizado_em = datetime.datetime.now(datetime.timezone.utc)
        else:
            novo = RepositorioAnalisado(url=url)
            _apply_repo_fields(novo, data, fonte=fonte_atual)
            db.add(novo)
        db.commit()

        # Injeção Automática no Radar
        aplicabilidade = data.get("aplicabilidade", "")
        mencionados = extract_projects_from_text(aplicabilidade)
        falhas_radar = []
        for proj in mencionados:
            injetou = update_project_radar(
                project_name=proj,
                item_name=data.get("repositorio") or data.get("recurso") or data.get("name") or "Repositório",
                item_url=url,
                analysis_data=data
            )
            if injetou is False:
                falhas_radar.append(proj)

        # brokers#22: update_project_radar devolve False quando não grava o Radar
        # (arquivo ilegível, sem permissão...) — a task não diz que injetou.
        if falhas_radar:
            msg_final = (f"Análise concluída, mas a injeção no Radar falhou em {len(falhas_radar)} de "
                         f"{len(mencionados)} projeto(s): {', '.join(falhas_radar)} (veja o log do servidor).")
        else:
            msg_final = "Análise concluída e injetada nos Radars aplicáveis!"
        atualizar_task(task_id, {"status": "completed", "progress": 100, "message": msg_final, "result": data})


    except Exception as e:
        # M-14: detalhe só no LOG; `error` exposto fica genérico + error_id.
        db.rollback()
        error_id = str(uuid.uuid4())
        logger.exception(f"[{error_id}] Falha em analyze_task_runner")
        atualizar_task(task_id, {"status": "error", "error": f"Erro interno (error_id={error_id})"})
    finally:
        db.close()


# Sprint 23 (Onda 8) — extraídos para routers/analyze.py:
# - GET /api/status/{task_id}
# - POST /api/analyze
# Os runners (analyze_task_runner, etc.) permanecem aqui — routers fazem
# late import via `from backend.app import <runner>`.


def _escrever_changelog(sdd_base, repo_name: str, commits: list) -> bool:
    """Sprint 50 (Bloco B): grava os commits novos em `_reversa_sdd/<repo>/CHANGELOG.md`.

    Resolve o teto de 2000 chars de `ultimas_atualizacoes` (que vira só um resumo).
    Só grava se a pasta de artefatos JÁ existe (repo já passou por RE alguma vez) —
    não cria pasta vazia só para um changelog. Fail-safe: erro → False, sem quebrar
    a verificação.

    Contenção (H-RT-1, app-core#11): `repo_name` tem de resolver para uma pasta
    FILHA DIRETA de `sdd_base` — '..', '.', caminho absoluto ou com subpastas são
    recusados (antes um nome '..' gravava na raiz do projeto)."""
    try:
        if not repo_name:
            return False
        from pathlib import Path as _P
        base = _P(sdd_base).resolve()
        d = (base / repo_name).resolve()
        if d == base or d.parent != base:
            return False
        if not d.exists():
            return False
        agora = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        linhas = ["# CHANGELOG — atualizações detectadas", "", f"> Última verificação: {agora}", ""]
        linhas += [f"- {str(c)}" for c in commits]
        prev = ""
        cl = d / "CHANGELOG.md"
        if cl.exists():
            try:
                prev = "\n\n---\n\n" + cl.read_text(encoding="utf-8")
            except OSError:
                prev = ""
        cl.write_text("\n".join(linhas) + prev, encoding="utf-8")
        return True
    except Exception:
        return False


def _pasta_artefatos_do_repo(repo, orch) -> str:
    """Nome da pasta de artefatos Reversa do repo em `sdd_base` (app-core#11).

    É a identidade que o PIPELINE usa (derivada da URL), nunca `repo.nome` (vem do
    LLM: 'node-rapids' para rapidsai/node, placeholders, '..'). Ordem:
    1. basename de `reversa_artifacts_dir` (a pasta real gravada pelo pipeline —
       inclusive `<repo>__<owner>` de homônimos e renomeações);
    2. `orch.resolver_identidade(url)` (lê o disco: não devolve a pasta de OUTRO
       repo homônimo);
    3. `_safe_repo_name(url)`."""
    pasta = str(getattr(repo, "reversa_artifacts_dir", "") or "").replace("\\", "/").rstrip("/")
    if pasta:
        return pasta.rsplit("/", 1)[-1]
    url = getattr(repo, "url", "") or ""
    resolver = getattr(orch, "resolver_identidade", None)
    if callable(resolver):
        try:
            return resolver(url, local=False)
        except Exception as e:
            logger.debug(f"_pasta_artefatos_do_repo: resolver_identidade falhou: {e}")
    from backend.reversa_orchestrator import _safe_repo_name
    return _safe_repo_name(url)


def check_updates_runner(task_id: str):
    """Verifica novos commits nos repositórios GitHub do histórico e analisa o impacto via LLM."""
    from backend.database import SessionLocal
    from backend.state import is_cancelled
    if _cancelada_antes_de_iniciar(task_id):
        return
    db = SessionLocal()
    # Merge: mantém o `kind` do router (idempotência — senão um reload da UI
    # dispara outra varredura completa enquanto esta roda).
    _iniciar_task(task_id, {"status": "running", "progress": 5, "message": "Carregando histórico de repositórios...", "result": None, "error": None})

    try:
        github_repos = (db.query(RepositorioAnalisado)
                        .filter(RepositorioAnalisado.url.like("%github.com%"))
                        .all())

        if not github_repos:
            atualizar_task(task_id, {"status": "completed", "progress": 100, "message": "Nenhum repositório GitHub no histórico.", "result": {"atualizados": [], "sem_novidades": [], "erros": []}})
            return

        local_context = read_local_context(base_path=PROJECTS_PATH)
        atualizados = []
        sem_novidades = []
        erros = []
        total = len(github_repos)

        for idx, repo in enumerate(github_repos):
            # app-core#9: cancelamento ENTRE itens (DELETE /api/status). O que já foi
            # verificado é gravado e reportado; os repos restantes não são tocados.
            if is_cancelled(task_id):
                db.commit()
                _encerrar_cancelada(
                    task_id,
                    f"Verificação cancelada pelo usuário após {idx}/{total} repositório(s).",
                    {"atualizados": atualizados, "sem_novidades": sem_novidades, "erros": erros},
                )
                return
            prog = 5 + int((idx / max(total, 1)) * 85)
            atualizar_task(task_id, {"progress": prog, "message": f"Verificando {repo.nome or repo.url} ({idx+1}/{total})..."})

            try:
                sha_atual = get_latest_commit(repo.url)
                if sha_atual is None:
                    erros.append({"url": repo.url, "erro": "Não foi possível obter o commit atual."})
                    continue

                sha_anterior = repo.hash_ultimo_commit or ""

                if sha_atual == sha_anterior:
                    sem_novidades.append({"url": repo.url, "nome": repo.nome})
                    repo.ultima_verificacao = datetime.datetime.now(datetime.timezone.utc)
                    continue

                # app-core#16: sem baseline (nenhum runner de análise grava o hash —
                # repo recém-analisado) não há o que comparar: a 1ª verificação só
                # REGISTRA o commit atual. Antes virava 'atualizado' com pendência de
                # RE (15-30 min) para um repo sem nenhuma atualização detectada.
                if not sha_anterior:
                    repo.hash_ultimo_commit = sha_atual
                    repo.ultima_verificacao = datetime.datetime.now(datetime.timezone.utc)
                    sem_novidades.append({"url": repo.url, "nome": repo.nome})
                    continue

                commits = get_commits_since(repo.url, sha_anterior)

                # Sprint 50 (Bloco B): atualização detectada (sha mudou). Por PADRÃO
                # marca pendência para o usuário DECIDIR a RE completa (aceitar/recusar
                # via /accept_update) — nada de RE silenciosa. AUTO_REVERSA=true
                # preserva o disparo automático (auto-aceito) — retrocompat.
                from backend.config import AUTO_REVERSA as _AUTO_REVERSA_CU
                repo.update_pendente = not _AUTO_REVERSA_CU

                if commits:
                    analysis = analyze_updates(repo.nome or repo.url, commits, local_context)

                    # Sprint 50: CHANGELOG completo em arquivo separado (resolve o teto
                    # de 2000 chars de `ultimas_atualizacoes`).
                    try:
                        from backend.reversa_orchestrator import get_default_orchestrator as _gdo_cl
                        _orq_cl = _gdo_cl()
                        # Pasta = identidade do pipeline (URL), não o nome do LLM (app-core#11).
                        _escrever_changelog(_orq_cl.sdd_base, _pasta_artefatos_do_repo(repo, _orq_cl), commits)
                    except Exception as _cl_e:
                        logger.debug(f"check_updates: changelog falhou: {_cl_e}")

                    # --- INTEGRAÇÃO REVERSA (retrocompat: só sob AUTO_REVERSA=true) ---
                    if _AUTO_REVERSA_CU:
                        try:
                            from backend.reversa_orchestrator import get_default_orchestrator
                            from backend.services.repo_persistence import aplicar_rev_data
                            rev_orch = get_default_orchestrator()
                            rev_data = rev_orch.execute_full_pipeline(
                                repo.url, doc_level="completo",
                                should_cancel=_reversa_should_cancel(task_id),
                            )
                            if rev_data.get("status") in ("Sucesso", "Parcial"):
                                # Sprint 46 Bloco C: keep-most-complete — uma re-execução
                                # mais pobre (ex.: 3B no failover) não rebaixa/apaga docs
                                # já guardados; o status reflete o resultado real.
                                aplicar_rev_data(repo, rev_data, "completo")
                        except Exception as rev_err:
                            logger.error(f"Falha na Engenharia Reversa em background para {repo.url}: {rev_err}")
                            try:
                                repo.reversa_status = f"Exceção: {str(rev_err)[:120]}"
                            except Exception as e:
                                logger.debug(f"check_updates_runner: falha ao gravar reversa_status: {e}")
                    # --------------------------

                    if "error" in analysis:
                        resumo = "; ".join(commits[:5])
                    else:
                        d = analysis.get("data", {})
                        resumo = f"{d.get('resumo_mudancas', '')} | Impacto: {d.get('impacto_nos_projetos', '')} | Ação: {d.get('acao_recomendada', '')}"
                else:
                    resumo = "Repositório atualizado (commits anteriores não rastreados)."

                repo.hash_ultimo_commit = sha_atual
                repo.ultima_verificacao = datetime.datetime.now(datetime.timezone.utc)
                repo.ultimas_atualizacoes = resumo[:2000]
                # Sprint 50: cada item atualizado oferece a RE completa (re_disponivel)
                # e carrega o repo_id para o front chamar /accept_update.
                atualizados.append({
                    "url": repo.url, "nome": repo.nome, "resumo": resumo,
                    "repo_id": repo.id, "re_disponivel": True,
                    "re_pendente": bool(repo.update_pendente),
                })

            except Exception as e:
                erros.append({"url": repo.url, "erro": str(e)})

        db.commit()
        atualizar_task(task_id, {
            "status": "completed",
            "progress": 100,
            "message": f"Verificacao concluida: {len(atualizados)} atualizado(s), {len(sem_novidades)} sem novidades.",
            "result": {"atualizados": atualizados, "sem_novidades": sem_novidades, "erros": erros},
        })

    except Exception as e:
        db.rollback()
        atualizar_task(task_id, {"status": "error", "error": str(e)})
    finally:
        db.close()


# Sprint 23 (Onda 8) — GET /api/check_updates extraído para routers/analyze.py


def update_all_runner(task_id: str, repo_urls: list):
    """Reavalia os repositórios em background."""
    from backend.database import SessionLocal
    from backend.state import is_cancelled
    if _cancelada_antes_de_iniciar(task_id):
        return
    db = SessionLocal()

    total = len(repo_urls)
    repos_status = {url: {"status": "pending"} for url in repo_urls}
    # Merge: mantém o `kind` do router (idempotência de /api/update_all).
    _iniciar_task(task_id, {
        "status": "running",
        "progress": 5,
        "message": f"Iniciando reavaliação de {total} repositórios...",
        "result": None,
        "error": None,
        "repos": repos_status
    })

    try:
        local_context = read_local_context(base_path=PROJECTS_PATH)
        updated_count = 0
        errors = []

        for i, url in enumerate(repo_urls):
            # app-core#9: cancelamento ENTRE itens — os já reavaliados ficam gravados
            # (commit por item); os restantes seguem 'pending' em `repos`.
            if is_cancelled(task_id):
                msg = f"Reavaliação cancelada pelo usuário após {i}/{total} repositório(s)."
                _encerrar_cancelada(task_id, msg, {"message": msg, "updated": updated_count, "errors": errors})
                return
            prog = 10 + int((i / max(total, 1)) * 80)
            repo_name = url.rstrip("/").split("/")[-1]
            repos_status[url] = {"status": "analyzing"}
            atualizar_task(task_id, {
                "progress": prog,
                "message": f"Reavaliando {i+1}/{total}: {repo_name}",
                "repos": repos_status
            })

            repo = db.query(RepositorioAnalisado).filter(RepositorioAnalisado.url == url).first()
            if not repo:
                err_msg = "Repositório não encontrado no BD durante reavaliação."
                repos_status[url] = {"status": "error", "error": err_msg}
                errors.append({"url": url, "error": err_msg})
                continue

            try:
                # app-core#14: recurso do Hugging Face vai para o scanner/analisador de
                # HF (como nos demais runners). Antes passava pelo get_repo_details do
                # GitHub e SEMPRE falhava ('Provedor de repositório não suportado.').
                is_hf = "huggingface.co" in url.lower()
                # 1. Busca detalhes via API (Network bound)
                repos_status[url] = {"status": "analyzing", "message": "Buscando detalhes da API..."}
                atualizar_task(task_id, {"repos": repos_status, "message": f"Reavaliando {i+1}/{total}: {repo_name} [Detalhes API]"})

                repo_details = get_hf_metadata(repo.url) if is_hf else get_repo_details(repo.url)
                if "error" in repo_details:
                    repos_status[url] = {"status": "error", "error": repo_details["error"]}
                    errors.append({"url": repo.url, "error": repo_details["error"]})
                    continue

                # 2. Análise Neural de Aplicabilidade (LLM bound)
                repos_status[url].update({"message": "Análise neural de aplicabilidade..."})
                # app-core#19: progresso DENTRO da fatia deste item (antes 60 fixo: a
                # barra ia 10→60→26→42→60... e voltava a cada repo).
                prog_meio = 10 + int(((i + 0.5) / max(total, 1)) * 80)
                atualizar_task(task_id, {"progress": prog_meio, "message": "Análise neural de aplicabilidade..."})
                result = normalizar_resultado_analise(
                    analyze_hf_resource(repo_details, local_context) if is_hf
                    else analyze_repository(repo_details, local_context)
                )

                # --- INTEGRAÇÃO REVERSA COMPLETA (opt-in via AUTO_REVERSA) ---
                from backend.config import AUTO_REVERSA as _AUTO_REVERSA_UA
                _AUTO_REVERSA_UA = _AUTO_REVERSA_UA and not is_hf  # HF não passa pela Reversa (como em analyze_task_runner)
                if _AUTO_REVERSA_UA:
                    try:
                        import json
                        from backend.reversa_orchestrator import get_default_orchestrator

                        def reversa_prog(msg):
                            repos_status[url].update({"message": f"Reversa: {msg}"})
                            atualizar_task(task_id, {"message": f"Reavaliando {i+1}/{total}: {repo_name} [{msg}]"})

                        rev_orch = get_default_orchestrator()
                        rev_data = rev_orch.execute_full_pipeline(
                            repo.url, on_progress=reversa_prog, doc_level="completo",
                            should_cancel=_reversa_should_cancel(task_id),
                        )

                        if rev_data.get("status") in ("Sucesso", "Parcial"):
                            # Sprint 46 Bloco C: keep-most-complete (não rebaixa docs).
                            from backend.services.repo_persistence import aplicar_rev_data
                            aplicar_rev_data(repo, rev_data, "completo")
                            db.commit()
                        elif rev_data.get("status") == "cancelled":
                            pass  # cancelamento do usuário: a Reversa anterior do card segue valendo
                        else:
                            rev_error_msg = rev_data.get("error", "Erro desconhecido")
                            logger.error(f"Pipeline Reversa retornou erro para {repo.url}: {rev_error_msg}")
                            repos_status[url].update({"reversa_error": rev_error_msg})
                            repo.reversa_state_json = json.dumps({"status": "Erro", "error": rev_error_msg})
                            repo.reversa_status = f"Erro: {rev_error_msg[:120]}"
                            db.commit()
                    except Exception as rev_err:
                        import traceback
                        tb = traceback.format_exc()
                        logger.error(f"Exceção na Reversa para {repo.url}: {rev_err}\n{tb}")
                        repos_status[url].update({"reversa_error": str(rev_err)})
                        repo.reversa_state_json = json.dumps({"status": "Exceção", "error": str(rev_err)})
                        repo.reversa_status = f"Exceção: {str(rev_err)[:120]}"
                        db.commit()
                # --------------------------

                if "error" in result:
                    repos_status[url] = {"status": "error", "error": result["error"]}
                    errors.append({"url": repo.url, "error": result["error"]})
                    continue

                data = result["data"]
                _copiar_campos_do_coletor(data, repo_details)  # vcs-sources#10: licença classificada
                # Sprint 40.3.C — _apply_repo_fields centralizado (helper em
                # services/repo_persistence.py). Antes: 8 linhas de atribuição
                # manual aqui + nos outros 2 runners. Agora: 1 chamada.
                _apply_repo_fields(repo, data, fonte="huggingface" if is_hf else None)
                repo.atualizado_em = datetime.datetime.now(datetime.timezone.utc)
                db.commit()

                # app-core#19: leva o novo veredito (`data`), como o analyze_file_runner —
                # a tabela do lote (updateRepoRow) lê risco/descrição/seguro de `data`;
                # sem ele a linha reavaliada ficava 'Analisado ⚠️' vazia.
                repos_status[url] = {"status": "completed", "acao": "reavaliado", "message": "Concluído!", "data": data}
                updated_count += 1
            except Exception as e:
                # Fix de cascata: rollback ANTES de seguir. Sem isto a sessão fica
                # em rollback pendente e o db.query do próximo item (fora deste
                # try) derruba a task inteira. `url` (não repo.url): após o
                # rollback o objeto expira e reler o atributo iria ao banco.
                db.rollback()
                repos_status[url] = {"status": "error", "error": str(e), "message": "Erro inesperado"}
                errors.append({"url": url, "error": str(e)})

        msg = f"{updated_count} repositório(s) reavaliado(s)."
        atualizar_task(task_id, {
            "status": "completed",
            "progress": 100,
            "message": msg,
            "result": {"message": msg, "updated": updated_count, "errors": errors}
        })

    except Exception as e:
        db.rollback()
        atualizar_task(task_id, {"status": "error", "error": str(e)})
    finally:
        db.close()


# Sprint 23 (Onda 8) — POST /api/update_all extraído para routers/analyze.py


def analyze_file_runner(task_id: str, filename: str, github_urls: list, skill_blocks: list):
    """Analisa repositórios e skills extraídos de um arquivo enviado, em background."""
    from backend.database import SessionLocal
    import concurrent.futures  # R2: timeout wall-clock por repo
    import contextvars  # R2: a thread-worker herda current_task_id
    from backend.state import current_task_id, is_cancelled  # R4: cancelamento
    from backend.config import REPO_ANALYSIS_TIMEOUT_S  # R2: teto de tempo
    if _cancelada_antes_de_iniciar(task_id):
        return
    # R4 (robustez batch): registra a task corrente no ContextVar para que o
    # cancel-check de _call_llm_with_fallback funcione neste runner também.
    # Antes só analyze_task_runner setava isso, então DELETE /api/status não
    # abortava o batch — o usuário só conseguia parar reiniciando o servidor.
    current_task_id.set(task_id)
    db = SessionLocal()
    total = len(github_urls) + len(skill_blocks)
    repos = {url: {"status": "pending"} for url in github_urls}
    _iniciar_task(task_id, {"status": "running", "progress": 5, "message": f"Iniciando análise: {len(github_urls)} repositórios e {len(skill_blocks)} skills...", "result": None, "error": None, "repos": repos})

    try:
        results = {"repos_analisados": [], "skills_analisadas": [], "errors": []}
        local_context = read_local_context(base_path=PROJECTS_PATH)
        # R2: repos que estouraram o teto, com o future do worker abandonado
        # (url, is_hf, future, detalhes) — colhidos no fim do laço se terminarem a tempo.
        _atrasados = []

        def _persistir_repo(url: str, analysis: dict, is_hf: bool, detalhes: dict | None = None) -> None:
            """Grava a análise do repo (novo/reavaliado), injeta nos Radars e
            registra o desfecho em `repos`/`results`. Usado no laço e na colheita
            tardia do R2 (análise que terminou depois do teto)."""
            data = analysis["data"]
            _copiar_campos_do_coletor(data, detalhes)  # vcs-sources#10: licença classificada
            # Marca o status Reversa como pendente; o pipeline pesado deve ser disparado
            # depois via POST /api/reversa/batch ou /api/reversa/analyze por URL especifica.
            data["reversa_status"] = "Pendente — use /api/reversa/batch para gerar artefatos"

            # Sprint 40.3.C — _apply_repo_fields centralizado em ambos
            # os caminhos (registro existente E registro novo). Antes:
            # ~60 linhas de atribuição manual divididas em 2 blocos.
            fonte_atual = "huggingface" if is_hf else "github"
            existing = db.query(RepositorioAnalisado).filter(RepositorioAnalisado.url == url).first()
            if existing:
                _apply_repo_fields(existing, data, fonte=fonte_atual)
                existing.atualizado_em = datetime.datetime.now(datetime.timezone.utc)
                acao = "reavaliado"
            else:
                novo = RepositorioAnalisado(url=url)
                _apply_repo_fields(novo, data, fonte=fonte_atual)
                db.add(novo)
                acao = "novo"
            db.commit()

            # Injeção Automática no Radar
            aplicabilidade = data.get("aplicabilidade", "")
            mencionados = extract_projects_from_text(aplicabilidade)
            for proj in mencionados:
                update_project_radar(
                    project_name=proj,
                    item_name=data.get("repositorio") or data.get("recurso") or data.get("name") or "Repositório",
                    item_url=url,
                    analysis_data=data
                )

            repos[url] = {"status": "done", "acao": acao, "data": data}
            results["repos_analisados"].append({"url": url, "nome": data.get("repositorio") or data.get("recurso") or data.get("name") or "", "acao": acao})

        def _encerrar_se_cancelado(onde: str) -> bool:
            """R4 / app-core#8: cancelamento cooperativo ENTRE itens (repos, colheita
            tardia, skills, fim do lote). O que já terminou fica salvo (commit por
            item); depois do cancel nada novo é gravado, a Reversa em background não
            é disparada e o status final é 'cancelled' (antes, um cancel durante o
            último repo ou no laço de skills virava 'completed')."""
            if not is_cancelled(task_id):
                return False
            atualizar_task(task_id, {
                "status": "cancelled",
                "message": f"Cancelado pelo usuário {onde}.",
                "repos": repos,
                "result": results,
            })
            return True

        for i, url in enumerate(github_urls):
            # R4 (robustez batch): cancel-check no topo do loop. Permite ao
            # usuário abortar via DELETE /api/status sem precisar matar o
            # servidor. Os repos já analisados ficam salvos (commit por item).
            if _encerrar_se_cancelado(f"após {i}/{len(github_urls)} repositórios"):
                return
            prog = 10 + int((i / max(total, 1)) * 80)
            is_hf = "huggingface.co" in url.lower()
            repo_name = url.rstrip("/").split("/")[-1]
            repos[url] = {"status": "analyzing"}
            atualizar_task(task_id, {"progress": prog, "message": f"{'IA Resource' if is_hf else 'Repo'} {i+1}/{len(github_urls)}: {repo_name}", "repos": repos})
            try:
                existing_check = db.query(RepositorioAnalisado).filter(RepositorioAnalisado.url == url).first()
                if existing_check and existing_check.descricao:
                    repos[url] = {"status": "done", "acao": "cache", "data": {
                        "repositorio": existing_check.nome,
                        "descricao_simplificada": existing_check.descricao,
                        "seguro": existing_check.seguro,
                        "nivel_risco": existing_check.nivel_risco,
                        "observacoes_seguranca": existing_check.observacoes_seguranca,
                        "aplicabilidade": existing_check.aplicabilidade,
                        "cuidados_implementacao": existing_check.cuidados,
                        "licenca_comercial": existing_check.licenca_comercial or "",
                        "vram_estimada": existing_check.vram_estimada or "",
                    }}
                    results["repos_analisados"].append({"url": url, "nome": existing_check.nome, "acao": "cache"})
                    continue

                # R2 (robustez batch): teto de tempo WALL-CLOCK por repo. O
                # read-timeout do requests com stream=True nunca dispara durante
                # geração longa (reseta a cada chunk), então um repo lento podia
                # prender o lote inteiro. Aqui damos um deadline real: se a
                # análise não terminar em REPO_ANALYSIS_TIMEOUT_S, marcamos erro
                # e seguimos para o próximo repo. (signal.alarm não funciona no
                # Windows; usamos ThreadPoolExecutor.future.result(timeout=...).)
                # url/detalhes entram como default: o worker abandonado no teto
                # continua rodando enquanto o laço avança para outros repos.
                if is_hf:
                    repo_details = get_hf_metadata(url)

                    def _progresso_hf(t, _url=url):
                        # Só a MENSAGEM do item, e só enquanto ele ainda está
                        # 'analyzing': o streaming chama o callback até o fim da
                        # geração, e o worker abandonado pelo teto R2 trocava o item
                        # inteiro — o Timeout (ou o 'done') voltava a 'analyzing'.
                        item = repos.get(_url)
                        if isinstance(item, dict) and item.get("status") == "analyzing":
                            item["message"] = f"Extraindo specs... ({t} tokens)"

                    def _do_analysis(_details=repo_details):
                        return analyze_hf_resource(_details, local_context, progress_callback=_progresso_hf)
                else:
                    repo_details = get_repo_details(url)

                    def _do_analysis(_details=repo_details):
                        return analyze_repository(_details, local_context)

                if isinstance(repo_details, dict) and "error" in repo_details:
                    repos[url] = {"status": "error", "error": repo_details["error"]}
                    results["errors"].append({"tipo": "repo", "item": url, "error": repo_details["error"]})
                    continue

                # NÃO usar o executor como context manager: o `__exit__` chama
                # shutdown(wait=True) e ESPERAVA a análise lenta terminar — o teto
                # nunca cortava e, no fim, o resultado pronto era descartado
                # (mesma armadilha documentada em _run_pipeline_with_walltime).
                # copy_context: a thread-worker enxerga current_task_id (cancel-check
                # R4 e telemetria da camada LLM).
                _ex = concurrent.futures.ThreadPoolExecutor(max_workers=1)
                _fut = _ex.submit(contextvars.copy_context().run, _do_analysis)
                try:
                    analysis = normalizar_resultado_analise(_fut.result(timeout=REPO_ANALYSIS_TIMEOUT_S))
                except concurrent.futures.TimeoutError:
                    msg = (f"Timeout: análise excedeu {REPO_ANALYSIS_TIMEOUT_S}s "
                           f"(modelo lento ou repo muito grande). Repo pulado.")
                    repos[url] = {"status": "error", "error": msg}
                    results["errors"].append({"tipo": "repo", "item": url, "error": msg})
                    # O worker não é morto (Python não mata threads): se a análise
                    # terminar enquanto o lote ainda roda, é aproveitada no fim do laço.
                    _atrasados.append((url, is_hf, _fut, repo_details))
                    continue
                finally:
                    _ex.shutdown(wait=False, cancel_futures=True)

                # Cancelado durante o item: a falha é a recusa da camada LLM ao
                # cancelamento (R4), não um erro do repo — o item fica 'cancelled'
                # e o topo do laço (ou o fim do lote) encerra a task.
                if is_cancelled(task_id) and (not isinstance(analysis, dict) or "error" in analysis):
                    repos[url] = {"status": "cancelled"}
                    continue

                if "error" in repo_details or "error" in analysis:
                    err_msg = repo_details.get("error") or analysis.get("error")
                    repos[url] = {"status": "error", "error": err_msg}
                    results["errors"].append({"tipo": "repo", "item": url, "error": err_msg})
                    continue

                _persistir_repo(url, analysis, is_hf, repo_details)

            except Exception as e:
                # Fix de cascata (como em scan_projects_runner): rollback ANTES de
                # seguir. Sem isto, uma falha de persistência (NOT NULL, 'database
                # is locked'...) deixa a sessão suja e TODOS os itens seguintes
                # falham com "transaction has been rolled back".
                db.rollback()
                repos[url] = {"status": "error", "error": str(e)}
                results["errors"].append({"tipo": "repo", "item": url, "error": str(e)})

        if _encerrar_se_cancelado(f"após {len(github_urls)}/{len(github_urls)} repositórios"):
            return

        # R2: colheita tardia. Um repo que estourou o teto NÃO é descartado se a
        # análise do worker abandonado terminou enquanto o lote andava (sem esperar:
        # quem ainda não terminou continua como Timeout).
        for url, is_hf, _fut, detalhes in _atrasados:
            if not _fut.done() or _fut.cancelled() or _fut.exception() is not None:
                continue
            analysis = normalizar_resultado_analise(_fut.result())
            if not isinstance(analysis, dict) or "error" in analysis or "data" not in analysis:
                continue
            try:
                _persistir_repo(url, analysis, is_hf, detalhes)
            except Exception as e:
                db.rollback()  # sessão limpa para os itens seguintes
                repos[url] = {"status": "error", "error": str(e)}
                continue
            # Aproveitado: o Timeout provisório sai do relatório de erros.
            results["errors"] = [err for err in results["errors"]
                                 if not (err.get("tipo") == "repo" and err.get("item") == url)]

        for j, skill_block in enumerate(skill_blocks):
            if _encerrar_se_cancelado(f"após {j}/{len(skill_blocks)} skills"):
                return
            prog = 10 + int(((len(github_urls) + j) / max(total, 1)) * 80)
            atualizar_task(task_id, {"progress": prog, "message": f"Skill {j+1}/{len(skill_blocks)}: {skill_block['nome']}"})
            try:
                skill_data = {
                    "nome": skill_block["nome"],
                    "arquivo": filename,
                    "projeto": "Arquivo Enviado",
                    "caminho": f"upload://{filename}/{skill_block['nome']}",
                    "conteudo": skill_block["conteudo"],
                }
                analysis = analyze_skill(skill_data, local_context)
                if "error" in analysis:
                    results["errors"].append({"tipo": "skill", "item": skill_block["nome"], "error": analysis["error"]})
                    continue
                data = analysis["data"]
                caminho_key = skill_data["caminho"]
                existing = db.query(SkillAnalisada).filter(SkillAnalisada.caminho == caminho_key).first()
                if existing:
                    existing.nome = data.get("skill", existing.nome)
                    existing.projeto = data.get("projeto_origem", "Arquivo Enviado")
                    existing.descricao = data.get("descricao_simplificada", "")
                    existing.seguro = data.get("seguro", "Indeterminado")
                    existing.nivel_risco = data.get("nivel_risco", "Desconhecido")
                    existing.observacoes_seguranca = data.get("observacoes_seguranca", "")
                    existing.aplicabilidade = data.get("aplicabilidade", "")
                    existing.cuidados = data.get("cuidados_implementacao", "")
                    existing.atualizado_em = datetime.datetime.now(datetime.timezone.utc)
                    results["skills_analisadas"].append({"nome": skill_block["nome"], "acao": "reavaliada"})
                else:
                    db.add(SkillAnalisada(
                        caminho=caminho_key,
                        nome=data.get("skill", skill_block["nome"]),
                        projeto=data.get("projeto_origem", "Arquivo Enviado"),
                        descricao=data.get("descricao_simplificada", ""),
                        seguro=data.get("seguro", "Indeterminado"),
                        nivel_risco=data.get("nivel_risco", "Desconhecido"),
                        observacoes_seguranca=data.get("observacoes_seguranca", ""),
                        aplicabilidade=data.get("aplicabilidade", ""),
                        cuidados=data.get("cuidados_implementacao", ""),
                    ))
                    results["skills_analisadas"].append({"nome": skill_block["nome"], "acao": "nova"})
                db.commit()

                # Injeção Automática no Radar (Skills)
                aplicabilidade = data.get("aplicabilidade", "")
                mencionados = extract_projects_from_text(aplicabilidade)
                for proj in mencionados:
                    update_project_radar(
                        project_name=proj,
                        item_name=data.get("skill", skill_block["nome"]),
                        item_url=skill_data["caminho"],
                        analysis_data=data
                    )
            except Exception as e:
                db.rollback()  # Fix de cascata (ver laço de repositórios acima).
                results["errors"].append({"tipo": "skill", "item": skill_block["nome"], "error": str(e)})

        total_done = len(results["repos_analisados"]) + len(results["skills_analisadas"])
        results["message"] = f"{total_done} item(ns) analisado(s) de '{filename}'."
        # Cancel durante o ÚLTIMO item: não sobrescreve com 'completed' nem dispara Reversa.
        if _encerrar_se_cancelado("ao fim do lote"):
            return
        # Reversa em background (não bloqueia o runner) — app-core#10: SÓ com
        # AUTO_REVERSA=true (opt-in da Sprint 23.1; sem ele o repo fica 'Pendente — use
        # /api/reversa/batch', como gravado acima) e só para repos NOVOS fora do
        # Hugging Face (hits de cache/reavaliados já têm ou geram a doc sob demanda;
        # HF fica fora da Reversa, como em analyze_task_runner). Antes disparava o
        # pipeline completo (15-30 min cada) para TODA URL tratada, sempre.
        from backend.config import AUTO_REVERSA
        urls_para_reversa = [
            r["url"] for r in results["repos_analisados"]
            if AUTO_REVERSA and r.get("acao") == "novo" and r.get("url", "").startswith("http")
            and "huggingface.co" not in r["url"].lower()
        ]
        if urls_para_reversa:
            import threading
            reversa_task_id = str(uuid.uuid4())
            results["reversa_task_id"] = reversa_task_id
            results["reversa_url_count"] = len(urls_para_reversa)
            threading.Thread(
                target=_reversa_lista_runner,
                args=(reversa_task_id, urls_para_reversa, "completo"),
                daemon=True,
            ).start()
        msg_final = "Análise do arquivo concluída!" + (" Reversa em background." if urls_para_reversa else "")
        atualizar_task(task_id, {"status": "completed", "progress": 100, "message": msg_final, "result": results})

    except Exception as e:
        db.rollback()
        atualizar_task(task_id, {"status": "error", "error": str(e)})
    finally:
        db.close()


def _reversa_lista_runner(task_id: str, urls: list, doc_level: str, paths_locais: list | None = None):
    """Aplica o pipeline Reversa a uma lista de URLs (e, opcionalmente, de projetos
    locais) em background separado. Usado pelo analyze_file_runner e pelo
    scan_projects_runner para nao bloquear o runner principal.

    O resultado de cada URL é gravado no RepositorioAnalisado (keep-most-complete).
    `paths_locais` (scan_projects): os projetos locais rodam ANTES das URLs; não há
    linha de banco para eles — os artefatos ficam em `_reversa_sdd`. (app-core#6:
    o `_bg` próprio do scan só contava status e nunca gravava as URLs no banco.)"""
    from backend.database import SessionLocal
    from backend.reversa_orchestrator import get_default_orchestrator
    from backend.state import is_cancelled
    if _cancelada_antes_de_iniciar(task_id):
        return
    paths_locais = list(paths_locais or [])
    alvos = [(lp, True) for lp in paths_locais] + [(u, False) for u in urls]
    total = len(alvos)
    db = SessionLocal()
    rev_orch = get_default_orchestrator()
    _iniciar_task(task_id, {
        "status": "running", "progress": 1,
        "message": (f"Reversa em background: {len(paths_locais)} projeto(s) local(is) + {len(urls)} URL(s)"
                    if paths_locais else f"Reversa em background: 0/{len(urls)}"),
        "result": None, "error": None,
    })
    sucesso, parcial, erro = 0, 0, 0
    erros = []

    def _parcial() -> dict:
        return {"sucesso": sucesso, "parcial": parcial, "erro": erro, "erros": erros}

    try:
        for i, (alvo, local) in enumerate(alvos):
            # Cancelamento ENTRE itens (DELETE /api/status/{reversa_task_id}).
            if is_cancelled(task_id):
                _encerrar_cancelada(task_id, f"Reversa em background cancelada pelo usuário após {i}/{total}.", _parcial())
                return
            prog = 5 + int((i / max(total, 1)) * 90)
            atualizar_task(task_id, {
                "progress": prog,
                "message": f"Reversa local [{alvo}]" if local else f"Reversa em background {i+1}/{total}: {alvo}",
            })
            chave = "path" if local else "url"
            try:
                if local:
                    rev_data = rev_orch.execute_full_pipeline(
                        alvo, local_path=alvo, doc_level=doc_level,
                        should_cancel=_reversa_should_cancel(task_id),
                    )
                else:
                    rev_data = rev_orch.execute_full_pipeline(
                        alvo, doc_level=doc_level, should_cancel=_reversa_should_cancel(task_id),
                    )
                status = rev_data.get("status")
                if status == "Sucesso":
                    sucesso += 1
                elif status == "Parcial":
                    parcial += 1
                elif status == "cancelled":
                    pass  # cancelamento do usuário não é erro (o laço encerra a task)
                else:
                    erro += 1
                    erros.append({chave: alvo, "error": _erro_do_pipeline(rev_data)})
                if local:
                    continue
                # Atualiza o repo no banco com o que foi gerado
                repo = db.query(RepositorioAnalisado).filter(RepositorioAnalisado.url == alvo).first()
                if repo and status in ("Sucesso", "Parcial"):
                    # Sprint 46 Bloco C: keep-most-complete — um re-run mais pobre
                    # não troca um doc longo por um curto nem zera regras/estado/pasta.
                    from backend.services.repo_persistence import aplicar_rev_data
                    aplicar_rev_data(repo, rev_data, doc_level)
                    db.commit()
            except Exception as e:
                db.rollback()  # sessão limpa para o próximo alvo
                erro += 1
                erros.append({chave: alvo, "error": str(e)})
        if is_cancelled(task_id):  # cancel durante o último item
            _encerrar_cancelada(task_id, f"Reversa em background cancelada pelo usuário após {total}/{total}.", _parcial())
            return
        atualizar_task(task_id, {
            "status": "completed", "progress": 100,
            "message": f"Reversa em background concluida: {sucesso} sucesso, {parcial} parcial, {erro} erro.",
            "result": _parcial(),
        })
    except Exception as e:
        atualizar_task(task_id, {"status": "error", "error": str(e)})
    finally:
        db.close()


# Sprint 23 (Onda 8) — POST /api/analyze_file extraído para routers/analyze.py
# Sprint 23 (Onda 6) — GET /api/projects extraído para routers/projects.py


def scan_projects_runner(task_id: str, project_name: str):
    """Varre um ou todos os projetos locais em background, extrai URLs e skills e os analisa via LLM."""
    from backend.database import SessionLocal
    from backend.state import is_cancelled
    if _cancelada_antes_de_iniciar(task_id):
        return
    db = SessionLocal()
    # Merge: mantém o `kind` (scan_projects:<projeto>) gravado pelo router.
    _iniciar_task(task_id, {"status": "running", "progress": 10, "message": f"Iniciando escaneamento: {project_name}...", "result": None, "error": None})

    try:
        atualizar_task(task_id, {"progress": 20, "message": "Mapeando diretórios e listando arquivos..."})
        projects_to_scan = list_local_projects(PROJECTS_PATH) if project_name.lower() == "todos" else [project_name]

        if not projects_to_scan:
            atualizar_task(task_id, {"status": "error", "error": "Nenhum projeto encontrado para escanear."})
            return

        # URL -> projetos onde ela foi encontrada (ordem de descoberta). A injeção
        # obrigatória no Radar vai para esses projetos — antes a URL entrava num set
        # sem origem e era injetada no `proj` que sobrava do laço (o ÚLTIMO projeto).
        all_found_urls: dict[str, set[str]] = {}
        all_found_skills = []
        total_projs = len(projects_to_scan)

        for idx, proj in enumerate(projects_to_scan):
            # progresso de 20% a 50% distribuído entre os projetos
            prog = 20 + int((idx / max(total_projs, 1)) * 30)
            atualizar_task(task_id, {"progress": prog, "message": f"Extraindo links e textos de {proj}..."})

            proj_path = os.path.join(PROJECTS_PATH, proj)
            for f in read_project_files(proj_path):
                for u in find_repo_urls(f["texto"]):
                    all_found_urls.setdefault(u, set()).add(proj)
                for s in find_skill_blocks(f["texto"]):
                    s["projeto_origem"] = proj
                    s["arquivo_origem"] = os.path.basename(f["caminho"])
                    # Caminho relativo COMPLETO do arquivo (ex.: skills/<a>/SKILL.md):
                    # o basename sozinho colidia entre skills (UNIQUE em caminho).
                    s["caminho_origem"] = os.path.join(proj, os.path.relpath(f["caminho"], proj_path))
                    # Dedup por projeto+nome (a mesma skill citada em 2 arquivos do
                    # projeto conta uma vez); homônimas de projetos DIFERENTES são
                    # skills distintas no modo 'todos' (antes a 2ª era descartada).
                    if not any(ex["projeto_origem"] == proj and ex["nome"].lower() == s["nome"].lower()
                               for ex in all_found_skills):
                        all_found_skills.append(s)

        if not all_found_urls and not all_found_skills:
            atualizar_task(task_id, {"status": "error", "error": f"Nenhum repositório ou skill encontrado em: {project_name}"})
            return

        atualizar_task(task_id, {"progress": 60, "message": f"Detectadas {len(all_found_urls)} URLs e {len(all_found_skills)} Skills. Iniciando análise neural..."})

        results = {"repos_analisados": [], "skills_analisadas": [], "errors": [], "reversa_local": []}
        local_context = read_local_context(base_path=PROJECTS_PATH)
        # A Reversa dos projetos locais e das URLs roda DEPOIS, numa task própria em
        # background (não bloqueia a varredura): cada projeto escaneado gera sua
        # documentação Reversa (Blueprint: "incorporada ao scan_projects_runner").
        # POST /api/reversa/analyze_local continua disponível para um projeto avulso.

        def _encerrar_se_cancelado(onde: str) -> bool:
            """Cancelamento ENTRE itens (como nos demais lotes): o que já foi
            analisado fica salvo; nada novo é analisado nem a Reversa é disparada."""
            if not is_cancelled(task_id):
                return False
            _encerrar_cancelada(task_id, f"Varredura cancelada pelo usuário {onde}.", results)
            return True

        url_list = list(all_found_urls)
        total_urls = len(url_list)
        for i, url in enumerate(url_list):
            if _encerrar_se_cancelado(f"após {i}/{total_urls} URL(s)"):
                return
            # progresso de 60% a 75% distribuído entre as URLs
            prog = 60 + int((i / max(total_urls, 1)) * 15)
            is_hf = "huggingface.co" in url.lower()
            atualizar_task(task_id, {"progress": prog, "message": f"Analisando {('IA ' if is_hf else '')}item {i+1}/{total_urls}: {url}"})
            try:
                if is_hf:
                    repo_details = get_hf_metadata(url)
                    analysis_result = analyze_hf_resource(
                        repo_details,
                        local_context,
                        progress_callback=lambda t: atualizar_task(task_id, {"message": f"Análise HF {i+1}/{total_urls}: {url} ({t} tokens)"})
                    )
                else:
                    repo_details = get_repo_details(url)
                    analysis_result = analyze_repository(
                        repo_details,
                        local_context,
                        progress_callback=lambda t: atualizar_task(task_id, {"message": f"Análise neural {i+1}/{total_urls}: {url} ({t} tokens)"})
                    )
                normalizar_resultado_analise(analysis_result)

                if "error" in repo_details or "error" in analysis_result:
                    err_msg = repo_details.get("error") or analysis_result.get("error")
                    results["errors"].append({"tipo": "repositorio", "item": url, "error": err_msg})
                    continue

                data = analysis_result["data"]
                coerce_data_text_fields(data)  # normaliza aplicabilidade/cuidados (lista->texto)
                _copiar_campos_do_coletor(data, repo_details)  # vcs-sources#10: licença classificada
                # Sprint 40.3.C — _apply_repo_fields centralizado.
                fonte_atual = "huggingface" if is_hf else "github"
                existing = db.query(RepositorioAnalisado).filter(RepositorioAnalisado.url == url).first()
                nome_para_log = (
                    data.get("repositorio") or data.get("recurso") or data.get("name") or ""
                )
                if existing:
                    _apply_repo_fields(existing, data, fonte=fonte_atual)
                    existing.atualizado_em = datetime.datetime.now(datetime.timezone.utc)
                    acao = "reavaliado"
                else:
                    novo = RepositorioAnalisado(url=url)
                    _apply_repo_fields(novo, data, fonte=fonte_atual)
                    db.add(novo)
                    acao = "novo"

                db.commit()
                # Só entra no resultado (e na fila da Reversa em background) o que
                # foi de fato gravado — antes era anexado ANTES do commit.
                results["repos_analisados"].append(
                    {"url": url, "nome": nome_para_log, "acao": acao}
                )

                # Injeção Automática no Radar (Scan de Projeto)
                # Injetamos obrigatoriamente em CADA projeto onde a URL foi encontrada
                # (com 'Todos', antes ia tudo para o último projeto da lista).
                origens = all_found_urls.get(url) or set()
                for proj_origem in sorted(origens):
                    update_project_radar(
                        project_name=proj_origem,
                        item_name=data.get("repositorio") or data.get("recurso") or data.get("name") or "Repositório",
                        item_url=url,
                        analysis_data=data
                    )

                # E também em outros projetos mencionados
                aplicabilidade = data.get("aplicabilidade", "")
                mencionados = extract_projects_from_text(aplicabilidade)
                for m_proj in mencionados:
                    if m_proj not in origens:
                        update_project_radar(project_name=m_proj, item_name=data.get("repositorio") or data.get("recurso") or data.get("name") or "Repositório", item_url=url, analysis_data=data)

            except Exception as e:
                # Fix de cascata: rollback ANTES de seguir. Sem isto, uma falha de
                # persistência (ex.: bind error) deixa a sessão suja e TODOS os
                # itens seguintes falham com "transaction has been rolled back".
                db.rollback()
                results["errors"].append({"tipo": "repositorio", "item": url, "error": str(e)})

        total_skills = len(all_found_skills)
        for j, skill_block in enumerate(all_found_skills):
            if _encerrar_se_cancelado(f"após {j}/{total_skills} skill(s)"):
                return
            # progresso de 75% a 90% distribuído entre as skills
            prog = 75 + int((j / max(total_skills, 1)) * 15)
            atualizar_task(task_id, {"progress": prog, "message": f"Analisando skill {j+1}/{total_skills}: {skill_block['nome']}"})
            try:
                analysis_result = analyze_skill(
                    skill_block,
                    local_context,
                    progress_callback=lambda t: atualizar_task(task_id, {"message": f"Skill {j+1}/{total_skills}: {skill_block['nome']} ({t} tokens)"})
                )
                if "error" in analysis_result:
                    results["errors"].append({"tipo": "skill", "item": skill_block["nome"], "error": analysis_result["error"]})
                    continue

                data = analysis_result["data"]
                coerce_data_text_fields(data)  # normaliza aplicabilidade/cuidados (lista->texto)
                # Chave ÚNICA por skill (SkillAnalisada.caminho é UNIQUE): caminho
                # relativo completo do arquivo + nome da skill. Antes era
                # projeto+basename, que colidia com vários '# Skill:' no mesmo arquivo
                # e com skills/<a>/SKILL.md x skills/<b>/SKILL.md. A busca é SÓ pela
                # chave: o `nome` gravado vem do LLM (data['skill']) e pode diferir do
                # nome parseado — filtrar por ele fazia a re-varredura errar a busca.
                caminho_key = f"{skill_block['caminho_origem']}#{skill_block['nome']}"
                existing = db.query(SkillAnalisada).filter(SkillAnalisada.caminho == caminho_key).first()

                if existing:
                    existing.descricao = data.get("descricao_simplificada", "")
                    existing.seguro = data.get("seguro", "Indeterminado")
                    existing.nivel_risco = data.get("nivel_risco", "Desconhecido")
                    existing.observacoes_seguranca = data.get("observacoes_seguranca", "")
                    existing.aplicabilidade = data.get("aplicabilidade", "")
                    existing.cuidados = data.get("cuidados_implementacao", "")
                    existing.atualizado_em = datetime.datetime.now(datetime.timezone.utc)
                    acao = "reavaliada"
                else:
                    db.add(SkillAnalisada(
                        caminho=caminho_key,
                        nome=data.get("skill", skill_block["nome"]),
                        projeto=data.get("projeto_origem", "Arquivo Enviado"),
                        descricao=data.get("descricao_simplificada", ""),
                        seguro=data.get("seguro", "Indeterminado"),
                        nivel_risco=data.get("nivel_risco", "Desconhecido"),
                        observacoes_seguranca=data.get("observacoes_seguranca", ""),
                        aplicabilidade=data.get("aplicabilidade", ""),
                        cuidados=data.get("cuidados_implementacao", ""),
                    ))
                    acao = "nova"

                db.commit()
                # Só depois do commit: a skill que falha não aparece mais como 'nova'
                # E como erro ao mesmo tempo.
                results["skills_analisadas"].append({"nome": skill_block["nome"], "acao": acao})

                # Injeção Automática no Radar (Skill Scan)
                update_project_radar(
                    project_name=skill_block["projeto_origem"],
                    item_name=data.get("skill", skill_block["nome"]),
                    item_url=caminho_key,
                    analysis_data=data
                )

                # Outros mencionados
                aplicabilidade = data.get("aplicabilidade", "")
                mencionados = extract_projects_from_text(aplicabilidade)
                for m_proj in mencionados:
                    if m_proj != skill_block["projeto_origem"]:
                        update_project_radar(project_name=m_proj, item_name=data.get("skill", skill_block["nome"]), item_url=caminho_key, analysis_data=data)

            except Exception as e:
                db.rollback()  # Fix de cascata (ver loop de repositórios acima).
                results["errors"].append({"tipo": "skill", "item": skill_block["nome"], "error": str(e)})

        atualizar_task(task_id, {"progress": 95, "message": "Salvando dados no banco local..."})
        db.commit()

        total = len(results["repos_analisados"]) + len(results["skills_analisadas"])
        results["message"] = f"{total} item(ns) encontrado(s) e analisado(s)."
        if _encerrar_se_cancelado("ao fim da varredura"):
            return

        # Dispara Reversa em background separado: para cada projeto local escaneado e para cada URL nova.
        # app-core#6: usa o MESMO runner de lista do analyze_file, que grava o resultado
        # de cada URL no RepositorioAnalisado (keep-most-complete) — o `_bg` antigo só
        # contava status e os cards ficavam sem os docs gerados.
        try:
            import threading
            urls_para_reversa = [r["url"] for r in results["repos_analisados"] if r.get("url", "").startswith("http")]
            paths_locais = [
                os.path.join(PROJECTS_PATH, p) for p in projects_to_scan
                if os.path.isdir(os.path.join(PROJECTS_PATH, p))
            ]
            if urls_para_reversa or paths_locais:
                reversa_task_id = str(uuid.uuid4())
                results["reversa_task_id"] = reversa_task_id
                results["reversa_url_count"] = len(urls_para_reversa)
                results["reversa_local_count"] = len(paths_locais)
                threading.Thread(
                    target=_reversa_lista_runner,
                    args=(reversa_task_id, urls_para_reversa, "completo"),
                    kwargs={"paths_locais": paths_locais},
                    daemon=True,
                ).start()
        except Exception as bg_err:
            logger.error(f"Falha ao agendar Reversa em background no scan_projects: {bg_err}")

        atualizar_task(task_id, {"status": "completed", "progress": 100, "message": "Varredura concluída! Reversa em background.", "result": results})

    except Exception as e:
        db.rollback()
        atualizar_task(task_id, {"status": "error", "error": str(e)})
    finally:
        db.close()


# Sprint 23 (Onda 6) — endpoints extraídos:
# - POST /api/scan_projects → routers/projects.py
# - POST /api/skills/scan, GET /api/skills/history, POST /api/skills/update_all,
#   DELETE /api/skills/{skill_id} → routers/skills.py


# Sprint 23 (Onda 7) — 5 endpoints de busca/processamento extraídos para
# routers/search_proactive.py:
# - POST /api/proactive_search
# - POST /api/directed_search
# - POST /api/process_roadmaps
# - POST /api/push_suggestions
# - POST /api/translate_responses


# Sprint 23 (Onda 9) — schemas + endpoints reversa extraídos para routers/reversa.py
# Pydantic schemas (OpenFolderRequest, ReversaLocalRequest, ScanLocalRequest,
# ReversaAnalyzeRequest, ReversaBatchRequest, ReversaChatRequest) e 15 endpoints
# /api/reversa/* foram movidos. Os runners (_reversa_url_runner,
# _reversa_local_runner, _local_scan_runner, _reversa_batch_runner,
# _reversa_single_runner) permanecem aqui — routers fazem late import.


def _run_pipeline_with_walltime(fn):
    """Executa fn() (pipeline Reversa) com teto wall-clock REVERSA_PIPELINE_TIMEOUT_S.

    Espelha o R2 do batch (analyze_file_runner): os runners de reversa chamavam
    execute_full_pipeline DIRETO, sem teto, então uma geração lenta-mas-constante
    (modelo em CPU) prendia a task por HORAS. Aqui damos um deadline real via
    ThreadPoolExecutor.future.result(timeout=...) — `signal.alarm` não funciona no
    Windows. Levanta TimeoutError ao estourar (em py3.11+, concurrent.futures.
    TimeoutError É o TimeoutError builtin — o projeto roda 3.12 — então o chamador
    captura `TimeoutError`).

    NÃO usamos o executor como context manager: o `__exit__` chama
    `shutdown(wait=True)`, que BLOQUEARIA até o worker terminar, anulando o teto
    (o TimeoutError ficaria preso esperando o pipeline lento). Em vez disso,
    `shutdown(wait=False, cancel_futures=True)` no finally devolve o controle ao
    usuário IMEDIATAMENTE no timeout. O .result(timeout) NÃO mata a thread worker
    (Python não mata threads); quem realmente a libera é o OLLAMA_GEN_DEADLINE_S
    (deadline de geração). Os dois são complementares.

    A thread-worker roda `fn` numa CÓPIA do contexto do chamador
    (`contextvars.copy_context`): threads do ThreadPoolExecutor não herdam
    ContextVars, e sem isto a camada LLM via `current_task_id=None` dentro do
    pipeline — a escolha force_provider/force_model do advisor, a telemetria
    `llm_info` e o cancel-check entre chamadas LLM ficavam sem efeito.
    """
    import concurrent.futures
    import contextvars
    from backend.config import REVERSA_PIPELINE_TIMEOUT_S
    _ex = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    try:
        return _ex.submit(contextvars.copy_context().run, fn).result(timeout=REVERSA_PIPELINE_TIMEOUT_S)
    finally:
        # wait=False: no timeout não esperamos o worker lento; ele termina sozinho
        # quando o deadline de geração liberar a chamada Ollama em curso.
        _ex.shutdown(wait=False, cancel_futures=True)


def _reversa_timeout_error(task_id: str) -> None:
    """Marca a task como erro honesto após estourar o teto wall-clock da reversa."""
    from backend.config import REVERSA_PIPELINE_TIMEOUT_S
    atualizar_task(task_id, {
        "status": "error", "progress": 100,
        "error": (f"Pipeline Reversa excedeu {REVERSA_PIPELINE_TIMEOUT_S}s "
                  f"(modelo lento ou host em CPU). Verifique a GPU do host Ollama "
                  f"ou ajuste OLLAMA_GEN_DEADLINE_S / REVERSA_PIPELINE_TIMEOUT_S."),
    })


def _make_reversa_progress_cb(task_id: str, initial_pct: int = 5):
    """Callback de progresso POR-FASE (fix do "60% travado").

    Antes, o cb gravava progress=60 FIXO para qualquer rótulo, então a barra
    ficava parada em 60% do início ao fim. Agora deriva o pct do rótulo
    "Fase X/7" (phase_pct_from_label) com clamp monotônico — a barra só sobe.
    Rótulos sem fase (clone/survey/batch/independentes/resume) mantêm o último.
    """
    from backend.progress_phase import phase_pct_from_label
    estado = {"pct": int(initial_pct)}

    def cb(msg: str):
        estado["pct"] = max(estado["pct"], phase_pct_from_label(msg, estado["pct"]))
        atualizar_task(task_id, {"message": f"Reversa: {msg}", "progress": estado["pct"]})

    return cb


def _reversa_should_cancel(task_id: str):
    """Predicado de cancelamento cooperativo amarrado ao task_id (Pendência 2).

    Fecha sobre o `task_id` (não o ContextVar), então funciona mesmo quando o
    pipeline roda na thread-worker do teto wall-clock. O orquestrador chama este
    predicado na fronteira de cada fase e aborta limpo (PipelineCancelled) quando
    a task foi marcada como cancelada em active_tasks.
    """
    from backend.state import is_cancelled
    return lambda: is_cancelled(task_id)


def _finalizar_reversa(task_id: str, result, mensagem_ok: str,
                       status_ok: tuple = ("Sucesso", "Parcial")) -> None:
    """Grava o desfecho de um runner Reversa de alvo único (URL, local, scan, single).

    xcut-contracts#5 / reversa-orch#5: o cancelamento cooperativo volta do
    orquestrador como {'status': 'cancelled'} (sem chave 'error') e antes caía no
    ramo de erro ('Falha nao especificada'), sobrescrevendo o 'cancelled' do
    DELETE /api/status. Agora: cancelado (pelo resultado OU pela task — ex.: rota
    Electron que converte o cancel em Inventário) → 'cancelled' com o resultado
    parcial; sucesso → 'completed'; demais → 'error' com mensagem real."""
    from backend.state import is_cancelled
    status = result.get("status") if isinstance(result, dict) else None
    if status == "cancelled" or is_cancelled(task_id):
        _encerrar_cancelada(task_id, "Pipeline Reversa cancelado pelo usuário (artefatos parciais preservados).",
                            result if isinstance(result, dict) else None)
    elif status in status_ok:
        atualizar_task(task_id, {"status": "completed", "progress": 100, "message": mensagem_ok, "result": result})
    else:
        atualizar_task(task_id, {"status": "error", "progress": 100, "error": _erro_do_pipeline(result)})


def _reversa_url_runner(
    task_id: str,
    url: str,
    doc_level: str,
    vcs: str = "auto",
    credentials: dict[str, str] | None = None,
    focus_path: str | None = None,
):
    """Executa pipeline Reversa por URL em background, com doc_level + VCS + focus_path."""
    from backend.reversa_orchestrator import get_default_orchestrator
    from backend.state import current_task_id, campos_de_alvo
    if _cancelada_antes_de_iniciar(task_id):
        return
    foco_msg = f" [focus={focus_path}]" if focus_path else ""
    # Merge (não substitui): mantém force_provider/force_model gravados pelo router.
    # O alvo (`target`) é a chave de dedup de /api/reversa/analyze: vale durante
    # todo o pipeline (antes a 1ª mensagem de fase apagava a URL do `message` e um
    # 2º pipeline recriava o MESMO diretório de clone).
    _iniciar_task(task_id, {"status": "running", "progress": 5, "message": f"Reversa ({vcs}){foco_msg}: clonando {url}", "result": None, "error": None,
                            **campos_de_alvo(url, "reversa")})
    cb = _make_reversa_progress_cb(task_id, initial_pct=5)
    # A camada LLM acha a task (force_*, llm_info, cancel-check) pelo ContextVar;
    # _run_pipeline_with_walltime o propaga para a thread-worker. Reset no fim
    # para não deixar a task "grudada" no contexto de quem chamou o runner.
    _ctx_token = current_task_id.set(task_id)
    try:
        rev_orch = get_default_orchestrator()
        try:
            result = _run_pipeline_with_walltime(lambda: rev_orch.execute_full_pipeline(
                repo_url=url, on_progress=cb, doc_level=doc_level,
                vcs=vcs, credentials=credentials, focus_path=focus_path,
                should_cancel=_reversa_should_cancel(task_id),
            ))
        except TimeoutError:
            _reversa_timeout_error(task_id)
            return
        _finalizar_reversa(task_id, result, "Pipeline Reversa concluido.")
    except Exception as e:
        atualizar_task(task_id, {"status": "error", "error": str(e)})
    finally:
        current_task_id.reset(_ctx_token)


def _reversa_local_runner(task_id: str, path: str, doc_level: str, focus_path: str | None = None):
    """Executa pipeline Reversa em um diretorio local em background, com focus_path opcional."""
    from backend.reversa_orchestrator import get_default_orchestrator
    from backend.state import current_task_id
    if _cancelada_antes_de_iniciar(task_id):
        return
    foco_msg = f" [focus={focus_path}]" if focus_path else ""
    # Merge (não substitui): mantém force_provider/force_model gravados pelo router.
    _iniciar_task(task_id, {"status": "running", "progress": 5, "message": f"Reversa local{foco_msg}: preparando {path}", "result": None, "error": None})
    cb = _make_reversa_progress_cb(task_id, initial_pct=5)
    # Task corrente para a camada LLM (ver _reversa_url_runner).
    _ctx_token = current_task_id.set(task_id)
    try:
        rev_orch = get_default_orchestrator()
        try:
            result = _run_pipeline_with_walltime(lambda: rev_orch.execute_full_pipeline(
                repo_url=path, on_progress=cb, doc_level=doc_level,
                local_path=path, focus_path=focus_path,
                should_cancel=_reversa_should_cancel(task_id),
            ))
        except TimeoutError:
            _reversa_timeout_error(task_id)
            return
        _finalizar_reversa(task_id, result, "Pipeline Reversa local concluido.")
    except Exception as e:
        atualizar_task(task_id, {"status": "error", "error": str(e)})
    finally:
        current_task_id.reset(_ctx_token)


def _local_scan_runner(
    task_id: str,
    path: str,
    recursivo: bool,
    doc_level: str,
    incluir_assets: bool,
    max_files: int,
):
    """Sprint 19: roda LocalSurveyor + pipeline Reversa em pasta local arbitrária.

    Sprint 4: a chamada direta ao pipeline foi substituída por
    `route_local_target`, que classifica o alvo (SOURCE/ELECTRON/binário) e
    roteia — SOURCE permanece byte-idêntico ao fluxo histórico.
    """
    from backend.local_surveyor import survey_local_directory
    from backend.reversa_orchestrator import get_default_orchestrator
    from backend.unpackers.router import route_local_target

    if _cancelada_antes_de_iniciar(task_id):
        return
    _iniciar_task(task_id, {"status": "running", "progress": 5, "message": f"Surveyor: mapeando {path}...", "result": None, "error": None})
    try:
        # Fase 0.5: survey determinístico
        survey = survey_local_directory(
            path=path, recursivo=recursivo,
            incluir_assets=incluir_assets, max_files=max_files,
        )
        if "error" in survey:
            atualizar_task(task_id, status="error", progress=100, error=survey["error"])
            return

        atualizar_task(
            task_id,
            progress=25,
            message=f"Survey concluído: tipo={survey['project_type']}, {survey['total_files']} arquivos. "
                    f"Iniciando pipeline Reversa...",
        )

        cb = _make_reversa_progress_cb(task_id, initial_pct=25)

        orch = get_default_orchestrator()
        # Sprint 4: classifica + roteia (SOURCE -> pipeline normal; ELECTRON ->
        # extrai asar + pipeline; binário -> Inventário). `token` volta do router
        # para reusarmos em safe_local_path sem recomputar. program_kind já vem
        # carimbado no result pelo próprio router.
        # Teto wall-clock (mesmo do fix da reversa travada): route_local_target
        # delega ao execute_full_pipeline no ramo SOURCE/ELECTRON/descompilável.
        try:
            result, token = _run_pipeline_with_walltime(
                lambda: route_local_target(
                    path, survey, orch, doc_level, cb,
                    should_cancel=_reversa_should_cancel(task_id),
                )
            )
        except TimeoutError:
            _reversa_timeout_error(task_id)
            return

        # Anexa o survey ao resultado para que o front possa inspecionar
        if isinstance(result, dict):
            result["local_survey"] = {
                "project_type": survey.get("project_type"),
                "total_files": survey.get("total_files"),
                "vcs_detected": survey.get("vcs_detected"),
                "code_files_by_lang": survey.get("code_files_by_lang"),
            }
            result["safe_local_path"] = token

        # Sprint 4: "Inventario" (alvo binário/electron minificado) também é um
        # desfecho de SUCESSO — o artefato gerado é o Inventário, não o Blueprint.
        # Task cancelada termina 'cancelled' mesmo que a rota tenha convertido o
        # cancel em Inventário (unpackers-core#9) — _finalizar_reversa checa a task.
        _finalizar_reversa(task_id, result, "Survey + pipeline concluidos.",
                           status_ok=("Sucesso", "Parcial", "Inventario"))
    except Exception as e:
        atualizar_task(task_id, status="error", error=str(e))


# Sprint 23 (Onda 9) — endpoints extraídos para routers/reversa.py:
# - POST /api/reversa/{analyze,analyze_local,upload_archive,scan_local,
#         analyze/{owner}/{repo}/{focus_path:path}, batch, reset, export_diagrams}
# - GET  /api/reversa/{status, agents_help, artifacts/{repo_name}}
# - DELETE /api/reversa/uninstall/{repo_name}


def _reversa_batch_runner(task_id: str, doc_level: str, max_repos: int, only_pending: bool):
    """Aplica o pipeline Reversa em lote sobre os repositorios ja no banco.

    Cancelamento (app-core#9 / xcut-contracts#6): checado ENTRE itens; dentro do
    item, o pipeline para na fronteira da fase seguinte — `current_task_id` fica no
    contexto do runner e `_run_pipeline_with_walltime` o propaga à thread-worker,
    então o `default_should_cancel` do orquestrador enxerga a task."""
    from backend.database import SessionLocal
    from backend.reversa_orchestrator import get_default_orchestrator
    from backend.state import current_task_id, is_cancelled
    if _cancelada_antes_de_iniciar(task_id):
        return
    db = SessionLocal()
    rev_orch = get_default_orchestrator()
    _iniciar_task(task_id, {"status": "running", "progress": 1, "message": "Carregando lista para Reversa em lote...", "result": None, "error": None})
    _ctx_token = current_task_id.set(task_id)
    try:
        q = db.query(RepositorioAnalisado).filter(RepositorioAnalisado.fonte == "github")
        if only_pending:
            q = q.filter((RepositorioAnalisado.reconstruction_plan_md == "") | (RepositorioAnalisado.reconstruction_plan_md.is_(None)))
        q = q.order_by(RepositorioAnalisado.id)
        if max_repos > 0:
            q = q.limit(max_repos)
        alvos = q.all()
        total = len(alvos)
        if total == 0:
            atualizar_task(task_id, {"status": "completed", "progress": 100, "message": "Nenhum repo elegivel.", "result": {"processados": 0, "erros": []}})
            return
        sucesso, erros = 0, []
        for i, repo in enumerate(alvos):
            if is_cancelled(task_id):
                _encerrar_cancelada(task_id, f"Reversa em lote cancelada pelo usuário após {i}/{total} item(ns).",
                                    {"processados": sucesso, "total": total, "erros": erros})
                return
            prog = 5 + int((i / max(total, 1)) * 90)
            atualizar_task(task_id, {"progress": prog, "message": f"Reversa lote {i+1}/{total}: {repo.nome or repo.url}"})
            try:
                # Teto wall-clock POR ITEM: um repo lento (modelo em CPU) não pode
                # prender o lote inteiro por horas (motivação original do R2).
                rev_data = _run_pipeline_with_walltime(
                    lambda: rev_orch.execute_full_pipeline(repo.url, doc_level=doc_level)
                )
                if rev_data.get("status") in ("Sucesso", "Parcial"):
                    # Sprint 46 Bloco C: keep-most-complete — regeneração não rebaixa docs.
                    from backend.services.repo_persistence import aplicar_rev_data
                    aplicar_rev_data(repo, rev_data, doc_level)
                    db.commit()
                    sucesso += 1
                elif rev_data.get("status") == "cancelled":
                    pass  # cancelamento do usuário: a Reversa anterior do card segue valendo
                else:
                    erros.append({"url": repo.url, "error": _erro_do_pipeline(rev_data)})
                    repo.reversa_status = f"Erro: {_erro_do_pipeline(rev_data)[:120]}"  # app-core#15: motivo real
                    db.commit()
            except TimeoutError:
                erros.append({"url": repo.url, "error": "Timeout: pipeline Reversa excedeu o teto wall-clock; item pulado."})
                try:
                    repo.reversa_status = "Timeout (modelo lento/CPU)"
                    db.commit()
                except Exception:
                    db.rollback()
            except Exception as e:
                erros.append({"url": repo.url, "error": str(e)})
                try:
                    repo.reversa_status = f"Excecao: {str(e)[:120]}"
                    db.commit()
                except Exception:
                    db.rollback()
        if is_cancelled(task_id):  # cancel durante o último item
            _encerrar_cancelada(task_id, f"Reversa em lote cancelada pelo usuário após {total}/{total} item(ns).",
                                {"processados": sucesso, "total": total, "erros": erros})
            return
        atualizar_task(task_id, {"status": "completed", "progress": 100, "message": f"Reversa em lote concluida: {sucesso}/{total} sucesso(s).", "result": {"processados": sucesso, "total": total, "erros": erros}})
    except Exception as e:
        atualizar_task(task_id, {"status": "error", "error": str(e)})
    finally:
        current_task_id.reset(_ctx_token)
        db.close()


def _reversa_queue_runner(task_id: str, repo_ids: list, doc_level: str):
    """Processa uma FILA de Engenharia Reversa sobre uma lista especifica de IDs,
    sequencialmente (um por vez), reportando done_ids/current_id por item para a UI.

    Cancelamento: como em `_reversa_batch_runner` (entre itens + fronteira de fase);
    o `should_cancel` de cada item também para o pipeline abandonado pelo teto
    wall-clock (app-core#18)."""
    from backend.database import SessionLocal
    from backend.reversa_orchestrator import get_default_orchestrator
    from backend.state import current_task_id, is_cancelled
    import threading
    if _cancelada_antes_de_iniciar(task_id):
        return
    db = SessionLocal()
    rev_orch = get_default_orchestrator()
    total = len(repo_ids)
    done_ids, erros = [], []
    _trava_cb = threading.Lock()  # app-core#18: callback de progresso x encerramento do item
    _iniciar_task(task_id, {
        "status": "running", "progress": 1,
        "message": f"Fila Reversa iniciada: 0/{total}",
        "result": {"total": total, "processados": 0, "done_ids": [], "current_id": None, "erros": []},
        "error": None,
    })

    def _resultado() -> dict:
        return {"total": total, "processados": len(done_ids), "done_ids": list(done_ids),
                "current_id": None, "erros": list(erros)}

    _ctx_token = current_task_id.set(task_id)
    try:
        for i, repo_id in enumerate(repo_ids):
            if is_cancelled(task_id):
                _encerrar_cancelada(task_id, f"Fila Reversa cancelada pelo usuário após {i}/{total} item(ns).", _resultado())
                return
            repo = db.query(RepositorioAnalisado).filter(RepositorioAnalisado.id == repo_id).first()
            nome = (repo.nome or repo.url) if repo else f"ID {repo_id}"
            prog = 2 + int((i / max(total, 1)) * 96)
            atualizar_task(task_id, {
                "progress": prog,
                "message": f"Fila Reversa {i+1}/{total}: {nome}",
                "result": {"total": total, "processados": len(done_ids), "done_ids": list(done_ids), "current_id": repo_id, "erros": list(erros)},
            })
            if not repo:
                erros.append({"repo_id": repo_id, "error": "Repositorio nao encontrado."})
                continue
            # app-core#18: o item "encerra" quando o pipeline volta OU estoura o teto.
            # O worker abandonado pelo teto (Python não mata threads) continua vivo:
            # sem esta marca o `_cb` dele reescrevia message/current_id da task
            # enquanto o item seguinte rodava — e até depois de 'completed' — e o
            # pipeline dele seguia em paralelo ao próximo. A trava fecha a janela
            # entre checar a marca e gravar.
            item_encerrado = threading.Event()
            try:
                # Sinal de vida na UI: repassa o progresso INTERNO do pipeline (fase +
                # heartbeat "X em andamento — Ns") para o message da task, com a posição
                # na fila. Sem isto o message ficava estático os 15-30 min de um repo e o
                # usuário não sabia se estava vivo ou morto.
                def _cb(msg, _i=i, _nome=nome, _rid=repo_id, _encerrado=item_encerrado):
                    with _trava_cb:
                        if _encerrado.is_set():
                            return  # item já encerrado (timeout): não escreve mais na task
                        atualizar_task(task_id, {
                            "message": f"Fila {_i + 1}/{total} · {_nome} — {msg}",
                            "result": {"total": total, "processados": len(done_ids),
                                       "done_ids": list(done_ids), "current_id": _rid, "erros": list(erros)},
                        })

                # Teto wall-clock POR ITEM (mesma proteção do lote): item lento
                # não prende a fila inteira. O `should_cancel` explícito para o pipeline
                # abandonado na fronteira da fase seguinte (e mantém o cancelamento do
                # usuário, que antes chegava via `current_task_id`).
                rev_data = _run_pipeline_with_walltime(
                    lambda: rev_orch.execute_full_pipeline(
                        repo.url, on_progress=_cb, doc_level=doc_level,
                        should_cancel=lambda _e=item_encerrado: _e.is_set() or is_cancelled(task_id),
                    )
                )
                if rev_data.get("status") in ("Sucesso", "Parcial"):
                    from backend.services.repo_persistence import aplicar_rev_data
                    aplicar_rev_data(repo, rev_data, doc_level)
                    db.commit()
                    done_ids.append(repo_id)
                elif rev_data.get("status") == "cancelled":
                    pass  # cancelamento do usuário: a Reversa anterior do card segue valendo
                else:
                    erros.append({"repo_id": repo_id, "url": repo.url, "error": _erro_do_pipeline(rev_data)})
                    repo.reversa_status = f"Erro: {_erro_do_pipeline(rev_data)[:120]}"  # app-core#15: motivo real
                    db.commit()
            except TimeoutError:
                erros.append({"repo_id": repo_id, "url": repo.url, "error": "Timeout: pipeline Reversa excedeu o teto wall-clock; item pulado."})
                try:
                    repo.reversa_status = "Timeout (modelo lento/CPU)"
                    db.commit()
                except Exception:
                    db.rollback()
            except Exception as e:
                erros.append({"repo_id": repo_id, "url": repo.url, "error": str(e)})
                try:
                    repo.reversa_status = f"Excecao: {str(e)[:120]}"
                    db.commit()
                except Exception:
                    db.rollback()
            finally:
                with _trava_cb:
                    item_encerrado.set()
        if is_cancelled(task_id):  # cancel durante o último item
            _encerrar_cancelada(task_id, f"Fila Reversa cancelada pelo usuário após {total}/{total} item(ns).", _resultado())
            return
        atualizar_task(task_id, {
            "status": "completed", "progress": 100,
            "message": f"Fila Reversa concluida: {len(done_ids)}/{total} sucesso(s).",
            "result": _resultado(),
        })
    except Exception as e:
        atualizar_task(task_id, {"status": "error", "error": str(e)})
    finally:
        current_task_id.reset(_ctx_token)
        db.close()


# Sprint 23 (Onda 9) — ReversaBatchRequest + POST /api/reversa/batch → routers/reversa.py


def _reversa_single_runner(task_id: str, url: str, doc_level: str, repo_id: int | None = None,
                           regenerar: bool = False):
    """Executa pipeline Reversa para um unico repositorio e atualiza o banco se repo_id for informado.

    `regenerar=True` descarta o checkpoint e refaz todas as fases (usado ao ACEITAR
    uma atualização detectada: a RE tem de refletir o código novo mesmo que o
    manifest antigo já tenha sido re-ancorado no commit novo)."""
    from backend.database import SessionLocal
    from backend.reversa_orchestrator import get_default_orchestrator
    from backend.state import campos_de_alvo
    if _cancelada_antes_de_iniciar(task_id):
        return
    db = SessionLocal()
    rev_orch = get_default_orchestrator()
    # O alvo (`target`) permite ao dedup de /api/reversa/analyze ver este pipeline.
    _iniciar_task(task_id, {"status": "running", "progress": 5, "message": f"Reversa: clonando {url}", "result": None, "error": None,
                            **campos_de_alvo(url, "reversa")})
    cb = _make_reversa_progress_cb(task_id, initial_pct=5)
    try:
        try:
            rev_data = _run_pipeline_with_walltime(
                lambda: rev_orch.execute_full_pipeline(
                    url, on_progress=cb, doc_level=doc_level,
                    should_cancel=_reversa_should_cancel(task_id),
                    regenerar=regenerar,
                )
            )
        except TimeoutError:
            _reversa_timeout_error(task_id)
            return
        if rev_data.get("status") in ("Sucesso", "Parcial") and repo_id is not None:
            repo = db.query(RepositorioAnalisado).filter(RepositorioAnalisado.id == repo_id).first()
            if repo:
                # Sprint 46 Bloco C: keep-most-complete — regeneração não rebaixa docs.
                from backend.services.repo_persistence import aplicar_rev_data
                aplicar_rev_data(repo, rev_data, doc_level)
                db.commit()
        _finalizar_reversa(task_id, rev_data, "Pipeline Reversa concluido.")
    except Exception as e:
        atualizar_task(task_id, {"status": "error", "error": str(e)})
    finally:
        db.close()


# Sprint 23 (Onda 9) — POST /api/reversa/analyze_by_id/{repo_id} → routers/reversa.py
# Sprint 23 (Onda 5) — HistoryCleanupRequest + POST /api/history/cleanup → routers/history.py
# Sprint 23 (Onda 9) — POST /api/reversa/chat/{repo_name} → routers/reversa.py


# Sprint 22 — endpoints extraídos para `backend/routers/`:
# - /api/health/llm, /api/llm/providers, /api/reversa/diagnose → routers/diagnose.py
# - /api/search/cross_repo, /api/search/index_stats, /api/search/rebuild_index → routers/search_index.py
# Os routers são registrados no app via include_router() no fim deste módulo.


def _run_startup_scan():
    """Orquestra as tres varreduras de startup em sequencia.

    Disparada como thread daemon pelo `lifespan` definido no topo do módulo.
    """
    def cb(pct, msg):
        atualizar_task(STARTUP_TASK_ID, {"progress": pct, "message": msg})
    try:
        r_roadmap = scan_and_process_roadmaps(progress_callback=cb)
        r_radar = scan_and_process_radars(progress_callback=cb)
        r_update = update_repos_and_skills(progress_callback=cb)
        atualizar_task(STARTUP_TASK_ID, {"status": "completed", "progress": 100, "message": "Varredura de inicializacao concluida.", "result": {"roadmaps": r_roadmap, "radares": r_radar, "atualizacoes": r_update}, "error": None})
    except Exception as e:
        atualizar_task(STARTUP_TASK_ID, {"status": "error", "error": str(e)})


def _warmup_llm_async():
    """Sprint 28 (perf 1/3) + Sprint 40.2 (perf fix): pre-warm do Ollama
    em background SEM adquirir `_llm_lock`.

    Antes (28→40.1): chamava `_call_ollama_text(...)` que internamente
    adquiria `_llm_lock` por toda a duração da chamada. Em cold-start de
    modelo 32B (host remoto via Tailscale), isso podia segurar o lock por
    30-300s → bloqueava QUALQUER endpoint LLM nesse intervalo (Reversa,
    Analyze, tradução). Sintoma percebido: "servidor lento sem motivo".

    Agora (40.2): faz HTTP direto ao primeiro host Ollama saudável, com
    `keep_alive` herdado de OLLAMA_KEEP_ALIVE. Não toca no lock. Falha
    silenciosa em qualquer cenário (offline, timeout, modelo ausente).
    """
    import logging
    import time
    import requests as _requests
    logger = logging.getLogger(__name__)
    try:
        # Espera 2s para o servidor estabilizar antes do warmup
        time.sleep(2)
        from backend.config import (
            MODELO_ANALISE,
            OLLAMA_REMOTO_URL,
            OLLAMA_LOCAL_URL,
            OLLAMA_KEEP_ALIVE,
            OLLAMA_NUM_CTX,
        )

        # Resolve o modelo principal (primeiro da lista CSV)
        model = (MODELO_ANALISE or "").split(",")[0].strip()
        if not model:
            return
        # Tenta primeiro o host remoto, depois o host local. Apenas faz
        # ping HEAD em /api/tags para saber qual está vivo — não bloqueia
        # outros endpoints durante o aquecimento.
        from backend import hosts_sem_resposta
        target_host = None
        for host in (OLLAMA_REMOTO_URL, OLLAMA_LOCAL_URL):
            if not host or hosts_sem_resposta.em_espera(host):
                continue
            inicio = hosts_sem_resposta.relogio()
            try:
                ping = _requests.get(f"{host}/api/tags", timeout=(1, 2))
            except Exception as e:
                # Marca o host mudo já no boot: a 1ª análise não paga o timeout.
                hosts_sem_resposta.registrar_falha(host, e, hosts_sem_resposta.relogio() - inicio)
                continue  # nosec B112 - tentativa de fallback, falha esperada
            hosts_sem_resposta.registrar_resposta(host)
            if ping.status_code == 200:
                target_host = host
                break
        if not target_host:
            logger.debug("[warmup] Nenhum host Ollama respondeu — pulando warmup.")
            return

        logger.info(f"[warmup] Pre-aquecendo {model} em {target_host} (sem lock)")
        t0 = time.monotonic()
        # Chamada minimalista: 1 token, keep_alive longo para manter em VRAM.
        # O num_ctx é o mesmo das gerações reais (llm_providers): sem ele, o
        # Ollama carrega o modelo com a janela padrão do servidor, que pode ser
        # a máxima do modelo. Medido num notebook de 32 GB: 131072 tokens,
        # 21,6 GB carregados e RAM a 98%; a 1ª análise ainda recarregava o
        # modelo para trocar de janela (18 s), desfazendo o aquecimento.
        _requests.post(
            f"{target_host}/api/generate",
            json={
                "model": model,
                "prompt": "ok",
                "stream": False,
                "keep_alive": OLLAMA_KEEP_ALIVE,
                "options": {"num_predict": 1, "temperature": 0.0,
                            "num_ctx": OLLAMA_NUM_CTX},
            },
            timeout=(5, 600),  # tolerante a cold start, mas sem segurar lock
        )
        logger.info(f"[warmup] Concluído em {time.monotonic() - t0:.1f}s")
    except Exception as e:
        logger.debug(f"[warmup] Falhou silenciosamente: {e}")


# ====================================================================
# Sprint 22 — Registro de routers extraídos
# ====================================================================
from backend.routers import diagnose as _r_diagnose  # noqa: E402
from backend.routers import search_index as _r_search_index  # noqa: E402
from backend.routers import history as _r_history  # noqa: E402
from backend.routers import projects as _r_projects  # noqa: E402
from backend.routers import skills as _r_skills  # noqa: E402
from backend.routers import search_proactive as _r_search_proactive  # noqa: E402
from backend.routers import analyze as _r_analyze  # noqa: E402
from backend.routers import reversa as _r_reversa  # noqa: E402
from backend.routers import system as _r_system  # noqa: E402
from backend.routers import validate as _r_validate  # noqa: E402
from backend.routers import benchmark as _r_benchmark  # noqa: E402
from backend.routers import device as _r_device  # noqa: E402
from backend.routers import conexoes as _r_conexoes  # noqa: E402

app.include_router(_r_diagnose.router)
app.include_router(_r_search_index.router)
app.include_router(_r_history.router)
app.include_router(_r_projects.router)
app.include_router(_r_skills.router)
app.include_router(_r_search_proactive.router)
app.include_router(_r_analyze.router)
app.include_router(_r_reversa.router)
app.include_router(_r_system.router)  # Sprint 41: shutdown/restart endpoints
app.include_router(_r_validate.router)  # Sprint 58: repo-validator (validação dinâmica)
app.include_router(_r_benchmark.router)  # Sprint 58: skill-ab-benchmark
app.include_router(_r_device.router)  # painel de custo computacional no dispositivo
app.include_router(_r_conexoes.router)  # aba Conexões: hosts remotos e chaves salvos


# ====================================================================
# Mount estático do frontend (deixar no fim — captura tudo que não bateu)
# ====================================================================
frontend_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "frontend")
if os.path.exists(frontend_dir):
    app.mount("/", StaticFiles(directory=frontend_dir, html=False), name="static")
