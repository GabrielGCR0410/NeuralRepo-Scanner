import datetime
import hashlib
import json
import logging
import contextvars
import os
import re  # Sprint 60 (lacuna #3): sanitização do nome de pasta em _safe_repo_name
import shutil  # Etapa 3 (reversa-orch#15): resolve o mmdc pelo PATHEXT (shims .cmd do npm)
import subprocess  # nosec B404 - chamadas restritas a git/mmdc sem shell=True, scope dev local
import threading
import unicodedata  # Etapa 3 (reversa-orch#6): identidade local sem acentos
from pathlib import Path
from backend.progress_heartbeat import run_with_heartbeat  # Pendência 2 — heartbeat de fase longa
from backend.unpackers.safe_extract import (  # Sprint 3 Peca B — guarda de contencao
    is_within_root,
    path_within_root,   # Sprint 49 Bloco 1 — walk seguro do digest da fonte
    prune_walk_dirs,    # Sprint 49 Bloco 1 — poda por realpath (junction/symlink)
)
from backend.reversa_agents import (
    ScoutAgent,
    ArchaeologistAgent,
    DetectiveAgent,
    ExplorerAgent,
    ExtractSoulAgent,  # Sprint 26 Bloco 1
    ClarifyAgent,      # Sprint 26 Bloco 3
    TracerAgent,       # Sprint 27 Bloco 1
    ChroniclerAgent,   # Sprint 27 Bloco 2
    ArchitectAgent,
    WriterAgent,
    ReviewerAgent,
    ReconstructorAgent,
    DataMasterAgent,
    DesignSystemAgent,
    VisorAgent,
    SecurityAuditorAgent,  # Sprint 46 Bloco B — §20 Modelo de Ameaças
    PrivacyAuditorAgent,   # Sprint 46 Bloco B — §21 Inventário de Dados Pessoais
    SkillManifestAgent,    # Sprint 60 (lacuna #5) — §22 Manifesto da Skill
    VerifierAgent,         # Sprint 49 Bloco 3 — spot-check claim × código real
)

logger = logging.getLogger(__name__)

# Raízes vêm de backend.config (default: <APP_ROOT>/_workspaces e
# <APP_ROOT>/_reversa_sdd; sobrescrevíveis por REVERSA_WORKSPACE_BASE /
# REVERSA_SDD_BASE — a suíte de testes as aponta para um tmp ANTES do import, de
# modo que nem uma thread de pipeline "vazada" após o teardown toca produção).
from backend.config import APP_ROOT as _APP_ROOT, SDD_BASE as _CFG_SDD_BASE, WORKSPACE_BASE as _CFG_WORKSPACE_BASE

_PROJECT_ROOT = _APP_ROOT
_WORKSPACE_BASE = _CFG_WORKSPACE_BASE
_SDD_BASE = _CFG_SDD_BASE
_STATE_BASE = _WORKSPACE_BASE / ".reversa_state"

# Pendência 2 — intervalo (s) do heartbeat de progresso emitido DURANTE uma fase
# longa (inferência LLM bloqueante). Sinal de vida na UI sem alterar a lógica.
_HEARTBEAT_DEFAULT_S = 20


def _heartbeat_interval_s() -> int | float:
    """Intervalo (s) do heartbeat. `REVERSA_HEARTBEAT_S`; <=0 desliga. Default 20.

    Etapa 4 (reversa-orch#19): era um `int()` cru no import — '20s' levantava
    ValueError e derrubava todo `from backend.reversa_orchestrator import ...` (as
    rotas que importam sob demanda respondiam 500). Leitura defensiva, como
    `_phase_timeout_s`: valor inválido (ou NaN/inf) cai no default; fração é aceita.
    """
    bruto = os.getenv("REVERSA_HEARTBEAT_S", str(_HEARTBEAT_DEFAULT_S))
    try:
        return int(bruto)
    except (ValueError, TypeError):
        pass
    try:
        valor = float(bruto)
    except (ValueError, TypeError):
        valor = float("nan")
    if valor != valor or valor in (float("inf"), float("-inf")):
        logger.warning(f"REVERSA_HEARTBEAT_S inválido ({bruto!r}) — usando {_HEARTBEAT_DEFAULT_S}s.")
        return _HEARTBEAT_DEFAULT_S
    return valor


_HEARTBEAT_INTERVAL_S = _heartbeat_interval_s()

# Sprint 59 — teto wall-clock POR FASE (aborta uma fase travada em vez de pendurar).
_PHASE_TIMEOUT_DEFAULT_S = 1800  # 30 min: bem acima do máx legítimo observado (~16min, Archaeologist)


def _phase_timeout_s() -> int:
    """Teto (s) por fase. `REVERSA_PHASE_TIMEOUT_S`; <=0 desabilita. Default 1800."""
    try:
        return int(os.getenv("REVERSA_PHASE_TIMEOUT_S", str(_PHASE_TIMEOUT_DEFAULT_S)))
    except (ValueError, TypeError):
        return _PHASE_TIMEOUT_DEFAULT_S


def _run_com_timeout(fn, timeout_s, *, label: str = "fase", ao_abandonar=None):
    """Roda `fn()` com teto wall-clock, PRESERVANDO o contexto atual (copy_context →
    mantém o override de modelo da fase, Sprint 48). Em timeout, levanta TimeoutError;
    o worker vira zumbi DAEMON e — de propósito — só escreve no próprio `box` (já
    abandonado), nunca em estado compartilhado, então não corrompe a fase seguinte.
    `timeout_s<=0` → roda direto (sem worker, regressão zero). Re-levanta a exceção de `fn`.

    Etapa 4 (reversa-orch#14): `ao_abandonar()` (opcional) roda no timeout, ANTES do
    TimeoutError — o chamador silencia ali o que o zumbi ainda emitiria (o heartbeat da
    fase seguia chamando `on_progress` até o alvo travado voltar)."""
    if not timeout_s or timeout_s <= 0:
        return fn()
    ctx = contextvars.copy_context()
    box: dict = {}

    def _worker():
        try:
            box["r"] = ctx.run(fn)
        except BaseException as e:  # noqa: BLE001 — propagada ao chamador via box
            box["e"] = e

    th = threading.Thread(target=_worker, name=f"fase-teto:{label}", daemon=True)
    th.start()
    th.join(timeout_s)
    if th.is_alive():
        if ao_abandonar is not None:
            try:
                ao_abandonar()
            except Exception as e:  # nosec B110 - o desfecho da fase é o TimeoutError abaixo
                logger.debug(f"_run_com_timeout: ao_abandonar de '{label}' falhou: {e}")
        raise TimeoutError(
            f"Fase '{label}' excedeu o teto de {int(timeout_s)}s (possível travamento) — abortada.")
    if "e" in box:
        raise box["e"]
    return box.get("r")


class PipelineCancelled(Exception):
    """Sinaliza cancelamento cooperativo do pipeline na fronteira de uma fase.

    Levantada por `raise_if_cancelled` antes de iniciar uma fase quando o
    predicado `should_cancel` retorna True. Capturada no topo de
    `execute_full_pipeline`, que ainda grava os artefatos PARCIAIS já produzidos
    (via o `finally` de _write_artifacts) e devolve status 'cancelled'.
    """


def raise_if_cancelled(should_cancel, phase_name: str) -> None:
    """Levanta PipelineCancelled(phase_name) se `should_cancel()` for True.

    `should_cancel=None` -> no-op (regressão zero). Helper PURO e testável:
    isola a decisão de cancelar da mecânica das fases.
    """
    if should_cancel is not None and should_cancel():
        raise PipelineCancelled(phase_name)


def default_should_cancel() -> bool:
    """Predicado default de cancelamento, derivado do ContextVar da task corrente.

    Usado quando o runner não injeta um `should_cancel` explícito. Lê
    `current_task_id` e consulta `is_cancelled`. Observação: quando o pipeline
    roda numa thread-worker (ThreadPoolExecutor do teto wall-clock), o ContextVar
    não é propagado automaticamente — por isso os runners passam um
    `should_cancel=lambda: is_cancelled(task_id)` explícito (fecha sobre o
    task_id, funciona em qualquer thread).
    """
    from backend.state import current_task_id, is_cancelled
    t = current_task_id.get()
    return bool(t and is_cancelled(t))


_DOC_LEVELS = ("blueprint_only", "essencial", "completo", "detalhado")
# Sprint 25.1: "blueprint_only" gera APENAS o arquivo Blueprint_Reversa_<repo>.md
# (mais o code_graph.json para o chat funcionar). Não cria os 15+ arquivos
# auxiliares (.md separados por fase). Útil quando o usuário só quer UM
# documento consolidado e legível para reconstrução.

# Etapa 4 (reversa-orch#17): formatos de saída do mermaid-cli aceitos no export_diagrams.
_FORMATOS_DIAGRAMA = frozenset({"svg", "png", "pdf"})


def _project_root() -> Path:
    """Retorna a raiz do projeto NeuralRepo Scanner."""
    return _PROJECT_ROOT


# Sprint 60 (lacuna #3): caracteres que o Windows PROÍBE em nome de arquivo/pasta.
# Sem sanitizar, um último segmento como `lp:acme` (atalho Launchpad do Bazaar)
# virava `workspace_dir/lp:acme` e o clone morria com WinError 267 ("nome de
# diretório inválido") ANTES da fase 1 — erro opaco, longe da causa.
_NOME_CHARS_INVALIDOS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
# Nomes reservados do DOS/Windows: existem como dispositivo, não podem virar pasta.
_NOMES_RESERVADOS_WIN = frozenset(
    ["CON", "PRN", "AUX", "NUL"]
    + [f"COM{i}" for i in range(1, 10)]
    + [f"LPT{i}" for i in range(1, 10)]
)


def _safe_repo_name(repo_url_or_path: str) -> str:
    """Deriva um nome estável e VÁLIDO como pasta, para URL ou path local.

    Sprint 60 (lacuna #3): além do último segmento, normaliza o que o sistema de
    arquivos recusa. Entradas que já eram válidas saem byte-idênticas — a
    normalização só age onde o comportamento anterior era um crash.
    """
    cleaned = repo_url_or_path.rstrip("/").replace("\\", "/")
    # Etapa 3 (app-core#20 / reversa-orch#7): remove só o SUFIXO '.git'. O antigo
    # `.replace(".git", "")` removia '.git' em QUALQUER posição — `octocat.github.io`
    # virava `octocathub.io` e `my.gitops` virava `myops` —, e a pasta de artefatos
    # deixava de bater com `repo.nome`, que a UI usa (PDF, prompt, clarify → 404).
    return _sanear_nome_de_pasta(cleaned.split("/")[-1].removesuffix(".git"))


def _safe_repo_name_pre_etapa3(repo_url_or_path: str) -> str:
    """Nome que o `_safe_repo_name` ANTERIOR à Etapa 3 derivava ('.git' removido em
    qualquer posição). Só serve para ACHAR pastas/checkpoints legados gravados com
    ele (`resolver_identidade`) — nunca para nomear uma identidade nova."""
    cleaned = repo_url_or_path.rstrip("/").replace("\\", "/")
    return _sanear_nome_de_pasta(cleaned.split("/")[-1].replace(".git", ""))


def _sanear_nome_de_pasta(base: str) -> str:
    """Normalização (Sprint 60, lacuna #3) do último segmento, já sem o '.git'."""
    # Esquema/host colado no último segmento, quando não há barra para separar:
    # `lp:acme` (Bazaar), `svn+ssh:repo`, `git@host:repo` — o nome real é o que
    # vem DEPOIS do último ':'. Se não houver nada depois (ex.: `C:`), preserva.
    if ":" in base:
        _depois = base.rsplit(":", 1)[1]
        if _depois:
            base = _depois

    # Qualquer caractere restante que o Windows proíbe vira '_' (fail-safe: o
    # nome perde legibilidade, mas nunca deixa o pipeline morrer no mkdir).
    base = _NOME_CHARS_INVALIDOS.sub("_", base)
    # Windows também recusa nome terminado em espaço ou ponto.
    base = base.rstrip(" .")
    if base.upper() in _NOMES_RESERVADOS_WIN:
        base = f"{base}_repo"

    # Defesa contra path traversal: um ultimo segmento '..' ou '.' faria
    # `workspace_dir / repo_name` escapar para a raiz do projeto, que o
    # GitProvider.clone apagaria recursivamente (force_remove_dir) antes do
    # clone. Redireciona para o fallback seguro em vez de devolver '..'/'.'.
    if base in ("", "..", "."):
        return "repo_sem_nome"
    return base


# Etapa 3 (reversa-orch#6): charset que os endpoints por repo aceitam
# (`routers/reversa._validate_repo_name_safe`: `[A-Za-z0-9._-]{1,200}`, sem '..').
_RE_NOME_ROUTER = re.compile(r"[A-Za-z0-9._-]{1,200}")
_NOME_LOCAL_MAX = 150  # folga para os sufixos `__<focus_slug>` / `_<hash6>`


def _nome_local_seguro(nome: str) -> str:
    """Basename de uma pasta LOCAL como identidade que o router aceita.

    Etapa 3 (reversa-orch#6): o nome cru da pasta ('Meu Projeto', 'Ação') virava a
    identidade, e TODOS os endpoints por repo (artifacts, status, clarify, PDF,
    prompt, uninstall, rename) respondiam 400. Mesma sanitização de
    `local_surveyor.derive_friendly_name` (acentos → ASCII; fora de `[A-Za-z0-9._-]`
    → '_'), mas nomes que o router já aceita saem byte-idênticos (pastas legadas).
    """
    nome = str(nome or "")
    if _RE_NOME_ROUTER.fullmatch(nome) and ".." not in nome:
        return nome
    s = unicodedata.normalize("NFD", nome)
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", s)
    s = re.sub(r"\.{2,}", ".", s).strip("_.")
    h = hashlib.sha1(nome.encode("utf-8")).hexdigest()[:8]  # nosec B324 - só unicidade
    if not s:
        return f"local_{h}"
    if len(s) > _NOME_LOCAL_MAX:
        s = f"{s[:_NOME_LOCAL_MAX - 9]}_{h}"
    return s


# ---------------------------------------------------------------------------
# Etapa 2 (xcut-contracts#0 / reversa-router#3 / reversa-orch#1) — identidade
# ---------------------------------------------------------------------------
# A identidade Reversa (pasta de artefatos, checkpoint e diretório de clone) era
# SÓ o último segmento da URL: `alice/widgets` e `bob/widgets` dividiam
# `_reversa_sdd/widgets`, `.reversa_state/widgets.json` e `_workspaces/widgets`,
# e o segundo repo herdava a análise do primeiro. Os helpers abaixo sustentam
# `ReversaOrchestrator.resolver_identidade`, que mantém o nome LEGADO sempre que
# não há colisão (as pastas existentes seguem referenciadas pelo banco e pela UI)
# e só desambigua quando a pasta existente pertence a OUTRA fonte.

_RE_ESQUEMA_URL = re.compile(r"^[a-z][a-z0-9+.-]*://", re.I)

# Etapa 3 (reversa-orch#10 / xcut-contracts#10): registro das renomeações de
# identidade (`rename_reversa_identity`), em `state_base`. Não termina em `.json`:
# `state_base/*.json` são só checkpoints (o /diagnose os conta por glob).
_ARQ_RENOMEACOES = "_renomeacoes_de_identidade.map"
_LOCK_RENOMEACOES = threading.Lock()

# Linha "Repositorio" da tabela de identificação do Blueprint (v2.1: "Repositorio /
# Localização"; versões antigas: só "Repositorio"). É a evidência de dono das pastas
# LEGADAS, cujo manifest.json ainda não registra a URL da fonte.
_RE_LINHA_REPOSITORIO = re.compile(
    r"^\|\s*Reposit[oó]rio(?:\s*/\s*Localiza[çc][ãa]o)?\s*\|\s*([^|\n]+?)\s*\|",
    re.M | re.I,
)


def _eh_url_remota(fonte: str) -> bool:
    """True para URL/identificador de repositório remoto; False para caminho local."""
    s = (fonte or "").strip()
    if not s:
        return False
    if "://" in s:
        return True
    # Caminho local: `C:\...`, `C:/...`, `/...`, `\\servidor\...`, relativo, `~`.
    if re.match(r"^[A-Za-z]:[\\/]", s) or s.startswith(("/", "\\", ".", "~")):
        return False
    # scp-like (`git@github.com:owner/repo`) ou esquema curto (`lp:acme`).
    return bool(re.match(r"^[^\\/\s]+:[^\\/]", s))


def _normalizar_fonte(fonte: str) -> str:
    """Forma canônica de uma fonte para COMPARAR identidade (nunca para exibir).

    URL: sem esquema, credenciais, `www.`, barra final e `.git`; scp-like vira
    `host/owner/repo`; minúsculas (GitHub/GitLab não diferenciam caixa — o banco
    real tem `Mintplex-Labs/anything-llm` e `mintplex-labs/anything-llm`).
    Caminho local: normpath + normcase, com `/`.
    """
    s = (fonte or "").strip().strip("<>`").strip()
    if not s:
        return ""
    if _eh_url_remota(s):
        s = _RE_ESQUEMA_URL.sub("", s.replace("\\", "/"))
        s = re.sub(r"^[^/@]*@", "", s)             # credenciais / `git@`
        s = re.sub(r"^([^/:]+):(?!/)", r"\1/", s)  # scp-like `host:owner/repo`
        s = re.sub(r"^www\.", "", s, flags=re.I)
        s = s.rstrip("/")
        if s.lower().endswith(".git"):
            s = s[:-4]
        return s.rstrip("/").lower()
    return os.path.normcase(os.path.normpath(s)).replace("\\", "/").lower()


