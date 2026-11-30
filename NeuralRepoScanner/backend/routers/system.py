"""Router: controle do ciclo de vida do servidor (Sprint 41).

Endpoints para o usuário desligar/reiniciar o servidor diretamente da UI,
sem precisar abrir terminal nem matar processo manualmente. Casos de uso:

- **Fim de sessão:** desligar para liberar VRAM do Ollama (modelo 32B carregado).
- **Recarregar config:** reiniciar para reler `.env` sem perder o estado SQLite.
- **Modo air-gapped real:** botão de panic switch sem deixar LLM rodando ocioso.

Cuidados de segurança:
- Endpoints **POST** (não GET) — evita prefetch acidental de browser/extensão.
- O CORS (Sprint 22, app.py) NÃO protege estes endpoints: ele só esconde a
  resposta de outra origem, e um POST "simples" (sem preflight) chega ao handler
  mesmo assim. A proteção contra páginas de outra origem é `_exigir_mesma_origem`
  (Origin/Sec-Fetch-Site — achado services-misc#5).
- Antes de encerrar, tentamos descarregar o modelo Ollama via `keep_alive=0`
  para liberar VRAM imediatamente (em vez de esperar 1h do OLLAMA_KEEP_ALIVE).
- Encerramento via SIGINT no próprio processo (`_pedir_sigint`: `os.kill` no
  POSIX, `signal.raise_signal` no Windows) em thread separada com delay de 1s —
  dá tempo da resposta HTTP voltar pro frontend antes do servidor cair — e
  `os._exit` se o shutdown gracioso não terminar em `_EXIT_GRACE_S`.

Não implementado intencionalmente:
- Auth por token. O sistema é air-gapped 100% local; superfície de ataque
  para este endpoint é a mesma que para qualquer outro: o usuário no
  próprio host.
"""
from __future__ import annotations

import logging
import os
import signal
import subprocess  # nosec B404 - dispara .bat local sem shell=True quando possível
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import requests
from fastapi import APIRouter, Depends, HTTPException, Query, Request

from backend.config import APP_PORT, OLLAMA_REMOTO_URL, OLLAMA_LOCAL_URL, MODELO_ANALISE
# M-1: require_admin centralizado em services/auth.py (reusado por reversa/analyze).
# Re-export para compatibilidade com testes que patcham backend.routers.system.require_admin.
from backend.services.auth import require_admin, _LOOPBACK_HOSTS  # noqa: F401

logger = logging.getLogger(__name__)
router = APIRouter(tags=["system"])


def _unload_ollama_model() -> dict:
    """Descarrega o modelo da VRAM Ollama setando `keep_alive=0` (Sprint 41).

    Sem isto, o modelo permanece em VRAM até OLLAMA_KEEP_ALIVE expirar
    (default 1h). Ao encerrar/reiniciar o servidor, faz sentido liberar
    a memória imediatamente — especialmente em modelos 32B.

    Retorna sumário do que foi tentado. Falhas são silenciosas (log apenas)
    — não bloqueiam o shutdown.
    """
    result = {"attempted": [], "ok": [], "failed": []}
    model = (MODELO_ANALISE or "").split(",")[0].strip()
    if not model:
        return result
    for host in (OLLAMA_REMOTO_URL, OLLAMA_LOCAL_URL):
        if not host:
            continue
        result["attempted"].append(host)
        try:
            # Ping rápido pra não esperar timeout em host offline
            ping = requests.get(f"{host}/api/tags", timeout=(1, 2))
            if ping.status_code != 200:
                result["failed"].append({"host": host, "reason": f"ping {ping.status_code}"})
                continue
            # `keep_alive=0` no /api/generate descarrega o modelo imediatamente
            requests.post(
                f"{host}/api/generate",
                json={
                    "model": model,
                    "prompt": "",
                    "stream": False,
                    "keep_alive": 0,
                    "options": {"num_predict": 0},
                },
                timeout=(2, 5),
            )
            result["ok"].append(host)
            logger.info(f"[system] Modelo {model} descarregado de {host}")
        except Exception as e:
            result["failed"].append({"host": host, "reason": str(e)})
            logger.debug(f"[system] Falha ao descarregar {host}: {e}")
    return result


# Prazo para o shutdown gracioso do uvicorn terminar o processo. Passou disso (ex.: uma
# task em background segurando a conexão com force=true), o fallback `os._exit` encerra.
_EXIT_GRACE_S = 10.0


