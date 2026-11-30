"""Testes de regressão — robustez do batch de análise (analyze_file_runner).

Cobrem as 4 correções R1-R4 da auditoria do batch de 61 repos:
- R1: _call_llm_with_fallback bloqueia (retorna erro) quando prompt excede o
      contexto do modelo, em vez de só logar warning e travar o worker.
- R2: analyze_file_runner aplica timeout wall-clock por repo (ThreadPoolExecutor).
- R3: /api/system/shutdown e /restart recusam com 409 se há task ativa, salvo force.
- R4: analyze_file_runner seta current_task_id e checa is_cancelled no loop.

Contexto: um batch travava em "0/61" quando o 1º repo (AppFlowy, enorme) prendia
o único worker do Ollama indefinidamente (read-timeout do stream nunca dispara).
"""
from __future__ import annotations

from unittest.mock import patch, MagicMock

import pytest
from fastapi.testclient import TestClient


# ===========================================================
# R1 — guard de contexto bloqueante
# ===========================================================

def test_r1_prompt_que_excede_contexto_retorna_erro_sem_chamar_provider():
    """Quando o prompt excede o limite do modelo, _call_llm_with_fallback deve
    retornar {success: False, context_overflow: True} ANTES de adquirir o lock
    ou chamar qualquer provider."""
    from backend import llm_analyzer

    # check_context_size reporta estouro (total > limit)
    fake_check = {
        "warning": "excede",
        "limit": 8000,
        "estimated_input_tokens": 50000,
        "reserved_output_tokens": 1536,
    }
    # get_provider é importado DENTRO da função (from backend.llm_providers import
    # get_provider), então patchamos no módulo de origem.
    with patch.object(llm_analyzer, "check_context_size", return_value=fake_check), \
         patch("backend.llm_providers.get_provider") as mock_get:
        result = llm_analyzer._call_llm_with_fallback("prompt gigante", mode="json")

    assert result["success"] is False
    assert result.get("context_overflow") is True
    # Nenhum provider deve ter sido chamado (curto-circuito antes do lock)
    mock_get.assert_not_called()


def test_r1_prompt_dentro_do_limite_nao_bloqueia():
    """Prompt que cabe no contexto NÃO deve ser bloqueado pelo guard R1."""
    from backend import llm_analyzer

    fake_check = {
        "warning": None,
        "limit": 8000,
        "estimated_input_tokens": 100,
        "reserved_output_tokens": 1536,
    }
    fake_provider = MagicMock()
    fake_provider.is_configured.return_value = True
    fake_provider.call_json.return_value = {"success": True, "provider": "ollama",
                                            "data": {"ok": 1}, "model": "m"}
    with patch.object(llm_analyzer, "check_context_size", return_value=fake_check), \
         patch.object(llm_analyzer, "_resolve_provider_chain", return_value=["ollama"]), \
         patch("backend.llm_providers.get_provider", return_value=fake_provider):
        result = llm_analyzer._call_llm_with_fallback("prompt pequeno", mode="json")

    assert result["success"] is True
    assert "context_overflow" not in result


def test_r1_margem_de_seguranca_nao_bloqueia():
    """Acima da margem de segurança mas DENTRO do limite → só warning, não bloqueia.

    (total <= limit; o guard R1 só barra quando total > limit.)
    """
    from backend import llm_analyzer

    fake_check = {
        "warning": "acima da margem",
        "limit": 8000,
        "estimated_input_tokens": 7000,  # 7000+1536=8536 > 8000? não: ajustamos
        "reserved_output_tokens": 500,   # total 7500 <= 8000 → não bloqueia
    }
    fake_provider = MagicMock()
    fake_provider.is_configured.return_value = True
    fake_provider.call_json.return_value = {"success": True, "provider": "ollama",
                                            "data": {}, "model": "m"}
    with patch.object(llm_analyzer, "check_context_size", return_value=fake_check), \
         patch.object(llm_analyzer, "_resolve_provider_chain", return_value=["ollama"]), \
         patch("backend.llm_providers.get_provider", return_value=fake_provider):
        result = llm_analyzer._call_llm_with_fallback("prompt", mode="json")

    assert result["success"] is True


# ===========================================================
# R3 — guarda no shutdown/restart
# ===========================================================

@pytest.fixture(scope="module")
def client():
    from backend.app import app
    return TestClient(app)


def test_r3_shutdown_recusa_com_task_ativa(client):
    """POST /api/system/shutdown sem force → 409 quando há task ativa."""
    import backend.routers.system as sysmod
    with patch.object(sysmod, "_count_active_tasks", return_value=3), \
         patch.object(sysmod, "_schedule_exit") as mock_exit:
        r = client.post("/api/system/shutdown")
    assert r.status_code == 409
    body = r.json()
    detail = body.get("detail", {})
    assert detail.get("active_tasks") == 3
    # O processo NÃO pode ter sido agendado para sair
    mock_exit.assert_not_called()


def test_r3_shutdown_forcado_passa_mesmo_com_task(client):
    """force=true encerra mesmo com task ativa."""
    import backend.routers.system as sysmod
    with patch.object(sysmod, "_count_active_tasks", return_value=5), \
         patch.object(sysmod, "_unload_ollama_model", return_value={"skipped": True}), \
         patch.object(sysmod, "_schedule_exit") as mock_exit:
        r = client.post("/api/system/shutdown?force=true")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"  # system_shutdown real retorna status="ok"
    mock_exit.assert_called_once()


