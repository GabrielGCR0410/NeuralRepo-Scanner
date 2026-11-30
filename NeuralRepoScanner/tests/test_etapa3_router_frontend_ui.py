"""Regressão (etapa 3 / router_frontend) — fluxos do frontend em Chromium headless.

Mesmo harness da etapa 2 (`test_etapa2_router_frontend_ui.py`): `index.html` +
`script_v4.js` REAIS num Chromium headless (Playwright), rede 100% interceptada —
mesma origem → app FastAPI real via `TestClient` (em memória), com os endpoints de
background/LLM mockados por teste; CDNs → stubs locais (ou abortadas, no teste de
uso offline); qualquer outro host → abortado. `/api/system/shutdown|restart`
NUNCA chegam ao app real (derrubariam o processo do pytest): sem mock, abortam.

Achados cobertos:
  * frontend#3 / reversa-router#9 / live#1 — PDF, AI Prompt e o badge de
    esclarecimentos endereçavam a pasta de artefatos por `repo.nome` (nome de
    exibição do LLM) e o badge disparava um GET /clarify POR CARD (400 para nomes
    com espaço); agora usam o basename de `reversa_artifacts_dir` e o badge só é
    buscado para repos com Reversa;
  * frontend#4 / services-misc#3 — Desligar/Reiniciar ignoravam o 409 (tarefas em
    andamento) e o 401: "Servidor encerrado"/"Servidor de volta!" com o servidor no ar;
  * frontend#8 — sem as CDNs (offline), `feather.replace()` sem guarda abortava o
    DOMContentLoaded e a UI ficava morta;
  * data-routers#17 — pollers ignoravam 'interrupted'/'cancelled' (polling eterno);
  * frontend#9 — "Cancelar análise" ficava travado em "Cancelando..." nas análises seguintes;
  * frontend#6 / frontend#12 — resultado do Hugging Face com título/descrição
    genéricos e o quadro de especificações do HF acumulando entre análises;
  * frontend#5 — modal do advisor sem rolagem: botões fora da tela;
  * frontend#7 — busca direcionada acoplava a uma tarefa alheia deduplicada.
"""
from __future__ import annotations

import json
import re
import shutil
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from tests.test_etapa2_router_frontend_ui import (  # noqa: F401 — fixtures reaproveitadas
    ORIGEM, _CABECALHOS_DESCARTADOS, _MOCKS_CARREGAMENTO, _STUBS_CDN, cliente_app, navegador,
)

_V1 = Path(__file__).resolve().parents[1]
_JS = _V1 / "frontend" / "script_v4.js"
_HTML = _V1 / "frontend" / "index.html"

_ROTAS_DE_SISTEMA = re.compile(r"/api/system/(shutdown|restart)")


class _Sessao:
    """Uma aba com o frontend real e a rede inteiramente interceptada.

    `dialogos_respostas`: função (tipo, mensagem) -> bool decidindo aceitar (True)
    ou recusar (False) cada alert/confirm; padrão: aceita tudo.
    """

    def __init__(self, browser, cliente, mocks, *, cdn_offline=False, viewport=None,
                 dialogos_respostas=None):
        self.cliente = cliente
        self.mocks = {**_MOCKS_CARREGAMENTO, **mocks}
        self.cdn_offline = cdn_offline
        self.dialogos_respostas = dialogos_respostas
        self.requisicoes: list[tuple[str, str]] = []
        self.urls: list[tuple[str, str]] = []  # (método, caminho?query)
        self.respostas: list[tuple[str, str, int]] = []
        self.dialogos: list[str] = []
        self.downloads = []
        self.erros_pagina: list[str] = []
        self.navegacoes = 0
        opcoes = {"accept_downloads": True}
        if viewport:
            opcoes["viewport"] = viewport
        self.ctx = browser.new_context(**opcoes)
        self.page = self.ctx.new_page()
        self.page.route("**/*", self._rotear)
        self.page.on("dialog", self._dialogo)
        self.page.on("download", lambda d: self.downloads.append(d))
        self.page.on("pageerror", lambda exc: self.erros_pagina.append(str(exc)))
        self.page.on("framenavigated",
                     lambda f: setattr(self, "navegacoes", self.navegacoes + 1)
                     if f == self.page.main_frame else None)

    def _dialogo(self, dialogo):
        self.dialogos.append(f"{dialogo.type}: {dialogo.message}")
        aceitar = True
        if self.dialogos_respostas is not None:
            aceitar = self.dialogos_respostas(dialogo.type, dialogo.message)
        dialogo.accept() if aceitar else dialogo.dismiss()

    def _rotear(self, route, request):
        url = request.url
        if not url.startswith(ORIGEM + "/"):
            if not self.cdn_offline:
                for nome, corpo in _STUBS_CDN.items():
                    if nome in url:
                        return route.fulfill(status=200, content_type="application/javascript", body=corpo)
                if "fonts.g" in url:
                    return route.fulfill(status=200, content_type="text/css", body="")
            return route.abort()
        partes = urlsplit(url)
        if partes.path.startswith("/api/"):
            self.requisicoes.append((request.method, partes.path))
            self.urls.append((request.method, partes.path + (f"?{partes.query}" if partes.query else "")))
        for (metodo, padrao), resposta in self.mocks.items():
            if metodo == request.method and re.fullmatch(padrao, partes.path):
                status, corpo = resposta(request)
                self.respostas.append((request.method, partes.path, status))
                return route.fulfill(status=status, content_type="application/json",
                                     body=json.dumps(corpo))
        if _ROTAS_DE_SISTEMA.fullmatch(partes.path):
            return route.abort()  # nunca desligar/reiniciar o processo do pytest
        alvo = partes.path + (f"?{partes.query}" if partes.query else "")
        cabecalhos = {}
        if request.headers.get("content-type"):
            cabecalhos["content-type"] = request.headers["content-type"]
        resp = self.cliente.request(request.method, alvo, content=request.post_data_buffer,
                                    headers=cabecalhos)
        self.respostas.append((request.method, partes.path, resp.status_code))
        hdrs = {k: v for k, v in resp.headers.items() if k.lower() not in _CABECALHOS_DESCARTADOS}
        route.fulfill(status=resp.status_code, headers=hdrs, body=resp.content)

    def esperar(self, expressao_js: str, timeout_ms: int = 15000):
        self.page.wait_for_function(expressao_js, timeout=timeout_ms)

    def esperar_que(self, condicao, timeout_s: float = 10.0, msg: str = ""):
        limite = time.monotonic() + timeout_s
        while not condicao() and time.monotonic() < limite:
            self.page.wait_for_timeout(100)
        assert condicao(), msg or f"condição não atingida; requisições: {self.requisicoes}; diálogos: {self.dialogos}"

    def contar(self, metodo: str, caminho: str) -> int:
        return sum(1 for r in self.requisicoes if r == (metodo, caminho))

    def fechar(self):
        self.ctx.close()


