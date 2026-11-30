"""Etapa 3 (agente testes_infra) — os testes live legados precisam conseguir FALHAR.

tests-infra#4 — `test_backend.py`: cada um dos 17 testes envolvia o `assert` num
`try/except Exception` que chamava `falha()`, e `falha()` só IMPRIME e incrementa um
contador global que o pytest nunca olha. HTTPError, AssertionError e URLError eram
engolidos: os testes passavam contra um servidor quebrado ou um contrato antigo
(ex.: `POST /api/scan_projects` de projeto inexistente hoje responde 400).
Regressão: cada teste roda contra um stub local que responde HTTP 500 para TUDO —
todos têm de falhar (nem passar, nem pular). A outra metade: os testes live SEM
efeito colateral rodam contra o app REAL (uvicorn em thread) e têm de passar —
as asserções novas não reprovam um servidor saudável e o contrato atual (400 do
scan_projects) fica verificado mesmo sem o opt-in live.

(tests-infra#5, o E2E Playwright, está em `test_etapa3_testes_infra_e2e.py`, que
reusa o `_servidor` daqui.)

Herméticos: servidores em 127.0.0.1 com porta efêmera; nada toca o servidor de
produção nem as portas 8003/9000.
"""
from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import test_backend  # testes live legados (raiz da v1, já no sys.path pelo conftest)

# Descoberta dinâmica: um teste live novo que volte a engolir falhas também é pego.
_TESTES_LIVE = sorted(
    nome for nome, obj in vars(test_backend).items()
    if nome.startswith("test_") and callable(obj)
)


class _Stub500(BaseHTTPRequestHandler):
    """Servidor "quebrado": HTTP 500 para qualquer método e caminho."""

    def _responder(self):
        tamanho = int(self.headers.get("Content-Length") or 0)
        if tamanho:
            self.rfile.read(tamanho)  # consome o corpo (JSON/multipart) antes de responder
        corpo = b'{"detail": "stub quebrado"}'
        self.send_response(500)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(corpo)))
        self.end_headers()
        self.wfile.write(corpo)

    do_GET = do_POST = do_DELETE = do_PUT = _responder

    def log_message(self, *args):  # sem log por requisição no stderr
        pass


@contextmanager
def _servidor(handler_cls):
    """Sobe `handler_cls` em 127.0.0.1:<porta efêmera> numa thread; devolve a URL base."""
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    th = threading.Thread(target=srv.serve_forever, name="stub-http-etapa3", daemon=True)
    th.start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}"
    finally:
        srv.shutdown()
        srv.server_close()
        th.join(timeout=5)


def _como_o_pytest_julga(teste) -> str:
    """Executa `teste()` e devolve o veredito que o pytest daria: passou, pulou ou falhou."""
    try:
        teste()
    except pytest.skip.Exception as exc:
        return f"pulou ({exc})"
    except (Exception, pytest.fail.Exception) as exc:  # qualquer exceção = teste falho
        return f"falhou ({type(exc).__name__})"
    return "passou"


# ── tests-infra#4 ─────────────────────────────────────────────────────────────

def test_dado_test_backend_quando_coletado_entao_expoe_os_17_testes_live():
    assert len(_TESTES_LIVE) == 17, _TESTES_LIVE


@pytest.mark.parametrize("nome", _TESTES_LIVE)
def test_dado_servidor_quebrado_quando_teste_live_legado_roda_entao_falha(nome, monkeypatch):
    # Arrange: todo endpoint responde HTTP 500.
    with _servidor(_Stub500) as base:
        monkeypatch.setattr(test_backend, "BASE", base)

        # Act
        veredito = _como_o_pytest_julga(getattr(test_backend, nome))

    # Assert: o erro do endpoint tem de derrubar o teste, não virar um print.
    assert veredito.startswith("falhou"), (
        f"{nome} {veredito} contra um servidor que responde HTTP 500 para tudo — "
        "a falha do endpoint está sendo engolida"
    )


# Só leitura, ou recusa ANTES de enfileirar task: rodar contra o app real não
# dispara pipeline em background dentro do processo do pytest.
_LIVE_SEM_EFEITO_COLATERAL = (
    "test_root",
    "test_history",
    "test_skills_history",
    "test_projects",
    "test_status_inexistente",
    "test_delete_history_inexistente",
    "test_delete_skill_inexistente",
    "test_post_scan_projects_inexistente",
)


@pytest.fixture(scope="module")
def servidor_saudavel():
    """O app REAL num uvicorn em thread: 127.0.0.1, porta efêmera, sem lifespan."""
    import uvicorn

    from backend.app import app

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, lifespan="off",
                                           ws="none", log_level="critical"))
    th = threading.Thread(target=server.run, name="uvicorn-etapa3", daemon=True)
    th.start()
    limite = time.monotonic() + 30
    while not server.started:
        if not th.is_alive() or time.monotonic() > limite:
            pytest.fail("uvicorn de teste não subiu")
        time.sleep(0.05)
    try:
        yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    finally:
        server.should_exit = True
        th.join(timeout=10)


@pytest.mark.parametrize("nome", _LIVE_SEM_EFEITO_COLATERAL)
def test_dado_app_real_quando_teste_live_sem_efeito_colateral_roda_entao_passa(
        nome, servidor_saudavel, monkeypatch):
    monkeypatch.setattr(test_backend, "BASE", servidor_saudavel)

    getattr(test_backend, nome)()  # levanta (= falha aqui) se o contrato divergir
