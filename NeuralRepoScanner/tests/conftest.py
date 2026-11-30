"""Configuração global pytest (Sprint 24, Lote E2).

Resolve o gargalo do `test_local_surveyor` (6m42s) — cada `TestClient(app)`
disparava o lifespan que executava `_run_startup_scan()` em thread daemon
varrendo `D:\\Projetos` real (centenas de arquivos), tornando a suite lenta
em máquinas com I/O carregado.

Aqui mockamos `_run_startup_scan` para no-op antes que qualquer teste
importe `backend.app`, mantendo os testes funcionalmente equivalentes mas
muito mais rápidos.

Sprint 40.2:
  - desabilita `LLM_WARMUP_ON_STARTUP` durante testes (warmup HTTP real ao
    Ollama em rajada com 100+ TestClient(app) saturava a rede)
  - 3 fixtures `autouse` extras: reset de circuit breakers, cache de
    health e telemetria — isolamento de estado para `pytest-randomly`
"""
from __future__ import annotations

import os
import sys

# Sprint 40.2: o warmup HTTP real dispara para cada TestClient(app) e pode
# saturar a rede em suíte cheia. Forçamos `false` antes de qualquer import
# de `backend.app` para que o `lifespan` veja o env var atualizado.
os.environ.setdefault("LLM_WARMUP_ON_STARTUP", "false")
os.environ.setdefault("STARTUP_SCAN_ENABLED", "false")

import pytest


@pytest.fixture(autouse=True, scope="session")
def _disable_startup_scan():
    """Substitui `_run_startup_scan` por no-op para acelerar a suite.

    A função real varre `PROJECTS_PATH` (D:\\Projetos), faz dezenas de
    chamadas HTTP para GitHub/Ollama, e pode demorar minutos. Em ambiente
    de teste isolado, queremos só validar que o app sobe — não rodar a
    varredura real.

    `autouse=True` + `scope="session"` garante que isso aconteça uma vez
    no início e cubra todos os testes.
    """
    # Importa o módulo (sem disparar lifespan ainda — só carga do arquivo)
    import backend.app as app_module

    # Substitui o runner por no-op idempotente
    original = getattr(app_module, "_run_startup_scan", None)

    def _noop_startup_scan():
        # Marca a task de startup como concluída sem fazer trabalho real
        try:
            from backend.state import active_tasks, STARTUP_TASK_ID
            active_tasks[STARTUP_TASK_ID] = {
                "status": "completed",
                "progress": 100,
                "message": "Startup scan desabilitado em ambiente de teste.",
                "result": {"test_mode": True},
                "error": None,
            }
        except Exception:
            pass

    app_module._run_startup_scan = _noop_startup_scan

    yield

    # Restaura no teardown (não estritamente necessário, mas mantém higiene)
    if original is not None:
        app_module._run_startup_scan = original


# ---------------------------------------------------------------------
# Sprint 40.2 — isolamento de estado dos providers LLM
# ---------------------------------------------------------------------
@pytest.fixture(autouse=True)
def _reset_llm_provider_circuit_state():
    """Garante que cada teste comece com circuit breakers fechados.

    O dict `_PROVIDERS` em `backend.llm_providers` é singleton (criado
    no import do módulo). Quando um teste muda `_unavailable_until` ou
    `_consecutive_fatal` em uma instância, esse estado vaza para o
    teste seguinte.

    `pytest-randomly` tornou esse acoplamento visível:
    `test_chain_com_circuit_aberto_economiza_tempo` falhava com ordem
    aleatória porque algum teste anterior deixava o circuit OpenRouter
    com `_consecutive_fatal>0`, contaminando a instância singleton.

    Esta fixture reseta antes E depois — defesa em profundidade.
    """
    try:
        from backend.llm_providers import _PROVIDERS
    except ImportError:
        yield
        return

    def _reset():
        for prov in _PROVIDERS.values():
            if hasattr(prov, "_unavailable_until"):
                prov._unavailable_until = 0.0
            if hasattr(prov, "_consecutive_fatal"):
                prov._consecutive_fatal = 0
            if hasattr(prov, "_last_circuit_reason"):
                prov._last_circuit_reason = ""

    _reset()
    yield
    _reset()


