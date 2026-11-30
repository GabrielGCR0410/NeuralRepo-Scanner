"""Estado compartilhado entre routers (Sprint 22).

Centraliza o dict global `active_tasks` (com persistência em SQLite via
`_PersistentTaskDict`), o TTL de tasks finalizadas, e constantes. Os routers
extraídos do monolito `app.py` importam daqui para compartilhar o mesmo
estado em memória, sem ciclos de import.
"""
from __future__ import annotations

import contextvars
import datetime
import json
import logging
import threading
from typing import Any, Dict

from backend.constants import TASK_TERMINAL_STATES

logger = logging.getLogger(__name__)

# data-routers#16: chave gravada numa task CANCELADA quando o runner grava o seu
# status final (ver `atualizar_task`). Sem ela, a task cancelada pode ter o runner
# ainda em curso (cancelamento cooperativo) e não pode sair da memória.
RUNNER_ENCERRADO = "runner_encerrado"


# Sprint 29: ContextVar propagado em threads filhas via copy_context.
# Cada background task seta `current_task_id` no início do runner. O LLM
# layer (llm_analyzer._call_llm_with_fallback) lê esse valor para registrar
# qual provider/modelo foi usado naquela task específica, sem precisar
# passar task_id por toda a stack de chamadas dos agentes.
current_task_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "current_task_id", default=None
)


class task_context:
    """Context manager que seta `current_task_id` durante o bloco.

    Uso típico no início de cada *_task_runner:

        def analyze_task_runner(task_id, url, ...):
            with task_context(task_id):
                # qualquer chamada LLM aqui registra automaticamente em
                # active_tasks[task_id]["llm_info"]
                ...
    """
    def __init__(self, task_id: str):
        self.task_id = task_id
        self._token = None

    def __enter__(self):
        self._token = current_task_id.set(self.task_id)
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self._token is not None:
            current_task_id.reset(self._token)
        return False


def is_cancelled(task_id: str) -> bool:
    """Sprint 33.A: checa se uma task foi cancelada pelo usuário.

    Runners cooperativos chamam este helper entre fases longas. Quando True,
    devem abortar limpamente, marcar status final e retornar. Exemplo:

        def my_runner(task_id, ...):
            for fase in fases:
                if is_cancelled(task_id):
                    active_tasks[task_id].update({"status": "cancelled"})
                    return
                executar_fase(fase)
    """
    if not task_id:
        return False
    task = active_tasks.get(task_id)
    if isinstance(task, dict):
        return bool(task.get("cancelled")) or task.get("status") == "cancelled"
    return False


def atualizar_task(task_id: str, campos: dict | None = None, **extra: Any) -> bool:
    """Atualiza `active_tasks[task_id]` apenas se a task ainda existir.

    Os *_runner de background rodam em threads daemon e podem terminar DEPOIS
    de a task ter sido removida de `active_tasks` — seja pelo TTL de tasks
    finalizadas (`_COMPLETED_TTL_SECONDS`), seja pelo cleanup de um teste que
    deleta a chave antes de o thread escrever o status final. Nesse caso o
    idioma `active_tasks[task_id].update({...})` levantaria `KeyError` dentro
    do thread daemon, virando um `PytestUnhandledThreadExceptionWarning` nos
    testes (e, em produção, um traceback solto no log).

    Este helper centraliza o mesmo guard já usado por `record_llm_usage`:
    escreve só quando a chave existe. Mantém a semântica de persistência (o
    `.update` do `_ObservableTaskDict` espelha no SQLite sob `_state_lock`).

    Aceita os campos de duas formas equivalentes, para facilitar a migração dos
    call sites existentes:
      - dict posicional — `atualizar_task(tid, {"status": "x"})`, espelhando o
        antigo `active_tasks[tid].update({...})`;
      - kwargs — `atualizar_task(tid, status="x")`.

    Cancelamento é TERMINAL (Etapa 3): numa task cancelada pelo usuário
    (DELETE /api/status), um `status` diferente de 'cancelled' não é gravado — o
    runner que termina DEPOIS do cancel (chamada LLM que já estava em curso, item
    de lote em andamento) não pode devolver a task para 'completed'/'error'. Os
    demais campos (resultado parcial, mensagem) continuam sendo gravados.

    data-routers#16: o status FINAL que o runner grava numa task cancelada marca
    `RUNNER_ENCERRADO` — só então o TTL de GET /api/status pode tirá-la da memória
    (antes do fim do runner, sumir de `active_tasks` faria `is_cancelled` virar False
    e o runner gravaria o resultado de uma análise cancelada).

    Retorna True se atualizou, False se a task já havia sido descartada.
    """
    info = active_tasks.get(task_id)
    if info is None:
        return False
    novos = dict(campos or {})
    novos.update(extra)
    if (info.get("cancelled") or info.get("status") == "cancelled") and novos.get("status") is not None:
        if novos["status"] in TASK_TERMINAL_STATES:
            novos[RUNNER_ENCERRADO] = True
        novos["status"] = "cancelled"
    if novos:
        info.update(novos)
    return True