def _pedir_sigint() -> None:
    """Entrega SIGINT ao PRÓPRIO processo — o mesmo pedido de encerramento de um Ctrl+C.

    Windows: `os.kill(pid, SIGINT)` NÃO é um Ctrl+C — para qualquer sinal fora de
    CTRL_C_EVENT/CTRL_BREAK_EVENT ele chama `TerminateProcess(pid, 2)` e mata na hora
    (exit code 2, sem o shutdown do uvicorn, sem atexit; achado services-misc#17).
    `signal.raise_signal` chama o handler de SIGINT registrado — o do uvicorn, que roda
    na thread principal e faz o shutdown gracioso. (CTRL_C_EVENT não serve: vai para o
    grupo de processos do console inteiro, inclusive o cmd do iniciar_servidor.bat.)
    POSIX: `os.kill` já entrega o sinal de verdade.
    """
    if sys.platform == "win32":
        signal.raise_signal(signal.SIGINT)
    else:
        os.kill(os.getpid(), signal.SIGINT)


def _encerrar_processo(delay_s: float, exit_code: int = 0, grace_s: float = _EXIT_GRACE_S) -> None:
    """Corpo da thread de `_schedule_exit`: espera, pede o shutdown gracioso e, se o
    processo ainda estiver vivo depois de `grace_s`, encerra com `os._exit`.

    Se o shutdown gracioso terminar, esta thread (daemon) morre junto com o processo
    e o fallback nunca roda. Antes o fallback só rodava se `os.kill` levantasse — o que
    nunca acontece — e no Windows o `os.kill` já era um kill seco."""
    time.sleep(delay_s)
    try:
        _pedir_sigint()
    except Exception as e:  # noqa: BLE001 — encerrar é obrigatório
        logger.warning(f"[system] SIGINT falhou ({e}); usando os._exit")
        time.sleep(0.5)
        os._exit(exit_code)  # noqa: SLF001
        return
    time.sleep(grace_s)
    logger.warning(f"[system] shutdown gracioso não terminou em {grace_s:.0f}s; usando os._exit")
    os._exit(exit_code)  # noqa: SLF001


def _schedule_exit(delay_s: float = 1.0, exit_code: int = 0) -> None:
    """Agenda o encerramento do processo após `delay_s` segundos.

    O delay é fundamental: garante que a resposta HTTP volte para o frontend
    ANTES do uvicorn cair. Sem isso, o navegador receberia "connection reset"
    e o usuário ficaria sem feedback.

    Pede SIGINT (`_pedir_sigint`) em vez de `sys.exit()` para que o handler de
    shutdown do uvicorn rode normalmente (libera porta, lifespan, etc.) — também
    no Windows, onde `os.kill(SIGINT)` era um TerminateProcess seco. Se o
    shutdown gracioso não encerrar o processo em `_EXIT_GRACE_S`, `os._exit`.
    """
    threading.Thread(target=_encerrar_processo, args=(delay_s, exit_code),
                     daemon=True).start()


def _spawn_restart_script() -> dict:
    """Dispara o script de reinício em processo destacado.

    No Windows usa `reiniciar_servidor.bat` que aguarda o processo atual
    cair e relança via `iniciar_servidor.bat`. Em outros SOs, simplesmente
    refaz `python -m uvicorn backend.app:app ...` em subprocess detachado.
    """
    project_root = Path(__file__).resolve().parent.parent.parent  # …/NeuralRepoScanner
    info: dict = {"platform": sys.platform, "script": None, "pid": None}

    if sys.platform == "win32":
        bat = project_root / "reiniciar_servidor.bat"
        if not bat.exists():
            info["error"] = f"reiniciar_servidor.bat não encontrado em {bat}"
            return info
        info["script"] = str(bat)
        # DETACHED_PROCESS=0x00000008 + CREATE_NEW_PROCESS_GROUP=0x00000200
        # garante que o subprocess sobreviva ao encerramento do uvicorn atual.
        # `shell=False` (lista de args) — bandit-safe.
        try:
            DETACHED = 0x00000008 | 0x00000200
            proc = subprocess.Popen(  # nosec B603 B607 - args fixos no Windows, cmd.exe sempre em PATH
                ["cmd.exe", "/c", "start", "", str(bat)],
                creationflags=DETACHED,
                close_fds=True,
                cwd=str(project_root),
            )
            info["pid"] = proc.pid
        except Exception as e:
            info["error"] = f"falha ao disparar bat: {e}"
    else:
        # POSIX: subprocess detached via setsid
        try:
            proc = subprocess.Popen(  # nosec B603 - args fixos, sem input do usuario
                [sys.executable, "-m", "uvicorn", "backend.app:app",
                 "--host", "127.0.0.1", "--port", str(APP_PORT)],
                cwd=str(project_root),
                start_new_session=True,
                close_fds=True,
            )
            info["script"] = "uvicorn (detached)"
            info["pid"] = proc.pid
        except Exception as e:
            info["error"] = f"falha ao disparar uvicorn detached: {e}"
    return info