@pytest.fixture(autouse=True)
def _resetar_locks_de_provider():
    """Instala semáforos NOVOS em `_provider_locks` antes de cada teste.

    Os semáforos em `backend.llm_analyzer._provider_locks` são singletons
    criados no import do módulo (Ollama=Semaphore(1), NVIDIA=Semaphore(8),
    etc.). Alguns testes adquirem esses semáforos dentro de threads daemon
    com `join(timeout=...)` (ex.: `test_sprint40_perf_startup`). Sob a carga
    da suíte completa a thread pode ser abandonada no meio de um par
    `acquire()`/`release()` e atravessar a fronteira entre testes, deixando o
    contador desbalanceado: ora preso em 0 (o `release` nunca acontece), ora
    acima do valor inicial (o `release` chega atrasado, já no teste seguinte).

    Esse vazamento tornava `test_sprint41_robustness.py` dependente da ordem:
    `test_lock_ollama_e_serial`,
    `test_acquire_llm_lock_or_fail_com_provider_especifico` e
    `test_acquire_llm_lock_or_fail_default_e_ollama` falhavam no run completo
    mas passavam em isolamento.

    Consertar o MESMO objeto (drenar e repor) não basta: a thread atrasada
    ainda o referencia e o seu `release` tardio voltaria a corromper o
    contador. Por isso recriamos o dicionário com semáforos NOVOS a cada
    teste. A thread atrasada guarda a referência ao objeto ANTIGO (capturado
    quando chamou `acquire`), então a liberação tardia cai no semáforo
    descartado, nunca no que o teste atual observa. Reatribuímos também o
    alias retrocompat `_llm_lock` para manter tudo coerente — todos os
    consumidores (produção em `routers/system.py` e os próprios testes) leem
    `_provider_locks`/`_llm_lock` no momento da chamada, nunca no import.
    """
    try:
        from backend import llm_analyzer
    except ImportError:
        yield
        return

    import threading

    # Espelha os valores definidos em `_provider_locks` (backend/llm_analyzer.py).
    valores_iniciais = {
        "ollama": 1, "lmstudio": 1, "nvidia": 8,
        "openrouter": 8, "xai": 4, "openai": 4, "google": 4,
    }
    novos = {nome: threading.Semaphore(n) for nome, n in valores_iniciais.items()}
    llm_analyzer._provider_locks = novos
    llm_analyzer._llm_lock = novos["ollama"]  # mantém o alias retrocompat coerente

    yield


@pytest.fixture(autouse=True)
def _clear_llm_health_cache():
    """Limpa o cache de `get_llm_health` (Sprint 40.2).

    Sem isso, testes que mockam OLLAMA_*_URL podem ver resultado cached
    do teste anterior, gerando flaky em ordem aleatória.
    """
    try:
        from backend import llm_analyzer
        llm_analyzer._health_cache.clear()
        llm_analyzer._health_cache.update({"value": None, "at": 0.0})
    except Exception:
        pass
    yield


@pytest.fixture(autouse=True)
def _limpa_hosts_sem_resposta():
    """Zera a memória de hosts Ollama sem resposta (30 s) entre testes.

    Sem isto, um teste que simula um host mudo deixaria o host marcado e o teste
    seguinte o veria fora do plano de tentativas.
    """
    try:
        from backend import hosts_sem_resposta
        hosts_sem_resposta.reset_for_tests()
    except Exception:
        pass
    yield


@pytest.fixture(autouse=True)
def _clear_llm_usage_stats():
    """Limpa `llm_usage_stats` antes de cada teste.

    Sprint 39.4 já tratava isso pontualmente no teste do snapshot; aqui
    elevamos para autouse — qualquer teste que inspecione contadores ou
    `last_at` recebe um estado virgem.
    """
    try:
        from backend.state import llm_usage_stats
        llm_usage_stats.clear()
    except Exception:
        pass
    yield