@pytest.fixture
def abrir_pagina(navegador, cliente_app):
    sessoes: list[_Sessao] = []

    def _abrir(mocks=None, **opcoes) -> _Sessao:
        sessao = _Sessao(navegador, cliente_app, mocks or {}, **opcoes)
        sessoes.append(sessao)
        sessao.page.goto(ORIGEM + "/")
        sessao.esperar("() => document.readyState === 'complete'")
        # O polling da varredura de inicialização (1º tick em ~800ms) esconde o
        # #loadingState ao terminar: espera por ele antes de iniciar qualquer fluxo,
        # senão o painel de progresso (e o "Cancelar análise") some no meio do teste.
        sessao.esperar_que(lambda: ("GET", "/api/status/startup") in sessao.requisicoes)
        sessao.esperar("() => document.getElementById('loadingState').classList.contains('hidden')")
        return sessao

    yield _abrir
    for sessao in sessoes:
        sessao.fechar()


def _card(id_: int, nome: str, url: str, reversa_artifacts_dir: str = "") -> dict:
    return {"id": id_, "nome": nome, "url": url, "descricao": "d", "aplicabilidade": "a",
            "seguro": "Sim", "cuidados": "c", "nivel_risco": "Baixo", "fonte": "github",
            "tags": [], "reversa_artifacts_dir": reversa_artifacts_dir}


def _status(status: str, **extra) -> dict:
    base = {"status": status, "progress": 40, "message": "trabalhando", "result": None, "error": None}
    base.update(extra)
    return base


# ---------------------------------------------------------------------------
# frontend#3 / reversa-router#9 / live#1 — cards endereçam a PASTA de artefatos
# ---------------------------------------------------------------------------

_BLUEPRINT = ("# Blueprint Reversa\n\n## 2. Stack Tecnológico Completo\n\n"
              "| Camada | Tecnologia | Versao | Proposito | Confianca |\n"
              "|--------|------------|--------|-----------|-----------|\n"
              "| Stack | Python 3.12 | - | - | \U0001F7E1 |\n") + ("Texto do Blueprint. " * 30)
_CLARIFY = {"clarifications": [
    {"id": "q1", "priority": "alta", "category": "negocio", "question": "Quem usa?", "context": "", "answer": ""},
    {"id": "q2", "priority": "media", "category": "dados", "question": "Qual banco?", "context": "", "answer": ""},
], "total": 2, "answered": 0, "pending": 2}


@pytest.fixture
def pasta_node():
    """Pasta de artefatos `e3uinode` (Blueprint + 2 esclarecimentos) no sdd hermético."""
    from backend.reversa_orchestrator import get_default_orchestrator

    base = get_default_orchestrator().sdd_base
    pasta = base / "e3uinode"
    pasta.mkdir(parents=True, exist_ok=True)
    (pasta / "manifest.json").write_text(
        json.dumps({"source": {"source_url": "https://github.com/rapidsai/e3uinode"}}), encoding="utf-8")
    (pasta / "Blueprint_Reversa_e3uinode.md").write_text(_BLUEPRINT, encoding="utf-8")
    (pasta / "clarifications.json").write_text(json.dumps(_CLARIFY), encoding="utf-8")
    try:
        yield pasta
    finally:
        shutil.rmtree(pasta, ignore_errors=True)


