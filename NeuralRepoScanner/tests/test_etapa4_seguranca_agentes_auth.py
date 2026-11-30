"""Etapa 4 (security#12) — X-Admin-Token/ADMIN_TOKEN com caractere não-ASCII.

BUG: `require_admin` passava as duas str direto a `secrets.compare_digest`, que
levanta TypeError quando qualquer lado tem caractere não-ASCII. Um header com
byte >= 0x80 (o Starlette decodifica em latin-1) dava 500 em vez de 401, e um
ADMIN_TOKEN acentuado (plausível em PT-BR: 'senha-ção') derrubava TODO endpoint
admin com 500 — até com o token correto.

FIX: a comparação constant-time é feita em BYTES: o token esperado em UTF-8
contra os bytes crus do header (latin-1 desfaz a decodificação do Starlette) e
contra o header em UTF-8 (cliente que mandou o token em latin-1 / chamada
direta). Divergência = 401; nunca 500. Continua fail-closed.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import backend.config
from backend.services import auth

TOKEN_ACENTUADO = "senha-ção"


@pytest.fixture(autouse=True)
def _so_loopback(monkeypatch):
    monkeypatch.setattr(backend.config, "ADMIN_ALLOW_REMOTE", False)


@pytest.fixture
def client():
    from backend.app import app
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def shutdown_dublado():
    with patch("backend.routers.system._count_active_tasks", return_value=0), \
         patch("backend.routers.system._unload_ollama_model", return_value={}), \
         patch("backend.routers.system.threading.Thread") as thread:
        yield thread


def _shutdown(client, token_bytes):
    headers = {} if token_bytes is None else {"X-Admin-Token": token_bytes}
    return client.post("/api/system/shutdown?force=true", headers=headers)


@pytest.mark.parametrize("token_no_fio", [
    "sécret".encode("latin-1"),
    "sécret".encode("utf-8"),
    b"\xff\xfe",
])
def test_header_nao_ascii_com_token_ascii_da_401(client, shutdown_dublado, monkeypatch, token_no_fio):
    monkeypatch.setattr(backend.config, "ADMIN_TOKEN", "s3cret")
    r = _shutdown(client, token_no_fio)
    assert r.status_code == 401, r.text
    shutdown_dublado.assert_not_called()


@pytest.mark.parametrize("token_no_fio,esperado", [
    (TOKEN_ACENTUADO.encode("utf-8"), 200),
    (TOKEN_ACENTUADO.encode("latin-1"), 200),
    (b"errado", 401),
    ("senha-cao".encode("ascii"), 401),
    (None, 401),
])
def test_admin_token_acentuado_funciona(client, shutdown_dublado, monkeypatch, token_no_fio, esperado):
    monkeypatch.setattr(backend.config, "ADMIN_TOKEN", TOKEN_ACENTUADO)
    r = _shutdown(client, token_no_fio)
    assert r.status_code == esperado, r.text
    assert shutdown_dublado.called is (esperado == 200)


def test_token_ascii_continua_exigido(client, shutdown_dublado, monkeypatch):
    monkeypatch.setattr(backend.config, "ADMIN_TOKEN", "s3cret")
    assert _shutdown(client, b"s3cret").status_code == 200
    assert _shutdown(client, b"s3creT").status_code == 401
    assert _shutdown(client, None).status_code == 401


def test_chamada_direta_com_str_nao_latin1_nao_levanta_typeerror(monkeypatch):
    monkeypatch.setattr(backend.config, "ADMIN_TOKEN", TOKEN_ACENTUADO)
    req = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"),
                          url=SimpleNamespace(path="/api/system/shutdown"), headers={})
    assert auth.require_admin(req, x_admin_token=TOKEN_ACENTUADO) is None
    with pytest.raises(HTTPException) as exc:
        auth.require_admin(req, x_admin_token="senha-ć☃")  # fora do latin-1
    assert exc.value.status_code == 401