def _count_active_tasks() -> int:
    """Conta tasks running/pending lendo do SQLite (sem _state_lock — padrão
    Sprint 41.I). Usado pela guarda R3 de shutdown/restart para não matar um
    batch em andamento silenciosamente."""
    from backend.database import SessionLocal, BackgroundTask
    try:
        db = SessionLocal()
        try:
            return (
                db.query(BackgroundTask)
                .filter(BackgroundTask.status.in_(["running", "pending"]))
                .count()
            )
        finally:
            db.close()
    except Exception as e:
        logger.debug(f"_count_active_tasks falhou: {e}")
        return 0


# ---------------------------------------------------------------------------
# M-1: `require_admin` e `_LOOPBACK_HOSTS` migraram para backend/services/auth.py
# (importados no topo deste módulo). São reusados por reversa/analyze nos
# endpoints de efeito pesado. O re-export preserva os patches dos testes que
# referenciam `backend.routers.system.require_admin`.
# ---------------------------------------------------------------------------

# `Sec-Fetch-Site` aceito: a própria origem (o frontend servido por este servidor)
# ou ação direta do usuário ("none"). "same-site" NÃO: outra porta do localhost
# é o mesmo "site" para o navegador, mas é outro app.
_SEC_FETCH_SITE_OK = {"same-origin", "none"}


def _exigir_mesma_origem(request: Request) -> None:
    """Anti-CSRF de /api/system/shutdown e /restart (achado services-misc#5).

    `require_admin` só confere que o cliente é loopback — e o navegador do PRÓPRIO
    usuário é loopback. Sem esta checagem, qualquer página aberta nele (outro site,
    ou outra porta do localhost) desligava/reiniciava o servidor com um POST
    "simples" (`fetch(url, {method: 'POST', mode: 'no-cors'})`): não há preflight,
    o CORS só esconde a resposta e o efeito acontece (com `force=true`, matando até
    um batch em andamento).

    Regra (a mesma do `CrossOriginProtection` do Go 1.25):
    - `Sec-Fetch-Site` presente (Chrome/Edge/Firefox/Safari atuais): só passa
      `same-origin` ou `none`.
    - Sem `Sec-Fetch-Site` (navegador antigo): o `Origin`, se vier, tem de ser o
      próprio servidor (mesmo host:porta do header Host). `Origin: null` (iframe
      sandbox, file://) é recusado.
    - Sem nenhum dos dois não é navegador (curl, scripts, TestClient): não há CSRF
      possível e valem só as camadas de `require_admin`.

    O frontend chama `fetch('/api/system/...', {method: 'POST'})` na própria origem,
    então o navegador manda `Sec-Fetch-Site: same-origin` e ele continua funcionando.
    """
    site = (request.headers.get("sec-fetch-site") or "").strip().lower()
    if site:
        if site in _SEC_FETCH_SITE_OK:
            return
        motivo = f"Sec-Fetch-Site={site}"
    else:
        origem = request.headers.get("origin")
        if origem is None:
            return
        try:
            host_origem = urlsplit(origem.strip()).netloc.lower()
        except ValueError:  # Origin malformado → trata como outra origem
            host_origem = ""
        host = (request.headers.get("host") or "").strip().lower()
        if host and host_origem == host:
            return
        motivo = f"Origin={origem[:100]}"
    logger.warning(f"[system] {request.url.path} recusado: requisição de outra origem ({motivo})")
    raise HTTPException(
        status_code=403,
        detail=("Requisição de outra origem recusada (proteção CSRF): desligar/reiniciar "
                "só pela interface do próprio servidor."),
    )