def _historico_node():
    return [
        # Nome de exibição do LLM ≠ pasta; caminho gravado no formato do Windows.
        _card(901, "node-rapids", "https://github.com/rapidsai/e3uinode",
              "C:\\Users\\x\\NeuralRepo Scanner\\_reversa_sdd\\e3uinode"),
        _card(902, "Buscador de Produtos e Descontos", "https://github.com/microsoft/e3uird"),
        _card(903, "sem-reversa", "https://github.com/o/e3uinada"),
    ]


def _card_por_id(sessao, id_: int):
    return sessao.page.locator(".history-card", has=sessao.page.locator(f".delete-btn[data-id='{id_}']"))


def _clarify_gets(sessao) -> list[str]:
    return [c for m, c in sessao.requisicoes if m == "GET" and c.startswith("/api/reversa/clarify/")]


def test_badge_de_esclarecimentos_so_para_repos_com_reversa_e_pela_pasta(abrir_pagina, pasta_node):
    sessao = abrir_pagina({("GET", r"/api/history"): lambda req: (200, _historico_node())})
    sessao.page.click("#tabBtnHistory")
    badge = _card_por_id(sessao, 901).locator(".clarify-badge")
    badge.wait_for(state="visible", timeout=10000)
    sessao.page.wait_for_timeout(500)  # dá tempo de eventuais fetches dos outros cards

    # Um GET por render do histórico (a carga inicial e o clique na aba), só do card
    # com Reversa e pela PASTA. Antes: um por card, por `repo.nome` (+400 no espaço).
    gets = _clarify_gets(sessao)
    assert gets and set(gets) == {"/api/reversa/clarify/e3uinode"}, gets
    assert "2 esclarecimento" in badge.inner_text()
    assert not [r for r in sessao.respostas if r[2] == 400], sessao.respostas

    badge.click()
    sessao.page.locator("#clarifySave").wait_for(state="visible")
    sessao.page.fill("textarea[data-cid='q1']", "Equipe interna")
    sessao.page.click("#clarifySave")
    sessao.esperar_que(lambda: ("POST", "/api/reversa/clarify/e3uinode") in sessao.requisicoes)


def test_ai_prompt_e_pdf_usam_a_pasta_de_artefatos(abrir_pagina, pasta_node):
    from backend.services.pdf_exporter import can_export

    sessao = abrir_pagina({("GET", r"/api/history"): lambda req: (200, _historico_node())})
    sessao.page.click("#tabBtnHistory")
    card = _card_por_id(sessao, 901)

    card.locator(".synthetic-prompt-btn").click()
    sessao.page.locator("#syntheticPromptText").wait_for(state="visible", timeout=10000)
    assert ("GET", "/api/reversa/synthetic_prompt/e3uinode") in sessao.requisicoes
    sessao.page.click("#promptCloseBtn")

    if can_export().get("any"):
        card.locator(".export-pdf-btn").click()
        sessao.esperar_que(lambda: sessao.downloads, msg=f"sem download; diálogos: {sessao.dialogos}")
        assert sessao.downloads[0].suggested_filename == "Blueprint_Reversa_e3uinode.pdf"
    assert not any("node-rapids" in c for _m, c in sessao.requisicoes), sessao.requisicoes
    assert not sessao.dialogos, sessao.dialogos


def test_card_sem_pasta_registrada_pergunta_a_pasta_ao_backend(abrir_pagina, pasta_node):
    """Linha antiga (sem `reversa_artifacts_dir`) com nome de exibição do LLM: o PDF
    vai para a pasta derivada da URL (`e3uird`), sem 400 por causa do espaço."""
    sessao = abrir_pagina({("GET", r"/api/history"): lambda req: (200, _historico_node())})
    sessao.page.click("#tabBtnHistory")
    botao = _card_por_id(sessao, 902).locator(".export-pdf-btn")

    botao.click()
    sessao.esperar_que(lambda: sessao.dialogos)

    assert ("POST", "/api/reversa/identity") in sessao.requisicoes
    assert ("GET", "/api/reversa/blueprint/e3uird/pdf") in sessao.requisicoes
    assert "Blueprint não encontrado" in sessao.dialogos[0]  # 404 legível, não 400
    assert not [r for r in sessao.respostas if r[2] == 400], sessao.respostas


