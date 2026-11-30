"""Conftest da suíte TDD da RAIZ do projeto (fora de `NeuralRepoScanner/`).

O código de produção continua em `NeuralRepoScanner/`; só a suíte do
registro TDD vive aqui. Este arquivo é o que torna isso possível:

1. **Import path** — insere a pasta da v1 em `sys.path` para que `import backend.*`
   funcione com o pytest rodando a partir da raiz. Feito no import do conftest,
   ou seja, ANTES da coleta dos testes.
2. **Ambiente de teste** — desliga o warmup do LLM e o startup scan ANTES de
   qualquer import de `backend.app` (senão o `lifespan` dispara HTTP real).
3. **Isolamento** — replica as fixtures `autouse` que a suíte da v1 já tinha, em
   especial a que impede QUALQUER teste de escrever no `_reversa_sdd`/
   `_workspaces` de PRODUÇÃO. Sem isso, rodar daqui poluiria os artefatos reais.

Nada aqui depende do diretório de trabalho: `backend/config.py` resolve o `.env`
e `backend/database.py` resolve o `repos.db` por `__file__`, não por CWD.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

# --------------------------------------------------------------------
# 1. Import path da v1
# --------------------------------------------------------------------
V1_DIR = Path(__file__).resolve().parent.parent / "NeuralRepoScanner"
if not V1_DIR.is_dir():  # pragma: no cover - falha de layout do projeto
    raise RuntimeError(f"pasta da v1 não encontrada: {V1_DIR}")
if str(V1_DIR) not in sys.path:
    sys.path.insert(0, str(V1_DIR))

# --------------------------------------------------------------------
# 2. Ambiente HERMÉTICO — antes de qualquer import de backend
# --------------------------------------------------------------------
# Sem `.env` real (nada de chaves de provider/warmup/startup scan) e com banco,
# artefatos, índices e log de custo num diretório temporário: o registro TDD
# nunca grava nos dados de produção. Mesmo módulo usado pela suíte da v1.
import hermetic_test_env  # noqa: E402

hermetic_test_env.ativar()

import pytest  # noqa: E402 — precisa vir depois do ajuste de sys.path/env


# --------------------------------------------------------------------
# 3. Fixtures de isolamento (espelham `NeuralRepoScanner/tests/conftest.py`)
# --------------------------------------------------------------------

@pytest.fixture(autouse=True, scope="session")
def _disable_startup_scan():
    """No-op no `_run_startup_scan` — a varredura real percorre `PROJECTS_PATH`."""
    import backend.app as app_module

    original = getattr(app_module, "_run_startup_scan", None)

    def _noop():
        try:
            from backend.state import STARTUP_TASK_ID, active_tasks
            active_tasks[STARTUP_TASK_ID] = {
                "status": "completed", "progress": 100,
                "message": "Startup scan desabilitado em ambiente de teste.",
                "result": {"test_mode": True}, "error": None,
            }
        except Exception:
            pass

    app_module._run_startup_scan = _noop
    yield
    if original is not None:
        app_module._run_startup_scan = original


@pytest.fixture(autouse=True)
def _isola_artefatos_reversa(tmp_path_factory):
    """Redireciona `_SDD_BASE`/`_WORKSPACE_BASE`/`_STATE_BASE` para um tmp.

    Trava de segurança mais importante daqui: sem ela, qualquer teste que use o
    orquestrador DEFAULT (endpoints `/status`, `/uninstall`, `/reset`, `/chat`,
    `/rename`) gravaria dentro do `_reversa_sdd` de produção.
    """
    import backend.reversa_orchestrator as ro

    base = tmp_path_factory.mktemp("reversa_artefatos")
    sdd, ws, st = base / "sdd", base / "ws", base / "state"
    for d in (sdd, ws, st):
        d.mkdir(parents=True, exist_ok=True)

    anterior = (ro._SDD_BASE, ro._WORKSPACE_BASE, ro._STATE_BASE,
                getattr(ro, "_DEFAULT_ORCHESTRATOR", None))
    ro._SDD_BASE, ro._WORKSPACE_BASE, ro._STATE_BASE = sdd, ws, st
    ro._DEFAULT_ORCHESTRATOR = None  # força recriação do singleton com os paths de tmp
    yield
    (ro._SDD_BASE, ro._WORKSPACE_BASE, ro._STATE_BASE, ro._DEFAULT_ORCHESTRATOR) = anterior


@pytest.fixture(autouse=True)
def _reset_llm_provider_circuit_state():
    """Circuit breakers fechados no início e no fim de cada teste (singletons)."""
    try:
        from backend.llm_providers import _ALL_PROVIDERS as _PROVS
    except ImportError:  # pragma: no cover
        yield
        return

    def _reset():
        for prov in _PROVS.values():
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
def _clear_llm_caches():
    """Zera cache de health e telemetria de uso do LLM entre testes."""
    try:
        from backend import llm_analyzer
        llm_analyzer._health_cache.clear()
        llm_analyzer._health_cache.update({"value": None, "at": 0.0})
        llm_analyzer._models_cache.clear()
    except Exception:
        pass
    try:
        from backend.state import llm_usage_stats
        llm_usage_stats.clear()
    except Exception:
        pass
    yield


@pytest.fixture(autouse=True)
def _reset_current_task_id():
    """Limpa o ContextVar `current_task_id` (runners o deixam sujo)."""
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