@router.post("/api/system/shutdown")
def system_shutdown(unload_llm: bool = True, force: bool = Query(False),
                    _admin: None = Depends(require_admin),
                    _origem: None = Depends(_exigir_mesma_origem)) -> dict:
    """Encerra o servidor de forma graciosa.

    Args:
        unload_llm: se True (default), descarrega o modelo Ollama antes
            de encerrar — libera VRAM imediatamente em vez de aguardar
            OLLAMA_KEEP_ALIVE.
        force: R3 (robustez batch) — se False (default) e houver task
            running/pending, recusa com HTTP 409 para não matar um batch de N
            repos por um clique/chamada acidental. Reenvie com `?force=true`.

    Retorna o resumo da ação **antes** do encerramento real (que acontece
    1s depois, dando tempo da resposta HTTP voltar ao cliente).
    """
    logger.info("[system] /api/system/shutdown recebido")
    if not force:
        active = _count_active_tasks()
        if active > 0:
            raise HTTPException(
                status_code=409,
                detail={
                    "message": (
                        f"Há {active} tarefa(s) em andamento. Encerrar agora "
                        f"perde o progresso não salvo. Confirme para forçar."
                    ),
                    "active_tasks": active,
                    "hint": "Reenvie com ?force=true para encerrar mesmo assim.",
                },
            )
    unload_info = _unload_ollama_model() if unload_llm else {"skipped": True}
    _schedule_exit(delay_s=1.0)
    return {
        "status": "ok",
        "action": "shutdown",
        "message": "Servidor será encerrado em 1 segundo. Para reabrir, execute iniciar_servidor.bat.",
        "unload_llm": unload_info,
    }


@router.post("/api/system/restart")
def system_restart(unload_llm: bool = True, force: bool = Query(False),
                   _admin: None = Depends(require_admin),
                   _origem: None = Depends(_exigir_mesma_origem)) -> dict:
    """Reinicia o servidor.

    Etapas:
    1. (opcional) Descarrega modelo Ollama
    2. Dispara `reiniciar_servidor.bat` em processo detached
    3. Agenda encerramento do processo atual em 1s — SÓ se o passo 2 deu certo; se o
       script não disparou, responde 500 e o servidor continua no ar.

    O `.bat` aguarda a porta APP_PORT liberar antes de relançar o uvicorn,
    evitando race com `iniciar_servidor.bat` que valida porta no início.

    R3 (robustez batch): mesma guarda do shutdown — recusa com 409 se houver
    task ativa, salvo `force=true`.
    """
    logger.info("[system] /api/system/restart recebido")
    if not force:
        active = _count_active_tasks()
        if active > 0:
            raise HTTPException(
                status_code=409,
                detail={
                    "message": (
                        f"Há {active} tarefa(s) em andamento. Reiniciar agora "
                        f"interrompe o progresso. Confirme para forçar."
                    ),
                    "active_tasks": active,
                    "hint": "Reenvie com ?force=true para reiniciar mesmo assim.",
                },
            )
    unload_info = _unload_ollama_model() if unload_llm else {"skipped": True}
    spawn_info = _spawn_restart_script()
    if spawn_info.get("error"):
        # Sem o script de reinício disparado, nada traria o servidor de volta: NÃO
        # encerra (antes encerrava e ainda respondia "ok" — achado services-misc#16).
        logger.error(f"[system] restart abortado: {spawn_info['error']}")
        raise HTTPException(
            status_code=500,
            detail={
                "message": ("Não foi possível disparar o script de reinício "
                            f"({spawn_info['error']}). O servidor continua no ar; "
                            "reinicie manualmente com iniciar_servidor.bat."),
                "spawn": spawn_info,
                "unload_llm": unload_info,
            },
        )
    _schedule_exit(delay_s=1.0)
    return {
        "status": "ok",
        "action": "restart",
        "message": "Servidor reiniciando. Aguarde 5-10 segundos e atualize a página.",
        "unload_llm": unload_info,
        "spawn": spawn_info,
    }


