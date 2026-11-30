"""Etapa 3 (security#2) — o gate admin era contornável por CSRF.

BUG: `require_admin` só conferia se o cliente era loopback. Uma página maliciosa
aberta no navegador do usuário também sai de 127.0.0.1: um `fetch(..., {mode:
'no-cors'})` ou um <form> auto-submetido (requisição "simples": sem preflight
CORS) derrubava o servidor (/api/system/shutdown), disparava a reavaliação paga
de todo o histórico (/api/update_all), apagava checkpoints (/api/reversa/reset)
ou empurrava arquivos para análise (/api/analyze_file, multipart). O CORS só
impede a página de LER a resposta — o efeito já aconteceu. O ADMIN_TOKEN não
servia de defesa: o frontend nunca envia X-Admin-Token.

FIX: `require_admin` recusa (403) requisição que o NAVEGADOR marca como vinda de
outra origem — a MESMA regra de `routers/system._exigir_mesma_origem`
(services-misc#5): Sec-Fetch-Site só same-origin/none; sem ele, o Origin (se
vier) tem de ter o mesmo host:porta do Host (nunca uma lista fixa de portas).
Cliente sem Sec-Fetch-Site e sem Origin (curl, scripts, TestClient) não é
navegador e segue liberado — o frontend real (mesma origem) não muda nada.
Cobre também data-routers#5 (endpoints pesados atrás de require_admin).
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import backend.config
from backend.services import auth

EVIL = "https://evil.example"


@pytest.fixture(autouse=True)
def _sem_token_e_so_loopback(monkeypatch):
    monkeypatch.setattr(backend.config, "ADMIN_TOKEN", "")
    monkeypatch.setattr(backend.config, "ADMIN_ALLOW_REMOTE", False)


@pytest.fixture
def client():
    from backend.app import app
    return TestClient(app)


@pytest.fixture
def shutdown_dublado():
    with patch("backend.routers.system._count_active_tasks", return_value=0), \
         patch("backend.routers.system._unload_ollama_model", return_value={}), \
         patch("backend.routers.system.threading.Thread") as thread:
        yield thread


# Cabeçalhos que o navegador carimba numa requisição cross-site "simples".
ATAQUES = {
    "fetch_no_cors_chromium": {"Origin": EVIL, "Sec-Fetch-Site": "cross-site",
                               "Content-Type": "text/plain"},
    "outro_servidor_local_same_site": {"Origin": "http://127.0.0.1:5173",
                                       "Sec-Fetch-Site": "same-site"},
    "navegador_sem_sec_fetch": {"Origin": EVIL, "Content-Type": "text/plain"},
    "outra_porta_local_sem_sec_fetch": {"Origin": "http://testserver:5173"},
    "arquivo_html_local_origin_null": {"Origin": "null"},
    "form_auto_submetido": {"Origin": EVIL, "Sec-Fetch-Site": "cross-site",
                            "Content-Type": "application/x-www-form-urlencoded"},
}


# ---------------------------------------------------------------------------
# Ataques: bloqueados ANTES do handler
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("cenario", sorted(ATAQUES))
def test_shutdown_cross_site_e_recusado_e_nao_agenda_saida(client, shutdown_dublado, cenario):
    r = client.post("/api/system/shutdown?force=true", headers=ATAQUES[cenario])
    assert r.status_code == 403, r.text
    shutdown_dublado.assert_not_called()


def test_update_all_cross_site_nao_dispara_reavaliacao(client):
    with patch("backend.app.update_all_runner") as runner:
        r = client.post("/api/update_all", headers=ATAQUES["fetch_no_cors_chromium"])
    assert r.status_code == 403
    runner.assert_not_called()


def test_reset_cross_site_nao_apaga_checkpoint(client):
    with patch("backend.reversa_orchestrator.get_default_orchestrator") as orq:
        r = client.post("/api/reversa/reset/qualquer", headers=ATAQUES["fetch_no_cors_chromium"])
    assert r.status_code == 403
    orq.assert_not_called()


def test_analyze_file_multipart_cross_site_e_recusado(client):
    with patch("backend.app.analyze_file_runner") as runner:
        r = client.post(
            "/api/analyze_file",
            files={"file": ("lista.txt", b"https://github.com/a/b\n", "text/plain")},
            headers={"Origin": EVIL, "Sec-Fetch-Site": "cross-site"},
        )
    assert r.status_code == 403
    runner.assert_not_called()


# data-routers#5 (mesmo buraco, lote runners): endpoint PESADO de LLM atrás de
# require_admin — de outra origem é recusado; da mesma origem, aceito.
@pytest.mark.parametrize("headers", [
    {"Origin": EVIL, "Sec-Fetch-Site": "cross-site"},
    {"Origin": EVIL},
], ids=["com_sec_fetch", "sem_sec_fetch"])
def test_analyze_de_origem_estrangeira_e_recusado(client, headers):
    with patch("backend.app.analyze_task_runner") as runner:
        r = client.post("/api/analyze", json={"url": "https://github.com/o/r"}, headers=headers)
    assert r.status_code == 403, r.text
    runner.assert_not_called()


@pytest.mark.parametrize("headers", [
    {"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"},
    {"Origin": "http://testserver"},
    {},
], ids=["ui_same_origin", "origin_igual_ao_host", "sem_cabecalhos"])
def test_analyze_da_mesma_origem_e_aceito(client, headers):
    import uuid
    url = f"https://github.com/o/r-{uuid.uuid4().hex[:8]}"  # URL única: sem dedup de task
    with patch("backend.app.analyze_task_runner") as runner:
        r = client.post("/api/analyze", json={"url": url}, headers=headers)
    assert r.status_code == 200, r.text
    assert r.json().get("task_id")
    runner.assert_called_once()


# ---------------------------------------------------------------------------
# Uso legítimo continua funcionando
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("headers", [
    {},                                                          # curl/scripts/TestClient
    {"Sec-Fetch-Site": "same-origin", "Origin": "http://testserver"},  # a própria UI
    {"Sec-Fetch-Site": "none"},                                  # ação do usuário (barra de endereço)
    {"Origin": "http://testserver"},                             # navegador sem Sec-Fetch-Site, mesma origem
    {"Referer": EVIL + "/pagina.html"},                          # sem Sec-Fetch-Site e sem Origin: não é navegador
], ids=["sem_cabecalhos", "ui_same_origin", "usuario_none", "origin_igual_ao_host", "so_referer"])
def test_shutdown_da_propria_ui_ou_cli_continua_ok(client, shutdown_dublado, headers):
    r = client.post("/api/system/shutdown", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["action"] == "shutdown"


def _req(origem: str, host: str):
    return SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"),
                           url=SimpleNamespace(path="/api/system/shutdown"),
                           headers={"origin": origem, "host": host})


def test_origin_so_vale_se_bate_com_o_host_da_requisicao():
    """Sem lista fixa de portas: o que conta é o host:porta do próprio Host."""
    porta = backend.config.APP_PORT
    assert auth.require_admin(_req(f"http://127.0.0.1:{porta}", f"127.0.0.1:{porta}"), None) is None
    assert auth.require_admin(_req("http://127.0.0.1:18743", "127.0.0.1:18743"), None) is None
    for origem, host in ((f"http://localhost:{porta}", f"127.0.0.1:{porta}"),
                         (f"http://127.0.0.1:{porta + 1}", f"127.0.0.1:{porta}")):
        with pytest.raises(HTTPException) as ei:
            auth.require_admin(_req(origem, host), None)
        assert ei.value.status_code == 403


def test_request_sem_atributo_headers_segue_compativel():
    """Requests sintéticos dos testes antigos (só client/url) continuam aceitos."""
    req = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"),
                          url=SimpleNamespace(path="/api/system/shutdown"))
    assert auth.require_admin(req, x_admin_token=None) is None


def test_token_valido_nao_libera_requisicao_cross_site(monkeypatch):
    monkeypatch.setattr(backend.config, "ADMIN_TOKEN", "segredo-forte")
    req = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"),
                          url=SimpleNamespace(path="/api/system/shutdown"),
                          headers={"origin": EVIL, "sec-fetch-site": "cross-site"})
    with pytest.raises(HTTPException) as ei:
        auth.require_admin(req, x_admin_token="segredo-forte")
    assert ei.value.status_code == 403
