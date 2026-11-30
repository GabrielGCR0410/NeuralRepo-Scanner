"""Router: análise de repositórios e tasks de background (Sprint 23, Onda 8).

Endpoints:
- POST /api/analyze — análise individual por URL
- POST /api/analyze_file — upload de arquivo com URLs/skills
- POST /api/update_all — reavaliação em lote do histórico
- GET /api/check_updates — verificação de novos commits
- GET /api/status/{task_id} — polling unificado de qualquer task

Os runners (analyze_task_runner, check_updates_runner, update_all_runner,
analyze_file_runner) continuam em `app.py` por ora (têm dependências fortes
com o pipeline Reversa). Late imports evitam ciclo.
"""
from __future__ import annotations

import datetime
import json
import logging
import uuid

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.config import _int_env
from backend.constants import TASK_STATUS_CANCELLED, TASK_TERMINAL_STATES
from backend.database import RepositorioAnalisado, get_db
from backend.file_parser import extract_text, find_repo_urls, find_skill_blocks
from backend.services.auth import require_admin  # M-1: gate de efeito pesado
from backend.services.idempotent import require_idempotent  # Sprint 41.C
from backend.state import (
    _COMPLETED_TTL_SECONDS,
    RUNNER_ENCERRADO,
    _completed_task_lock,
    _completed_task_seen_at,
    active_tasks,
    campos_de_alvo,
    find_active_task_for,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["analyze"])

# M-RT-4: teto específico para /api/analyze_file. O MAX_UPLOAD_BYTES global
# (600 MB em config.py) é grande demais para este endpoint, que só processa
# texto (txt/pdf/docx) — formatos que raramente passam de poucos MB. Lemos o
# upload em chunks e abortamos cedo com 413 ao ultrapassar este teto, evitando
# bufferizar centenas de MB em RAM. Configurável via env, default conservador.
# Leitura tolerante (data-routers#7): valor vazio/malformado ("25MB") cai no padrão com
# aviso, em vez de derrubar o import do backend.
_MAX_ANALYZE_FILE_BYTES = _int_env("MAX_ANALYZE_FILE_BYTES", 25 * 1024 * 1024)  # 25 MiB

# data-routers#18: assinatura do contêiner binário OLE2/CFB — o .doc do Word 97-2003.
# O leitor de .docx (zip) não o abre: antes todo .doc real voltava com o críptico
# 'Erro ao ler DOCX: File is not a zip file'.
_ASSINATURA_OLE2 = bytes.fromhex("D0CF11E0A1B11AE1")
_MSG_DOC_LEGADO = ("Arquivo .doc no formato antigo do Word (97-2003) não é suportado — abra-o no "
                   "Word ou no LibreOffice, salve como .docx e envie de novo.")


class AnalyzeRequest(BaseModel):
    url: str
    # Opt-in: quando True, dispara também o pipeline Reversa completo
    # (15-30 min com modelo 3B). Default False = análise rápida (~1-2 min).
    with_reversa: bool = False
    # Sprint 30: confirmação do aviso de complexidade.
    # False (default) → backend pode retornar `advisor` em vez de iniciar task.
    # True → ignora o advisor e dispara direto.
    acknowledged_size_warning: bool = False
    # Sprint 30: força um provider específico ("openrouter", "ollama", etc.)
    force_provider: str | None = None
    # Seleção de modelo pelo usuário: id do modelo (ex.: "anthropic/claude-opus-4")
    # escolhido no advisor (top-5) ou digitado livre. Aplicado ao force_provider.
    force_model: str | None = None


