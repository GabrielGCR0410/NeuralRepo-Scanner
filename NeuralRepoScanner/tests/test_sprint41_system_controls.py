"""Sprint 41 — controles de sistema (shutdown / restart) via UI.

Endpoints testados:
- POST /api/system/shutdown
- POST /api/system/restart
- GET  /api/system/ping

Estratégia TDD: mockamos `_schedule_exit` e `_spawn_restart_script` em
ALTO nível, validando o contrato HTTP (status, payload, side-effects
solicitados) sem realmente derrubar o processo de teste. O `unload_ollama`
também é mockado para não chamar HTTP contra Ollama real.
"""
from __future__ import annotations

from unittest.mock import patch, MagicMock

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def client():
    from backend.app import app
    return TestClient(app)


# ===========================================================
# /api/system/ping — health check sem efeitos colaterais
# ===========================================================

def test_ping_retorna_alive(client):
    """`/api/system/ping` deve responder 200 com timestamp e pid."""
    r = client.get("/api/system/ping")
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == "alive"
    assert isinstance(data["timestamp"], (int, float))
    assert isinstance(data["pid"], int) and data["pid"] > 0


def test_ping_pode_ser_chamado_repetidamente(client):
    """Polling do botão de reiniciar bate em /ping repetidamente — não deve
    ter side effect (sem cache, sem lock, sem estado)."""
    for _ in range(5):
        r = client.get("/api/system/ping")
        assert r.status_code == 200


# ===========================================================
# /api/system/shutdown — descarrega LLM + agenda exit
# ===========================================================

def test_shutdown_agenda_exit_e_descarrega_llm(client):
    """Endpoint deve:
    1. Retornar 200 com `action=shutdown`
    2. Tentar descarregar o modelo Ollama (`_unload_ollama_model`)
    3. Agendar exit (`_schedule_exit`) sem derrubar o processo de teste
    """
    # R3 (robustez batch): a guarda de shutdown recusa com 409 se houver task
    # ativa. Este teste valida o caminho normal (sem batch), então mockamos
    # _count_active_tasks=0 para não depender de resíduo de outros testes na suíte.
    with patch("backend.routers.system._count_active_tasks", return_value=0), \
         patch("backend.routers.system._unload_ollama_model",
               return_value={"attempted": ["http://x"], "ok": ["http://x"], "failed": []}) as mock_unload, \
         patch("backend.routers.system._schedule_exit") as mock_exit:
        r = client.post("/api/system/shutdown")

    assert r.status_code == 200
    data = r.json()
    assert data["status"] == "ok"
    assert data["action"] == "shutdown"
    assert "encerrado" in data["message"].lower()
    # Descarregamento foi tentado
    mock_unload.assert_called_once()
    # Exit foi agendado (com delay >0 para resposta HTTP voltar primeiro)
    mock_exit.assert_called_once()
    delay_arg = mock_exit.call_args.kwargs.get("delay_s") or mock_exit.call_args.args[0]
    assert delay_arg >= 0.5, "Delay precisa ser >= 0.5s para a resposta HTTP voltar"


def test_shutdown_unload_llm_false_pula_descarregamento(client):
    """Quando `unload_llm=false`, _unload_ollama_model NÃO deve ser chamado."""
    with patch("backend.routers.system._count_active_tasks", return_value=0), \
         patch("backend.routers.system._unload_ollama_model") as mock_unload, \
         patch("backend.routers.system._schedule_exit"):
        r = client.post("/api/system/shutdown?unload_llm=false")

    assert r.status_code == 200
    mock_unload.assert_not_called()
    assert r.json()["unload_llm"] == {"skipped": True}


# ===========================================================
# /api/system/restart — descarrega LLM + dispara script + exit
# ===========================================================