def test_r3_shutdown_sem_task_passa(client):
    """Sem task ativa, shutdown normal funciona sem precisar de force."""
    import backend.routers.system as sysmod
    with patch.object(sysmod, "_count_active_tasks", return_value=0), \
         patch.object(sysmod, "_unload_ollama_model", return_value={"skipped": True}), \
         patch.object(sysmod, "_schedule_exit") as mock_exit:
        r = client.post("/api/system/shutdown")
    assert r.status_code == 200
    mock_exit.assert_called_once()


def test_r3_restart_recusa_com_task_ativa(client):
    """POST /api/system/restart sem force → 409 quando há task ativa."""
    import backend.routers.system as sysmod
    with patch.object(sysmod, "_count_active_tasks", return_value=2), \
         patch.object(sysmod, "_schedule_exit") as mock_exit:
        r = client.post("/api/system/restart")
    assert r.status_code == 409
    mock_exit.assert_not_called()


def test_r3_restart_forcado_passa(client):
    import backend.routers.system as sysmod
    with patch.object(sysmod, "_count_active_tasks", return_value=2), \
         patch.object(sysmod, "_unload_ollama_model", return_value={"skipped": True}), \
         patch.object(sysmod, "_spawn_restart_script", return_value={"skipped": True}), \
         patch.object(sysmod, "_schedule_exit") as mock_exit:
        r = client.post("/api/system/restart?force=true")
    assert r.status_code == 200
    mock_exit.assert_called_once()


# ===========================================================
# R2 + R4 — timeout por repo + cancelamento (via runner real)
# ===========================================================

def test_r4_runner_aborta_quando_cancelado_durante_o_loop():
    """analyze_file_runner deve checar is_cancelled no topo do loop e abortar
    com status cancelled, sem analisar nenhum repo.

    Modela o cenário REAL: o runner inicia normalmente (status running) e o
    usuário cancela via DELETE /api/status DURANTE a execução. Simulamos isso
    fazendo is_cancelled retornar True quando o loop o consulta — o runner
    deve então parar antes de buscar detalhes/analisar qualquer repo.

    (O runner importa is_cancelled localmente de backend.state, então o patch
    precisa ser em backend.state.is_cancelled.)
    """
    from backend import app as app_module
    from backend.state import active_tasks

    tid = "t-robustez-cancel"
    active_tasks[tid] = {
        "status": "running", "progress": 0, "cancelled": False,
        "message": "x", "result": None, "error": None,
    }
    try:
        with patch.object(app_module, "read_local_context", return_value={}), \
             patch("backend.state.is_cancelled", return_value=True), \
             patch.object(app_module, "get_repo_details") as mock_details, \
             patch.object(app_module, "analyze_repository") as mock_analyze:
            app_module.analyze_file_runner(
                tid, "lista.txt",
                ["https://github.com/o/r1", "https://github.com/o/r2"],
                [],
            )
        # Cancelado no topo do loop → nunca buscou detalhes nem analisou
        mock_details.assert_not_called()
        mock_analyze.assert_not_called()
        assert active_tasks[tid]["status"] == "cancelled"
    finally:
        active_tasks.pop(tid, None)
        _clean_db_task(tid)


def test_r2_timeout_por_repo_marca_erro_e_continua():
    """Se a análise de um repo estoura REPO_ANALYSIS_TIMEOUT_S, o repo é marcado
    como erro e o batch continua para o próximo (não trava o lote)."""
    from backend import app as app_module
    from backend.state import active_tasks
    import concurrent.futures

    tid = "t-robustez-timeout"
    active_tasks[tid] = {
        "status": "running", "progress": 0,
        "message": "x", "result": None, "error": None, "repos": {},
    }

    # Reduz o timeout para o teste não esperar 600s. REPO_ANALYSIS_TIMEOUT_S é
    # importado DENTRO de analyze_file_runner (from backend.config import ...),
    # então patchamos em backend.config — o import lê o valor no momento da chamada.
    import time as _t
    import backend.config as _cfg

    def _lento(*a, **k):
        _t.sleep(5)  # maior que o timeout de teste
        return {"data": {}}

    try:
        with patch.object(app_module, "read_local_context", return_value={}), \
             patch.object(_cfg, "REPO_ANALYSIS_TIMEOUT_S", 0.5), \
             patch.object(app_module, "get_repo_details", return_value={"nome": "r1"}), \
             patch.object(app_module, "analyze_repository", side_effect=_lento):
            app_module.analyze_file_runner(
                tid, "lista.txt", ["https://github.com/o/r1"], [],
            )
        # O repo deve ter virado erro de timeout, não travado
        repos = active_tasks[tid].get("repos", {})
        st = repos.get("https://github.com/o/r1", {})
        assert st.get("status") == "error"
        assert "imeout" in (st.get("error") or "")
    finally:
        active_tasks.pop(tid, None)
        _clean_db_task(tid)


def _clean_db_task(tid: str) -> None:
    """Remove resíduo da task do SQLite (a persistência é síncrona)."""
    try:
        from backend.database import SessionLocal, BackgroundTask
        db = SessionLocal()
        db.query(BackgroundTask).filter(BackgroundTask.task_id == tid).delete()
        db.commit()
        db.close()
    except Exception:
        pass