def test_artefatos_reversa_envia_a_pasta_conhecida(abrir_pagina, pasta_node, monkeypatch):
    import os

    abertas = []
    monkeypatch.setattr(os, "startfile", lambda p: abertas.append(str(p)), raising=False)
    corpos = []
    sessao = abrir_pagina({("GET", r"/api/history"): lambda req: (200, _historico_node())})
    sessao.page.on("request", lambda r: corpos.append(r.post_data) if r.url.endswith("/open_folder") else None)
    sessao.page.click("#tabBtnHistory")

    _card_por_id(sessao, 901).locator(".open-reversa-btn").click()
    sessao.esperar_que(lambda: abertas)

    assert abertas == [str(pasta_node)]
    assert json.loads(corpos[0]).get("repo_name") == "e3uinode"


def test_artefatos_reversa_nao_abre_pasta_parecida_e_mostra_a_sugestao(abrir_pagina, pasta_node, monkeypatch):
    """reversa-router#1 no card: `e3uinode-fetch` não abre a pasta `e3uinode` de outro
    repo (antes: o fuzzy abria em silêncio); o aviso cita a pasta parecida."""
    import os

    abertas = []
    monkeypatch.setattr(os, "startfile", lambda p: abertas.append(str(p)), raising=False)
    historico = [_card(904, "fetch", "https://github.com/foo/e3uinode-fetch")]
    sessao = abrir_pagina({("GET", r"/api/history"): lambda req: (200, historico)})
    sessao.page.click("#tabBtnHistory")

    _card_por_id(sessao, 904).locator(".open-reversa-btn").click()
    sessao.esperar_que(lambda: sessao.dialogos)

    assert abertas == []
    assert "ainda não tem artefatos Reversa" in sessao.dialogos[0]
    assert "e3uinode" in sessao.dialogos[0]  # sugestão, sem abrir


# ---------------------------------------------------------------------------
# frontend#4 / services-misc#3 — Desligar / Reiniciar respeitam o 409 e o 401
# ---------------------------------------------------------------------------

_DETALHE_409 = {"detail": {"message": "Há 1 tarefa(s) em andamento. Encerrar agora perde o progresso.",
                           "active_tasks": 1, "hint": "Reenvie com ?force=true para encerrar mesmo assim."}}


def _mock_sistema(acao: str, respostas: list):
    """Mock de POST /api/system/<acao>: devolve `respostas` em ordem e registra `force`."""
    chamadas = []

    def _resp(req):
        chamadas.append(parse_qs(urlsplit(req.url).query).get("force", ["false"])[0])
        return respostas[min(len(chamadas), len(respostas)) - 1]

    return {("POST", rf"/api/system/{acao}"): _resp}, chamadas


def _banner(sessao) -> tuple[str, str]:
    el = sessao.page.locator("#systemBanner")
    return el.inner_text(), el.get_attribute("class")


def _botoes_de_sistema_habilitados(sessao) -> bool:
    return not sessao.page.is_disabled("#shutdownServerBtn") and not sessao.page.is_disabled("#restartServerBtn")


def test_desligar_com_tarefas_em_andamento_nao_mente_e_reabilita(abrir_pagina):
    mocks, chamadas = _mock_sistema("shutdown", [(409, _DETALHE_409)])
    # aceita "Desligar o servidor?" e RECUSA forçar
    sessao = abrir_pagina(mocks, dialogos_respostas=lambda tipo, msg: "Desligar o servidor" in msg)

    sessao.page.click("#shutdownServerBtn")
    sessao.esperar_que(lambda: _botoes_de_sistema_habilitados(sessao) and len(sessao.dialogos) >= 2)

    texto, classes = _banner(sessao)
    assert "tarefa(s) em andamento" in texto  # antes: "Servidor encerrado. Pode fechar esta aba."
    assert "err" in classes.split() and "ok" not in classes.split()
    assert chamadas == ["false"]  # recusou forçar: nenhum ?force=true
    assert "force" in sessao.dialogos[1].lower() or "mesmo assim" in sessao.dialogos[1]


def test_desligar_forcado_apos_confirmacao(abrir_pagina):
    mocks, chamadas = _mock_sistema("shutdown", [
        (409, _DETALHE_409), (200, {"status": "ok", "message": "Servidor será encerrado em 1 segundo."})])
    sessao = abrir_pagina(mocks)  # aceita tudo: confirma e força

    sessao.page.click("#shutdownServerBtn")
    sessao.esperar_que(lambda: "ok" in (_banner(sessao)[1] or "").split())

    assert chamadas == ["false", "true"]
    assert "Servidor será encerrado" in _banner(sessao)[0]


def test_desligar_com_admin_token_exigido_mostra_o_erro(abrir_pagina):
    mocks, _ = _mock_sistema("shutdown", [(401, {"detail": "X-Admin-Token ausente ou inválido."})])
    sessao = abrir_pagina(mocks)

    sessao.page.click("#shutdownServerBtn")
    sessao.esperar_que(lambda: _botoes_de_sistema_habilitados(sessao) and sessao.page.locator("#systemBanner.err").count())

    assert "X-Admin-Token" in _banner(sessao)[0]