@router.get("/status/{task_id}")
def get_task_status(task_id: str):
    """Retorna o estado atual de uma tarefa em background.

    Resolução em camadas:
    1. Memória (`active_tasks`) — caminho rápido, sempre tentado primeiro.
    2. SQLite (`background_tasks`) — fallback que sobrevive a reinício do
       servidor; expõe status `interrupted` para o usuário em vez de 404.

    Tarefas finalizadas (completed/error/interrupted/cancelled) ficam em memória
    por _COMPLETED_TTL_SECONDS para tolerar pollings concorrentes do frontend; uma
    cancelada só sai depois que o runner gravou o status final (data-routers#16).
    """
    now = datetime.datetime.now(datetime.timezone.utc)

    # Limpeza preguiçosa de tarefas finalizadas que excederam o TTL em memória.
    # data-routers#15: varredura e inserção (abaixo) sob a MESMA trava — pollings
    # concorrentes não iteram o dict enquanto outro insere/remove.
    with _completed_task_lock:
        expired = [
            tid for tid, seen_at in _completed_task_seen_at.items()
            if (now - seen_at).total_seconds() > _COMPLETED_TTL_SECONDS
            and not _runner_ainda_rodando(active_tasks.get(tid))
        ]
        for tid in expired:
            _completed_task_seen_at.pop(tid, None)
    for tid in expired:
        active_tasks.pop(tid, None)

    task = active_tasks.get(task_id)

    # Fallback: tenta recuperar do banco se não está em memória
    if not task:
        from backend.database import SessionLocal, BackgroundTask
        db = SessionLocal()
        try:
            row = db.query(BackgroundTask).filter(BackgroundTask.task_id == task_id).first()
            if row:
                result = None
                if row.result_json:
                    try:
                        result = json.loads(row.result_json)
                    except (json.JSONDecodeError, TypeError):
                        # M-15: contrato de /api/status exige sempre dict. JSON
                        # não-parseável vira {"_unparsed": ...} em vez de string
                        # crua, evitando que o frontend receba um tipo inesperado.
                        result = {"_unparsed": row.result_json}
                task = {
                    "status": row.status,
                    "progress": row.progress,
                    "message": row.message,
                    "result": result,
                    "error": row.error or None,
                }
        finally:
            db.close()

    if not task:
        raise HTTPException(status_code=404, detail="Tarefa não encontrada no escopo local")

    # Marca o momento da primeira leitura após finalização (inicia contagem do TTL).
    # data-routers#16: 'cancelled' também é terminal (TASK_TERMINAL_STATES) — antes a
    # task cancelada ficava em active_tasks, com `repos`/`result`, até reiniciar.
    if task.get("status") in TASK_TERMINAL_STATES:
        with _completed_task_lock:
            _completed_task_seen_at.setdefault(task_id, now)

    return task


def _runner_ainda_rodando(task) -> bool:
    """Task cancelada cujo runner ainda não gravou o status final (cancelamento
    cooperativo: o runner só vê o cancel na próxima checagem). Ela não pode sair da
    memória ainda: `is_cancelled` viraria False e o runner gravaria o resultado
    (data-routers#16). O TTL a remove na varredura seguinte ao fim do runner."""
    return (isinstance(task, dict) and task.get("status") == TASK_STATUS_CANCELLED
            and not task.get(RUNNER_ENCERRADO))


@router.delete("/status/{task_id}")
def cancel_task(task_id: str):
    """Sprint 33.A: cancela uma task em andamento.

    Seta o flag `cancelled=True` no estado da task. Runners de longa duração
    devem checar esse flag periodicamente (via `state.is_cancelled(task_id)`)
    e abortar o trabalho.

    Importante: chamadas LLM em andamento NÃO são interrompidas — o cancelamento
    só tem efeito ENTRE chamadas (entre fases do pipeline Reversa, por exemplo).
    O timeout do `_llm_lock` (10 min) protege contra travamentos definitivos.
    """
    task = active_tasks.get(task_id)
    if not task:
        # Tenta no banco
        from backend.database import SessionLocal, BackgroundTask
        db = SessionLocal()
        try:
            row = db.query(BackgroundTask).filter(BackgroundTask.task_id == task_id).first()
            if not row:
                raise HTTPException(status_code=404, detail=f"Task {task_id} não encontrada.")
            if row.status in ("completed", "error", "cancelled", "interrupted"):
                return {"task_id": task_id, "status": row.status, "cancelled": False,
                        "message": f"Task já está em estado terminal ({row.status}) — nada a cancelar."}
            row.status = "cancelled"
            row.error = "Cancelada pelo usuário via DELETE /api/status"
            db.commit()
            return {"task_id": task_id, "status": "cancelled", "cancelled": True,
                    "message": "Task marcada como cancelada no banco."}
        finally:
            db.close()

    status = task.get("status")
    if status in ("completed", "error", "cancelled", "interrupted"):
        return {"task_id": task_id, "status": status, "cancelled": False,
                "message": f"Task já está em estado terminal ({status}) — nada a cancelar."}

    # Marca cancelled=True E muda status. Runners cooperativos devem checar.
    task["cancelled"] = True
    task.update({"status": "cancelled", "message": "Cancelamento solicitado pelo usuário..."})
    return {"task_id": task_id, "status": "cancelled", "cancelled": True,
            "message": "Cancelamento solicitado. Runners cooperativos abortam entre fases."}