@pytest.fixture(autouse=True)
def _reset_current_task_id():
    """Reseta o ContextVar `current_task_id` antes e depois de cada teste.

    Os runners (`analyze_task_runner`, `analyze_file_runner`) fazem
    `current_task_id.set(task_id)` SEM reset. Em produção isso é inofensivo
    (cada task roda em sua própria thread via copy_context), mas em testes
    tudo roda na mesma thread — então um teste que chama um runner direto
    DEIXA o ContextVar "sujo", contaminando testes seguintes que assumem
    `current_task_id.get() is None` (ex: test_sprint29_telemetry). Esta
    fixture garante isolamento determinístico sob pytest-randomly.
    """
    try:
        from backend.state import current_task_id
        current_task_id.set(None)
    except Exception:
        pass
    yield
    try:
        from backend.state import current_task_id
        current_task_id.set(None)
    except Exception:
        pass


@pytest.fixture(autouse=True)
def _isola_env_ferramentas_js(monkeypatch):
    """Hermeticidade (Sprint 57): remove `WAKARU_BIN` do ambiente de teste.

    O `.env` do desenvolvedor aponta o `wakaru.exe` real; sem isolar, `load_dotenv`
    o injeta em `os.environ` e o wakaru fica "disponível" nos testes de roteamento
    Electron que esperam o caminho webcrack/extração — quebrando-os. Testes que
    QUEREM o wakaru o ativam explicitamente (setenv/monkeypatch de is_available).
    Também garante que o modo 'código recuperado' (contextvar de safe_extract)
    começa DESLIGADO em cada teste (evita vazamento entre testes)."""
    monkeypatch.delenv("WAKARU_BIN", raising=False)
    try:
        import backend.unpackers.safe_extract as se
        tok = se.set_recovered_code_mode(False)
    except ImportError:
        tok = None
        se = None
    yield
    if se is not None and tok is not None:
        se.reset_recovered_code_mode(tok)


@pytest.fixture(autouse=True)
def _isola_artefatos_reversa(tmp_path_factory):
    """Impede QUALQUER teste de gravar no `_reversa_sdd` / `_workspaces` / state de
    PRODUÇÃO: redireciona os 3 defaults do orquestrador para um tmp e reseta o
    singleton default, restaurando tudo no teardown.

    Bug (2026-06-11): `test_endpoint_scan_local_aceita_path` executava o
    BackgroundTask real do `scan_local` com o orquestrador DEFAULT (cujo
    `sdd_base` = `_reversa_sdd` de produção), deixando uma pasta-lixo por run (uma
    por `--basetemp`: `pytest-NNNN`, `audit_*`, `nr_*`, `wf_*`...). Em vez de
    corrigir teste por teste, fechamos a CLASSE inteira aqui: o orquestrador
    default e qualquer `ReversaOrchestrator()` SEM paths explícitos passam a
    escrever no tmp. Testes que já constroem `ReversaOrchestrator(sdd_base=...)`
    não são afetados (já isolados).
    """
    try:
        import backend.reversa_orchestrator as ro
    except ImportError:
        yield
        return

    base = tmp_path_factory.mktemp("reversa_artefatos")
    sdd, ws, st = base / "sdd", base / "ws", base / "state"
    for d in (sdd, ws, st):
        d.mkdir(parents=True, exist_ok=True)

    old = (
        ro._SDD_BASE, ro._WORKSPACE_BASE, ro._STATE_BASE,
        getattr(ro, "_DEFAULT_ORCHESTRATOR", None),
    )
    ro._SDD_BASE, ro._WORKSPACE_BASE, ro._STATE_BASE = sdd, ws, st
    ro._DEFAULT_ORCHESTRATOR = None  # força recriação do singleton com os paths de tmp
    yield
    ro._SDD_BASE, ro._WORKSPACE_BASE, ro._STATE_BASE, ro._DEFAULT_ORCHESTRATOR = old