def test_reiniciar_com_tarefas_em_andamento_nao_recarrega_a_pagina(abrir_pagina):
    mocks, chamadas = _mock_sistema("restart", [(409, _DETALHE_409)])
    sessao = abrir_pagina(mocks, dialogos_respostas=lambda tipo, msg: "Reiniciar o servidor" in msg)
    navegacoes_antes = sessao.navegacoes

    sessao.page.click("#restartServerBtn")
    sessao.esperar_que(lambda: _botoes_de_sistema_habilitados(sessao) and len(sessao.dialogos) >= 2)
    sessao.page.wait_for_timeout(2000)  # o handler antigo recarregava em ~1s

    assert sessao.navegacoes == navegacoes_antes  # antes: recarregava "Servidor de volta!"
    assert "tarefa(s) em andamento" in _banner(sessao)[0]
    assert chamadas == ["false"]


def test_reiniciar_espera_o_processo_novo_antes_de_recarregar(abrir_pagina):
    """Com o restart aceito, a página só recarrega quando o ping vem de OUTRO pid
    (o processo antigo responde por ~1s antes de sair)."""
    pids = {"n": 0}

    def _ping(req):
        pids["n"] += 1
        return 200, {"status": "alive", "pid": 111 if pids["n"] <= 3 else 222}

    mocks, chamadas = _mock_sistema("restart", [(200, {"status": "ok", "message": "reiniciando"})])
    mocks[("GET", r"/api/system/ping")] = _ping
    sessao = abrir_pagina(mocks)
    navegacoes_antes = sessao.navegacoes

    sessao.page.click("#restartServerBtn")
    sessao.esperar_que(lambda: sessao.navegacoes > navegacoes_antes, timeout_s=15)

    assert chamadas == ["false"]
    assert pids["n"] >= 4  # recarregou só depois do pid novo


# ---------------------------------------------------------------------------
# frontend#8 — uso offline (CDNs indisponíveis)
# ---------------------------------------------------------------------------

def test_sem_cdn_a_interface_continua_ligada(abrir_pagina):
    sessao = abrir_pagina({("GET", r"/api/history"): lambda req: (200, _historico_node())},
                          cdn_offline=True)
    sessao.esperar("() => document.getElementById('historyCount').textContent === '3'")

    sessao.page.fill("#repoUrl", "nao-e-url")
    sessao.page.click("#analyzeBtn")
    sessao.esperar_que(lambda: any("URL válida" in d for d in sessao.dialogos))

    assert not [e for e in sessao.erros_pagina if "is not defined" in e], sessao.erros_pagina
    assert not [d for d in sessao.dialogos if "não-tratado" in d], sessao.dialogos


# ---------------------------------------------------------------------------
# data-routers#17 — 'interrupted' / 'cancelled' / 404 encerram o polling
# ---------------------------------------------------------------------------

def _mocks_analise(sequencia: list):
    """POST /api/analyze → task an-1; GET /api/status/an-1 percorre `sequencia`
    ((status_http, corpo)) e repete o último."""
    estado = {"i": 0}

    def _status_resp(req):
        estado["i"] += 1
        return sequencia[min(estado["i"], len(sequencia)) - 1]

    return {
        ("POST", r"/api/analyze"): lambda req: (200, {"task_id": "an-1", "status": "pending"}),
        ("GET", r"/api/status/an-1"): _status_resp,
    }


@pytest.mark.parametrize("terminal, texto", [
    ((200, _status("interrupted", error="Servidor reiniciou enquanto a tarefa estava em execucao.")), "interrompida"),
    ((200, _status("cancelled")), "Cancelado"),
    ((404, {"detail": "Tarefa não encontrada no escopo local"}), "interrompida"),
], ids=["interrupted", "cancelled", "404"])
def test_analise_para_de_consultar_quando_a_tarefa_e_encerrada(abrir_pagina, terminal, texto):
    sessao = abrir_pagina(_mocks_analise([(200, _status("running")), terminal]))
    sessao.page.fill("#repoUrl", "https://github.com/octocat/Hello-World")
    sessao.page.click("#analyzeBtn")

    sessao.esperar_que(lambda: sessao.dialogos, timeout_s=8)
    consultas = sessao.contar("GET", "/api/status/an-1")
    sessao.page.wait_for_timeout(1500)

    assert texto in sessao.dialogos[0]
    assert sessao.contar("GET", "/api/status/an-1") == consultas  # parou de consultar
    assert not sessao.page.is_disabled("#analyzeBtn")
    assert sessao.page.locator("#loadingState").get_attribute("class").split().count("hidden") == 1


# status terminal sem resultado -> trecho esperado no aviso ao usuário
_ENCERRAMENTOS = {
    "interrupted": (_status("interrupted", error="Servidor reiniciou enquanto a tarefa estava em execucao."),
                    "interrompida"),
    "cancelled": (_status("cancelled", message="Cancelamento solicitado pelo usuário..."), "Cancelado"),
}