def _mesma_fonte(a: str | None, b: str | None) -> bool:
    """As duas fontes (URL ou caminho) identificam o MESMO repositório?"""
    na, nb = _normalizar_fonte(a or ""), _normalizar_fonte(b or "")
    return bool(na) and na == nb


def _dono_da_url(url: str) -> str:
    """Segmento do DONO (owner/grupo) de uma URL de repositório — o penúltimo
    segmento —, saneado para o charset aceito pelo router (`[A-Za-z0-9._-]`).
    Devolve "" quando a URL não tem dono derivável (ex.: `lp:acme`)."""
    s = _RE_ESQUEMA_URL.sub("", (url or "").strip().replace("\\", "/")).rstrip("/")
    s = re.sub(r"^([^/:]+):(?!/)", r"\1/", s)  # scp-like `git@host:owner/repo`
    partes = [p for p in s.split("/") if p]
    if len(partes) < 3:
        # Só `host/repo` ou `repo`: não há segmento de dono.
        return ""
    dono = re.sub(r"[^A-Za-z0-9._-]", "_", partes[-2]).strip("._")
    return re.sub(r"\.{2,}", ".", dono)


def _limpar_valor_fonte(valor: str) -> str:
    """Extrai a URL/caminho de uma célula Markdown (texto puro, `<url>`, `` `url` ``
    ou link `[x](url)`)."""
    v = (valor or "").strip()
    m = re.match(r"^\[[^\]]*\]\(([^)]+)\)$", v)
    if m:
        v = m.group(1)
    return v.strip().strip("<>`").strip()


def _parece_fonte(valor) -> bool:
    """Evidência de dono útil: URL remota ou caminho ABSOLUTO (descarta "N/A",
    vazio e texto livre)."""
    if not isinstance(valor, str):
        return False
    s = _limpar_valor_fonte(valor)
    if not s:
        return False
    return _eh_url_remota(s) or bool(re.match(r"^([A-Za-z]:[\\/]|[\\/])", s))


# ---------------------------------------------------------------------------
# Etapa 2 (reversa-orch#0 / xcut-contracts#1) — checkpoint × snapshot da fonte
# ---------------------------------------------------------------------------
# O checkpoint (`.reversa_state/<repo>.json`) nunca era invalidado: depois de um
# commit novo (accept_update → "RE completa", AUTO_REVERSA, "Gerar Reversa"), as 19
# fases eram puladas e o manifest re-ancorava as docs ANTIGAS no commit novo. O
# checkpoint agora guarda a âncora da Sprint 49 (commit_hash + source_digest) do
# snapshot que as suas fases analisaram, e é descartado quando ela não bate.


def _ancora_da_fonte(repo_path: str | Path, fonte: str | None) -> dict:
    """Âncora do snapshot que as fases VÃO analisar: a mesma identidade que o
    manifest.json registra (Sprint 49 — commit do HEAD + digest da árvore), mais a
    fonte (URL ou caminho). Fail-safe: sem git/digest, os campos ficam None."""
    ancora = {"fonte": fonte or None, "commit_hash": _git_commit_hash(repo_path), "source_digest": None}
    try:
        ancora["source_digest"] = _source_digest(repo_path)["digest"]
    except Exception as e:
        logger.debug(f"_ancora_da_fonte: digest indisponível para {repo_path}: {e}")
    return ancora


def _ancoras_divergem(antiga: dict | None, atual: dict | None, *, local: bool) -> bool:
    """True só com PROVA de que o snapshot da fonte mudou.

    - commit dos dois lados → ele decide. Num scan LOCAL (árvore in-place), o digest
      também é comparado: pega edições ainda não commitadas.
    - num CLONE (URL), o digest é ignorado quando há commit: ele inclui mtime e muda
      a cada `git clone`, mesmo sem nenhuma mudança na fonte.
    - sem commit dos dois lados → o digest é a única âncora.
    - sem dado comparável (checkpoint/manifest legado) → False: retoma, como antes.
    """
    if not isinstance(antiga, dict) or not isinstance(atual, dict):
        return False
    ca, cb = antiga.get("commit_hash"), atual.get("commit_hash")
    da, db = antiga.get("source_digest"), atual.get("source_digest")
    if ca and cb:
        if ca != cb:
            return True
        return bool(local and da and db and da != db)
    if da and db:
        return da != db
    return False


# Espelha o fallback do ScoutAgent quando o grafo não pode ser construído.
_GRAFO_INDISPONIVEL = {"nodes": [], "edges": [], "totais": {}, "parser_usado": "indisponivel"}
_RESUMO_GRAFO_INDISPONIVEL = "🔴 LACUNA — Knowledge graph não pôde ser construído."


def _reidratar_grafo_scout(scout: dict, repo_dir: str | Path) -> None:
    """reversa-orch#3: devolve ao Scout RETOMADO do checkpoint o knowledge graph.

    A M-20 omite `_graph`/`_graph_resumo_md` do state.json; ao retomar, o Scout é
    pulado e Archaeologist, Architect, Clarify, Tracer, Writer, Reconstructor e
    DataMaster recebiam um scout SEM grafo (rastreabilidade toda 🔴 LACUNA e o
    Blueprint dizendo que o grafo não foi construído). O grafo é RECONSTRUÍDO do
    código em vez de lido do code_graph.json em disco: o checkpoint só é retomado
    quando a âncora da fonte bate, então o código atual é o mesmo que o Scout
    analisou — e o arquivo em disco pode ser de outra corrida (ex.: queda antes do
    `_write_artifacts`). Mesmo contrato do ScoutAgent, inclusive o fallback.
    """
    from backend.code_graph import build_graph, graph_summary_md
    try:
        graph = build_graph(repo_dir)
        scout["_graph"] = graph.to_dict()
        scout["_graph_resumo_md"] = graph_summary_md(graph)
    except Exception as e:
        logger.warning(f"Retomada: falha ao reconstruir o knowledge graph do Scout: {e}")
        scout["_graph"] = dict(_GRAFO_INDISPONIVEL)
        scout["_graph_resumo_md"] = _RESUMO_GRAFO_INDISPONIVEL


# M-20: chaves pesadas do Scout que NÃO devem ser re-serializadas no state.json
# nem no envelope reversa_state_json. O knowledge graph (`_graph`) e seu resumo
# em Markdown (`_graph_resumo_md`) já são persistidos integralmente em
# code_graph.json por `_write_artifacts`. Mantê-los no `state` fazia o pipeline
# re-serializar o grafo inteiro ~16x (uma vez por fase, em cada _save_state),
# inflando o state.json e o tempo de I/O sem ganho algum.
_SCOUT_HEAVY_KEYS = ("_graph", "_graph_resumo_md")


def _dumpable_state(state: dict) -> dict:
    """Devolve uma cópia RASA de `state` pronta para serializar, omitindo as
    chaves pesadas do Scout (`_graph`/`_graph_resumo_md`).

    A cópia é rasa de propósito: só `state` e `state["artifacts"]` e
    `artifacts["scout"]` são clonados (dicts novos), o resto compartilha as
    mesmas referências — barato e suficiente para `json.dumps`. O state em
    memória permanece intacto, então os agentes que leem `scout["_graph"]`
    (e `_write_artifacts`, que grava code_graph.json a partir dele) continuam
    enxergando o grafo completo.
    """
    if not isinstance(state, dict):
        return state
    arts = state.get("artifacts")
    scout = arts.get("scout") if isinstance(arts, dict) else None
    if not (isinstance(scout, dict) and any(k in scout for k in _SCOUT_HEAVY_KEYS)):
        # Nada a omitir — devolve o próprio state (json.dumps não muta nada).
        return state
    scout_slim = {k: v for k, v in scout.items() if k not in _SCOUT_HEAVY_KEYS}
    arts_copy = {**arts, "scout": scout_slim}
    return {**state, "artifacts": arts_copy}


def _conteudo_blueprint_valido(blueprint_md: str) -> bool:
    """Valida se o Blueprint principal tem conteudo real (nao vazio, nao stub de erro).  # D-4

    Usado por _write_artifacts para decidir se o Blueprint_Reversa_<repo>.md deve
    ser gravado e para sinalizar `state['blueprint_ok']`. Quando o WriterAgent
    falha, sua saida vira `{'_error': ...}` e tanto `blueprint_md` quanto `sdd_md`
    ficam vazios; em outros cenarios o conteudo pode ser apenas um stub curto de
    erro. Em ambos os casos retornamos False para nao mascarar Blueprint ausente.
    """
    if not blueprint_md or not blueprint_md.strip():  # D-4 — vazio/None
        return False
    txt = blueprint_md.strip()
    # Stub gerado quando uma fase nao produziu conteudo (ver _write em _write_artifacts)
    if txt == "_Sem conteúdo gerado._":  # D-4 — placeholder explicito
        return False
    # Texto muito curto que aparenta ser apenas uma mensagem de erro/stub de fase
    low = txt.lower()
    if len(txt) < 40 and ("_error" in low or "erro" in low or "error" in low):  # D-4 — stub de erro curto
        return False
    return True


def _blueprint_preserva_existente(antigo: str, novo: str) -> bool:
    """True se o Blueprint EXISTENTE deve ser preservado em vez de sobrescrito.

    Pedido do usuário: "a documentação mais completa é que deve permanecer". Uma
    regeneração que caia num modelo menor (failover) pode produzir um Blueprint
    mais pobre que o anterior; neste caso preservamos o existente (mais completo,
    medido por tamanho de conteúdo) e guardamos o novo como `.candidate.md` para
    eventual merge manual. Retorna True quando o ANTIGO é mais completo.
    """
    antigo = (antigo or "").strip()
    novo = (novo or "").strip()
    return bool(antigo) and len(antigo) > len(novo)


def _reescrever_identidade_blueprint(texto: str, antigo: str, novo: str) -> str:
    """Troca SÓ os tokens de IDENTIDADE `antigo` → `novo` no texto de um Blueprint.

    Etapa 3 (reversa-orch#9): o rename fazia `.replace(antigo, novo)` no documento
    inteiro — com uma identidade comum ('app', 'src', 'api') todo `app/main.py`
    virava `Loja_Online/main.py`, 'whatsapp' virava 'whatsLoja' e a URL da fonte
    quebrava. A identidade aparece em três lugares (WriterAgent, Blueprint v2.1):
      - referências ao arquivo: `Blueprint_Reversa_<antigo>.md` / `.candidate.md`;
      - o CABEÇALHO (título e blocos antes do 1º `---` ou `## `), como token
        inteiro — nunca dentro de caminho, URL ou palavra;
      - a linha `| Nome | <antigo> |` da tabela de identificação.
    O resto do documento (caminhos, a fonte, a prosa) fica intacto.
    """
    if not texto or not antigo or antigo == novo:
        return texto
    esc = re.escape(antigo)
    texto = re.sub(rf"Blueprint_Reversa_{esc}(?=(?:\.candidate)?\.md\b)",
                   lambda _m: f"Blueprint_Reversa_{novo}", texto)
    token = re.compile(rf"(?<![\w./\\-]){esc}(?![\w/\\-]|\.\w)")
    linhas = texto.splitlines(keepends=True)
    for i, linha in enumerate(linhas):
        if i and (linha.strip() == "---" or linha.startswith("## ")):
            break  # fim do cabeçalho
        linhas[i] = token.sub(lambda _m: novo, linha)
    texto = "".join(linhas)
    return re.sub(rf"^(\|\s*Nome\s*\|\s*){esc}(\s*\|)",
                  lambda m: f"{m.group(1)}{novo}{m.group(2)}", texto, flags=re.M)


def _candidate_obsoleto(candidate_md: str, principal_md: str) -> bool:
    """True quando o `.candidate.md` ficou OBSOLETO e pode ser removido.

    Complemento de `_blueprint_preserva_existente`: o candidate só faz sentido
    enquanto for ESTRITAMENTE mais completo (mais longo) que o Blueprint principal
    — é um doc parqueado para merge manual. Quando o principal recém-escrito o
    iguala/supera (mais novo + maior/mais detalhado, mesma métrica de tamanho de
    conteúdo), o candidate vira documento órfão → remove. Candidate vazio/só
    espaços também é obsoleto (nada a preservar).
    """
    candidate_md = (candidate_md or "").strip()
    principal_md = (principal_md or "").strip()
    if not candidate_md:
        return True
    return len(principal_md) >= len(candidate_md)


# ---------------------------------------------------------------------------
# Sprint 49 (Bloco 1) — ancoragem doc↔código
# ---------------------------------------------------------------------------
# O manifest.json hasheava apenas a SAÍDA (artefatos gerados): era impossível
# auditar "este Blueprint descreve qual snapshot do código?". Os helpers abaixo
# capturam a identidade da ENTRADA no momento da gravação dos artefatos.

# Pastas sem semântica de fonte (mesma família dos demais walkers do projeto):
# lixo aqui não pode mudar a identidade do snapshot escaneado.
_ANCHOR_IGNORAR_DIRS = {
    ".git", "node_modules", "__pycache__", ".reversa", "venv", ".venv",
    "dist", "build", ".next", ".nuxt", "coverage", ".pytest_cache",
    "target", "out", ".idea", ".vscode",
}


