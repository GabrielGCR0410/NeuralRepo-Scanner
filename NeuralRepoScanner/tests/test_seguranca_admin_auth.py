"""Regressao de seguranca — Fix 4: auth dos endpoints destrutivos de sistema.

Origem: auditoria de seguranca. /api/system/shutdown e /api/system/restart
matavam/reiniciavam o processo SEM nenhuma autenticacao — 1 POST derrubava o
servico se a porta 8003 fosse exposta (ex.: tailnet).

Correcao (backend/routers/system.py): dependency `require_admin` com duas camadas:
  1. Loopback-only por padrao (so 127.0.0.1/::1); ADMIN_ALLOW_REMOTE=true libera.
  2. Token opcional: se ADMIN_TOKEN setado, exige header X-Admin-Token
     (comparacao constant-time).

Os testes cobrem a dependency isolada (logica) e a integracao via TestClient
(garantindo que o uso local single-user — sem token — continua funcionando).
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import backend.config
from backend.routers import system


def _req(host, path="/api/system/shutdown"):
    """Request sintetico minimo (so o que require_admin acessa)."""
    return SimpleNamespace(
        client=SimpleNamespace(host=host),
        url=SimpleNamespace(path=path),
    )


# ===========================================================================
# Camada 1 — loopback-only
# ===========================================================================
class TestLoopback:
    def test_loopback_sem_token_passa(self, monkeypatch):
        monkeypatch.setattr(backend.config, "ADMIN_TOKEN", "")
        monkeypatch.setattr(backend.config, "ADMIN_ALLOW_REMOTE", False)
        # 127.0.0.1 e local -> nao levanta
        assert system.require_admin(_req("127.0.0.1"), x_admin_token=None) is None

    def test_host_remoto_bloqueado_por_padrao(self, monkeypatch):
        monkeypatch.setattr(backend.config, "ADMIN_TOKEN", "")
        monkeypatch.setattr(backend.config, "ADMIN_ALLOW_REMOTE", False)
        with pytest.raises(HTTPException) as ei:
            system.require_admin(_req("100.90.12.34"), x_admin_token=None)
        assert ei.value.status_code == 403

    def test_host_remoto_liberado_com_allow_remote(self, monkeypatch):
        monkeypatch.setattr(backend.config, "ADMIN_TOKEN", "")
        monkeypatch.setattr(backend.config, "ADMIN_ALLOW_REMOTE", True)
        # com ADMIN_ALLOW_REMOTE=true, host remoto passa (sem token configurado)
        assert system.require_admin(_req("100.90.12.34"), x_admin_token=None) is None


# ===========================================================================
# Camada 2 — token opcional
# ===========================================================================
class TestToken:
    def test_token_setado_sem_header_401(self, monkeypatch):
        monkeypatch.setattr(backend.config, "ADMIN_TOKEN", "segredo-forte")
        monkeypatch.setattr(backend.config, "ADMIN_ALLOW_REMOTE", False)
        with pytest.raises(HTTPException) as ei:
            system.require_admin(_req("127.0.0.1"), x_admin_token=None)
        assert ei.value.status_code == 401

    def test_token_setado_header_errado_401(self, monkeypatch):
        monkeypatch.setattr(backend.config, "ADMIN_TOKEN", "segredo-forte")
        monkeypatch.setattr(backend.config, "ADMIN_ALLOW_REMOTE", False)
        with pytest.raises(HTTPException) as ei:
            system.require_admin(_req("127.0.0.1"), x_admin_token="errado")
        assert ei.value.status_code == 401

    def test_token_setado_header_certo_passa(self, monkeypatch):
        monkeypatch.setattr(backend.config, "ADMIN_TOKEN", "segredo-forte")
        monkeypatch.setattr(backend.config, "ADMIN_ALLOW_REMOTE", False)
        assert system.require_admin(_req("127.0.0.1"), x_admin_token="segredo-forte") is None


# ===========================================================================
# Integracao via TestClient — uso local (sem token) continua funcionando
# ===========================================================================
@pytest.fixture
def client():
    from backend.app import app
    return TestClient(app)


@pytest.fixture(autouse=True)
def _zero_active_tasks():
    with patch("backend.routers.system._count_active_tasks", return_value=0):
        yield


class TestIntegracao:
    def test_shutdown_local_sem_token_continua_ok(self, client, monkeypatch):
        """Default (sem ADMIN_TOKEN) + host testclient (loopback) -> 200."""
        monkeypatch.setattr(backend.config, "ADMIN_TOKEN", "")
        monkeypatch.setattr(backend.config, "ADMIN_ALLOW_REMOTE", False)
        with patch("backend.routers.system._unload_ollama_model", return_value={}), \
             patch("backend.routers.system.threading.Thread"):
            r = client.post("/api/system/shutdown")
        assert r.status_code == 200
        assert r.json()["status"] == "ok"
        assert r.json()["action"] == "shutdown"

    def test_shutdown_com_token_exige_header(self, client, monkeypatch):
        """Com ADMIN_TOKEN setado, POST sem header -> 401."""
        monkeypatch.setattr(backend.config, "ADMIN_TOKEN", "segredo-forte")
        monkeypatch.setattr(backend.config, "ADMIN_ALLOW_REMOTE", False)
        with patch("backend.routers.system._unload_ollama_model", return_value={}), \
             patch("backend.routers.system.threading.Thread"):
            r = client.post("/api/system/shutdown")
        assert r.status_code == 401

    def test_shutdown_com_token_e_header_correto_ok(self, client, monkeypatch):
        monkeypatch.setattr(backend.config, "ADMIN_TOKEN", "segredo-forte")
        monkeypatch.setattr(backend.config, "ADMIN_ALLOW_REMOTE", False)
        with patch("backend.routers.system._unload_ollama_model", return_value={}), \
             patch("backend.routers.system.threading.Thread"):
            r = client.post("/api/system/shutdown",
                            headers={"X-Admin-Token": "segredo-forte"})
        assert r.status_code == 200

    def test_restart_com_token_exige_header(self, client, monkeypatch):
        monkeypatch.setattr(backend.config, "ADMIN_TOKEN", "segredo-forte")
        monkeypatch.setattr(backend.config, "ADMIN_ALLOW_REMOTE", False)
        with patch("backend.routers.system.threading.Thread"):
            r = client.post("/api/system/restart")
        assert r.status_code == 401


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