# Sprint 29: estatísticas globais de uso de providers desde o startup.
# Contadores: chamadas, sucessos, fallbacks acionados, último modelo usado.
# Lido por GET /api/llm/providers para exibir no painel de status.
llm_usage_stats: Dict[str, Dict[str, Any]] = {}
_usage_stats_lock = threading.Lock()


def record_llm_usage(provider: str, model: str, success: bool, fallback_from: list | None = None,
                     host: str | None = None) -> None:
    """Registra um uso de LLM nas estatísticas globais.

    Também propaga o último uso para `active_tasks[current_task_id]["llm_info"]`
    se houver task corrente no ContextVar.
    """
    if not provider:
        return
    with _usage_stats_lock:
        s = llm_usage_stats.setdefault(provider, {
            "calls": 0, "success": 0, "failed": 0,
            "fallback_triggered": 0, "last_model": "", "last_at": None,
        })
        s["calls"] += 1
        if success:
            s["success"] += 1
        else:
            s["failed"] += 1
        if fallback_from:
            s["fallback_triggered"] += 1
        if model:
            s["last_model"] = model
        s["last_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()

    # Propaga para a task corrente (se houver) — frontend lê via /api/status
    tid = current_task_id.get()
    if tid and tid in active_tasks:
        try:
            active_tasks[tid]["llm_info"] = {
                "provider": provider,
                "model": model,
                "success": success,
                "fallback_from": list(fallback_from) if fallback_from else [],
                # Nome do dispositivo ou da chave que atendeu (aba Conexões),
                # nunca a URL; o badge ao vivo mostra "@ <nome>".
                "host": host or "",
                "updated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            }
        except Exception:
            pass  # nosec B110 - active_tasks pode estar sendo descartado por TTL; telemetria nao bloqueia


# TTL para tasks finalizadas em memória (segundos)
_COMPLETED_TTL_SECONDS = 60
STARTUP_TASK_ID = "startup"


# Lock global compartilhado entre `_PersistentTaskDict` e `_ObservableTaskDict`
# (Sprint 24, Lote B2). Garante que mutações simultâneas vindas de:
# - Background tasks atualizando progresso em paralelo
# - Endpoints HTTP fazendo `active_tasks[task_id] = ...`
# - Pollings do frontend consultando estado
# não corrompam o dict interno nem causem persistência incompleta no SQLite.
# RLock permite re-entrada (mesma thread chamando _persist em chain).
_state_lock = threading.RLock()


class _ObservableTaskDict(dict):
    """Dict que dispara persistência sempre que .update(...) ou setitem é chamado."""

    def __init__(self, initial: dict, task_id: str):
        super().__init__(initial or {})
        self._task_id = task_id

    def update(self, *args, **kwargs):  # type: ignore[override]
        with _state_lock:
            super().update(*args, **kwargs)
            _PersistentTaskDict._persist(self._task_id, self)

    def __setitem__(self, key, value):
        with _state_lock:
            super().__setitem__(key, value)
            _PersistentTaskDict._persist(self._task_id, self)


class _PersistentTaskDict(dict):
    """Dict de tasks que espelha cada mutação no SQLite (tabela `background_tasks`).

    Permite ao GET /api/status/{task_id} consultar o banco quando a task
    foi descartada da memória (reinício do servidor ou após TTL).

    Thread-safety (Sprint 24): mutações protegidas por `_state_lock` global.
    """

    def __setitem__(self, key, value):
        with _state_lock:
            super().__setitem__(key, value)
            if not isinstance(value, _ObservableTaskDict):
                wrapped = _ObservableTaskDict(value, key)
                super().__setitem__(key, wrapped)
                self._persist(key, wrapped)
            else:
                self._persist(key, value)

    @staticmethod
    def _persist(task_id: str, task: dict) -> None:
        try:
            from backend.database import SessionLocal, BackgroundTask
            db = SessionLocal()
            try:
                existing = db.query(BackgroundTask).filter(BackgroundTask.task_id == task_id).first()
                result_json = ""
                result_val = task.get("result")
                if result_val is not None:
                    try:
                        # M-15: allow_nan=False rejeita NaN/Infinity (JSON inválido
                        # para parsers estritos como o do frontend); cai no envelope.
                        result_json = json.dumps(
                            result_val, ensure_ascii=False, default=str, allow_nan=False
                        )
                    except (TypeError, ValueError) as ser_err:
                        # M-15: antes gravava `str(result_val)` cru — texto não-JSON
                        # que quebrava quem fazia json.loads(result_json). Agora grava
                        # um envelope JSON VÁLIDO descrevendo a falha + uma amostra do
                        # repr, e loga em vez de engolir o erro em silêncio.
                        logger.warning(
                            f"_persist: result da task {task_id} não serializável "
                            f"({ser_err}); gravando envelope de erro."
                        )
                        try:
                            result_json = json.dumps(
                                {
                                    "_serialization_error": str(ser_err),
                                    "repr": str(result_val)[:2000],
                                },
                                ensure_ascii=False,
                            )
                        except Exception:  # nosec B110 - último recurso: envelope mínimo garantido
                            result_json = json.dumps({"_serialization_error": "unserializable"})
                if existing:
                    existing.status = task.get("status", "pending")
                    existing.progress = int(task.get("progress") or 0)
                    existing.message = task.get("message", "") or ""
                    existing.result_json = result_json
                    existing.error = task.get("error", "") or ""
                else:
                    db.add(BackgroundTask(
                        task_id=task_id,
                        status=task.get("status", "pending"),
                        progress=int(task.get("progress") or 0),
                        message=task.get("message", "") or "",
                        result_json=result_json,
                        error=task.get("error", "") or "",
                    ))
                db.commit()
            finally:
                db.close()
        except Exception as e:
            logger.warning(f"Falha ao persistir background_task {task_id}: {e}")


# ====================================================================
# Sprint 25.1: deduplicação de tasks por URL/path
# Evita que o usuário dispare 2 vezes a mesma análise por engano.
#
# Etapa 3 (app-core#7 / xcut-contracts#7 / data-routers#4 / reversa-router#6):
# o ALVO fica num campo PRÓPRIO da entrada da task — `target` (normalizado) e
# `target_kinds` (que trabalho a task faz sobre ele: "analyze", "reversa"...) —
# gravado JUNTO com a task (router / `require_idempotent`) e mantido pelos
# runners (merge em `app._iniciar_task`). Antes o dedup procurava a URL como
# SUBSTRING do `message`: os runners reescrevem o message em milissegundos (sem a
# URL) e o dedup deixava passar duplicatas durante toda a execução; e o texto
# livre casava alvos alheios ('.../tool' em '.../tool-extra', o projeto 'IA' em
# 'Iniciando...', 'Reversa' em toda mensagem da Reversa).
# ====================================================================

def normalizar_alvo(alvo: str | None) -> str:
    """Chave canônica de dedup de um alvo (URL, caminho local ou nome de projeto).

    `https://github.com/Acme/Repo`, `.../acme/repo/`, `.../acme/repo.git` e
    `http://www.github.com/acme/repo` são o MESMO repo; `.../acme/repo-extra` não.
    Caminhos Windows: separador e caixa normalizados (FS case-insensitive).
    """
    s = str(alvo or "").strip().lower().replace("\\", "/")
    if s.startswith("http://"):
        s = "https://" + s[len("http://"):]
    if s.startswith("https://www."):
        s = "https://" + s[len("https://www."):]
    s = s.rstrip("/")
    if s.endswith(".git"):
        s = s[:-len(".git")].rstrip("/")
    return s


def campos_de_alvo(alvo: str | None, *tipos: str) -> dict:
    """Campos de dedup para gravar na entrada da task (`active_tasks[tid]`).

    `tipos`: o trabalho que a task faz sobre o alvo — ex.: ("analyze",) para a
    análise rápida, ("analyze", "reversa") quando ela também roda o pipeline.
    """
    return {"target": normalizar_alvo(alvo), "target_kinds": [t for t in tipos if t]}


def registrar_alvo(task_id: str, alvo: str | None, *tipos: str) -> bool:
    """Grava o alvo numa task JÁ criada (ex.: pelo endpoint decorado com
    `require_idempotent`). Retorna False se a task não existe mais."""
    info = active_tasks.get(task_id)
    if not isinstance(info, dict):
        return False
    info.update(campos_de_alvo(alvo, *tipos))
    return True


def find_active_task_for(url_or_path: str, task_kind: str = "") -> str | None:
    """Procura uma task ativa (running/pending) para o MESMO alvo.

    Compara o alvo normalizado (`normalizar_alvo`) com o campo `target` que a task
    recebeu ao ser criada (`campos_de_alvo` / `registrar_alvo`) — nunca o texto
    livre de `message`, que os runners reescrevem a cada fase.

    Args:
        url_or_path: identificador do alvo (URL, caminho local ou nome de projeto)
        task_kind: opcional — só casa tasks que fazem ESSE trabalho sobre o alvo
                   (`target_kinds`, ex.: "analyze", "reversa"). Vazio = qualquer.

    Busca no dict em memória, a fonte de verdade das tasks vivas (no boot, as que
    estavam 'running' no banco viram 'interrupted'). Lê uma cópia de `items()`
    sem `_state_lock`: a leitura não pode ficar enfileirada atrás das gravações
    no SQLite feitas sob o lock (mesmo motivo da Sprint 41.I em /api/tasks/active).
    """
    alvo = normalizar_alvo(url_or_path)
    if not alvo:
        return None
    try:
        for tid, info in list(active_tasks.items()):
            if not isinstance(info, dict):
                continue
            if info.get("status") not in ("running", "pending"):
                continue
            if info.get("target") != alvo:
                continue
            if task_kind and task_kind not in (info.get("target_kinds") or ()):
                continue
            return tid
    except Exception as e:
        logger.debug(f"find_active_task_for falhou: {e}")
    return None


def find_active_task_by_kind(kind: str) -> str | None:
    """Procura uma task ativa (running/pending) do mesmo `kind`.

    Sprint 41.C: para endpoints que NÃO operam sobre um target específico
    (ex: `/api/check_updates` varre todo o histórico), a chave de dedup é
    o "tipo da operação" — só pode existir UMA task daquele tipo ativa por
    vez. Sem isso, duplo-click ou polling do frontend disparava 2 instâncias
    de `check_updates_runner` competindo pelo `_llm_lock` por horas.

    Args:
        kind: rótulo do tipo da task (ex: "check_updates", "update_all",
              "scan_projects", "process_roadmaps", "proactive_search").
              Tasks marcam seu próprio `kind` em `active_tasks[id]["kind"]`.

    Retorna `task_id` da task em andamento daquele tipo, ou None.
    """
    if not kind:
        return None
    # Busca primeiro no dict in-memory (mais rápido + sempre atualizado)
    try:
        with _state_lock:
            for tid, info in list(active_tasks.items()):
                if not isinstance(info, dict):
                    continue
                if info.get("kind") != kind:
                    continue
                if info.get("status") in ("running", "pending"):
                    return tid
    except Exception as e:
        logger.debug(f"find_active_task_by_kind (memória) falhou: {e}")
    return None


# ====================================================================
# Singletons globais — compartilhados por TODOS os routers
# ====================================================================

# Dict de tasks ativas em background. Cada chave é um task_id (uuid)
# e o valor é um _ObservableTaskDict que persiste no SQLite a cada mutação.
active_tasks: Dict[str, Any] = _PersistentTaskDict()

# task_id -> timestamp UTC em que a task foi consultada após completar/erro.
# Tasks finalizadas vivem na memória por _COMPLETED_TTL_SECONDS para tolerar
# polling concorrente do frontend (script_v4.js faz loop de 800 ms).
_completed_task_seen_at: Dict[str, datetime.datetime] = {}

# data-routers#15: trava PRÓPRIA do dict acima. GET /api/status roda em threads do
# threadpool: a varredura do TTL iterava o dict enquanto outra requisição inseria a
# 1ª leitura de uma task ('dictionary changed size during iteration' → HTTP 500).
# Não é o `_state_lock`: esse fica preso durante as gravações no SQLite, e o polling
# não pode enfileirar atrás delas. Nunca é mantida durante I/O.
_completed_task_lock = threading.Lock()