@router.post("/analyze")
def analyze_repo(request: AnalyzeRequest, background_tasks: BackgroundTasks,
                 _admin: None = Depends(require_admin)):
    """Inicia a análise de um repositório em background.

    Sprint 25.1: detecta tarefas duplicadas — se já existe uma task ativa para a
    mesma URL nos últimos 30 min, devolve o task_id existente em vez de criar
    uma duplicata que ficaria competindo pelo `_llm_lock`.

    Sprint 30: quando `with_reversa=True` (pipeline longo), avalia complexidade
    via GitHub API antes de disparar. Repos grandes retornam `advisor` em vez
    de iniciar a task — o frontend mostra modal com opções.
    """
    from backend.app import analyze_task_runner

    # Dedup: se já existe ANÁLISE ativa para essa URL, devolve a existente. Compara
    # o alvo gravado na task (campo `target`), não o texto de `message` — o runner
    # o reescreve já no início e a duplicata passava durante toda a execução.
    existing = find_active_task_for(request.url, task_kind="analyze")
    if existing:
        return {
            "task_id": existing,
            "with_reversa": request.with_reversa,
            "dedup": True,
            "message": "Já existe uma análise em andamento para esta URL. Acompanhe via /api/status/{task_id}.",
        }

    # Sprint 30: advisor de complexidade — só roda quando o usuário marcou Reversa
    # (análise rápida sem Reversa é leve o suficiente para não justificar o aviso)
    if request.with_reversa and not request.acknowledged_size_warning:
        try:
            from backend.size_advisor import evaluate
            from backend.config import GITHUB_TOKEN
            advisor = evaluate(request.url, github_token=GITHUB_TOKEN or None)
            if advisor.recommend_cloud:
                return {
                    "task_id": None,
                    "advisor": advisor.to_dict(),
                    "with_reversa": True,
                    "message": "Repositório complexo — confirme a escolha de provider.",
                }
        except Exception:
            pass  # nosec B110 - advisor nunca deve bloquear o fluxo principal de analise

    task_id = str(uuid.uuid4())
    msg = (
        f"Aguardando fila (com Engenharia Reversa) — {request.url}"
        if request.with_reversa
        else f"Aguardando fila — {request.url}"
    )
    tipos = ("analyze", "reversa") if request.with_reversa else ("analyze",)
    active_tasks[task_id] = {
        "status": "pending", "progress": 0,
        "message": msg, "result": None, "error": None,
        **campos_de_alvo(request.url, *tipos),  # chave de dedup (mantida pelo runner)
    }
    if request.force_provider:
        active_tasks[task_id]["force_provider"] = request.force_provider
    if request.force_model:
        active_tasks[task_id]["force_model"] = request.force_model
    background_tasks.add_task(analyze_task_runner, task_id, request.url, request.with_reversa)
    return {"task_id": task_id, "with_reversa": request.with_reversa, "dedup": False}


@router.get("/check_updates")
@require_idempotent(runner_kind="check_updates")  # Sprint 41.C — bloqueia duplo-disparo
def check_updates(background_tasks: BackgroundTasks,
                  _admin: None = Depends(require_admin)):  # data-routers#5: mesma guarda CSRF/loopback
    """Inicia verificação de novos commits nos repositórios GitHub do histórico."""
    from backend.app import check_updates_runner

    task_id = str(uuid.uuid4())
    active_tasks[task_id] = {
        "status": "pending", "progress": 0,
        "message": "Verificacao agendada...",
        "result": None, "error": None,
        "kind": "check_updates",  # Sprint 41.C — marker para idempotência
    }
    background_tasks.add_task(check_updates_runner, task_id)
    return {"task_id": task_id, "dedup": False}


def _urls_da_reavaliacao_ativa(task_id: str) -> dict:
    """Campos extras da resposta de dedup de /api/update_all.

    O frontend faz `renderFileTable(urls)` e acompanha cada linha pelo `repos` da
    task. Sem `urls` na resposta de dedup ele quebrava com TypeError (urls.length)
    — o que passou a ser alcançável durante TODA a reavaliação agora que o runner
    preserva o `kind`. Devolvemos as URLs da reavaliação EM ANDAMENTO, para a UI
    reanexar à task existente.
    """
    info = active_tasks.get(task_id) or {}
    urls = list((info.get("repos") or {}).keys())
    return {"urls": urls, "total_items": len(urls)}