def _git_commit_hash(repo_path: str | Path) -> str | None:
    """SHA do HEAD do diretório escaneado, ou None (pasta sem git é caso
    NORMAL: scan_local/upload de ZIP). Fail-safe: nunca levanta."""
    try:
        out = subprocess.run(  # nosec B603 B607 - git fixo, sem shell, timeout
            ["git", "-C", str(repo_path), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=10,
        )
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    except Exception:
        pass
    return None


def _branch_do_clone(repo_path: str | Path, padrao: str = "main") -> str:
    """Branch atual do clone (vcs-sources#15) — o TracerAgent monta os links
    blob/<branch>/arquivo#Lnn com ela; antes era sempre 'main' e os links de repos
    em 'master'/'develop' davam 404. Sem git, HEAD destacado ou erro: `padrao`.
    Fail-safe: nunca levanta."""
    try:
        out = subprocess.run(  # nosec B603 B607 - git fixo, sem shell, timeout
            ["git", "-C", str(repo_path), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True, text=True, timeout=10,
        )
        branch = out.stdout.strip() if out.returncode == 0 else ""
        if branch and branch != "HEAD":
            return branch
    except Exception:
        pass
    return padrao


def _source_digest(repo_path: str | Path, max_files: int | None = None) -> dict:
    """Identidade do snapshot escaneado: SHA-256 sobre a lista ORDENADA de
    `relpath|size|mtime_ns` dos arquivos da árvore.

    Não lê conteúdo (rápido em repos grandes) e ainda detecta qualquer adição,
    remoção ou edição de arquivo. A árvore é NÃO CONFIÁVEL (T3): o walk usa a
    mesma poda por realpath dos demais walkers (`prune_walk_dirs`), barrando
    junction/symlink no Windows. Cap honesto via `REVERSA_ANCHOR_MAX_FILES`.
    """
    root = Path(repo_path)
    if not root.is_dir():
        raise ValueError(f"repo_path inválido para ancoragem: {root}")
    if max_files is None:
        try:
            max_files = max(1, int(os.getenv("REVERSA_ANCHOR_MAX_FILES", "20000")))
        except ValueError:
            max_files = 20000
    root_real = os.path.realpath(root)
    entradas: list[str] = []
    truncated = False
    for r, dirs, files in os.walk(root):
        prune_walk_dirs(dirs, r, root_real, _ANCHOR_IGNORAR_DIRS)
        for f in files:
            if len(entradas) >= max_files:
                truncated = True
                break
            p = Path(r) / f
            if not path_within_root(p, root_real):
                continue
            try:
                st = p.stat()
                rel = p.relative_to(root).as_posix()
            except (OSError, ValueError):
                continue
            entradas.append(f"{rel}|{st.st_size}|{st.st_mtime_ns}")
        if truncated:
            break
    entradas.sort()
    digest = hashlib.sha256("\n".join(entradas).encode("utf-8")).hexdigest()
    return {"digest": digest, "files": len(entradas), "truncated": truncated}


def _verifier_habilitado() -> bool:
    """Gate do VerifierAgent (Sprint 49 Bloco 3). Default LIGADO; valores
    'desligado' usuais recaem no pipeline byte-idêntico ao pré-Sprint 49."""
    return os.getenv("REVERSA_VERIFIER", "true").strip().lower() not in ("0", "false", "no", "off")


def _focus_slug(focus_path: str) -> str:
    """Converte um focus_path como 'cli/src/' em slug seguro para nome de pasta.

    Exemplos:
        'cli/src/'        -> 'cli_src'
        'packages/auth'   -> 'packages_auth'
        ''                -> ''
    """
    if not focus_path:
        return ""
    s = focus_path.strip().strip("/").replace("\\", "/")
    s = s.replace("/", "_").replace(" ", "_")
    # Mantém só [A-Za-z0-9_.-]
    import re as _re
    s = _re.sub(r"[^A-Za-z0-9_.-]", "", s)
    return s


class ReversaOrchestrator:
    """
    Orquestrador completo do pipeline Reversa fundido ao NeuralRepo Scanner.
    Suporta análise por URL (com clonagem) e análise local (sem clonagem),
    três níveis de documentação (essencial, completo, detalhado),
    checkpoint persistente fora do diretório clonado e agentes
    independentes (Data Master, Design System, Visor) em paralelo às
    sete fases canônicas (Scout, Archaeologist, Detective, Architect,
    Writer, Reviewer, Reconstructor).
    """

    def __init__(
        self,
        workspace_dir: str | Path | None = None,
        sdd_base: str | Path | None = None,
        state_base: str | Path | None = None,
    ):
        self.workspace_dir = Path(workspace_dir) if workspace_dir else _WORKSPACE_BASE
        self.sdd_base = Path(sdd_base) if sdd_base else _SDD_BASE
        self.state_base = Path(state_base) if state_base else _STATE_BASE
        self.workspace_dir.mkdir(parents=True, exist_ok=True)
        self.sdd_base.mkdir(parents=True, exist_ok=True)
        self.state_base.mkdir(parents=True, exist_ok=True)

    def trigram_index_dir(self) -> Path | None:
        """Índice de busca que corresponde ao `sdd_base` DESTE orquestrador.

        `None` (= índice padrão da instalação) quando o sdd_base é o padrão. Um
        orquestrador com sdd_base próprio (ex.: tmp de teste) indexa num diretório
        irmão do seu state_base — nunca no índice de busca de produção, e sem
        sujar o workspace_dir (reservado a clones).
        """
        try:
            if self.sdd_base.resolve() == Path(_SDD_BASE).resolve():
                return None
        except OSError:
            pass
        return self.state_base.parent / ".trigram_index"

    # ------------------------------------------------------------------
    # H-RT-1 (defesa-em-profundidade): contenção de repo_name no orchestrator
    # ------------------------------------------------------------------
    #
    # O router (`_validate_repo_name_safe`) já rejeita charset perigoso nos
    # path-params. Estes guards são a SEGUNDA camada: mesmo que um caller futuro
    # esqueça a validação do router, o orchestrator nunca monta um path fora do
    # sandbox Reversa. NÃO usamos regex de charset aqui (rejeitaria nomes
    # legítimos já em disco); usamos contenção por realpath via `is_within_root`,
    # que aceita qualquer nome que resolva DENTRO da base e recusa apenas o que
    # escapa (`..`, separadores absolutos, etc.).

    def _guard_repo_token(self, repo_name: str, base: Path) -> str:
        """Recusa `repo_name` vazio ou que escape de `base` (via realpath).

        Resolve `base / repo_name` e exige que o resultado permaneça contido em
        `base` (resolvida). Nomes de repo legítimos sempre resolvem DENTRO da
        base, então passam; tokens com `..` ou separadores que escapam levantam
        `ValueError`. Levanta antes de qualquer leitura/escrita do filesystem.

        Etapa 4 (reversa-orch#20): um token que resolve para a PRÓPRIA base ('.',
        'a/..') também é recusado — `is_within_root` conta a igualdade como contida,
        e o uninstall de '.' apagava os arquivos da raiz de `_reversa_sdd`.
        """
        if not repo_name or not str(repo_name).strip():
            raise ValueError("repo_name não pode ser vazio.")
        base_resolved = Path(base).resolve()
        cand = (base_resolved / repo_name).resolve()
        if cand == base_resolved or not is_within_root(cand, base_resolved):
            raise ValueError("repo_name fora do sandbox Reversa.")
        return repo_name

    def _guard_sdd(self, repo_name: str) -> str:
        """Contenção contra `sdd_base` (artefatos)."""
        return self._guard_repo_token(repo_name, self.sdd_base)

    def _guard_state(self, repo_name: str) -> str:
        """Contenção contra `state_base` (checkpoint)."""
        return self._guard_repo_token(repo_name, self.state_base)

    # ------------------------------------------------------------------
    # Etapa 2: identidade por FONTE (xcut-contracts#0 / reversa-router#3 /
    # reversa-orch#1)
    # ------------------------------------------------------------------

    def _fonte_dos_artefatos(self, nome: str) -> str | None:
        """Fonte (URL/caminho) que os artefatos de `sdd_base/<nome>` descrevem.

        Ordem: `manifest.json` (`source.source_url`, gravado desde a Etapa 2) →
        linha "Repositorio" do Blueprint → `regras_negocio.json` ("repository"). As
        duas últimas cobrem as pastas LEGADAS. O Blueprint vem antes do
        regras_negocio.json porque, numa pasta já colidida pelo bug, o regras foi
        regravado pela corrida do homônimo enquanto o Blueprint (vindo do
        checkpoint) seguiu descrevendo o repo original. Fail-safe: None.
        """
        try:
            self._guard_sdd(nome)
        except ValueError:
            return None
        pasta = self.sdd_base / nome
        if not pasta.is_dir():
            return None
        try:
            manifest = json.loads((pasta / "manifest.json").read_text(encoding="utf-8"))
            valor = (manifest.get("source") or {}).get("source_url")
            if _parece_fonte(valor):
                return _limpar_valor_fonte(valor)
        except Exception:
            pass  # nosec B110 - manifest ausente/corrompido: tenta a próxima evidência
        try:
            with (pasta / f"Blueprint_Reversa_{nome}.md").open(encoding="utf-8", errors="ignore") as fh:
                inicio = fh.read(65536)
            # A 1ª linha "Repositorio" com URL/caminho (uma tabela gerada pelo LLM
            # com "| Repositório | <texto> |" não mascara a tabela de identificação).
            for m in _RE_LINHA_REPOSITORIO.finditer(inicio):
                if _parece_fonte(m.group(1)):
                    return _limpar_valor_fonte(m.group(1))
        except OSError:
            pass  # nosec B110 - Blueprint ausente: tenta a próxima evidência
        try:
            regras = json.loads((pasta / "regras_negocio.json").read_text(encoding="utf-8"))
            valor = regras.get("repository")
            if _parece_fonte(valor):
                return _limpar_valor_fonte(valor)
        except Exception:
            pass  # nosec B110 - sem evidência legível
        return None

    def _fonte_do_checkpoint(self, nome: str) -> str | None:
        """Fonte registrada no checkpoint `state_base/<nome>.json` (ou None)."""
        try:
            f = self._state_file(nome)
            st = json.loads(f.read_text(encoding="utf-8")) if f.exists() else None
        except Exception:
            return None
        if not isinstance(st, dict):
            return None
        ancora = st.get("source_anchor")
        valor = (ancora.get("fonte") if isinstance(ancora, dict) else None) or st.get("source_url")
        return _limpar_valor_fonte(valor) if _parece_fonte(valor) else None

    def _identidade_ocupada(self, nome: str) -> bool:
        """Já existe pasta de artefatos OU checkpoint com este nome?"""
        try:
            return (self.sdd_base / self._guard_sdd(nome)).exists() or self._state_file(nome).exists()
        except ValueError:
            return True

    # Etapa 3 (reversa-orch#10 / xcut-contracts#10): uma identidade RENOMEADA
    # (`rename_reversa_identity`, também via accept_update com do_rename) precisa
    # valer nas corridas seguintes da MESMA fonte. Antes, uma corrida por URL
    # recomputava o nome da URL: re-análise completa numa pasta duplicada com o nome
    # antigo, enquanto o banco (`repo.nome`) e a pasta renomeada ficavam obsoletos.

    def _renomeacoes(self) -> dict[str, str]:
        """`{nome_antigo: nome_novo}` das renomeações registradas ({} se nenhuma)."""
        try:
            dados = json.loads((self.state_base / _ARQ_RENOMEACOES).read_text(encoding="utf-8"))
        except Exception:
            return {}
        mapa = dados.get("renomeacoes") if isinstance(dados, dict) else None
        if not isinstance(mapa, dict):
            return {}
        return {str(k): str(v) for k, v in mapa.items() if k and isinstance(v, str) and v}

    def _registrar_renomeacao(self, antigo: str, novo: str) -> None:
        """Registra `antigo` → `novo` (gravação atômica). `novo` volta a ser uma
        identidade viva: uma renomeação anterior que partia dele é descartada (assim
        renomear de volta restaura o nome original, sem ciclo)."""
        with _LOCK_RENOMEACOES:
            mapa = self._renomeacoes()
            mapa.pop(novo, None)
            mapa[antigo] = novo
            arq = self.state_base / _ARQ_RENOMEACOES
            tmp = arq.with_name(arq.name + ".tmp")
            tmp.write_text(json.dumps({"renomeacoes": mapa}, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, arq)

    def _destino_renomeado(self, nome: str, fonte: str, *, sem_dono_vale: bool) -> str | None:
        """Identidade ATUAL de `nome` depois de renomeações (segue a cadeia), se ela
        ainda existe e é da mesma `fonte`. Sem evidência de dono no destino, só vale
        com `sem_dono_vale` e com `nome` livre (a mesma regra do nome legado). None
        quando `nome` não foi renomeado ou o destino não vale para esta fonte."""
        mapa = self._renomeacoes()
        atual, vistos = nome, {nome}
        while atual in mapa and mapa[atual] not in vistos:
            atual = mapa[atual]
            vistos.add(atual)
        if atual == nome:
            return None
        try:
            existe = (self.sdd_base / self._guard_sdd(atual)).exists() or self._state_file(atual).exists()
        except ValueError:
            return None
        if not existe:
            return None
        dono = self._fonte_dos_artefatos(atual) or self._fonte_do_checkpoint(atual)
        if dono is not None:
            return atual if _mesma_fonte(dono, fonte) else None
        return atual if sem_dono_vale and not self._identidade_ocupada(nome) else None

    def _identidade_anterior_vale(self, anterior: str, atual: str, fonte: str) -> bool:
        """Etapa 3: a identidade `anterior` (nome que a fonte recebia ANTES de uma
        correção de nomenclatura) ainda deve valer? Só quando o nome `atual` está
        livre, `anterior` existe (pasta ou checkpoint) e é da MESMA fonte — ou não
        tem evidência de dono (era desta fonte que ele era derivado)."""
        try:
            existe = ((self.sdd_base / self._guard_sdd(anterior)).exists()
                      or self._state_file(anterior).exists())
        except ValueError:
            return False
        if not existe or self._identidade_ocupada(atual):
            return False
        dono = self._fonte_dos_artefatos(anterior) or self._fonte_do_checkpoint(anterior)
        return dono is None or _mesma_fonte(dono, fonte)

    def resolver_identidade(
        self,
        fonte: str,
        *,
        nome_legado: str | None = None,
        focus_path: str | None = None,
        local: bool | None = None,
        nome_anterior: str | None = None,
    ) -> str:
        """Nome da IDENTIDADE Reversa de uma fonte (URL remota ou caminho local):
        pasta de artefatos (`sdd_base/<nome>`), checkpoint (`state_base/<nome>.json`)
        e diretório de clone (`workspace_dir/<nome>`).

        Só LÊ o disco (sem efeito colateral) — reutilizável pelo router para achar
        a pasta certa de uma URL (ex.: open_folder).

        Regra (compatível com as pastas legadas, referenciadas pelo banco e pela UI):
          0. Etapa 3 — uma identidade RENOMEADA (`rename_reversa_identity`) vale
             para a mesma fonte (segue a cadeia de renomeações); e `nome_anterior`
             (o nome que a fonte recebia antes de uma correção de nomenclatura;
             para URL, o default é o do `_safe_repo_name` pré-Etapa 3) segue
             valendo enquanto o nome atual estiver livre e a pasta/checkpoint
             antigo for da MESMA fonte ou sem evidência de dono;
          1. candidato LEGADO: `_safe_repo_name(fonte)` (+ `__<focus_slug>`), ou
             `nome_legado` quando o chamador já o conhece (scan local: basename);
          2. o legado é mantido se a pasta não existe, se pertence à MESMA fonte ou
             se não há evidência de dono;
          3. se pertence a OUTRA fonte: `<repo>__<owner>` (URL) ou
             `<legado>_<hash6>` (caminho local), com a mesma verificação; último
             recurso: `<repo>__<owner>_<hash6>`.
        A evidência de dono vem dos artefatos (manifest → Blueprint → regras) e,
        só quando a pasta não tem nenhuma, do checkpoint.
        """
        fonte = str(fonte or "")
        if local is None:
            local = not _eh_url_remota(fonte)
        slug = _focus_slug(focus_path or "")
        sufixo = f"__{slug}" if slug else ""
        legado = nome_legado or f"{_safe_repo_name(fonte)}{sufixo}"
        # Etapa 3 (reversa-orch#10): o usuário renomeou esta identidade — vale a nova.
        renomeada = self._destino_renomeado(legado, fonte, sem_dono_vale=True)
        if renomeada:
            return renomeada
        # Etapa 3 (app-core#20 / reversa-orch#7): uma URL com '.git' no MEIO do nome
        # (`octocat.github.io`) foi gravada, antes da correção, sob o nome mutilado
        # (`octocathub.io`); (reversa-orch#6) uma pasta local, sob o basename cru
        # ('Meu Projeto'). Essas pastas/checkpoints legados continuam sendo a
        # identidade da mesma fonte: nada fica órfão nem é re-analisado.
        if nome_anterior is None and not local and legado == f"{_safe_repo_name(fonte)}{sufixo}":
            nome_anterior = f"{_safe_repo_name_pre_etapa3(fonte)}{sufixo}"
        if nome_anterior and nome_anterior != legado:
            anterior = self._destino_renomeado(nome_anterior, fonte, sem_dono_vale=True) or nome_anterior
            if self._identidade_anterior_vale(anterior, legado, fonte):
                return anterior
        h = hashlib.sha1(_normalizar_fonte(fonte).encode("utf-8")).hexdigest()[:6]  # nosec B324 - só unicidade
        if local:
            alternativos = [f"{legado}_{h}"]
        else:
            repo = _safe_repo_name(fonte)
            dono = _dono_da_url(fonte)
            if dono:
                alternativos = [f"{repo}__{dono}{sufixo}", f"{repo}__{dono}_{h}{sufixo}"]
            else:
                alternativos = [f"{repo}_{h}{sufixo}"]
        candidatos = [legado] + [c for c in alternativos if c != legado]
        for i, nome in enumerate(candidatos):
            if i:
                # Etapa 3 (reversa-orch#10): alternativo (`<repo>__<owner>`...) renomeado.
                renomeada = self._destino_renomeado(nome, fonte, sem_dono_vale=False)
                if renomeada:
                    return renomeada
            dono_atual = self._fonte_dos_artefatos(nome) or self._fonte_do_checkpoint(nome)
            if dono_atual is None:
                # Sem evidência de dono: nome livre, ou pasta legada ilegível. O
                # legado fica com ela (compatibilidade); um alternativo só se livre.
                if i == 0 or not self._identidade_ocupada(nome):
                    return nome
                continue
            if _mesma_fonte(dono_atual, fonte):
                return nome
        return candidatos[-1]

    # ------------------------------------------------------------------
    # Clonagem e preparação do diretório-alvo
    # ------------------------------------------------------------------

    def clone_target_repository(
        self,
        repo_url: str,
        depth: int = 200,
        vcs: str = "auto",
        credentials: dict[str, str] | None = None,
    ) -> str:
        """Clona um repositório remoto em workspace_dir, suportando Git, Hg, SVN e Bzr (Sprint 17).

        Args:
            repo_url: URL ou identificador do repositório
            depth: shallow clone (só Git respeita; demais ignoram)
            vcs: `"auto"` para detecção via `detect_from_url`, ou nome explícito
                 (`git` | `hg` | `svn` | `bzr`) para forçar provider
            credentials: opcional {"username", "password"} (usado por SVN/Hg privados)

        Devolve o path absoluto do diretório clonado. Levanta `Exception` em falha.
        """
        from backend.vcs import detect_from_url, get_provider
        from backend.vcs.url_guard import validate_clone_url

        # H-1 (anti-SSRF): valida a URL ANTES de detectar VCS/clonar. Bloqueia
        # file://, esquemas locais, IPs internos/loopback/metadata e (quando a
        # resolução DNS está ligada) hosts fora da allowlist que resolvem para
        # IP privado. Levanta ValueError com mensagem segura.
        validate_clone_url(repo_url)

        # Etapa 2 (reversa-orch#1): o clone segue a MESMA identidade da pasta de
        # artefatos/checkpoint — um homônimo de outro owner não apaga este clone.
        repo_name = self.resolver_identidade(repo_url, local=False)
        target_path = self.workspace_dir / repo_name

        vcs_name = vcs if vcs and vcs != "auto" else detect_from_url(repo_url)
        provider = get_provider(vcs_name)
        if provider is None:
            raise Exception(f"VCS '{vcs_name}' não suportado.")
        if not provider.is_installed():
            raise Exception(
                f"Binário '{provider.binary}' para VCS '{vcs_name}' não está instalado no PATH. "
                f"Instale-o ou use outro VCS via parâmetro `vcs`."
            )

        logger.info(f"Clonando ({vcs_name}) {repo_url} para {target_path} (depth={depth})...")
        return provider.clone(repo_url, target_path, depth=depth, credentials=credentials, timeout=180)

    def prepare_local_target(self, local_path: str | Path) -> str:
        """Para análise de sistemas locais: valida que o caminho existe e o devolve."""
        p = Path(local_path).expanduser().resolve()
        if not p.exists() or not p.is_dir():
            raise Exception(f"Caminho local inválido para análise Reversa: {p}")
        return str(p)

    # ------------------------------------------------------------------
    # Checkpoint persistente fora do clone
    # ------------------------------------------------------------------

    def _state_file(self, repo_name: str) -> Path:
        # H-RT-1 (defesa-em-profundidade): contém o token contra state_base
        # antes de montar o path do checkpoint.
        self._guard_state(repo_name)
        return self.state_base / f"{repo_name}.json"

    def _load_state(self, repo_name: str) -> dict:
        f = self._state_file(repo_name)
        if f.exists():
            try:
                return json.loads(f.read_text(encoding="utf-8"))
            except Exception as e:
                logger.debug(f"_load_state: falha ao parsear {f}: {e}")
        return self._estado_inicial(repo_name)

    @staticmethod
    def _estado_inicial(repo_name: str) -> dict:
        """Checkpoint vazio (nenhuma fase concluída)."""
        return {
            "version": "1.3.0",
            "repo_name": repo_name,
            "completed_phases": [],
            "artifacts": {},
            "doc_level": "completo",
            "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        }

    def _ancora_do_manifest(self, repo_name: str) -> dict | None:
        """Âncora (Sprint 49) do snapshot descrito pelos artefatos JÁ gravados em
        `sdd_base/<repo>/manifest.json`, no formato de `_ancora_da_fonte`. None
        quando não há manifest ou ele não traz nenhum dado comparável."""
        try:
            self._guard_sdd(repo_name)
            manifest = json.loads((self.sdd_base / repo_name / "manifest.json").read_text(encoding="utf-8"))
            src = manifest.get("source") or {}
        except Exception:
            return None
        if not isinstance(src, dict):
            return None
        ancora = {
            "fonte": src.get("source_url") or None,
            "commit_hash": src.get("commit_hash") or None,
            "source_digest": src.get("source_digest") or None,
        }
        return ancora if any(ancora.values()) else None

    @staticmethod
    def _motivo_descarte_checkpoint(
        state: dict,
        ancora_atual: dict,
        repo_url: str | None,
        ancora_manifest: dict | None,
        *,
        local: bool,
        regenerar: bool,
    ) -> str | None:
        """Etapa 2 (reversa-orch#0 / xcut-contracts#1 / reversa-router#3): por que o
        checkpoint carregado NÃO pode ser retomado (None = pode).

        - `regenerar=True` (modo explícito de regeneração);
        - checkpoint de OUTRA fonte (`source_url`/âncora de outra URL ou caminho);
        - snapshot diferente: a âncora gravada no checkpoint (ou, num checkpoint
          LEGADO sem âncora, a do manifest.json da Sprint 49) diverge da atual.
        Checkpoint legado sem nenhum dado comparável segue retomável (como antes).
        """
        if not (state.get("completed_phases") or state.get("artifacts")):
            return None  # nada a retomar
        if regenerar:
            return "regeneração solicitada"
        src = state.get("source_url")
        if src and repo_url and not _mesma_fonte(src, repo_url):
            return "o checkpoint é de outra fonte"
        anterior = state.get("source_anchor")
        if not isinstance(anterior, dict) or not anterior:
            anterior = ancora_manifest
        if isinstance(anterior, dict):
            if (anterior.get("fonte") and ancora_atual.get("fonte")
                    and not _mesma_fonte(anterior["fonte"], ancora_atual["fonte"])):
                return "o checkpoint é de outra fonte"
            if _ancoras_divergem(anterior, ancora_atual, local=local):
                return "a fonte mudou desde o checkpoint (commit/digest diferente)"
        return None

    def _save_state(self, repo_name: str, state: dict) -> None:
        # M-20: carimba o timestamp no state em memória (barato, in-place) mas
        # serializa uma cópia rasa SEM o knowledge graph do Scout — ele já vai
        # íntegro em code_graph.json. O state em memória continua com `_graph`.
        state["updated_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        self._state_file(repo_name).write_text(
            json.dumps(_dumpable_state(state), indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    def reset_state(self, repo_name: str) -> bool:
        """Apaga o checkpoint do repositório, forçando nova execução completa."""
        self._guard_state(repo_name)  # H-RT-1: contenção antes de tocar o disco
        f = self._state_file(repo_name)
        if f.exists():
            f.unlink()
            return True
        return False

    # ------------------------------------------------------------------
    # Sprint 26 (Bloco 3): Clarificações interativas
    # ------------------------------------------------------------------

    def _clarifications_file(self, repo_name: str) -> Path:
        # H-RT-1 (defesa-em-profundidade): contém o token contra sdd_base antes
        # de montar o path do clarifications.json.
        self._guard_sdd(repo_name)
        return self.sdd_base / repo_name / "clarifications.json"

    def _load_clarifications(self, repo_name: str | None) -> dict[str, str]:
        """Carrega respostas anteriores do `clarifications.json` se existir.

        Devolve um dict simples `{id: answer}` para passar ao ClarifyAgent.
        Retorna {} se o arquivo não existir ou estiver corrompido.
        """
        if not repo_name:
            return {}
        try:
            f = self._clarifications_file(repo_name)
            if not f.exists():
                return {}
            data = json.loads(f.read_text(encoding="utf-8"))
            answers = {}
            for c in data.get("clarifications", []):
                ans = c.get("answer", "").strip()
                if ans:
                    answers[c["id"]] = ans
                    if c.get("answered_at"):
                        answers[f"_{c['id']}_at"] = c["answered_at"]
            return answers
        except Exception as e:
            logger.debug(f"_load_clarifications: falha lendo {repo_name}: {e}")
            return {}

    def get_clarifications(self, repo_name: str) -> dict:
        """Retorna o conteúdo atual do clarifications.json para a UI consumir."""
        self._guard_sdd(repo_name)  # H-RT-1: contenção antes de tocar o disco
        f = self._clarifications_file(repo_name)
        if not f.exists():
            return {"repo_name": repo_name, "clarifications": [], "total": 0, "answered": 0, "pending": 0}
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            data.setdefault("repo_name", repo_name)
            return data
        except Exception as e:
            logger.warning(f"get_clarifications: falha lendo {repo_name}: {e}")
            return {"repo_name": repo_name, "clarifications": [], "error": str(e)}

    def apply_clarifications(self, repo_name: str, answers: dict[str, str]) -> dict:
        """Aplica respostas do usuário ao clarifications.json e persiste.

        `answers` é `{id: texto_resposta}`. Itens sem id correspondente são
        ignorados silenciosamente. Retorna o JSON atualizado.
        """
        self._guard_sdd(repo_name)  # H-RT-1: contenção antes de tocar o disco
        f = self._clarifications_file(repo_name)
        if not f.exists():
            return {"error": "Nenhum clarifications.json encontrado para este repo.", "repo_name": repo_name}
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except Exception as e:
            return {"error": f"clarifications.json corrompido: {e}", "repo_name": repo_name}

        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        updated = 0
        for c in data.get("clarifications", []):
            cid = c.get("id")
            if cid in answers and answers[cid].strip():
                c["answer"] = answers[cid].strip()
                c["answered_at"] = now_iso
                updated += 1
        data["answered"] = sum(1 for c in data.get("clarifications", []) if c.get("answer"))
        data["pending"] = sum(1 for c in data.get("clarifications", []) if not c.get("answer"))
        data["updated_at"] = now_iso

        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        return {**data, "updated_count": updated}

    def get_status(self, repo_name: str) -> dict:
        """Retorna o estado atual do pipeline para um repositório."""
        self._guard_sdd(repo_name)  # H-RT-1: contenção do path de artefatos
        state = self._load_state(repo_name)  # _state_file também contém via _guard_state
        artifacts_dir = self.sdd_base / repo_name
        files = []
        if artifacts_dir.exists():
            files = sorted(p.name for p in artifacts_dir.iterdir() if p.is_file())
        return {
            "repo_name": repo_name,
            "doc_level": state.get("doc_level"),
            "completed_phases": state.get("completed_phases", []),
            "artifacts_dir": str(artifacts_dir),
            "artifact_files": files,
            "created_at": state.get("created_at"),
            "updated_at": state.get("updated_at"),
        }

    # ------------------------------------------------------------------
    # Fase 1 isolada: Scout (mapeamento determinístico)
    # ------------------------------------------------------------------

    def run_scout_phase(self, repo_dir: str | Path) -> bool:
        """Executa a Fase 1 (Reconhecimento) de forma isolada, sem depender do LLM.

        Faz inventário determinístico do repositório e grava o resultado em
        `{repo_dir}/.reversa/context/surface.json`.

        Estrutura do JSON gerado:
        {
          "architecture": "<stack detectada>",
          "files": ["caminho1", "caminho2", ...],
          "manifests": {"package.json": "...", "requirements.txt": "..."},
          "total_files": N,
          "generated_at": "<iso utc>"
        }

        Retorna True em caso de sucesso.
        """
        p = Path(repo_dir)
        if not p.exists() or not p.is_dir():
            raise ValueError(f"repo_dir inválido para run_scout_phase: {p}")

        ignore_dirs = {
            ".git", "node_modules", "__pycache__", ".reversa", "venv", ".venv",
            "dist", "build", ".next", ".nuxt", "coverage", ".pytest_cache",
            "target", "out", ".idea", ".vscode",
        }
        manifest_names = {
            "package.json", "requirements.txt", "pyproject.toml", "setup.py",
            "go.mod", "Cargo.toml", "pom.xml", "build.gradle", "composer.json",
            "Gemfile", "mix.exs", "Dockerfile", "docker-compose.yml",
        }

        files: list[str] = []
        manifests: dict[str, str] = {}
        for root, dirs, fnames in os.walk(p):
            dirs[:] = [d for d in dirs if d not in ignore_dirs]
            for f in fnames:
                full = Path(root) / f
                try:
                    rel = full.relative_to(p).as_posix()
                except ValueError:
                    rel = full.name
                files.append(rel)
                if f in manifest_names and len(manifests) < 10:
                    try:
                        manifests[f] = full.read_text(encoding="utf-8", errors="ignore")[:2000]
                    except Exception:
                        manifests[f] = ""

        # Detecção de stack a partir dos manifests/arquivos
        stack_hints: list[str] = []
        if "package.json" in manifests:
            stack_hints.append("Node.js/JavaScript")
        if "requirements.txt" in manifests or "pyproject.toml" in manifests or "setup.py" in manifests:
            stack_hints.append("Python")
        if "go.mod" in manifests:
            stack_hints.append("Go")
        if "Cargo.toml" in manifests:
            stack_hints.append("Rust")
        if "Dockerfile" in manifests or "docker-compose.yml" in manifests:
            stack_hints.append("Docker")
        if not stack_hints:
            stack_hints.append("Indeterminada")

        surface_data = {
            "architecture": " + ".join(stack_hints),
            "files": files[:500],  # limita para evitar JSON gigantesco
            "manifests": manifests,
            "total_files": len(files),
            "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        }

        context_dir = p / ".reversa" / "context"
        context_dir.mkdir(parents=True, exist_ok=True)
        surface_file = context_dir / "surface.json"
        surface_file.write_text(
            json.dumps(surface_data, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        return True

    # ------------------------------------------------------------------
    # Manifesto SHA-256 dos artefatos
    # ------------------------------------------------------------------

    def _write_manifest(self, sdd_dir: Path, repo_path: str | Path | None = None,
                        original_path: str | Path | None = None,
                        source_url: str | None = None) -> dict:
        entries = {}
        for p in sorted(sdd_dir.iterdir()):
            if not p.is_file() or p.name == "manifest.json":
                continue
            with p.open("rb") as fh:
                digest = hashlib.sha256(fh.read()).hexdigest()
            entries[p.name] = {"sha256": digest, "bytes": p.stat().st_size}
        manifest = {
            "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "files": entries,
        }
        # Sprint 49 (Bloco 1): ancoragem doc↔código. Com `repo_path`, o manifest
        # passa a registrar QUAL snapshot da fonte estes artefatos descrevem
        # (commit do HEAD quando há git + digest determinístico da árvore).
        # Sem `repo_path` (chamada legada), manifest idêntico ao histórico.
        # Fail-safe: erro na ancoragem vira registro honesto em source.error —
        # a gravação do manifest dos artefatos NUNCA quebra por causa dela.
        if repo_path:
            try:
                dig = _source_digest(repo_path)
                manifest["source"] = {
                    "commit_hash": _git_commit_hash(repo_path),
                    "source_digest": dig["digest"],
                    "source_files": dig["files"],
                    "source_truncated": dig["truncated"],
                    # Sprint 50: caminho ORIGINAL escaneado (container do scan local).
                    # Para alvos extraídos (Electron), difere de repo_path (dir do JS).
                    # Usado para detectar re-scan da mesma fonte e reusar a pasta.
                    "original_path": str(original_path) if original_path else None,
                }
            except Exception as e:
                logger.warning(f"Ancoragem doc↔código falhou (seguindo sem ela): {e}")
                manifest["source"] = {
                    "error": f"ancoragem falhou: {e}",
                    "commit_hash": None,
                    "source_digest": None,
                    "source_files": 0,
                    "source_truncated": False,
                    "original_path": str(original_path) if original_path else None,
                }
            # Etapa 2 (xcut-contracts#0): QUAL fonte (URL/caminho) os artefatos
            # descrevem — evidência de dono da pasta para `resolver_identidade`.
            if source_url:
                manifest["source"]["source_url"] = str(source_url)
        (sdd_dir / "manifest.json").write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        return manifest

    # ------------------------------------------------------------------
    # Plan.md ao estilo Reversa
    # ------------------------------------------------------------------

    # Seções do plan.md: (título, ((fase no state, rótulo, descrição), ...)).
    _PLANO_SECOES = (
        ("Fase 1: Reconhecimento", (
            ("scout", "Scout", "mapeamento de estrutura, dependências, README"),)),
        ("Fase 2: Escavação", (
            ("archaeologist", "Archaeologist", "módulos, regras de negócio, entidades, fluxograma"),)),
        ("Fase 3: Interpretação", (
            ("detective", "Detective", "arqueologia Git, máquinas de estado, RBAC, TODOs"),
            ("architect", "Architect", "C4 (contexto, containers, components), ERD, matriz de impacto"))),
        ("Fase 4: Geração", (
            ("writer", "Writer", "SDD, OpenAPI, user stories, escala de confiança"),)),
        ("Fase 5: Revisão", (
            ("reviewer", "Reviewer", "score de cobertura, lacunas críticas, perguntas"),)),
        ("Fase 6: Reconstrução", (
            ("reconstructor", "Reconstructor", "RECONSTRUCTION_PLAN.md bottom-up"),)),
        ("Agentes Independentes", (
            ("data_master", "Data Master", "DDL, migrations, ORMs, ERD detalhado"),
            ("design_system", "Design System", "paleta, tipografia, tokens"),
            ("visor", "Visor", "inventário de telas a partir de imagens"))),
    )

    def _write_plan_md(
        self,
        sdd_dir: Path,
        repo_name: str,
        doc_level: str,
        completed_phases=None,
        phase_errors=None,
    ) -> None:
        """Grava o plan.md (checklist das fases ao estilo Reversa).

        Etapa 4 (reversa-orch#21): o checklist reflete ESTA corrida — [x] só nas fases
        de `completed_phases`; [ ] nas pendentes ou não executadas (cancelamento, erro
        que interrompeu a corrida, agentes independentes desligados); a fase que está
        em `phase_errors` sai marcada como falha (1ª linha do erro). Antes era um
        template fixo com TODAS as fases [x], até numa corrida cancelada na fase 3.
        """
        now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        concluidas = set(completed_phases or ())
        erros = phase_errors if isinstance(phase_errors, dict) else {}
        linhas = [
            f"# Plano de Exploração — {repo_name}",
            "",
            f"> Criado pelo Reversa em {now}",
            f"> Nível de documentação: {doc_level}",
            "> Legenda: [x] concluída · [ ] pendente ou não executada · ⚠️ falhou (re-executa na próxima corrida)",
        ]
        for titulo, fases in self._PLANO_SECOES:
            linhas += ["", f"## {titulo}"]
            for fase, rotulo, descricao in fases:
                marca = "x" if fase in concluidas else " "
                linha = f"- [{marca}] {rotulo} — {descricao}"
                if fase in erros and fase not in concluidas:
                    motivo = (str(erros[fase]).strip().splitlines() or [""])[0].strip()
                    if len(motivo) > 160:
                        motivo = motivo[:157] + "..."
                    linha += f" — ⚠️ falhou: {motivo}" if motivo else " — ⚠️ falhou"
                linhas.append(linha)
        (sdd_dir / "plan.md").write_text("\n".join(linhas) + "\n", encoding="utf-8")

    # ------------------------------------------------------------------
    # Gravação dos artefatos no disco
    # ------------------------------------------------------------------

    def _write_artifacts(
        self,
        repo_path: str,
        state: dict,
        repo_url: str,
        repo_name_override: str | None = None,
        original_path: str | None = None,
        preservar_blueprint: bool = True,
    ) -> None:
        # Etapa 2 (reversa-orch#0): `preservar_blueprint=False` quando os artefatos
        # já gravados descrevem OUTRO snapshot da fonte (commit diferente) — aí o
        # Blueprint antigo, mesmo mais longo, não pode continuar como o principal
        # enquanto o manifest ancora a pasta no snapshot novo.
        # Etapa 3 (reversa-orch#13): `blueprint_ok` descreve ESTA gravação. O state
        # retomado do checkpoint traz o True da corrida anterior; se a gravação do
        # Blueprint levantasse (disco cheio, arquivo travado) antes da atribuição lá
        # embaixo, o status sairia 'Sucesso' com o valor velho e nada em disco.
        state["blueprint_ok"] = False
        # Sprint 3 Peca B: honra a identidade canonica ja resolvida pela pipeline
        # (override > focus_slug > repo_dir.name). Com override=None, mantem o
        # comportamento historico (basename do repo_path) — regressao zero.
        repo_name = repo_name_override or Path(repo_path).name
        sdd_dir = self.sdd_base / repo_name
        # Guarda de contencao: um repo_name com token '..' (ou separadores)
        # faria `sdd_base / repo_name` escapar da base. Fecha a borda ANTES do
        # mkdir para nunca criar pasta fora de self.sdd_base.
        if not is_within_root(sdd_dir, self.sdd_base):
            raise ValueError(
                f"repo_name '{repo_name}' escaparia de sdd_base "
                f"({self.sdd_base}) — gravacao recusada por contencao."
            )
        sdd_dir.mkdir(parents=True, exist_ok=True)

        arts = state.get("artifacts", {})
        doc_level = state.get("doc_level", "completo")
        header = f"> **Fonte:** [{repo_url}]({repo_url})\n>\n> **Doc Level:** {doc_level}\n\n" if repo_url else f"> **Doc Level:** {doc_level}\n\n"

        # Injeta _repo_url no scout para o WriterAgent usar no Blueprint
        scout_arts = arts.get("scout") or {}
        if isinstance(scout_arts, dict):
            scout_arts["_repo_url"] = repo_url
            scout_arts.setdefault("_repo_name", repo_name)

        # Grava o Blueprint Reversa unificado como arquivo principal
        writer = arts.get("writer", {}) or {}
        # D-4: se o WriterAgent falhou, arts["writer"] vira {"_error": ...} e
        # blueprint_md/sdd_md ficam vazios — _conteudo_blueprint_valido detecta
        # esse caso (vazio OU stub de erro) para não mascarar Blueprint ausente.
        blueprint_md = writer.get("blueprint_md") or writer.get("sdd_md", "")
        blueprint_atualizado = False
        if _conteudo_blueprint_valido(blueprint_md):  # D-4
            blueprint_path = sdd_dir / f"Blueprint_Reversa_{repo_name}.md"
            # "Manter a documentação mais completa" (pedido do usuário): se já
            # existe um Blueprint anterior mais completo (mais longo), não o
            # rebaixa; salva a nova versão como .candidate.md para merge manual.
            antigo_md = ""
            if blueprint_path.exists():
                try:
                    antigo_md = blueprint_path.read_text(encoding="utf-8")
                except OSError:
                    antigo_md = ""
            if preservar_blueprint and _blueprint_preserva_existente(antigo_md, blueprint_md):
                (sdd_dir / f"Blueprint_Reversa_{repo_name}.candidate.md").write_text(
                    blueprint_md, encoding="utf-8")
                logger.warning(
                    "[reversa] Blueprint existente de '%s' é mais completo "
                    "(%d vs %d chars) — preservado; nova versão salva como "
                    ".candidate.md para merge.",
                    repo_name, len(antigo_md.strip()), len(blueprint_md.strip()),
                )
            else:
                blueprint_path.write_text(blueprint_md, encoding="utf-8")
                # Limpeza do candidate órfão (pedido do usuário): o Blueprint principal
                # recém-escrito é o mais novo e completo agora. Um `.candidate.md` parqueado
                # de uma regeneração anterior que o principal já iguala/supera (em detalhe/
                # tamanho) virou lixo — remove. Mantém o candidate SÓ enquanto ele ainda for
                # ESTRITAMENTE mais completo que o principal (aí ainda há o que mesclar).
                candidate_path = sdd_dir / f"Blueprint_Reversa_{repo_name}.candidate.md"
                if candidate_path.exists():
                    candidate_md = ""
                    try:
                        candidate_md = candidate_path.read_text(encoding="utf-8")
                    except OSError:
                        candidate_md = ""
                    # Etapa 2: com a fonte mudada, o candidate também é de outro
                    # snapshot — não há mais o que mesclar.
                    if not preservar_blueprint or _candidate_obsoleto(candidate_md, blueprint_md):
                        try:
                            candidate_path.unlink()
                            logger.info(
                                "[reversa] candidate de '%s' obsoleto (principal %d >= "
                                "candidate %d chars) — removido.",
                                repo_name, len(blueprint_md.strip()), len(candidate_md.strip()),
                            )
                        except OSError as e:
                            logger.debug(
                                "[reversa] falha ao remover candidate de '%s': %s", repo_name, e)
            blueprint_atualizado = True
        # D-4: registra de forma explícita no state se o Blueprint principal foi
        # realmente escrito. execute_full_pipeline usa isso para evitar reportar
        # sucesso enganoso quando o documento principal está ausente/vazio.
        state["blueprint_ok"] = blueprint_atualizado  # D-4

        # Persiste o knowledge graph completo para reuso pelo /api/reversa/chat
        graph_dict = scout_arts.get("_graph") if isinstance(scout_arts, dict) else None
        if isinstance(graph_dict, dict) and graph_dict.get("nodes"):
            try:
                (sdd_dir / "code_graph.json").write_text(
                    json.dumps(graph_dict, ensure_ascii=False, indent=2), encoding="utf-8"
                )
            except Exception as e:
                logger.warning(f"Falha ao persistir code_graph.json: {e}")

        # Sprint 16: atualiza o índice trigram incrementalmente para este repo.
        # Roda fora do caminho crítico — se falhar, apenas loga (busca continua
        # funcionando com o índice anterior; rebuild manual via endpoint resolve).
        if blueprint_atualizado:
            try:
                from backend.trigram_index import update_index_for_repo
                update_index_for_repo(
                    repo_name, sdd_base=self.sdd_base,
                    index_dir=self.trigram_index_dir(),
                )
                logger.info(f"Índice trigram atualizado para '{repo_name}'.")
            except Exception as e:
                logger.warning(f"Falha ao atualizar índice trigram para '{repo_name}': {e}")

        # Sprint 27 (Bloco 1): persiste matriz de rastreabilidade
        tracer_arts = arts.get("tracer") or {}
        if isinstance(tracer_arts, dict) and tracer_arts.get("traceability_matrix_md"):
            try:
                trace_file = sdd_dir / "traceability_matrix.md"
                trace_file.write_text(tracer_arts["traceability_matrix_md"], encoding="utf-8")
            except Exception as e:
                logger.warning(f"Falha ao persistir traceability_matrix.md: {e}")

        # Sprint 49 (Bloco 3): persiste o relatório de verificação claim×código
        verifier_arts = arts.get("verifier") or {}
        if isinstance(verifier_arts, dict) and verifier_arts.get("verification_md"):
            try:
                (sdd_dir / "verification_report.md").write_text(
                    verifier_arts["verification_md"], encoding="utf-8")
            except Exception as e:
                logger.warning(f"Falha ao persistir verification_report.md: {e}")

        # Sprint 27 (Bloco 2): persiste linha do tempo histórica
        chron_arts = arts.get("chronicler") or {}
        if isinstance(chron_arts, dict) and chron_arts.get("timeline_md"):
            try:
                tl_file = sdd_dir / "timeline.md"
                tl_file.write_text(chron_arts["timeline_md"], encoding="utf-8")
            except Exception as e:
                logger.warning(f"Falha ao persistir timeline.md: {e}")

        # Sprint 26 (Bloco 3): persiste clarifications.json — mescla respostas já
        # gravadas (se houver) com as perguntas recém-geradas pelo ClarifyAgent.
        clarify_arts = arts.get("clarify") or {}
        if isinstance(clarify_arts, dict) and clarify_arts.get("clarifications"):
            try:
                clarif_file = sdd_dir / "clarifications.json"
                existing_answers: dict[str, dict] = {}
                if clarif_file.exists():
                    try:
                        prev_data = json.loads(clarif_file.read_text(encoding="utf-8"))
                        for c in prev_data.get("clarifications", []):
                            if c.get("answer"):
                                existing_answers[c["id"]] = {
                                    "answer": c["answer"],
                                    "answered_at": c.get("answered_at"),
                                }
                    except Exception:
                        pass  # nosec B110 - JSON corrompido em clarifications.json, mantem respostas vazias
                # Aplica respostas anteriores na nova lista. Etapa 3 (reversa-orch#4): o
                # clarifications.json é do USUÁRIO — a resposta gravada nele (inclusive uma
                # correção feita via POST /clarify) prevalece sobre a cópia em cache no
                # state; antes só preenchia item SEM resposta, e numa retomada (Clarify
                # pulado pelo checkpoint) a resposta antiga do state sobrescrevia a nova.
                for c in clarify_arts.get("clarifications", []):
                    prev = existing_answers.get(c["id"])
                    if prev:
                        c["answer"] = prev["answer"]
                        c["answered_at"] = prev.get("answered_at")
                clarify_arts["repo_name"] = repo_name
                clarify_arts["updated_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
                clarify_arts["answered"] = sum(1 for c in clarify_arts["clarifications"] if c.get("answer"))
                clarify_arts["pending"] = sum(1 for c in clarify_arts["clarifications"] if not c.get("answer"))
                clarif_file.write_text(
                    json.dumps(clarify_arts, indent=2, ensure_ascii=False), encoding="utf-8"
                )
            except Exception as e:
                logger.warning(f"Falha ao persistir clarifications.json: {e}")

        scout = arts.get("scout", {})
        archeo = arts.get("archaeologist", {})
        detective = arts.get("detective", {})
        arch = arts.get("architect", {})
        writer = arts.get("writer", {})
        reviewer = arts.get("reviewer", {})
        reconstructor = arts.get("reconstructor", {})
        data_master = arts.get("data_master", {})
        design_system = arts.get("design_system", {})
        visor = arts.get("visor", {})

        # Sprint 25.1: no modo "blueprint_only", o Blueprint_Reversa_<repo>.md já
        # foi gravado acima — pula a escrita dos 15+ arquivos auxiliares e só
        # mantém `regras_negocio.json` (machine-readable) + manifest + plan.
        if doc_level == "blueprint_only":
            regras_data = {
                "repository": repo_url,
                "doc_level": doc_level,
                "regras_negocio": archeo.get("regras_negocio", []),
                "adrs": archeo.get("adrs", []),
                "entidades": [
                    e.get("nome", e) if isinstance(e, dict) else str(e)
                    for e in archeo.get("entidades", [])
                ],
            }
            (sdd_dir / "regras_negocio.json").write_text(
                json.dumps(regras_data, indent=4, ensure_ascii=False), encoding="utf-8"
            )
            self._write_plan_md(sdd_dir, repo_name, doc_level,  # Etapa 4 (reversa-orch#21)
                                completed_phases=state.get("completed_phases"),
                                phase_errors=state.get("phase_errors"))
            self._write_manifest(sdd_dir, repo_path=repo_path, original_path=original_path or repo_path,  # Sprint 49/50: ancora a fonte
                                 source_url=repo_url)  # Etapa 2: dono da pasta
            return  # Pula os _write() abaixo — só queremos o Blueprint consolidado

        def _write(filename: str, content: str) -> None:
            (sdd_dir / filename).write_text(
                header + (content if content else "_Sem conteúdo gerado._"),
                encoding="utf-8",
            )

        _write("inventory.md", f"# Inventário de Arquivos\n{scout.get('inventory_md', '')}")
        _write("dependencies.md", f"# Dependências\n{scout.get('dependencies_md', '')}")

        _write("code_analysis.md", (
            f"# Análise de Código\n\n## Fluxograma Principal\n"
            f"```mermaid\n{archeo.get('flowchart_mermaid', 'graph TD; A-->B;')}\n```\n\n"
            f"{archeo.get('data_dictionary_md', '')}"
        ))
        _write("data_dictionary.md", f"# Dicionário de Dados\n{archeo.get('data_dictionary_md', '')}")

        _write("domain.md", f"# Domínio — ADRs e Conhecimento Implícito\n{detective.get('domain_md', '')}")
        if doc_level != "essencial":
            _write("state_machines.md", f"# Máquinas de Estado\n{detective.get('state_machines_md', '')}")
            _write("permissions.md", f"# Permissões e RBAC\n{detective.get('permissions_md', '')}")

        _write("c4_context.md", f"# C4 — Contexto\n```mermaid\n{arch.get('c4_context', 'graph TD; A-->B;')}\n```")
        if doc_level != "essencial":
            _write("c4_containers.md", f"# C4 — Containers\n```mermaid\n{arch.get('c4_containers', 'graph TD; A-->B;')}\n```")
            _write("c4_components.md", f"# C4 — Components\n```mermaid\n{arch.get('c4_components', 'graph TD; A-->B;')}\n```")
        _write("erd.md", f"# ERD — Entidades e Relacionamentos\n```mermaid\n{arch.get('erd_mermaid', 'erDiagram')}\n```")
        if doc_level != "essencial":
            _write("spec_impact_matrix.md", f"# Matriz de Impacto\n{arch.get('spec_impact_matrix_md', '')}")

        _write("sdd.md", f"# SDD — Software Design Document\n{writer.get('sdd_md', '')}")
        _write("openapi.md", f"# Especificação de API\n{writer.get('openapi_md', '')}")
        _write("user_stories.md", f"# User Stories\n{writer.get('user_stories_md', '')}")

        _write("confidence_report.md", f"# Relatório de Confiança\n{reviewer.get('confidence_report_md', '')}")
        _write("questions.md", f"# Perguntas para Lacunas Críticas\n{reviewer.get('questions_md', '')}")

        _write("RECONSTRUCTION_PLAN.md", reconstructor.get("reconstruction_plan_md", "# Plano de Reconstrução\n_Não gerado._"))

        if data_master.get("data_master_md"):
            _write("data_master.md", data_master.get("data_master_md", ""))
        if design_system.get("design_system_md"):
            _write("design_system.md", design_system.get("design_system_md", ""))
        if visor.get("visor_md"):
            _write("visor.md", visor.get("visor_md", ""))

        regras_data = {
            "repository": repo_url,
            "doc_level": doc_level,
            "regras_negocio": archeo.get("regras_negocio", []),
            "adrs": archeo.get("adrs", []),
            "entidades": [
                e.get("nome", e) if isinstance(e, dict) else str(e)
                for e in archeo.get("entidades", [])
            ],
            "state_machines_presente": bool(detective.get("state_machines_md", "").strip()),
            "permissions_presente": bool(detective.get("permissions_md", "").strip()),
            "todos_count": detective.get("todos_count", 0),
            "data_master_presente": data_master.get("tem_dados", False),
            "design_system_presente": design_system.get("tem_design", False),
            "screenshots_count": visor.get("screenshots_count", 0),
        }
        (sdd_dir / "regras_negocio.json").write_text(
            json.dumps(regras_data, indent=4, ensure_ascii=False), encoding="utf-8"
        )

        self._write_plan_md(sdd_dir, repo_name, doc_level,  # Etapa 4 (reversa-orch#21)
                            completed_phases=state.get("completed_phases"),
                            phase_errors=state.get("phase_errors"))
        # Etapa 3 (reversa-orch#8): `original_path` também fora do blueprint_only — o
        # scan_local da UI manda 'completo', e sem ele `_resolve_friendly_token` nunca
        # reconhecia o re-scan da mesma fonte (pasta duplicada `<nome>_<hash>`).
        self._write_manifest(sdd_dir, repo_path=repo_path, original_path=original_path or repo_path,  # Sprint 49/50: ancora a fonte
                             source_url=repo_url)  # Etapa 2: dono da pasta

    # ------------------------------------------------------------------
    # Pipeline principal
    # ------------------------------------------------------------------

    def execute_full_pipeline(
        self,
        repo_url: str,
        on_progress=None,
        doc_level: str = "completo",
        local_path: str | None = None,
        skip_independent: bool = False,
        vcs: str = "auto",
        credentials: dict[str, str] | None = None,
        focus_path: str | None = None,
        local_survey: dict | None = None,
        repo_name_override: str | None = None,
        should_cancel=None,
        original_path: str | None = None,
        regenerar: bool = False,
    ) -> dict:
        """Executa o pipeline completo, tolerando falhas em fases individuais.
        Cada fase com try/except proprio: uma falha vira um stub de erro e o
        pipeline segue para as proximas fases. _write_artifacts roda em finally
        para que a pasta seja gerada com tudo o que foi conseguido.

        Args:
            vcs: 'auto' detecta pelo URL; ou força 'git'|'hg'|'svn'|'bzr' (Sprint 17)
            credentials: opcional {"username","password"} para SVN/Hg privados
            focus_path: subpasta dentro do repo a ser analisada (Sprint 18). Quando
                        passada, o pipeline opera apenas sobre `repo_path/focus_path`
                        e o artefato é salvo em `_reversa_sdd/<repo>__<focus_slug>/`.
            regenerar: Etapa 2 — descarta o checkpoint e re-executa TODAS as fases
                        mesmo sem mudança na fonte. Default False: o checkpoint é
                        retomado, mas só quando é da MESMA fonte e do MESMO snapshot
                        (commit/digest) — senão é descartado automaticamente.
        """
        if doc_level not in _DOC_LEVELS:
            doc_level = "completo"

        # Pendência 2 — cancelamento cooperativo. Sem predicado injetado, cai no
        # default (ContextVar). Os runners injetam um lambda explícito por task.
        if should_cancel is None:
            should_cancel = default_should_cancel

        def notify(msg: str) -> None:
            logger.info(msg)
            if on_progress:
                on_progress(msg)

        focus_slug = _focus_slug(focus_path or "")
        logger.info(
            f"Iniciando pipeline Reversa fundido | doc_level={doc_level} | url={repo_url} | "
            f"local={local_path} | vcs={vcs} | focus={focus_path or '(nenhum)'}"
        )
        repo_path = None
        repo_dir = None
        repo_name = None
        state = {"doc_level": doc_level, "completed_phases": [], "artifacts": {}, "phase_errors": {}}
        arts = state["artifacts"]
        completed = state["completed_phases"]
        phase_errors = state.setdefault("phase_errors", {})
        clone_error: str | None = None
        cancelled = False  # Pendência 2 — vira True ao capturar PipelineCancelled
        fonte_mudou = False  # Etapa 2 — os artefatos já gravados são de OUTRO snapshot?
        # Etapa 3 (reversa-orch#2): True só depois que a identidade E o seu state
        # (checkpoint retomado ou estado inicial) foram resolvidos. Antes disso não há
        # o que gravar: um erro prévio (focus_path inexistente/'..') fazia o `finally`
        # regravar a pasta da análise COMPLETA com um state vazio ('[None](None)').
        estado_resolvido = False
        erro_artefatos: str | None = None  # Etapa 3 (reversa-orch#13)
        try:
            if local_path:
                notify("Análise local: validando diretório...")
                repo_path = self.prepare_local_target(local_path)
            else:
                notify("Clonando repositório...")
                repo_path = self.clone_target_repository(repo_url, vcs=vcs, credentials=credentials)

            # Sprint 18: aplica focus_path ANTES de derivar repo_dir/repo_name
            if focus_path:
                focus_clean = focus_path.strip().strip("/").replace("\\", "/")
                # Containment (path traversal): recusa segmentos '..' e exige que o
                # caminho resolvido permaneça dentro do repo clonado/local.
                if ".." in focus_clean.split("/"):
                    raise Exception(f"focus_path inválido (segmento '..' não permitido): '{focus_clean}'")
                base_resolved = Path(repo_path).resolve()
                sub = (base_resolved / focus_clean).resolve()
                if base_resolved != sub and not str(sub).startswith(str(base_resolved) + os.sep):
                    raise Exception(f"focus_path '{focus_clean}' escapa do diretório do repositório")
                if not sub.exists() or not sub.is_dir():
                    raise Exception(f"focus_path '{focus_clean}' não existe dentro de {repo_path}")
                repo_path = str(sub)

            repo_dir = Path(repo_path)
            # Sprint 18: quando focus_path é usado, o repo_name vira `<repo>__<focus_slug>`
            # para que o artefato fique numa pasta distinta da análise total.
            # Sprint 3 Peca B: `repo_name_override` (quando informado) tem
            # precedencia sobre ambos — fonte unica da identidade canonica usada
            # em _load_state, _save_state, _write_artifacts e artifacts_dir.
            # A logica de focus_path acima (slicing do repo_path) NAO muda.
            # Etapa 2 (xcut-contracts#0 / reversa-orch#1): sem override, o nome
            # legado (último segmento / basename) só é mantido se a pasta não for de
            # OUTRA fonte — `resolver_identidade` desambigua homônimos.
            fonte_id = repo_url or str(repo_dir)  # identidade da FONTE (URL ou caminho)
            # Etapa 3 (reversa-orch#6): num scan LOCAL a identidade sai no charset que
            # o router aceita (`_nome_local_seguro`: 'Meu Projeto' → 'Meu_Projeto'); o
            # nome que a pasta recebia antes continua valendo para análises legadas.
            if repo_name_override:
                repo_name = repo_name_override
            elif focus_slug:
                base_fonte = repo_url or local_path or str(repo_dir.parent)
                base_name = _safe_repo_name(base_fonte)
                nome_anterior = None
                if local_path:
                    nome_anterior = f"{_safe_repo_name_pre_etapa3(base_fonte)}__{focus_slug}"
                    base_name = _nome_local_seguro(base_name)
                repo_name = self.resolver_identidade(
                    fonte_id, nome_legado=f"{base_name}__{focus_slug}",
                    focus_path=focus_path, local=bool(local_path),
                    nome_anterior=nome_anterior,
                )
            else:
                repo_name = self.resolver_identidade(
                    fonte_id, nome_legado=(_nome_local_seguro(repo_dir.name) if local_path else None),
                    local=bool(local_path),
                    nome_anterior=(repo_dir.name if local_path else None),
                )

            # Etapa 2 (reversa-orch#0 / xcut-contracts#1): âncora do snapshot que as
            # fases VÃO analisar. Um checkpoint de outra fonte ou de outro snapshot
            # (commit/digest diferente) é DESCARTADO em vez de retomado.
            ancora = _ancora_da_fonte(repo_dir, fonte_id)
            ancora_artefatos = self._ancora_do_manifest(repo_name)
            # Blueprint antigo "mais completo" só é preservado se descreve a MESMA
            # fonte/commit. Aqui só vale prova forte (fonte ou commit diferentes): o
            # digest muda a cada re-clone/re-extração e não pode, sozinho, derrubar a
            # proteção "a documentação mais completa permanece".
            if ancora_artefatos:
                fonte_mudou = bool(
                    (ancora_artefatos.get("fonte") and not _mesma_fonte(ancora_artefatos["fonte"], fonte_id))
                    or (ancora_artefatos.get("commit_hash") and ancora.get("commit_hash")
                        and ancora_artefatos["commit_hash"] != ancora["commit_hash"])
                )

            state = self._load_state(repo_name)
            motivo_descarte = self._motivo_descarte_checkpoint(
                state, ancora, repo_url, ancora_artefatos,
                local=bool(local_path), regenerar=regenerar,
            )
            if motivo_descarte:
                notify(f"Checkpoint descartado: {motivo_descarte} — todas as fases serão executadas.")
                state = self._estado_inicial(repo_name)
            estado_resolvido = True  # Etapa 3 (reversa-orch#2)
            # O Blueprint em disco segue sendo de OUTRO snapshot até o Writer gravar
            # um novo: a marca sobrevive a uma corrida interrompida (cancel/queda),
            # cujo `finally` já re-ancora o manifest no snapshot novo.
            fonte_mudou = fonte_mudou or bool(state.get("blueprint_de_outro_snapshot"))
            state["blueprint_de_outro_snapshot"] = fonte_mudou
            state["doc_level"] = doc_level
            state["local_path"] = str(repo_dir)
            state["source"] = "local" if local_path else "git"
            state["source_url"] = repo_url
            state["source_anchor"] = ancora
            if focus_path:
                state["focus_path"] = focus_path
            arts = state.setdefault("artifacts", {})
            completed = state.setdefault("completed_phases", [])
            phase_errors = state.setdefault("phase_errors", {})

            # H-2 (compat com state.json já envenenado): versões anteriores
            # marcavam a fase falha como concluída E como erro ao mesmo tempo.
            # Ao retomar um checkpoint antigo, podamos de `completed` toda fase
            # que está em `phase_errors` — só a interseção (fases REALMENTE com
            # erro), nunca fases OK — para que elas RE-EXECUTEM no resume em vez
            # de ficarem puladas para sempre.
            for _ph in list(phase_errors):
                if _ph in completed:
                    completed.remove(_ph)

            # Etapa 2 (xcut-contracts#3, compat com checkpoint antigo): os agentes
            # passaram a normalizar o JSON do LLM na saída, mas um state.json gravado
            # ANTES disso ainda guarda artefatos mal tipados (null/objeto em campo de
            # lista) e derrubaria as fases seguintes na retomada. Reaplica a mesma
            # normalização (idempotente) aos artefatos dos produtores retomados.
            from backend.agents._helpers import (
                _normalizar_campos, _ESQUEMA_SCOUT, _ESQUEMA_DOMINIO, _ESQUEMA_ARQUITETURA,
            )
            for _fase, _esquema in (("scout", _ESQUEMA_SCOUT), ("archaeologist", _ESQUEMA_DOMINIO),
                                    ("architect", _ESQUEMA_ARQUITETURA)):
                if _fase in arts:
                    arts[_fase] = _normalizar_campos(arts[_fase], _esquema)

            # Etapa 2: grava já a âncora/fonte — reserva a identidade (um homônimo
            # concorrente a vê em `resolver_identidade`) e uma queda antes do 1º
            # save de fase não deixa checkpoint sem âncora. Fail-safe: só loga.
            try:
                self._save_state(repo_name, state)
            except Exception as e:
                logger.debug(f"execute_full_pipeline: falha no save inicial do checkpoint: {e}")

            # Sprint 28 (perf 3/3): lock fino para serializar mutações de state
            # quando fases rodam em paralelo via ThreadPoolExecutor.
            import threading as _threading
            _state_lock = _threading.Lock()

            def _salvar_checkpoint(momento: str) -> None:
                """Etapa 3 (reversa-orch#11): o checkpoint é BEST-EFFORT, como o save
                inicial e o final. Uma falha ao gravá-lo (state.json travado por
                antivírus/OneDrive, disco cheio) escapava de `_executar_fase` como
                clone_error e abortava TODAS as fases seguintes. Agora só loga: a fase
                já está no state em memória e o próximo save bem-sucedido a persiste."""
                try:
                    self._save_state(repo_name, state)
                except Exception as e:
                    logger.warning(
                        f"Checkpoint de '{repo_name}' não gravado após {momento} "
                        f"(seguindo sem ele): {e}")

            def _executar_fase_core(nome: str, label: str, factory, *, notify_inline: bool = True):
                """Núcleo da execução de fase — sem save_state ao final.

                Quando usado em paralelo, o save é feito UMA vez no fim do batch
                (em `_executar_fases_paralelas`) para evitar race na escrita do arquivo.
                """
                import time as _time
                if nome in completed:
                    if notify_inline:
                        notify(f"{label} — retomando do checkpoint.")
                    return
                # Pendência 2 — cancelamento POR-WORKER: no batch paralelo, este é
                # o único ponto de checagem dentro de cada fase (a fronteira do
                # batch só checa uma vez antes do submit). Levanta ANTES do try
                # abaixo, então o except Exception interno não a captura — sobe
                # como PipelineCancelled até o topo do pipeline.
                raise_if_cancelled(should_cancel, nome)
                if notify_inline:
                    notify(label)
                # Sprint 48 — roteamento de modelo por agente: fixa o modelo desta
                # fase ANTES de rodar o agente. Os shims _call_ollama de _helpers
                # leem a contextvar e aplicam o override. Como run_with_heartbeat
                # chama factory() NA MESMA THREAD, o set é visto pelo agente; e
                # como contextvar é por-thread, vale também no batch paralelo (cada
                # worker seta o seu). Sem tier setado no .env → modelo_para_agente
                # devolve MODELO_REVERSA → comportamento idêntico ao anterior.
                from backend.model_router import _modelo_fase_atual, modelo_para_agente
                from backend.reversa_agents import _chamadas_llm_fase  # Etapa 3 (reversa-orch#12)
                _cv_token = _modelo_fase_atual.set(modelo_para_agente(nome))
                # Etapa 3 (reversa-orch#12): conta as chamadas ao LLM DESTA fase (o shim
                # de `backend.reversa_agents` registra cada desfecho). Os agentes seguem
                # o contrato da camada LLM ('' / {'error'}) e caem no fallback em
                # silêncio: com todos os providers fora do ar, o pipeline dizia
                # 'Sucesso' e checkpointava tudo como concluído, sem re-tentar nunca.
                llm_da_fase = {"chamadas": 0, "falhas": 0}
                _cv_llm = _chamadas_llm_fase.set(llm_da_fase)
                _t0 = _time.monotonic()
                try:
                    # Pendência 2 — heartbeat de progresso DURANTE a fase longa.
                    # No caminho paralelo (notify_inline=False) não emitimos
                    # batimentos para não interleavar mensagens entre threads.
                    # Sprint 59 — teto POR FASE: o heartbeat dá visibilidade, mas só
                    # ABORTA com `_run_com_timeout` (fase travada não pendura mais até o
                    # teto global de 1h). Em timeout → TimeoutError cai no `except` abaixo
                    # → fase degrada e o pipeline segue (não derruba o repo inteiro).
                    # Etapa 4 (reversa-orch#14): a fase ABANDONADA pelo teto não emite
                    # mais — o heartbeat do zumbi mandava "<fase> em andamento — Ns" às
                    # fases seguintes e depois do retorno (mensagem velha na task
                    # concluída; na fila, `current_id` voltava ao item abandonado). O
                    # lock garante que nenhum batimento em curso sai depois do abandono.
                    fase_abandonada = _threading.Event()
                    _lock_batimento = _threading.Lock()

                    def _notify_da_fase(msg: str) -> None:
                        with _lock_batimento:
                            if not fase_abandonada.is_set():
                                notify(msg)

                    def _abandonar_fase() -> None:
                        with _lock_batimento:
                            fase_abandonada.set()

                    def _rodar_fase():
                        return run_with_heartbeat(
                            factory,
                            on_progress=(_notify_da_fase if notify_inline else None),
                            label=f"{nome} em andamento",
                            interval_s=_HEARTBEAT_INTERVAL_S,
                            parar=fase_abandonada,
                        )

                    result = _run_com_timeout(_rodar_fase, _phase_timeout_s(), label=nome,
                                              ao_abandonar=_abandonar_fase)
                    n_llm, n_falhas = llm_da_fase["chamadas"], llm_da_fase["falhas"]
                    with _state_lock:
                        arts[nome] = result
                        if n_llm and n_falhas >= n_llm:
                            # Todas as chamadas ao LLM falharam: a saída é só fallback.
                            # Fica em `phase_errors` e FORA de `completed` (mesma regra
                            # H-2 de fase falha) — status honesto ('Parcial') e a fase
                            # re-executa na próxima corrida. A saída de fallback fica em
                            # `arts` para as fases seguintes (melhor que nada).
                            phase_errors[nome] = (
                                f"LLM indisponível: as {n_llm} chamada(s) ao LLM desta fase "
                                "falharam — saída só de fallback; a fase será re-executada "
                                "na próxima corrida.")
                            logger.warning(f"Fase '{nome}' degradada: {phase_errors[nome]}")
                        else:
                            if nome not in completed:
                                completed.append(nome)
                            phase_errors.pop(nome, None)
                except Exception as e:
                    err_msg = str(e)
                    logger.error(f"Fase '{nome}' falhou: {err_msg}")
                    with _state_lock:
                        phase_errors[nome] = err_msg
                        arts.setdefault(nome, {"_error": err_msg})
                        # H-2 (checkpoint envenenado): NÃO marcamos fase falha
                        # como concluída. Antes, adicioná-la a `completed` fazia
                        # o resume pular a fase permanentemente (o guard inicial
                        # `if nome in completed: return` nunca a re-executava),
                        # persistindo o erro no state.json para sempre. Mantendo
                        # só `phase_errors[nome]`, a fase RE-EXECUTA na retomada.
                finally:
                    _modelo_fase_atual.reset(_cv_token)  # Sprint 48: limpa o override da fase
                    _chamadas_llm_fase.reset(_cv_llm)  # Etapa 3: fecha a contagem da fase
                    elapsed = round(_time.monotonic() - _t0, 2)
                    with _state_lock:
                        state.setdefault("phase_durations", {})[nome] = elapsed

            def _executar_fase(nome: str, label: str, factory):
                """Executa UMA fase sequencialmente, com gc antes/depois e save final.

                Sprint 27 (Bloco 3): pausa preventiva entre fases (gc.collect)
                + phase_durations registrado no state.
                """
                import gc
                # Pendência 2 — cancelamento cooperativo na FRONTEIRA da fase:
                # antes de iniciar a próxima fase, aborta limpo se o usuário pediu.
                raise_if_cancelled(should_cancel, nome)
                if nome in completed:
                    notify(f"{label} — retomando do checkpoint.")
                    return
                gc.collect()
                _executar_fase_core(nome, label, factory)
                try:
                    _salvar_checkpoint(f"a fase '{nome}'")
                finally:
                    gc.collect()

            def _executar_fases_paralelas(jobs: list, label_batch: str):
                """Sprint 28 (perf 3/3): roda múltiplas fases em paralelo.

                Cada item de `jobs` é `(nome, label, factory)`. Útil para agentes
                determinísticos (Clarify/Tracer/Chronicler) que NÃO usam o LLM
                e podem rodar simultaneamente com um agente LLM (ExtractSoul) —
                o lock `_llm_lock` serializa apenas as chamadas Ollama, então as
                fases heurísticas progridem grátis em background.

                save_state acontece uma vez no fim, para evitar race no arquivo
                state.json. Notificações são impressas em ordem alfabética dos
                nomes ao iniciar o batch (não conforme cada thread arranca).
                """
                import gc
                from concurrent.futures import ThreadPoolExecutor
                # Pendência 2 — cancelamento na fronteira do batch paralelo.
                raise_if_cancelled(should_cancel, label_batch)
                # Filtra jobs já completos no checkpoint
                pending = [j for j in jobs if j[0] not in completed]
                if not pending:
                    notify(f"{label_batch} — todas as fases já no checkpoint.")
                    return
                gc.collect()
                notify(f"{label_batch} (executando {len(pending)} agentes em paralelo: {', '.join(j[0] for j in pending)})")
                with ThreadPoolExecutor(max_workers=len(pending)) as pool:
                    # Cada job roda numa CÓPIA do contexto atual (uma por job: um
                    # Context não pode ser executado por duas threads ao mesmo tempo).
                    # Sem isto as threads do pool nascem sem `current_task_id` e a
                    # camada LLM não enxerga a task — o ExtractSoul ignorava o
                    # provider/modelo escolhido pelo usuário (Etapa 2, runners).
                    futures = [
                        pool.submit(contextvars.copy_context().run,
                                    _executar_fase_core, nome, label, factory, notify_inline=False)
                        for nome, label, factory in pending
                    ]
                    for f in futures:
                        f.result()  # propaga exceções já tratadas internamente
                try:
                    _salvar_checkpoint(f"o lote '{label_batch}'")
                finally:
                    gc.collect()

            scout_do_checkpoint = "scout" in completed  # Etapa 2 (reversa-orch#3)
            _executar_fase("scout", "Fase 1/7: Scout — mapeando estrutura, dependências e README...",
                           lambda: ScoutAgent(repo_dir).run())
            # Etapa 2 (reversa-orch#3): o Scout RETOMADO do checkpoint vem sem o
            # knowledge graph (M-20 o omite do state.json); sem isto, todas as fases
            # seguintes rodavam sem grafo. Um Scout que acabou de rodar não é tocado.
            if scout_do_checkpoint and isinstance(arts.get("scout"), dict) and not arts["scout"].get("_graph"):
                notify("Scout (checkpoint): reconstruindo o knowledge graph a partir do código...")
                _reidratar_grafo_scout(arts["scout"], repo_dir)
            # Injeta repo_url no scout para o WriterAgent montar o cabecalho do Blueprint
            if isinstance(arts.get("scout"), dict):
                arts["scout"]["_repo_url"] = repo_url or str(repo_dir)
                # Sprint 56 (fix do split-brain de nome): o `repo_name` resolvido
                # (override > URL > basename) é a IDENTIDADE autoritativa. O Scout
                # seta `_repo_name` pelo basename do `local_path` — que com a
                # consolidação (Sprint 54) virou um nome de estágio ("deminified"/
                # "src"). Forçamos (não `setdefault`) para o Blueprint usar a
                # identidade real, alinhado ao `artifacts_dir`/chat/uninstall.
                arts["scout"]["_repo_name"] = repo_name
                # Sprint 19: injeta o survey local (determinístico) para que agentes seguintes
                # tenham acesso ao tipo de projeto, tree, assets, DDL etc. detectados ANTES do LLM.
                if local_survey:
                    arts["scout"]["_local_survey"] = local_survey
                    arts["scout"].setdefault("sistema_resumo", "")
                    # Se Scout não conseguiu produzir sistema_resumo, gera um stub via heurística
                    if not arts["scout"]["sistema_resumo"]:
                        ptype = local_survey.get("project_type", "mixed")
                        nfiles = local_survey.get("total_files", 0)
                        arts["scout"]["sistema_resumo"] = (
                            f"Sistema local do tipo `{ptype}` com {nfiles} arquivos. "
                            f"VCS detectado: {local_survey.get('vcs_detected') or 'nenhum'}."
                        )
            _executar_fase("archaeologist", "Fase 2/7: Archaeologist — extraindo módulos, entidades e regras de negócio...",
                           lambda: ArchaeologistAgent(repo_dir, arts.get("scout", {})).run())
            _executar_fase("detective", "Fase 3/7: Detective — analisando histórico git, máquinas de estado e permissões...",
                           lambda: DetectiveAgent(repo_dir, arts.get("archaeologist", {}), arts.get("scout", {})).run())
            _executar_fase("explorer", "Fase 3.5/7: Explorer — descrevendo modulos e classes via knowledge graph...",
                           lambda: ExplorerAgent(repo_dir, arts.get("scout", {}), arts.get("archaeologist", {})).run())

            # Sprint 28 (perf 3/3): batch paralelo das fases 3.6 a 3.9.
            # ExtractSoul (LLM) compete pelo _llm_lock; Clarify, Tracer e Chronicler
            # são heurísticos puros → rodam grátis em threads enquanto o ExtractSoul
            # espera o LLM. Economia típica: 30s-2min por pipeline.
            previous_clarif = self._load_clarifications(repo_name)
            _executar_fases_paralelas([
                ("extract_soul",
                 "Fase 3.6/7: ExtractSoul — sintetizando DNA estratégico do projeto...",
                 lambda: ExtractSoulAgent(arts.get("scout", {}), arts.get("archaeologist", {}),
                                          arts.get("detective", {}), arts.get("explorer", {})).run()),
                ("clarify",
                 "Fase 3.7/7: ClarifyAgent — identificando lacunas e gerando perguntas...",
                 lambda: ClarifyAgent(arts.get("scout", {}), arts.get("archaeologist", {}),
                                      arts.get("detective", {}), arts.get("explorer", {}),
                                      previous_answers=previous_clarif).run()),
                ("tracer",
                 "Fase 3.8/7: TracerAgent — gerando matriz de rastreabilidade...",
                 lambda: TracerAgent(arts.get("scout", {}), arts.get("archaeologist", {}),
                                     arts.get("detective", {}),
                                     repo_url=repo_url or str(repo_dir),
                                     default_branch=_branch_do_clone(repo_dir)).run()),
                ("chronicler",
                 "Fase 3.9/7: ChroniclerAgent — montando linha do tempo do projeto...",
                 lambda: ChroniclerAgent(repo_dir, max_commits=2000).run()),
            ], label_batch="Fases 3.6-3.9: ExtractSoul + Clarify + Tracer + Chronicler")
            _executar_fase("architect", "Fase 4/7: Architect — gerando diagramas C4 e ERD...",
                           lambda: ArchitectAgent(arts.get("archaeologist", {}), arts.get("scout", {}), arts.get("detective", {}), arts.get("explorer", {})).run())
            # Sprint 46 Bloco B: auditorias §20/§21 rodam ANTES do Writer (que as consome).
            _executar_fase("security_audit", "Fase 4.5/7: Security Auditor — modelo de ameaças (OWASP)...",
                           lambda: SecurityAuditorAgent(arts.get("scout", {}), arts.get("archaeologist", {}), arts.get("detective", {})).run())
            _executar_fase("privacy_audit", "Fase 4.6/7: Privacy Auditor — inventário de dados pessoais (LGPD)...",
                           lambda: PrivacyAuditorAgent(arts.get("archaeologist", {}), arts.get("scout", {})).run())
            # Sprint 60 (lacuna #5): §22 do Blueprint. Determinístico e sem LLM —
            # alvo que não é Skill sai em `is_skill=False` em milissegundos, então
            # a fase é barata o bastante para rodar sempre (sem gate de env).
            _executar_fase("skill_manifest", "Fase 4.7/7: Skill Manifest — manifesto, prompts e guardrails...",
                           lambda: SkillManifestAgent(repo_dir, arts.get("scout", {})).run())
            _executar_fase("writer", "Fase 5/7: Writer — criando Blueprint v2.1, user stories e API spec...",
                           lambda: WriterAgent(arts.get("scout", {}), arts.get("archaeologist", {}), arts.get("architect", {}), arts.get("detective", {}), arts.get("explorer", {}), arts.get("extract_soul", {}),
                                               clarify=arts.get("clarify", {}),
                                               security_audit=arts.get("security_audit", {}),
                                               privacy_audit=arts.get("privacy_audit", {}),
                                               tracer=arts.get("tracer", {}),  # Sprint 49 Bloco 2
                                               skill=arts.get("skill_manifest", {})).run())  # Sprint 60
            # Sprint 49 (Bloco 3): Verifier audita uma amostra de claims contra o
            # CÓDIGO REAL das evidências do Tracer — único agente que compara
            # claim×código. Gate REVERSA_VERIFIER (default on); off → pipeline
            # byte-idêntico ao pré-Sprint 49.
            if _verifier_habilitado():
                _executar_fase("verifier", "Fase 5.5/7: Verifier — auditando claims contra o código real...",
                               lambda: VerifierAgent(repo_dir, arts.get("tracer", {})).run())
            _executar_fase("reviewer", "Fase 6/7: Reviewer — validando e classificando confiança dos artefatos...",
                           lambda: ReviewerAgent(arts.get("scout", {}), arts.get("archaeologist", {}), arts.get("architect", {}), arts.get("writer", {}), arts.get("detective", {}),
                                                 tracer=arts.get("tracer", {}),          # Sprint 49 Bloco 2
                                                 verifier=arts.get("verifier", {})).run())  # Sprint 49 Bloco 3
            _executar_fase("reconstructor", "Fase 7/7: Reconstructor — gerando plano de reconstrução...",
                           lambda: ReconstructorAgent(arts.get("scout", {}), arts.get("archaeologist", {}), arts.get("architect", {}), arts.get("writer", {}), arts.get("reviewer", {}), arts.get("detective", {})).run())

            if not skip_independent:
                _executar_fase("data_master", "Agente Independente: Data Master — documentando banco de dados...",
                               lambda: DataMasterAgent(repo_dir, arts.get("scout", {}), arts.get("archaeologist", {})).run())
                _executar_fase("design_system", "Agente Independente: Design System — extraindo tokens de design...",
                               lambda: DesignSystemAgent(repo_dir, arts.get("scout", {})).run())
                _executar_fase("visor", "Agente Independente: Visor — inventariando telas...",
                               lambda: VisorAgent(repo_dir, arts.get("scout", {})).run())

        except PipelineCancelled as pc:
            # Pendência 2 — cancelamento cooperativo: NÃO é erro. O finally abaixo
            # ainda grava os artefatos PARCIAIS já produzidos; devolvemos status
            # 'cancelled' após o bloco.
            cancelled = True
            logger.info(f"Pipeline cancelado pelo usuario na fronteira da fase '{pc}'.")
        except Exception as e:
            clone_error = str(e)
            logger.error(f"Falha critica antes do pipeline: {clone_error}")
        finally:
            # Sempre tenta gravar o que foi conseguido, mesmo com erros parciais —
            # mas só com a identidade e o state resolvidos (Etapa 3, reversa-orch#2).
            if repo_path and estado_resolvido:
                try:
                    notify("Gravando artefatos em disco (tolerante a falhas)...")
                    # Sprint 3 Peca B: passa a identidade canonica ja resolvida
                    # (override > focus_slug > repo_dir.name) para fechar o
                    # split-brain — _write_artifacts nao recomputa mais o nome.
                    self._write_artifacts(
                        repo_path, state, repo_url or str(repo_dir),
                        repo_name_override=repo_name,
                        original_path=original_path,
                        preservar_blueprint=not fonte_mudou,  # Etapa 2 (reversa-orch#0)
                    )
                    if fonte_mudou and state.get("blueprint_ok"):
                        # O Blueprint do snapshot novo foi gravado: a marca cai.
                        state["blueprint_de_outro_snapshot"] = False
                except Exception as wa:
                    logger.error(f"Erro ao gravar artefatos parciais: {wa}")
                    erro_artefatos = f"Falha ao gravar os artefatos: {wa}"  # Etapa 3 (reversa-orch#13)
            if repo_name and estado_resolvido:
                try:
                    self._save_state(repo_name, state)
                except Exception as e:
                    logger.debug(f"execute_full_pipeline: falha em _save_state final: {e}")

        if cancelled:
            # Pendência 2 — desfecho honesto de cancelamento (artefatos parciais
            # já gravados no finally; checkpoint permite retomar o que faltou).
            return {
                "status": "cancelled",
                "blueprint_ok": bool(state.get("blueprint_ok", False)),
                "doc_level": doc_level,
                "repo_name": repo_name,
                "artifacts_dir": str(self.sdd_base / repo_name) if repo_name else "",
                "completed_phases": completed,
                "phase_errors": phase_errors,
            }

        if clone_error and not completed:
            return {"status": "Erro", "error": clone_error}

        arch = arts.get("architect", {}) or {}
        archeo = arts.get("archaeologist", {}) or {}
        det = arts.get("detective", {}) or {}
        writer_arts = arts.get("writer", {}) or {}
        reviewer_arts = arts.get("reviewer", {}) or {}
        reconstructor_arts = arts.get("reconstructor", {}) or {}
        dm = arts.get("data_master", {}) or {}
        ds = arts.get("design_system", {}) or {}
        vs = arts.get("visor", {}) or {}

        n_completed = len(completed)
        n_errors = len(phase_errors)
        if n_errors == 0 and n_completed >= 7:
            status_geral = "Sucesso"
        elif n_completed > 0:
            status_geral = "Parcial"
        else:
            status_geral = "Erro"
        # Etapa 3 (reversa-orch#11): um erro FORA das fases interrompeu a corrida no
        # meio (clone_error com fases já concluídas) — as fases seguintes nunca
        # rodaram, então o desfecho não pode ser 'Sucesso'; e a mensagem vai no
        # resultado (antes sumia e o runner mostrava "Falha nao especificada").
        if clone_error and status_geral == "Sucesso":
            status_geral = "Parcial"
        erro_execucao = "; ".join(e for e in (clone_error, erro_artefatos) if e)

        # D-4: o Blueprint_Reversa_<repo>.md é o artefato principal. Se o
        # WriterAgent falhou (ou produziu conteúdo vazio/stub), _write_artifacts
        # marca state['blueprint_ok']=False e NÃO grava o arquivo. Nesse caso, um
        # status "Sucesso"/"Parcial" mascararia a ausência do documento central.
        # Rebaixamos para "Falha" para que os runners não tratem como sucesso —
        # os artefatos independentes (DataMaster/DesignSystem/Visor) e os demais
        # .md já foram gravados normalmente; só o status final fica honesto.
        blueprint_ok = bool(state.get("blueprint_ok", False))  # D-4
        if not blueprint_ok and status_geral != "Erro":  # D-4 — não rebaixa erro de clone (mais grave)
            logger.warning(
                "D-4: Blueprint principal ausente/vazio (WriterAgent falhou?) — "
                f"status rebaixado de '{status_geral}' para 'Falha'."
            )
            status_geral = "Falha"  # D-4

        logger.info(f"Pipeline finalizado | status={status_geral} | blueprint_ok={blueprint_ok} | fases={n_completed} | erros={n_errors} | dir={self.sdd_base / (repo_name or 'desconhecido')}")
        return {
            "status": status_geral,
            "blueprint_ok": blueprint_ok,  # D-4 — sinaliza explicitamente se o Blueprint principal foi gravado
            "doc_level": doc_level,
            "repo_name": repo_name,
            "artifacts_dir": str(self.sdd_base / repo_name) if repo_name else "",
            "phase_errors": phase_errors,
            "completed_phases": completed,
            # Etapa 2 (reversa-orch#0): os docs anteriores desta identidade eram de
            # OUTRO snapshot (commit/fonte) — sinal para a persistência não aplicar o
            # "mantém o mais completo" sobre docs desatualizados.
            "fonte_mudou": fonte_mudou,
            "c4_context": arch.get("c4_context", ""),
            "erd": arch.get("erd_mermaid", ""),
            "regras_negocio": {
                "regras_negocio": archeo.get("regras_negocio", []),
                "adrs": archeo.get("adrs", []),
                "entidades": [
                    e.get("nome", e) if isinstance(e, dict) else str(e)
                    for e in archeo.get("entidades", [])
                ],
            },
            "c4_containers": arch.get("c4_containers", ""),
            "c4_components": arch.get("c4_components", ""),
            "sdd_md": writer_arts.get("sdd_md", ""),
            "confidence_report_md": reviewer_arts.get("confidence_report_md", ""),
            "reconstruction_plan_md": reconstructor_arts.get("reconstruction_plan_md", ""),
            "reversa_state_json": json.dumps(_dumpable_state(state), ensure_ascii=False),
            "domain_md": det.get("domain_md", ""),
            "state_machines_md": det.get("state_machines_md", ""),
            "permissions_md": det.get("permissions_md", ""),
            "data_master_md": dm.get("data_master_md", ""),
            "design_system_md": ds.get("design_system_md", ""),
            "visor_md": vs.get("visor_md", ""),
            "openapi_md": writer_arts.get("openapi_md", ""),
            "user_stories_md": writer_arts.get("user_stories_md", ""),
            # Sprint 26 (Bloco 1): DNA estratégico do projeto
            "soul_md": (arts.get("extract_soul", {}) or {}).get("soul_md", ""),
            # Etapa 3 (reversa-orch#11/#13): erro que interrompeu a corrida e/ou que
            # impediu a gravação dos artefatos (só se houve).
            **({"error": erro_execucao} if erro_execucao else {}),
        }

    # ------------------------------------------------------------------
    # Operações pontuais (uninstall, export-diagrams)
    # ------------------------------------------------------------------

    def uninstall(self, repo_name: str) -> dict:
        """Remove artefatos e checkpoint de um repositório (não toca no clone).

        Etapa 4 (reversa-orch#18): remove a pasta de artefatos INTEIRA e tira o
        Blueprint do índice trigram. Antes só os arquivos do topo saíam e o `rmdir`
        falhava em silêncio quando havia subpastas (`_work/` do Electron, Sprint 54;
        `diagrams/` do export): a pasta sobrevivia (o próximo scan do mesmo programa
        ganhava um token `<nome>_<hash>`) e o índice seguia listando o Blueprint.
        `files_removed` lista os arquivos que sumiram, relativos à pasta (posix).
        """
        self._guard_sdd(repo_name)  # H-RT-1: contenção antes de apagar arquivos
        sdd = self.sdd_base / repo_name
        removed_files = []
        if sdd.exists():
            # Inventário do que existe DE FATO sob a pasta: não desce em junction/
            # symlink (no Windows o os.walk desce em junction mesmo sem followlinks).
            root_real = os.path.realpath(sdd)
            encontrados = []
            for raiz, dirs, arquivos in os.walk(sdd):
                prune_walk_dirs(dirs, raiz, root_real, ())
                encontrados += [Path(raiz) / a for a in arquivos]
            from backend.vcs.base import force_remove_dir
            # rmtree com contenção (M-22) e tolerante a read-only; não segue
            # junction/symlink internos (remove o link, nunca o alvo).
            force_remove_dir(sdd, confine_under=self.sdd_base)
            removed_files = [p.relative_to(sdd).as_posix() for p in encontrados
                             if not os.path.lexists(p)]
            if sdd.exists():
                logger.warning(f"uninstall: a pasta '{repo_name}' não pôde ser removida por inteiro.")
            try:
                from backend.trigram_index import update_index_for_repo
                update_index_for_repo(
                    repo_name, sdd_base=self.sdd_base,
                    index_dir=self.trigram_index_dir(),
                )
            except Exception as e:
                logger.warning(f"uninstall: falha ao tirar '{repo_name}' do índice trigram: {e}")
        state_removed = self.reset_state(repo_name)
        return {
            "repo_name": repo_name,
            "files_removed": removed_files,
            "state_removed": state_removed,
        }

    def rename_reversa_identity(self, old_name: str, new_name: str) -> dict:
        """Sprint 50 (Bloco A): renomeia a IDENTIDADE de um repo de forma atômica.

        Move `sdd_base/<old>` → `sdd_base/<new>`, renomeia
        `Blueprint_Reversa_<old>.md` → `<new>.md`, reescreve o token `<old>` por
        `<new>` no conteúdo do Blueprint e no `manifest.json`, e move o checkpoint
        `state_base/<old>.json` → `<new>.json`.

        Fail-secure:
          - ambos os nomes passam pelos guards de contenção (`_guard_sdd`/
            `_guard_state`): `..`/separadores que escapem do sandbox → ValueError
            ANTES de tocar o disco;
          - se `sdd_base/<new>` JÁ existe → aborta sem mover nada (não faz
            merge/overwrite).

        Reaproveitado pelo Bloco B (re-checagem) quando o nome do programa muda.
        """
        # Contenção dos dois nomes (levanta ValueError antes de qualquer I/O).
        self._guard_sdd(old_name)
        self._guard_sdd(new_name)
        self._guard_state(old_name)
        self._guard_state(new_name)

        if old_name == new_name:
            return {"old_name": old_name, "new_name": new_name, "changed": False}

        old_dir = self.sdd_base / old_name
        new_dir = self.sdd_base / new_name
        if not old_dir.exists():
            raise ValueError(f"rename: origem inexistente '{old_name}'.")
        if new_dir.exists():
            raise ValueError(
                f"rename: destino '{new_name}' já existe — abortado (anti-overwrite)."
            )

        # 1) Move a pasta de artefatos inteira.
        os.rename(old_dir, new_dir)

        # 2) Renomeia o Blueprint (e o `.candidate.md`, se houver) reescrevendo SÓ os
        # tokens de identidade (Etapa 3, reversa-orch#9 — antes era um `.replace`
        # cego no documento inteiro, que corrompia caminhos, URLs e prosa).
        renomeados: dict[str, str] = {}
        for sufixo in (".md", ".candidate.md"):
            old_bp = new_dir / f"Blueprint_Reversa_{old_name}{sufixo}"
            new_bp = new_dir / f"Blueprint_Reversa_{new_name}{sufixo}"
            if not old_bp.exists():
                continue
            try:
                conteudo = _reescrever_identidade_blueprint(
                    old_bp.read_text(encoding="utf-8"), old_name, new_name)
                new_bp.write_text(conteudo, encoding="utf-8")
                old_bp.unlink()
                renomeados[old_bp.name] = new_bp.name
            except OSError as e:
                logger.warning(f"rename: falha ao reescrever {old_bp.name}: {e}")

        # Manifest: renomeia a ENTRADA do Blueprint e recalcula sha256/bytes do que
        # foi reescrito; o bloco `source` (fonte/âncora — evidência de dono de
        # `resolver_identidade`) fica intacto.
        manifest = new_dir / "manifest.json"
        if manifest.exists():
            try:
                original = manifest.read_text(encoding="utf-8")
                try:
                    dados = json.loads(original)
                except ValueError:
                    dados = None
                if isinstance(dados, dict) and isinstance(dados.get("files"), dict):
                    entradas = {}
                    for nome, meta in dados["files"].items():
                        nome = renomeados.get(nome, nome)
                        if nome in renomeados.values() and (new_dir / nome).is_file():
                            p = new_dir / nome
                            meta = {**(meta if isinstance(meta, dict) else {}),
                                    "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
                                    "bytes": p.stat().st_size}
                        entradas[nome] = meta
                    dados["files"] = entradas
                    txt = json.dumps(dados, indent=2, ensure_ascii=False)
                else:
                    # manifest ilegível: só o nome do arquivo do Blueprint muda
                    txt = re.sub(rf"Blueprint_Reversa_{re.escape(old_name)}(?=(?:\.candidate)?\.md\b)",
                                 lambda _m: f"Blueprint_Reversa_{new_name}", original)
                manifest.write_text(txt, encoding="utf-8")
            except OSError as e:
                logger.warning(f"rename: falha ao reescrever manifest: {e}")

        # 3) Move o checkpoint — e o Blueprint em cache nele passa a ter a identidade
        # nova (uma retomada regravaria o Blueprint com o nome antigo no título).
        old_state = self.state_base / f"{old_name}.json"
        new_state = self.state_base / f"{new_name}.json"
        if old_state.exists() and not new_state.exists():
            os.rename(old_state, new_state)
            try:
                st = json.loads(new_state.read_text(encoding="utf-8"))
                if isinstance(st, dict):
                    st["repo_name"] = new_name
                    arts_ck = st.get("artifacts") if isinstance(st.get("artifacts"), dict) else {}
                    writer_ck = arts_ck.get("writer")
                    if isinstance(writer_ck, dict):
                        for chave in ("blueprint_md", "sdd_md"):
                            if isinstance(writer_ck.get(chave), str):
                                writer_ck[chave] = _reescrever_identidade_blueprint(
                                    writer_ck[chave], old_name, new_name)
                    scout_ck = arts_ck.get("scout")
                    if isinstance(scout_ck, dict) and scout_ck.get("_repo_name") == old_name:
                        scout_ck["_repo_name"] = new_name
                    new_state.write_text(json.dumps(st, indent=2, ensure_ascii=False), encoding="utf-8")
            except Exception as e:
                logger.warning(f"rename: checkpoint movido, mas não reescrito: {e}")

        # 4) Etapa 3 (reversa-orch#10 / xcut-contracts#10): registra a renomeação para
        # que as corridas seguintes da MESMA fonte (URL recomputa o nome antigo) caiam
        # na identidade nova (`resolver_identidade` segue o registro).
        try:
            self._registrar_renomeacao(old_name, new_name)
        except OSError as e:
            logger.warning(f"rename: falha ao registrar '{old_name}' → '{new_name}': {e}")

        logger.info("rename_reversa_identity: '%s' → '%s'.", old_name, new_name)
        return {"old_name": old_name, "new_name": new_name, "changed": True}

    def export_diagrams(self, repo_name: str, fmt: str = "svg") -> dict:
        """Tenta exportar diagramas Mermaid via mermaid-cli (mmdc), se instalado.

        `fmt` ∈ {svg, png, pdf} (sem diferenciar maiúsculas). Etapa 4 (reversa-orch#17):
        vinha cru da query string para `diag_dir / f"{stem}_{i}.{fmt}"` — o `-o` do mmdc
        — e 'svg/../../../x.svg' escrevia FORA de `diagrams/` (endpoint sem admin).
        """
        self._guard_sdd(repo_name)  # H-RT-1: contenção do path de artefatos
        fmt = str(fmt or "").strip().lower()
        if fmt not in _FORMATOS_DIAGRAMA:
            return {"status": "Erro", "error": "fmt inválido: use svg, png ou pdf."}
        sdd = self.sdd_base / repo_name
        if not sdd.exists():
            return {"status": "Erro", "error": f"Pasta de artefatos não encontrada: {sdd}"}

        diag_dir = sdd / "diagrams"
        diag_dir.mkdir(exist_ok=True)
        # Etapa 3 (reversa-orch#15): resolve o executável como o shell faria. No
        # Windows o `npm install -g @mermaid-js/mermaid-cli` instala só shims
        # (mmdc.cmd/.ps1) e o CreateProcess sem shell só acha '.exe': o endpoint
        # dizia "não está instalado" com o mmdc instalado. `shutil.which` honra o
        # PATHEXT; ausente → o mesmo aviso de antes (no 1º diagrama a exportar).
        mmdc = shutil.which("mmdc")
        sources = [p for p in sdd.iterdir() if p.suffix == ".md" and p.read_text(encoding="utf-8", errors="ignore").count("```mermaid")]
        exported = []
        errors = []
        for src in sources:
            text = src.read_text(encoding="utf-8", errors="ignore")
            blocks = text.split("```mermaid")
            for i, blk in enumerate(blocks[1:], 1):
                code = blk.split("```", 1)[0].strip()
                if not code:
                    continue
                tmp_mmd = diag_dir / f"{src.stem}_{i}.mmd"
                out = diag_dir / f"{src.stem}_{i}.{fmt}"
                if not is_within_root(out, diag_dir) or not is_within_root(tmp_mmd, diag_dir):
                    # Etapa 4 (reversa-orch#17): defesa-em-profundidade da saída.
                    errors.append({"file": src.name, "error": "saída fora de diagrams/ — ignorada"})
                    continue
                tmp_mmd.write_text(code, encoding="utf-8")
                try:
                    if not mmdc:
                        raise FileNotFoundError("mmdc")
                    # mmdc (mermaid-cli) com args fixos, sem input do usuario
                    res = subprocess.run(  # nosec B603 B607
                        [mmdc, "-i", str(tmp_mmd), "-o", str(out)],
                        capture_output=True, text=True, timeout=60,
                    )
                    if res.returncode == 0:
                        exported.append(str(out))
                    else:
                        errors.append({"file": tmp_mmd.name, "error": res.stderr.strip()[:300]})
                except FileNotFoundError:
                    return {
                        "status": "Erro",
                        "error": "mermaid-cli (mmdc) não está instalado. Execute: npm install -g @mermaid-js/mermaid-cli",
                    }
                except subprocess.TimeoutExpired:
                    errors.append({"file": tmp_mmd.name, "error": "timeout (60s)"})

        return {
            "status": "Sucesso" if exported else "Parcial",
            "exported": exported,
            "errors": errors,
            "output_dir": str(diag_dir),
        }


_DEFAULT_ORCHESTRATOR: ReversaOrchestrator | None = None


def get_default_orchestrator() -> ReversaOrchestrator:
    """Retorna o orchestrator singleton compartilhado pelo backend."""
    global _DEFAULT_ORCHESTRATOR
    if _DEFAULT_ORCHESTRATOR is None:
        _DEFAULT_ORCHESTRATOR = ReversaOrchestrator()
    return _DEFAULT_ORCHESTRATOR


def agents_help() -> dict:
    """Explica com analogias o que cada agente Reversa faz dentro do Verificador."""
    return {
        "agentes": [
            {
                "nome": "Scout",
                "fase": 1,
                "papel": "Cartógrafo do projeto. Mapeia a superfície: estrutura, linguagens, dependências e propósito do sistema.",
                "saida_principal": "inventory.md, dependencies.md",
            },
            {
                "nome": "Archaeologist",
                "fase": 2,
                "papel": "Escavador. Extrai módulos, regras de negócio implícitas, entidades e fluxograma central a partir do código real.",
                "saida_principal": "code_analysis.md, data_dictionary.md",
            },
            {
                "nome": "Detective",
                "fase": 3,
                "papel": "Investigador. Lê o histórico Git, identifica máquinas de estado e matriz de permissões, e extrai TODOs como evidências.",
                "saida_principal": "domain.md, state_machines.md, permissions.md",
            },
            {
                "nome": "Explorer",
                "fase": 3.5,
                "papel": "Explorador agentic estilo Code Wiki. Navega o knowledge graph e descreve cada modulo central e classe principal em chamadas curtas e focadas.",
                "saida_principal": "module_descriptions, class_descriptions (consumidos pelo Writer)",
            },
            {
                "nome": "ExtractSoul",
                "fase": 3.6,
                "papel": "Filósofo do projeto (Sprint 26). Sintetiza DNA estratégico em 5 seções: Propósito, Padrões Macro, Trade-offs, Filosofia e DNA Estratégico.",
                "saida_principal": "soul_md (Alma do Projeto — abre o Blueprint v1.1)",
            },
            {
                "nome": "Clarify",
                "fase": 3.7,
                "papel": "Entrevistador (Sprint 26). Detecta lacunas heurísticas em regras/estados/RBAC/domínio/topologia e gera perguntas interativas para o usuário.",
                "saida_principal": "clarifications.json (com GET/POST /api/reversa/clarify/{repo})",
            },
            {
                "nome": "Tracer",
                "fase": 3.8,
                "papel": "Detetive de rastreabilidade (Sprint 27). Cruza requisitos com arquivo:linha via knowledge graph e gera links clicáveis (url_patterns Sprint 18).",
                "saida_principal": "traceability_matrix.md",
            },
            {
                "nome": "Chronicler",
                "fase": 3.9,
                "papel": "Historiador (Sprint 27). Lê até 2000 commits, classifica por tema (feat/fix/refactor/...), gera timeline Mermaid + marcos.",
                "saida_principal": "timeline.md",
            },
            {
                "nome": "Architect",
                "fase": 4,
                "papel": "Arquiteto em 2 fases (Sprint 26 Bloco 2): Fase A produz topology_md (camadas/fluxos/padrões); Fase B usa topology como guia para C4 + ERD + impact matrix.",
                "saida_principal": "topology_md, c4_context.md, c4_containers.md, c4_components.md, erd.md",
            },
            {
                "nome": "Writer",
                "fase": 5,
                "papel": "Escritor técnico. Produz SDD com escala de confiança, OpenAPI e user stories.",
                "saida_principal": "sdd.md, openapi.md, user_stories.md",
            },
            {
                "nome": "Reviewer",
                "fase": 6,
                "papel": "Revisor sênior. Calcula score de cobertura, classifica confiança por artefato e gera perguntas críticas.",
                "saida_principal": "confidence_report.md, questions.md",
            },
            {
                "nome": "Reconstructor",
                "fase": 7,
                "papel": "Engenheiro de reconstrução. Gera RECONSTRUCTION_PLAN.md bottom-up com stack, ordem de build e fases.",
                "saida_principal": "RECONSTRUCTION_PLAN.md",
            },
            {
                "nome": "Data Master",
                "fase": "independente",
                "papel": "DBA. Documenta o banco de dados a partir de DDL, migrations e modelos ORM.",
                "saida_principal": "data_master.md",
            },
            {
                "nome": "Design System",
                "fase": "independente",
                "papel": "Designer. Extrai paleta, tipografia, espaçamentos e tokens a partir de CSS/Tailwind/themes.",
                "saida_principal": "design_system.md",
            },
            {
                "nome": "Visor",
                "fase": "independente",
                "papel": "Documentador de UI. Inventaria telas a partir de imagens disponíveis no projeto.",
                "saida_principal": "visor.md",
            },
        ],
        "doc_levels": {
            "blueprint_only": "Apenas o Blueprint_Reversa_<repo>.md consolidado + code_graph.json (default a partir da Sprint 25.1).",
            "essencial": "Artefatos principais; ideal para projetos simples.",
            "completo": "Documentação completa com diagramas C4, ERD, ADRs, OpenAPI e matrizes.",
            "detalhado": "Máxima profundidade; recomendado para sistemas enterprise.",
        },
    }