@pytest.mark.parametrize("status", list(_ENCERRAMENTOS))
def test_upload_de_arquivo_para_quando_encerrado(abrir_pagina, status):
    corpo, texto = _ENCERRAMENTOS[status]
    sessao = abrir_pagina({
        ("POST", r"/api/analyze_file"): lambda req: (200, {"task_id": "af-1", "urls": ["https://github.com/a/b"]}),
        ("GET", r"/api/status/af-1"): lambda req: (200, corpo),
    })
    sessao.page.set_input_files("#fileInput", files=[
        {"name": "links.txt", "mimeType": "text/plain", "buffer": b"https://github.com/a/b"}])

    sessao.esperar_que(lambda: sessao.dialogos, timeout_s=8)
    consultas = sessao.contar("GET", "/api/status/af-1")
    sessao.page.wait_for_timeout(1500)

    assert texto in sessao.dialogos[0]
    assert sessao.contar("GET", "/api/status/af-1") == consultas
    assert not sessao.page.is_disabled("#analyzeBtn")


@pytest.mark.parametrize("status", list(_ENCERRAMENTOS))
def test_reavaliar_todos_para_quando_encerrado(abrir_pagina, status):
    corpo, texto = _ENCERRAMENTOS[status]
    sessao = abrir_pagina({
        ("GET", r"/api/history"): lambda req: (200, [_card(1, "b", "https://github.com/a/b")]),
        ("POST", r"/api/update_all"): lambda req: (200, {"task_id": "ua-1", "urls": ["https://github.com/a/b"]}),
        ("GET", r"/api/status/ua-1"): lambda req: (200, corpo),
    })
    sessao.page.click("#tabBtnHistory")
    sessao.page.click("#updateAllBtn")

    sessao.esperar_que(lambda: len(sessao.dialogos) >= 2, timeout_s=8)  # confirm + aviso
    consultas = sessao.contar("GET", "/api/status/ua-1")
    sessao.page.wait_for_timeout(1500)

    assert texto in sessao.dialogos[-1]
    assert sessao.contar("GET", "/api/status/ua-1") == consultas
    assert not sessao.page.is_disabled("#updateAllBtn")


@pytest.mark.parametrize("status", list(_ENCERRAMENTOS))
def test_escanear_projeto_para_quando_encerrado(abrir_pagina, status):
    corpo, texto = _ENCERRAMENTOS[status]
    sessao = abrir_pagina({
        ("GET", r"/api/projects"): lambda req: (200, ["DemoProj"]),
        ("POST", r"/api/scan_projects"): lambda req: (200, {"task_id": "sp-1", "status": "pending"}),
        ("GET", r"/api/status/sp-1"): lambda req: (200, corpo),
    })
    sessao.esperar("() => document.querySelectorAll('#projectSelect option').length > 2")
    sessao.page.select_option("#projectSelect", "DemoProj")
    sessao.page.click("#scanProjectBtn")

    sessao.esperar_que(lambda: sessao.dialogos, timeout_s=8)
    consultas = sessao.contar("GET", "/api/status/sp-1")
    sessao.page.wait_for_timeout(1500)

    assert texto in sessao.dialogos[0]
    assert sessao.contar("GET", "/api/status/sp-1") == consultas
    assert not sessao.page.is_disabled("#scanProjectBtn")
    assert "hidden" in sessao.page.locator("#loadingState").get_attribute("class").split()


def test_js_todo_poller_de_status_trata_encerramento():
    """Toda checagem `status === 'error'` de um poller de /api/status fica dentro de
    um ramo que também trata cancelled/interrupted (`statusEncerraSemResultado`)."""
    linhas = _JS.read_text(encoding="utf-8").splitlines()
    soltos = []
    for i, linha in enumerate(linhas):
        if re.search(r"\b(taskLog|taskData|task|s|data)\.status === 'error'", linha):
            contexto = "\n".join(linhas[max(0, i - 2):i + 1])
            if "statusEncerraSemResultado(" not in contexto:
                soltos.append(i + 1)
    assert not soltos, f"checagem de 'error' sem tratar cancelled/interrupted nas linhas {soltos}"


# ---------------------------------------------------------------------------
# frontend#9 — "Cancelar análise" volta ao normal na análise seguinte
# ---------------------------------------------------------------------------

