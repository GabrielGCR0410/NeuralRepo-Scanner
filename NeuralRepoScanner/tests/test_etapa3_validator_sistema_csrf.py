"""Etapa 3 (validator_sistema) — services-misc#5: CSRF nos endpoints de ciclo de vida.

`require_admin` só confere que o cliente é loopback (+ ADMIN_TOKEN opcional, vazio por
padrão). Só que o navegador do PRÓPRIO usuário é loopback: qualquer página aberta nele
(outro site, ou outra porta do localhost) desligava/reiniciava o servidor com um POST
"simples" — `fetch('http://127.0.0.1:9000/api/system/shutdown?force=true',
{method: 'POST', mode: 'no-cors'})` não tem preflight, e o CORS só esconde a resposta,
não impede o efeito. `force=true` ainda pulava a guarda de tasks ativas (batch morto).

Os testes cobrem os DOIS lados: requisição de outra origem → 403 sem descarregar o LLM,
sem disparar o script de restart e sem agendar o exit; o frontend servido pelo próprio
servidor (mesma origem, porta 9000) e clientes que não são navegador (sem Origin nem
Sec-Fetch-Site: curl, scripts, TestClient) continuam funcionando.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

import backend.config

_ENDPOINTS = ["/api/system/shutdown", "/api/system/restart"]


@pytest.fixture(autouse=True)
def _admin_padrao(monkeypatch):
    """Instalação padrão: sem ADMIN_TOKEN e sem acesso remoto (só loopback)."""
    monkeypatch.setattr(backend.config, "ADMIN_TOKEN", "")
    monkeypatch.setattr(backend.config, "ADMIN_ALLOW_REMOTE", False)


@pytest.fixture
def efeitos():
    """Troca TODO efeito real (descarregar LLM, disparar o .bat, matar o processo)
    por mocks — nenhum teste daqui derruba o processo do pytest."""
    with patch("backend.routers.system._count_active_tasks", return_value=0), \
         patch("backend.routers.system._unload_ollama_model", return_value={}) as unload, \
         patch("backend.routers.system._spawn_restart_script",
               return_value={"platform": "test", "script": None, "pid": None}) as spawn, \
         patch("backend.routers.system._schedule_exit") as sair:
        yield {"unload": unload, "spawn": spawn, "exit": sair}


def _cliente(origem_do_app: str) -> TestClient:
    """Cliente cujo Host é o do app servido em `origem_do_app` (ex.: a UI em :9000)."""
    from backend.app import app
    return TestClient(app, base_url=origem_do_app)


# Cabeçalhos que um navegador manda num POST vindo de OUTRA origem.
_ATAQUES = {
    # navegador atual, página de outro site (o gatilho do achado)
    "outro_site": {"Origin": "http://evil.example", "Sec-Fetch-Site": "cross-site",
                   "Content-Type": "text/plain"},
    # outra porta do localhost: é same-SITE (porta não conta), mas NÃO same-origin
    "outra_porta_localhost": {"Origin": "http://localhost:18848", "Sec-Fetch-Site": "same-site"},
    "outra_porta_127": {"Origin": "http://127.0.0.1:18848", "Sec-Fetch-Site": "same-site"},
    # iframe sandbox / file:// mandam Origin: null
    "origin_null": {"Origin": "null", "Sec-Fetch-Site": "cross-site"},
    # navegador antigo, sem Sec-Fetch-*: só o Origin denuncia a outra origem
    "navegador_antigo": {"Origin": "http://evil.example"},
    "navegador_antigo_origin_null": {"Origin": "null"},
}


@pytest.mark.parametrize("endpoint", _ENDPOINTS)
@pytest.mark.parametrize("cabecalhos", list(_ATAQUES.values()), ids=list(_ATAQUES))
def test_post_de_outra_origem_e_recusado_sem_efeito(efeitos, endpoint, cabecalhos):
    cliente = _cliente("http://127.0.0.1:9000")

    r = cliente.post(f"{endpoint}?force=true&unload_llm=false", headers=cabecalhos,
                     content=b"x")

    assert r.status_code == 403, r.text
    efeitos["exit"].assert_not_called()
    efeitos["spawn"].assert_not_called()
    efeitos["unload"].assert_not_called()


@pytest.mark.parametrize("endpoint", _ENDPOINTS)
@pytest.mark.parametrize("origem", ["http://127.0.0.1:9000", "http://localhost:9000"])
def test_frontend_da_mesma_origem_continua_funcionando(efeitos, endpoint, origem):
    """O uso legítimo: a UI servida pelo próprio servidor (porta 9000) faz
    `fetch('/api/system/...', {method: 'POST'})` — o navegador manda
    `Sec-Fetch-Site: same-origin` e o `Origin` do próprio app."""
    cliente = _cliente(origem)

    r = cliente.post(endpoint, headers={"Origin": origem, "Sec-Fetch-Site": "same-origin",
                                        "Sec-Fetch-Mode": "cors"})

    assert r.status_code == 200, r.text
    assert r.json()["status"] == "ok"
    efeitos["exit"].assert_called_once()


@pytest.mark.parametrize("endpoint", _ENDPOINTS)
def test_navegador_antigo_na_mesma_origem_continua_funcionando(efeitos, endpoint):
    """Sem Sec-Fetch-* (navegador antigo): o Origin igual ao Host da requisição basta."""
    cliente = _cliente("http://127.0.0.1:9000")

    r = cliente.post(endpoint, headers={"Origin": "http://127.0.0.1:9000"})

    assert r.status_code == 200, r.text
    efeitos["exit"].assert_called_once()


@pytest.mark.parametrize("endpoint", _ENDPOINTS)
def test_cliente_que_nao_e_navegador_continua_funcionando(efeitos, endpoint):
    """curl/scripts não mandam Origin nem Sec-Fetch-Site: não há CSRF possível (o CSRF
    precisa do navegador da vítima); valem só as camadas de `require_admin`."""
    cliente = _cliente("http://127.0.0.1:9000")

    r = cliente.post(endpoint)

    assert r.status_code == 200, r.text
    efeitos["exit"].assert_called_once()


def test_token_de_admin_continua_exigido_mesmo_na_mesma_origem(efeitos, monkeypatch):
    """A checagem de origem SOMA à de `require_admin`, não a substitui."""
    monkeypatch.setattr(backend.config, "ADMIN_TOKEN", "segredo-forte")
    cliente = _cliente("http://127.0.0.1:9000")

    r = cliente.post("/api/system/shutdown",
                     headers={"Origin": "http://127.0.0.1:9000", "Sec-Fetch-Site": "same-origin"})

    assert r.status_code == 401
    efeitos["exit"].assert_not_called()


def test_frontend_chama_os_endpoints_na_propria_origem():
    """Contrato com a UI: os botões usam URL RELATIVA (mesma origem), o que faz o
    navegador mandar `Sec-Fetch-Site: same-origin` — o caso liberado acima."""
    import re

    js = (Path(__file__).resolve().parents[1] / "frontend" / "script_v4.js").read_text(encoding="utf-8")
    # Integração da etapa 3: o router_frontend (frontend#4) centralizou os dois botões
    # em `_postSystemAction(acao, ...)`, que faz `fetch(`/api/system/${acao}...`)`.
    # O contrato testado é o mesmo: URL RELATIVA (mesma origem), nunca absoluta.
    chamadas = re.findall(r"fetch\(\s*[`'\"](/api/system/[^`'\"]*)[`'\"]", js)
    assert any(c.startswith("/api/system/${acao}") for c in chamadas), chamadas
    assert "_postSystemAction('shutdown'" in js and "_postSystemAction('restart'" in js
    assert not re.search(r"fetch\(\s*[`'\"]https?://[^`'\"]*/api/system/", js)
