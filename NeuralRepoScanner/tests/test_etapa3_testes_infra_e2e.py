"""Etapa 3 (agente testes_infra) — tests-infra#5: o E2E Playwright precisa conseguir FALHAR.

`test_e2e_search.test_search` coletava os erros de DOM (sem <title>, sem
#tabBtnHistory/#tabBtnSkills) e terminava em `return 1` — valor que o pytest
ignora (e, sendo o teste async, nem gera PytestReturnNotNoneWarning). Só falhava
com exceção não tratada do Playwright; um build sem as abas passava.

Regressão: o teste roda num Chromium headless contra uma página local SEM esses
elementos e tem de levantar AssertionError listando cada um.

Hermético: página servida em 127.0.0.1 com porta efêmera, screenshots no tmp.
Pula se Playwright/Chromium não estiverem instalados.
"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler

import pytest

from tests.test_etapa3_testes_infra import _servidor


class _PaginaSemAbas(BaseHTTPRequestHandler):
    """Build de frontend "quebrado": HTML 200 sem <title>, #tabBtnHistory e #tabBtnSkills."""

    def do_GET(self):
        corpo = (b"<!doctype html><html><head><title></title></head>"
                 b"<body><p>build sem as abas</p></body></html>")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(corpo)))
        self.end_headers()
        self.wfile.write(corpo)

    def log_message(self, *args):  # sem log por requisição no stderr
        pass


async def test_dado_pagina_sem_abas_quando_e2e_search_roda_entao_falha(monkeypatch, tmp_path):
    pytest.importorskip("playwright.async_api", reason="Playwright não instalado")
    from playwright.async_api import Error as PlaywrightError

    import test_e2e_search as e2e

    # Arrange: screenshots no tmp (não na árvore) e URL de um frontend sem as abas.
    monkeypatch.setattr(e2e, "ARTIFACTS_DIR", str(tmp_path))
    with _servidor(_PaginaSemAbas) as base:
        monkeypatch.setattr(e2e, "_URL", f"{base}/")

        # Act
        try:
            await e2e.test_search()
        except AssertionError as exc:
            mensagem = str(exc)
        except PlaywrightError as exc:
            if "Executable doesn't exist" in str(exc):
                pytest.skip("Chromium do Playwright não instalado (playwright install chromium)")
            raise
        else:
            pytest.fail("test_search PASSOU numa página sem <title>, #tabBtnHistory e #tabBtnSkills")

    # Assert: a falha lista cada elemento ausente.
    assert "<title>" in mensagem
    assert "#tabBtnHistory" in mensagem
    assert "#tabBtnSkills" in mensagem