def test_restart_dispara_script_e_agenda_exit(client):
    """Endpoint deve:
    1. Retornar 200 com `action=restart`
    2. Descarregar Ollama
    3. Disparar `_spawn_restart_script` (sem realmente rodar o bat)
    4. Agendar exit
    """
    with patch("backend.routers.system._count_active_tasks", return_value=0), \
         patch("backend.routers.system._unload_ollama_model",
               return_value={"attempted": [], "ok": [], "failed": []}) as mock_unload, \
         patch("backend.routers.system._spawn_restart_script",
               return_value={"platform": "win32", "script": "x.bat", "pid": 1234}) as mock_spawn, \
         patch("backend.routers.system._schedule_exit") as mock_exit:
        r = client.post("/api/system/restart")

    assert r.status_code == 200
    data = r.json()
    assert data["status"] == "ok"
    assert data["action"] == "restart"
    assert data["spawn"]["pid"] == 1234
    mock_unload.assert_called_once()
    mock_spawn.assert_called_once()
    mock_exit.assert_called_once()


# ===========================================================
# Helpers internos
# ===========================================================

def test_unload_ollama_silencia_hosts_offline():
    """`_unload_ollama_model` não deve propagar exceção quando Ollama está offline."""
    from backend.routers.system import _unload_ollama_model

    def fake_get(*args, **kwargs):
        raise ConnectionError("offline")

    with patch("backend.routers.system.requests.get", side_effect=fake_get):
        result = _unload_ollama_model()

    # Nada explodiu, e `failed` registra os hosts tentados
    assert "attempted" in result
    assert "failed" in result
    assert len(result["failed"]) >= 1


def test_unload_ollama_sem_modelo_configurado_retorna_vazio():
    """Quando MODELO_ANALISE é vazio, helper retorna sem fazer HTTP."""
    from backend.routers import system as sysmod

    with patch.object(sysmod, "MODELO_ANALISE", ""), \
         patch.object(sysmod.requests, "get") as mock_get, \
         patch.object(sysmod.requests, "post") as mock_post:
        result = sysmod._unload_ollama_model()

    assert result["attempted"] == []
    mock_get.assert_not_called()
    mock_post.assert_not_called()


def test_unload_ollama_envia_keep_alive_zero():
    """Para realmente descarregar, payload precisa de `keep_alive=0`."""
    from backend.routers.system import _unload_ollama_model

    captured = {}

    def fake_get(url, *args, **kwargs):
        m = MagicMock()
        m.status_code = 200
        m.json.return_value = {"models": []}
        return m

    def fake_post(url, json=None, **kwargs):
        captured["url"] = url
        captured["payload"] = json or {}
        m = MagicMock()
        m.status_code = 200
        return m

    with patch("backend.routers.system.requests.get", side_effect=fake_get), \
         patch("backend.routers.system.requests.post", side_effect=fake_post):
        _unload_ollama_model()

    assert captured.get("payload", {}).get("keep_alive") == 0
    assert "generate" in captured.get("url", "")


def test_spawn_restart_script_retorna_info_estruturada():
    """`_spawn_restart_script` deve retornar dict com platform/script/pid
    OU info de erro — nunca levantar exceção (errors caem em `info["error"]`)."""
    from backend.routers.system import _spawn_restart_script

    # Mocka o Popen para não disparar processo real
    with patch("backend.routers.system.subprocess.Popen") as mock_popen, \
         patch.object(__import__("backend.routers.system", fromlist=["Path"]).Path,
                      "exists", return_value=True):
        mock_popen.return_value = MagicMock(pid=9999)
        info = _spawn_restart_script()

    assert "platform" in info
    # No win32 deve ter pid; em outro SO, também
    if info.get("script") is not None:
        assert "pid" in info


# ===========================================================
# Integração com app — o router está registrado
# ===========================================================

def test_router_system_esta_no_app():
    """Sprint 41: garante que app.py inclui o router de system."""
    from backend.app import app
    paths = {r.path for r in app.routes if hasattr(r, "path")}
    assert "/api/system/shutdown" in paths
    assert "/api/system/restart" in paths
    assert "/api/system/ping" in paths