@router.post("/update_all")
@require_idempotent(runner_kind="update_all", extra_on_dedup=_urls_da_reavaliacao_ativa)  # Sprint 41.C
def update_all(background_tasks: BackgroundTasks, db: Session = Depends(get_db),
               _admin: None = Depends(require_admin)):
    """Reavalia todos os repositórios do histórico em background."""
    from backend.app import update_all_runner

    repos = db.query(RepositorioAnalisado).all()
    if not repos:
        raise HTTPException(status_code=404, detail="Nenhum repositório no histórico para reavaliar.")

    repo_urls = [repo.url for repo in repos]
    task_id = str(uuid.uuid4())
    active_tasks[task_id] = {
        "status": "pending", "progress": 0,
        "message": f"Agendando reavaliação de {len(repo_urls)} repositórios...",
        "result": None, "error": None,
        "kind": "update_all",  # Sprint 41.C
    }
    background_tasks.add_task(update_all_runner, task_id, repo_urls)
    return {"task_id": task_id, "urls": repo_urls, "total_items": len(repo_urls), "dedup": False}


@router.post("/analyze_file")
def analyze_file(background_tasks: BackgroundTasks, file: UploadFile = File(...),
                 _admin: None = Depends(require_admin)):
    """Recebe um arquivo (.txt, .pdf, .docx), extrai URLs e skills e as analisa em background."""
    from backend.app import analyze_file_runner

    # M-27: filename ausente (multipart sem `filename`) causava AttributeError
    # mais abaixo (`file.filename.rsplit`). Rejeita cedo com 400 explícito.
    if not file.filename:
        raise HTTPException(status_code=400, detail="Arquivo sem nome (filename ausente).")

    # '.doc' continua aceito na extensão (o seletor do frontend o oferece e um DOCX
    # salvo como .doc é lido normalmente), mas NÃO é anunciado: o .doc binário do
    # Word 97-2003 (OLE2) não tem leitor — ver _ASSINATURA_OLE2 abaixo (data-routers#18).
    allowed_ext = [".txt", ".pdf", ".docx", ".doc"]
    ext = "." + file.filename.rsplit(".", 1)[-1].lower() if "." in file.filename else ""
    if ext not in allowed_ext:
        raise HTTPException(status_code=400, detail=f"Formato não suportado: {ext}. Use: .txt, .pdf ou .docx")

    # M-6 / M-RT-4: lê o upload em chunks com TETO e aborta com 413 ANTES de
    # extract_text (espelha o anti-DoS de /api/reversa/upload_archive). O teto é o
    # _MAX_ANALYZE_FILE_BYTES (25 MiB default), bem mais baixo que o MAX_UPLOAD_BYTES
    # global, pois aqui só processamos texto. O early-abort acontece ANTES de
    # acumular o chunk, então a RAM fica limitada ao teto + 1 chunk.
    try:
        chunks: list[bytes] = []
        total = 0
        _CHUNK = 1024 * 1024  # 1 MB
        while True:
            chunk = file.file.read(_CHUNK)
            if not chunk:
                break
            total += len(chunk)
            if total > _MAX_ANALYZE_FILE_BYTES:
                # Aborta cedo sem guardar este chunk — não materializa o resto em RAM.
                raise HTTPException(
                    status_code=413,
                    detail="Arquivo excede o limite para análise.",
                )
            chunks.append(chunk)
        file_bytes = b"".join(chunks)
        if ext in (".doc", ".docx") and file_bytes.startswith(_ASSINATURA_OLE2):
            raise HTTPException(status_code=400, detail=_MSG_DOC_LEGADO)
        text = extract_text(file.filename, file_bytes)
    except HTTPException:
        # Erro HTTP intencional (413) — propaga sem mascarar.
        raise
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception:
        # M-14: detalhe só no LOG; corpo genérico + error_id (sem vazar str(e)).
        error_id = str(uuid.uuid4())
        logger.exception(f"[{error_id}] Falha ao ler arquivo enviado em /api/analyze_file")
        raise HTTPException(status_code=500, detail=f"Erro ao ler o arquivo (error_id={error_id}).")

    if not text or len(text.strip()) < 10:
        raise HTTPException(status_code=400, detail="O arquivo está vazio ou não contém texto legível.")

    github_urls = find_repo_urls(text)
    skill_blocks = find_skill_blocks(text)

    if not github_urls and not skill_blocks:
        raise HTTPException(status_code=404, detail="Nenhum repositório ou skill de IA foi encontrado no arquivo enviado.")

    task_id = str(uuid.uuid4())
    active_tasks[task_id] = {
        "status": "pending", "progress": 0,
        "message": f"Detectados {len(github_urls)} repositórios e {len(skill_blocks)} skills. Iniciando análise...",
        "result": None, "error": None,
    }
    background_tasks.add_task(analyze_file_runner, task_id, file.filename, github_urls, skill_blocks)
    # Contrato com o frontend (script_v4.js usa `urls.length` e `total_items`):
    return {"task_id": task_id, "urls": github_urls, "total_items": len(github_urls) + len(skill_blocks)}
