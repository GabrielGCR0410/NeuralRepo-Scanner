"""M-25 (#3c LOW) — cabeçalhos de segurança também na resposta HTTP 500.

O middleware `_security_headers` (BaseHTTPMiddleware) injeta os headers no caminho
normal, mas a resposta 500 do `@app.exception_handler(Exception)` é formada pelo
ServerErrorMiddleware, que roda FORA do `_security_headers`. Sem a correção, o 500
saía SEM X-Content-Type-Options/X-Frame-Options/Referrer-Policy/CSP.

A correção extraiu `_apply_security_headers(resp)` (mesmos valores/CSP) e o chamou
TANTO no middleware QUANTO no handler global antes de retornar o JSONResponse(500).

Estratégia: TestClient(raise_server_exceptions=False) — necessário porque, com o
default True, o TestClient re-levanta a exceção (após o handler já ter formado a
resposta), impedindo inspecionar o 500 que um cliente HTTP real receberia.
Air-gapped: o runner é mockado; a exceção é forçada via monkeypatch, sem rede.
"""
from __future__ import annotations

from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def nonraise_client():
    from backend.app import app
    return TestClient(app, raise_server_exceptions=False)


def test_resposta_500_carrega_headers_de_seguranca(nonraise_client):
    """Exceção não-tratada => 500, e a resposta 500 deve trazer os 4 headers de
    segurança (antes do fix, saíam ausentes porque o handler global roda fora do
    middleware `_security_headers`)."""
    with patch("backend.app.analyze_task_runner"), \
         patch("backend.routers.analyze.find_active_task_for",
               side_effect=RuntimeError("boom-nao-tratado")):
        r = nonraise_client.post("/api/analyze", json={"url": "https://github.com/x/y"})

    assert r.status_code == 500
    # Corpo intocado (não pode divergir do contrato M-14).
    body = r.json()
    assert body.get("detail") == "Erro interno"
    assert "error_id" in body

    # Headers de segurança presentes mesmo no 500.
    assert r.headers.get("X-Content-Type-Options") == "nosniff"
    assert r.headers.get("X-Frame-Options") == "DENY"
    assert r.headers.get("Referrer-Policy") == "no-referrer"
    csp = r.headers.get("Content-Security-Policy")
    assert csp and "default-src 'self'" in csp


def test_csp_do_500_e_identica_a_do_caminho_normal(nonraise_client):
    """A CSP do 500 deve ser EXATAMENTE a mesma do caminho 200 (mesmo valor, sem
    divergir) — ambos derivam do helper compartilhado `_apply_security_headers`."""
    # CSP no caminho normal (200).
    ok = nonraise_client.get("/api/system/ping")
    assert ok.status_code == 200
    csp_ok = ok.headers.get("Content-Security-Policy")

    # CSP no caminho 500.
    with patch("backend.app.analyze_task_runner"), \
         patch("backend.routers.analyze.find_active_task_for",
               side_effect=RuntimeError("boom-nao-tratado")):
        err = nonraise_client.post("/api/analyze", json={"url": "https://github.com/x/y"})
    assert err.status_code == 500
    csp_err = err.headers.get("Content-Security-Policy")

    assert csp_ok is not None
    assert csp_err == csp_ok