@router.get("/api/system/ping")
def system_ping() -> dict:
    """Health-check leve usado pelo frontend para detectar quando o servidor
    voltou após um restart. Retorna sempre 200 com timestamp do servidor.
    """
    # "app" permite ao NeuralLauncher.vbs confirmar que quem responde na porta é
    # de fato o NeuralRepo Scanner (antes aceitava QUALQUER servidor na porta).
    return {"status": "alive", "app": "NeuralRepo Scanner", "timestamp": time.time(), "pid": os.getpid()}


@router.get("/api/tasks/active")
def tasks_active() -> dict:
    """Sprint 41.D + 41.I — lista as tasks running/pending agora.

    Sprint 41.I: lê do SQLite em vez do `active_tasks` in-memory para
    EVITAR o `_state_lock` global. O `_PersistentTaskDict` (state.py:155)
    faz SQLite I/O dentro do `_state_lock` a cada update — quando há várias
    tasks ativas escrevendo progress, o endpoint ficava enfileirado
    indefinidamente. Lendo direto do banco quebramos essa dependência.

    Trade-off: dados podem ser ~1s "atrasados" em relação ao in-memory
    (latência da última escrita no SQLite). Para badge UI isso é OK.

    Retorna:
    - `running`/`pending`: arrays de tasks com task_id, kind, progress, message
    - `running_count`/`pending_count`: contadores
    - `llm_locks`: snapshot das filas dos `_provider_locks` (Sprint 41.F)
    - `timestamp`: para o frontend detectar atraso de dados

    O frontend usa isso para badge + diagnóstico rápido quando há dúvida
    se a UI travou ou se há fila legítima.
    """
    from backend.database import SessionLocal, BackgroundTask

    running: list[dict] = []
    pending: list[dict] = []
    now = time.time()

    db = SessionLocal()
    try:
        rows = (
            db.query(BackgroundTask)
            .filter(BackgroundTask.status.in_(["running", "pending"]))
            .order_by(BackgroundTask.updated_at.desc())
            .limit(50)
            .all()
        )
        for t in rows:
            # `kind` não está na tabela (campo só em active_tasks in-memory).
            # Heurística simples baseada na mensagem para o frontend mostrar algo útil.
            msg = (t.message or "")
            kind = "unknown"
            ml = msg.lower()
            if "verificando" in ml and "/" in ml:
                kind = "check_updates"
            elif "repo " in ml and "/" in ml:
                kind = "update_all"
            elif "reversa" in ml:
                kind = "reversa"
            elif "varredura" in ml or "scan" in ml:
                kind = "scan"
            elif "roadmap" in ml:
                kind = "process_roadmaps"
            elif "sugest" in ml or "push" in ml:
                kind = "push_suggestions"
            elif "iniciando análise" in ml or "estrutura github" in ml:
                kind = "analyze"

            entry = {
                "task_id": t.task_id,
                "status": t.status,
                "kind": kind,
                "progress": t.progress or 0,
                "message": msg[:200],
                "llm_info": None,  # não persistido na tabela
            }
            if t.status == "running":
                running.append(entry)
            else:
                pending.append(entry)
    finally:
        db.close()

    # Snapshot das filas dos locks por provider (Sprint 41.F).
    # Best-effort — Semaphore._value pode não ser confiável em todas as
    # versões do Python, mas funciona em CPython 3.12.
    llm_locks: dict = {}
    # Capacidades fixas dos provider locks (espelham llm_analyzer._provider_locks).
    # threading.Semaphore puro NÃO expõe `_initial_value` (só BoundedSemaphore),
    # por isso derivamos total_slots deste mapa em vez de ler `_initial_value`.
    _PROVIDER_CAPACITY = {
        "ollama": 1, "lmstudio": 1, "nvidia": 8,
        "openrouter": 8, "xai": 4, "openai": 4, "google": 4,
    }
    try:
        from backend.llm_analyzer import _provider_locks
        for name, lock in _provider_locks.items():
            if hasattr(lock, "_value"):
                free = lock._value
                total = _PROVIDER_CAPACITY.get(name, free)
                llm_locks[name] = {
                    "free_slots": free,
                    "total_slots": total,
                    "busy": free < total,
                }
    except Exception as e:
        logger.debug(f"tasks_active: falha ao snapshot _provider_locks: {e}")

    return {
        "running": running,
        "pending": pending,
        "running_count": len(running),
        "pending_count": len(pending),
        "llm_locks": llm_locks,
        "llm_lock_busy": any(info.get("busy") for info in llm_locks.values()),
        "timestamp": now,
    }