def test_cancelar_analise_funciona_de_novo_na_analise_seguinte(abrir_pagina):
    cancelados = set()
    tarefas = iter(["an-A", "an-B"])

    def _status_resp(req):
        tid = urlsplit(req.url).path.rsplit("/", 1)[-1]
        return 200, _status("cancelled" if tid in cancelados else "running")

    def _cancelar(req):
        tid = urlsplit(req.url).path.rsplit("/", 1)[-1]
        cancelados.add(tid)
        return 200, {"task_id": tid, "status": "cancelled", "cancelled": True,
                     "message": "Cancelamento solicitado."}

    sessao = abrir_pagina({
        ("POST", r"/api/analyze"): lambda req: (200, {"task_id": next(tarefas), "status": "pending"}),
        ("GET", r"/api/status/an-[AB]"): _status_resp,
        ("DELETE", r"/api/status/an-[AB]"): _cancelar,
    })
    for tid in ("an-A", "an-B"):
        sessao.page.fill("#repoUrl", "https://github.com/octocat/Hello-World")
        sessao.page.click("#analyzeBtn")
        sessao.esperar_que(lambda: ("GET", f"/api/status/{tid}") in sessao.requisicoes)
        botao = sessao.page.locator("#cancelTaskBtn")
        assert not botao.is_disabled(), f"{tid}: botão travado"  # antes: B pegava "Cancelando..." desabilitado
        assert "Cancelar análise" in botao.inner_text()
        botao.click()
        sessao.esperar_que(lambda: ("DELETE", f"/api/status/{tid}") in sessao.requisicoes)
        sessao.esperar("() => !document.getElementById('analyzeBtn').disabled", timeout_ms=8000)


# ---------------------------------------------------------------------------
# frontend#6 / frontend#12 — resultado do Hugging Face
# ---------------------------------------------------------------------------

def _resultado_hf(recurso: str, licenca: str, vram: str) -> dict:
    return {"recurso": recurso, "tipo": "modelo", "analise_tecnica": f"Análise técnica de {recurso}.",
            "seguro": "Sim", "nivel_risco": "Baixo", "observacoes_seguranca": "ok",
            "aplicabilidade": "RAG", "licenca_comercial": licenca, "vram_estimada": vram}


def test_resultado_hf_mostra_nome_e_descricao_e_um_unico_quadro(abrir_pagina):
    resultados = {
        "https://huggingface.co/org/model-a": _resultado_hf("org/model-a", "MIT", "24 GB"),
        "https://huggingface.co/org/model-b": _resultado_hf("org/model-b", "Apache-2.0", "8 GB"),
        "https://github.com/x/gh-repo": {"repositorio": "x/gh-repo", "descricao_simplificada": "Repo GitHub.",
                                         "seguro": "Sim", "nivel_risco": "Baixo", "aplicabilidade": "a",
                                         "cuidados_implementacao": "c", "observacoes_seguranca": "o"},
    }
    ids = {url: f"hf-{i}" for i, url in enumerate(resultados)}
    por_id = {ids[url]: res for url, res in resultados.items()}

    def _analisar(req):
        return 200, {"task_id": ids[json.loads(req.post_data)["url"]], "status": "pending"}

    def _status_resp(req):
        res = por_id[urlsplit(req.url).path.rsplit("/", 1)[-1]]
        return 200, {"status": "completed", "progress": 100, "message": "ok", "result": res, "error": None}

    sessao = abrir_pagina({("POST", r"/api/analyze"): _analisar, ("GET", r"/api/status/hf-\d"): _status_resp})
    quadros = sessao.page.locator("#resultDashboard .hf-meta-board")

    def _analisar_url(url):
        sessao.page.fill("#repoUrl", url)
        sessao.page.click("#analyzeBtn")
        sessao.esperar("() => document.getElementById('progressETA').textContent.includes('Concluído')")
        sessao.page.wait_for_timeout(200)

    _analisar_url("https://huggingface.co/org/model-a")
    assert sessao.page.inner_text("#rRepoName") == "org/model-a"  # antes: "Repositório"
    assert sessao.page.inner_text("#rDescription") == "Análise técnica de org/model-a."  # antes: "Sem descrição."
    assert quadros.count() == 1

    _analisar_url("https://huggingface.co/org/model-b")
    assert quadros.count() == 1  # antes: 2 (acumulava)
    assert "Apache-2.0" in quadros.first.inner_text() and "MIT" not in quadros.first.inner_text()

    _analisar_url("https://github.com/x/gh-repo")
    assert quadros.count() == 0  # antes: 2 quadros de outros modelos no repo do GitHub
    assert sessao.page.inner_text("#rRepoName") == "x/gh-repo"


# ---------------------------------------------------------------------------
# frontend#5 — modal do advisor rola e todos os botões são alcançáveis
# ---------------------------------------------------------------------------

_ADVISOR = {
    "recommend_cloud": True,
    "reasons": [f"Motivo {i}: repositório grande e com muitas linguagens" for i in range(6)],
    "metrics": {"total_files": 2400, "total_size_mb": 180, "languages": ["py", "ts", "go", "rs", "c", "java"],
                "max_depth": 12},
    "suggested_provider": "openrouter", "suggested_model": "m/0",
    "suggested_models": [{"id": f"provedor/modelo-{i}", "quality": 90 - i, "cost_brl": 1.5 + i,
                          "cost_usd": 0.3 + i} for i in range(5)],
    "estimated_time_local_min": 45, "estimated_time_cloud_min": 6,
    "estimated_tokens_in": 900000, "usd_brl": 5.4, "fx_source": "teste",
}


def test_modal_do_advisor_rola_e_cancelar_e_alcancavel(abrir_pagina):
    sessao = abrir_pagina({("POST", r"/api/analyze"): lambda req: (200, {"task_id": None, "advisor": _ADVISOR})},
                          viewport={"width": 1366, "height": 657})
    # o checkbox real é visualmente oculto (toggle estilizado): marca direto no DOM
    sessao.page.eval_on_selector("#withReversaToggle", "el => { el.checked = true; }")
    sessao.page.fill("#repoUrl", "https://github.com/grande/repo")
    sessao.page.click("#analyzeBtn")
    sessao.page.locator("#advisorCancel").wait_for(state="attached", timeout=10000)

    sessao.page.click("#advisorCancel", timeout=5000)  # antes: "element is outside of the viewport"

    sessao.esperar("() => !document.getElementById('advisorCancel')", timeout_ms=5000)
    assert not sessao.page.is_disabled("#analyzeBtn")


# ---------------------------------------------------------------------------
# frontend#7 — busca direcionada não acopla em tarefa alheia deduplicada
# ---------------------------------------------------------------------------

def _mocks_busca(status_da_tarefa: dict):
    return {
        ("GET", r"/api/projects"): lambda req: (200, ["Projeto_Alpha"]),
        ("POST", r"/api/directed_search"): lambda req: (200, {
            "task_id": "t-dedup", "dedup": True,
            "message": "Já existe uma análise em andamento para projeto=Projeto_Alpha."}),
        ("GET", r"/api/status/t-dedup"): lambda req: (200, status_da_tarefa),
    }


def _buscar(sessao):
    sessao.esperar("() => [...document.querySelectorAll('#searchProjeto option')].some(o => o.value === 'Projeto_Alpha')")
    sessao.page.fill("#searchDescricao", "parser de PDF")
    sessao.page.select_option("#searchProjeto", "Projeto_Alpha")
    sessao.page.click("#directedSearchBtn")


def test_busca_direcionada_nao_acompanha_tarefa_alheia(abrir_pagina):
    # Um "Escanear Projeto" do mesmo projeto, que termina sem `suggestions`: antes a
    # UI acompanhava ESTA tarefa e dizia "Nenhum repositório encontrado".
    alheia = {"status": "completed", "progress": 100, "message": "Varredura concluída!",
              "result": {"repos_analisados": []}, "error": None, "kind": "scan_projects"}
    sessao = abrir_pagina(_mocks_busca(alheia))

    _buscar(sessao)
    sessao.esperar_que(lambda: sessao.dialogos, timeout_s=8)

    assert "outra tarefa" in sessao.dialogos[0]
    assert sessao.page.locator("#directedResults").get_attribute("class").split().count("hidden") == 1
    assert sessao.page.inner_text("#directedSearchBtn span") == "Buscar Repositórios"


def test_busca_direcionada_acompanha_a_mesma_busca_deduplicada(abrir_pagina):
    mesma = {"status": "completed", "progress": 100, "message": "ok", "error": None,
             "kind": "directed_search:Projeto_Alpha",
             "result": {"suggestions": [{"name": "pdf-kit", "url": "https://github.com/o/pdf-kit",
                                         "description": "Parser", "stars": 10, "source": "github"}]}}
    sessao = abrir_pagina(_mocks_busca(mesma))

    _buscar(sessao)
    sessao.esperar("() => !document.getElementById('directedResults').classList.contains('hidden')",
                   timeout_ms=8000)

    assert "pdf-kit" in sessao.page.inner_text("#directedResultsBody")
    assert not sessao.dialogos


# ---------------------------------------------------------------------------
# frontend#11 (pedido cruzado do validator_sistema) — benchmark mostra o motivo
# ---------------------------------------------------------------------------

def test_benchmark_recusado_mostra_o_motivo(abrir_pagina):
    sessao = abrir_pagina({("POST", r"/api/benchmark/run"): lambda req: (200, {
        "status": "indisponivel", "motivo": "Ollama fora do ar (conexão recusada em 127.0.0.1:11434)."})})
    sessao.page.click("#tabBtnCapacidades")
    sessao.page.fill("#benchRuleset", "Prefira funções puras.")
    sessao.page.fill("#benchTasks", "date picker em React")

    sessao.page.click("#benchRunBtn")
    sessao.esperar("() => !document.getElementById('benchRunBtn').disabled && "
                   "document.getElementById('benchResult').textContent.includes('indisponivel')")

    texto = sessao.page.inner_text("#benchResult")
    assert "Ollama fora do ar" in texto  # antes: só "indisponivel"
    assert sessao.page.locator("#benchResult script, #benchResult img").count() == 0


# ---------------------------------------------------------------------------
# Cache-busting do script (o navegador não pode servir o script_v4.js antigo)
# ---------------------------------------------------------------------------

def test_index_referencia_versao_nova_do_script():
    m = re.search(r'script_v4\.js\?v=(\d+)', _HTML.read_text(encoding="utf-8"))
    assert m and int(m.group(1)) >= 20
