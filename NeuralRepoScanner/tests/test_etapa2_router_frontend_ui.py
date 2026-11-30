"""Regressão (etapa 2 / router_frontend) — fluxos do frontend em Chromium headless.

O frontend é Vanilla JS sem runner próprio. Estes testes carregam o `index.html`
+ `script_v4.js` REAIS num Chromium headless (Playwright) e clicam nos botões,
com a rede 100% interceptada (`page.route`):

  * mesma origem (`http://neuralrepo.test`) → por padrão vai para o app FastAPI
    REAL via `TestClient` (ponte em memória: sem porta, sem uvicorn); endpoints
    que dependem de LLM/background são mockados por teste;
  * CDNs (feather, mermaid, marked, fontes) → stubs locais; qualquer outro host
    → abortado. O Chromium ainda sobe com `--host-resolver-rules` que recusa
    toda resolução DNS: nada sai da máquina (suíte hermética).

Sem Playwright ou sem o Chromium do Playwright instalado, os testes de navegador
são pulados (as checagens estáticas deste módulo continuam rodando).

Achados cobertos:
  * reversa-router#0 / services-misc#1 / frontend#1 — botão "PDF" do histórico
    (pré-checagem HEAD → "Erro ao exportar PDF: HTTP 404");
  * frontend#0 — "Escanear Projeto" chamava `displayFileResults()`, inexistente:
    os resultados nunca apareciam;
  * frontend#2 — depois que qualquer outro fluxo terminava, a Eng. Reversa de
    programa local ficava bloqueada ("Uma análise já está em andamento") até
    recarregar a página.
"""
from __future__ import annotations

import json
import re
import shutil
import time
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

_V1 = Path(__file__).resolve().parents[1]
_JS = _V1 / "frontend" / "script_v4.js"

ORIGEM = "http://neuralrepo.test"

_STUBS_CDN = {
    "feather": "window.feather={replace:function(){},icons:{}};",
    "mermaid": ("window.mermaid={initialize:function(){},"
                "run:function(){return Promise.resolve();}};"),
    "marked": "window.marked={parse:function(s){return String(s);}};",
}

# Chamadas feitas no carregamento da página: respostas fixas e inofensivas para o
# teste não depender do estado do banco hermético (compartilhado pela sessão) nem
# disparar runners de background (check_updates) ou o relatório de startup.
_MOCKS_CARREGAMENTO = {
    ("GET", r"/api/status/startup"): lambda req: (200, {"status": "not_found"}),
    ("GET", r"/api/check_updates"): lambda req: (404, {"detail": "desligado no teste"}),
    ("GET", r"/api/tasks/active"): lambda req: (200, {"running_count": 0, "pending_count": 0,
                                                      "running": [], "pending": [],
                                                      "llm_lock_busy": False}),
    ("GET", r"/api/history"): lambda req: (200, []),
    ("GET", r"/api/skills/history"): lambda req: (200, []),
    ("GET", r"/api/projects"): lambda req: (200, []),
}

_CABECALHOS_DESCARTADOS = {"content-length", "content-encoding", "transfer-encoding"}


# ---------------------------------------------------------------------------
# Harness
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def navegador():
    sync_api = pytest.importorskip("playwright.sync_api")
    try:
        pw = sync_api.sync_playwright().start()
    except Exception as exc:  # pragma: no cover - depende do ambiente
        pytest.skip(f"Playwright indisponível: {exc}")
    try:
        browser = pw.chromium.launch(
            headless=True,
            # Recusa toda resolução DNS: nem preconnect/prefetch sai da máquina.
            args=["--host-resolver-rules=MAP * ~NOTFOUND"],
        )
    except Exception as exc:  # pragma: no cover - depende do ambiente
        pw.stop()
        pytest.skip(f"Chromium do Playwright não instalado: {exc}")
    try:
        yield browser
    finally:
        browser.close()
        pw.stop()


@pytest.fixture(scope="module")
def cliente_app():
    from backend.app import app

    return TestClient(app)


class _Sessao:
    """Uma aba com o frontend real e a rede inteiramente interceptada."""

    def __init__(self, browser, cliente, mocks):
        self.cliente = cliente
        self.mocks = {**_MOCKS_CARREGAMENTO, **mocks}
        self.requisicoes: list[tuple[str, str]] = []  # (método, caminho) das chamadas /api/
        self.dialogos: list[str] = []
        self.downloads = []
        self.erros_console: list[str] = []
        self.ctx = browser.new_context(accept_downloads=True)
        self.page = self.ctx.new_page()
        self.page.route("**/*", self._rotear)
        self.page.on("dialog", self._dialogo)
        self.page.on("download", lambda download: self.downloads.append(download))
        self.page.on("pageerror", lambda exc: self.erros_console.append(str(exc)))
        self.page.on("console", lambda msg: self.erros_console.append(msg.text)
                     if msg.type == "error" else None)

    def _dialogo(self, dialogo):
        self.dialogos.append(f"{dialogo.type}: {dialogo.message}")
        dialogo.accept()

    def _rotear(self, route, request):
        url = request.url
        if not url.startswith(ORIGEM + "/"):
            for nome, corpo in _STUBS_CDN.items():
                if nome in url:
                    return route.fulfill(status=200, content_type="application/javascript", body=corpo)
            if "fonts.g" in url:
                return route.fulfill(status=200, content_type="text/css", body="")
            return route.abort()
        partes = urlsplit(url)
        if partes.path.startswith("/api/"):
            self.requisicoes.append((request.method, partes.path))
        for (metodo, padrao), resposta in self.mocks.items():
            if metodo == request.method and re.fullmatch(padrao, partes.path):
                status, corpo = resposta(request)
                return route.fulfill(status=status, content_type="application/json",
                                     body=json.dumps(corpo))
        return self._ponte_app(route, request, partes)

    def _ponte_app(self, route, request, partes):
        """Encaminha a requisição ao app FastAPI real (TestClient, em memória)."""
        alvo = partes.path + (f"?{partes.query}" if partes.query else "")
        cabecalhos = {}
        if request.headers.get("content-type"):
            cabecalhos["content-type"] = request.headers["content-type"]
        resp = self.cliente.request(request.method, alvo, content=request.post_data_buffer,
                                    headers=cabecalhos)
        hdrs = {k: v for k, v in resp.headers.items() if k.lower() not in _CABECALHOS_DESCARTADOS}
        route.fulfill(status=resp.status_code, headers=hdrs, body=resp.content)

    def esperar(self, expressao_js: str, timeout_ms: int = 15000):
        self.page.wait_for_function(expressao_js, timeout=timeout_ms)

    def esperar_requisicao(self, metodo: str, caminho: str, timeout_s: float = 10.0):
        limite = time.monotonic() + timeout_s
        while (metodo, caminho) not in self.requisicoes and time.monotonic() < limite:
            self.page.wait_for_timeout(100)
        assert (metodo, caminho) in self.requisicoes, (
            f"{metodo} {caminho} não foi enviado; requisições: {self.requisicoes}")

    def esperar_download(self, timeout_s: float = 10.0):
        limite = time.monotonic() + timeout_s
        while not self.downloads and time.monotonic() < limite:
            self.page.wait_for_timeout(100)
        assert self.downloads, f"nenhum download ocorreu; diálogos: {self.dialogos}"
        return self.downloads[0]

    def fechar(self):
        self.ctx.close()


@pytest.fixture
def abrir_pagina(navegador, cliente_app):
    sessoes: list[_Sessao] = []

    def _abrir(mocks=None) -> _Sessao:
        sessao = _Sessao(navegador, cliente_app, mocks or {})
        sessoes.append(sessao)
        sessao.page.goto(ORIGEM + "/")
        return sessao

    yield _abrir
    for sessao in sessoes:
        sessao.fechar()


def _card_historico(nome: str) -> dict:
    return {"id": 1, "nome": nome, "url": f"https://github.com/exemplo/{nome}",
            "descricao": "d", "aplicabilidade": "a", "seguro": "Sim", "cuidados": "c",
            "nivel_risco": "Baixo", "fonte": "github", "tags": ""}


# ---------------------------------------------------------------------------
# Botão PDF do histórico (reversa-router#0 / services-misc#1 / frontend#1)
# ---------------------------------------------------------------------------

_BLUEPRINT_MINIMO = (
    "# Blueprint Reversa\n\n"
    "## 2. Stack Tecnológico Completo\n\n"
    "| Camada | Tecnologia | Versao | Proposito | Confianca |\n"
    "|--------|------------|--------|-----------|-----------|\n"
    "| Stack | Python 3.12 | - | - | 🟡 |\n"
)


@pytest.fixture
def repo_com_blueprint():
    from backend.reversa_orchestrator import get_default_orchestrator
    from backend.services.pdf_exporter import can_export

    if not can_export().get("any"):
        pytest.skip("nenhum backend de PDF instalado (weasyprint/reportlab)")
    repo = "_etapa2_rf_pdf_ui"
    pasta = get_default_orchestrator().sdd_base / repo
    pasta.mkdir(parents=True, exist_ok=True)
    (pasta / f"Blueprint_Reversa_{repo}.md").write_text(_BLUEPRINT_MINIMO, encoding="utf-8")
    try:
        yield repo
    finally:
        shutil.rmtree(pasta, ignore_errors=True)


def _clicar_pdf(sessao: _Sessao):
    sessao.page.click("#tabBtnHistory")
    sessao.page.click(".export-pdf-btn")
    # o `finally` do handler reabilita o botão: fim do fluxo (sucesso ou erro)
    sessao.esperar("() => !document.querySelector('.export-pdf-btn').disabled")


def _chamadas_pdf(sessao: _Sessao) -> list[tuple[str, str]]:
    return [r for r in sessao.requisicoes if r[1].endswith("/pdf")]


def test_botao_pdf_baixa_o_pdf_com_um_unico_get(abrir_pagina, repo_com_blueprint):
    repo = repo_com_blueprint
    sessao = abrir_pagina({("GET", r"/api/history"): lambda req: (200, [_card_historico(repo)])})

    _clicar_pdf(sessao)

    assert not sessao.dialogos, sessao.dialogos  # antes: "Erro ao exportar PDF: HTTP 404"
    download = sessao.esperar_download()
    assert download.suggested_filename == f"Blueprint_Reversa_{repo}.pdf"
    assert Path(download.path()).read_bytes().startswith(b"%PDF")
    # um único GET: sem HEAD e sem gerar o PDF duas vezes
    assert _chamadas_pdf(sessao) == [("GET", f"/api/reversa/blueprint/{repo}/pdf")]


def test_botao_pdf_sem_blueprint_mostra_o_detail_do_backend(abrir_pagina):
    repo = "_etapa2_rf_pdf_sem_blueprint"
    sessao = abrir_pagina({("GET", r"/api/history"): lambda req: (200, [_card_historico(repo)])})

    _clicar_pdf(sessao)

    assert _chamadas_pdf(sessao) == [("GET", f"/api/reversa/blueprint/{repo}/pdf")]
    assert len(sessao.dialogos) == 1
    assert "Erro ao exportar PDF" in sessao.dialogos[0]
    assert "Blueprint não encontrado" in sessao.dialogos[0]
    assert not sessao.downloads


# ---------------------------------------------------------------------------
# "Escanear Projeto" mostra os resultados (frontend#0)
# ---------------------------------------------------------------------------

# Formato do `result` do scan_projects_runner (backend/app.py).
_RESULTADO_SCAN = {
    "repos_analisados": [
        {"url": "https://github.com/octocat/Hello-World", "nome": "Hello-World", "acao": "novo"},
        {"url": "https://github.com/octocat/Spoon-Knife", "nome": "Spoon-Knife", "acao": "reavaliado"},
    ],
    "skills_analisadas": [{"nome": "Skill <b>Injetada</b>", "acao": "nova"}],
    "errors": [{"tipo": "repositorio", "item": "https://github.com/exemplo/quebrado",
                "error": "rate limit do GitHub"}],
    "reversa_local": [],
    "message": "3 item(ns) encontrado(s) e analisado(s).",
    "reversa_task_id": "rev-1", "reversa_url_count": 2, "reversa_local_count": 1,
}


def test_js_define_o_renderer_chamado_pelo_scan_de_projeto():
    js = _JS.read_text(encoding="utf-8")
    assert "displayFileResults(taskLog.result" in js
    assert re.search(r"function\s+displayFileResults\s*\(", js), (
        "o scan de projeto chama displayFileResults(), que não está definida")


def test_scan_de_projeto_concluido_mostra_repos_skills_e_erros(abrir_pagina):
    sessao = abrir_pagina({
        ("GET", r"/api/projects"): lambda req: (200, ["DemoProj"]),
        ("POST", r"/api/scan_projects"): lambda req: (200, {"task_id": "scan-1", "status": "pending"}),
        ("GET", r"/api/status/scan-1"): lambda req: (200, {
            "status": "completed", "progress": 100, "message": "Varredura concluída!",
            "result": _RESULTADO_SCAN, "error": None}),
    })
    sessao.esperar("() => document.querySelectorAll('#projectSelect option').length > 2")
    sessao.page.select_option("#projectSelect", "DemoProj")

    sessao.page.click("#scanProjectBtn")
    sessao.esperar("() => document.getElementById('progressETA').textContent.includes('Concluído')")
    sessao.esperar("() => !document.getElementById('fileResults').classList.contains('hidden')",
                   timeout_ms=5000)

    assert sessao.page.inner_text("#fileResultsTitle") == "Scan: DemoProj"
    corpo = sessao.page.inner_text("#fileResultsBody")
    assert "3 item(ns) encontrado(s) e analisado(s)." in corpo
    assert "Hello-World" in corpo and "Novo" in corpo
    assert "Spoon-Knife" in corpo and "Reavaliado" in corpo
    assert "Skill <b>Injetada</b>" in corpo  # texto escapado, não HTML
    assert sessao.page.locator("#fileResultsBody b").count() == 0
    assert "rate limit do GitHub" in corpo
    assert sessao.page.locator(
        "#fileResultsBody a[href='https://github.com/octocat/Hello-World']").count() == 1
    assert not [e for e in sessao.erros_console if "displayFileResults" in e], sessao.erros_console
    assert not sessao.page.is_disabled("#scanProjectBtn")


# ---------------------------------------------------------------------------
# Scan local liberado depois que outro fluxo termina (frontend#2)
# ---------------------------------------------------------------------------

_MSG_BLOQUEIO = "Uma análise já está em andamento"

_STATUS_ANALISE = {
    "concluida": {"status": "completed", "progress": 100, "message": "ok", "error": None,
                  "result": {"repositorio": "Hello-World", "descricao_simplificada": "d",
                             "seguro": "Sim", "nivel_risco": "Baixo", "aplicabilidade": "a",
                             "cuidados_implementacao": "c", "observacoes_seguranca": "o"}},
    "erro": {"status": "error", "progress": 30, "message": "x", "result": None,
             "error": "falha simulada"},
    "rodando": {"status": "running", "progress": 40, "message": "analisando", "result": None,
                "error": None},
}

_MOCKS_SCAN_LOCAL = {
    ("POST", r"/api/reversa/scan_local"): lambda req: (200, {"task_id": "ls-1", "status": "pending"}),
    ("GET", r"/api/status/ls-1"): lambda req: (200, {"status": "running", "progress": 5,
                                                     "message": "classificando",
                                                     "result": {"program_kind": "electron"},
                                                     "error": None}),
}


def _mocks_analise(cenario: str) -> dict:
    return {
        ("POST", r"/api/analyze"): lambda req: (200, {"task_id": "an-1", "status": "pending"}),
        ("GET", r"/api/status/an-1"): lambda req: (200, _STATUS_ANALISE[cenario]),
        **_MOCKS_SCAN_LOCAL,
    }


def _analisar_url(sessao: _Sessao):
    sessao.page.fill("#repoUrl", "https://github.com/octocat/Hello-World")
    sessao.page.click("#analyzeBtn")


def _iniciar_scan_local(sessao: _Sessao) -> str:
    sessao.page.fill("#localPathInput", r"C:\Program Files\Programa Qualquer")
    sessao.page.click("#localScanBtn")
    return sessao.page.inner_text("#localScanStatus")


def _esperar_scan_local_enviado(sessao: _Sessao):
    sessao.esperar_requisicao("POST", "/api/reversa/scan_local")


def test_js_fluxos_encerram_pelo_stop_active_flow():
    """Todo ramo terminal (concluído/erro) libera o progressTimer E o activeFlowBtn.

    `clearInterval(progressTimer)` solto deixava `activeFlowBtn` apontando para o
    botão do fluxo encerrado, e a guarda de re-entrância de `startLocalScan`
    recusava o scan local até recarregar a página.
    """
    js = _JS.read_text(encoding="utf-8")
    inicio = js.index("function stopActiveFlow()")
    fim = js.index("}", js.index("activeFlowBtn = null;", inicio))
    fora = [m.start() for m in re.finditer(r"clearInterval\(\s*progressTimer\s*\)", js)
            if not inicio <= m.start() <= fim]
    linhas = [js.count("\n", 0, pos) + 1 for pos in fora]
    assert not linhas, f"clearInterval(progressTimer) fora de stopActiveFlow nas linhas {linhas}"


@pytest.mark.parametrize("cenario", ["concluida", "erro"])
def test_scan_local_liberado_depois_da_analise_de_url(abrir_pagina, cenario):
    sessao = abrir_pagina(_mocks_analise(cenario))
    _analisar_url(sessao)
    # os dois ramos terminais reabilitam o botão de análise
    sessao.esperar("() => !document.getElementById('analyzeBtn').disabled")

    status = _iniciar_scan_local(sessao)

    assert _MSG_BLOQUEIO not in status
    _esperar_scan_local_enviado(sessao)


def test_scan_local_liberado_depois_do_scan_de_projeto(abrir_pagina):
    sessao = abrir_pagina({
        ("GET", r"/api/projects"): lambda req: (200, ["DemoProj"]),
        ("POST", r"/api/scan_projects"): lambda req: (200, {"task_id": "scan-1", "status": "pending"}),
        ("GET", r"/api/status/scan-1"): lambda req: (200, {
            "status": "completed", "progress": 100, "message": "ok",
            "result": _RESULTADO_SCAN, "error": None}),
        **_MOCKS_SCAN_LOCAL,
    })
    sessao.esperar("() => document.querySelectorAll('#projectSelect option').length > 2")
    sessao.page.select_option("#projectSelect", "DemoProj")
    sessao.page.click("#scanProjectBtn")
    sessao.esperar("() => document.getElementById('progressETA').textContent.includes('Concluído')")

    status = _iniciar_scan_local(sessao)

    assert _MSG_BLOQUEIO not in status
    _esperar_scan_local_enviado(sessao)


def test_scan_local_continua_bloqueado_enquanto_outro_fluxo_roda(abrir_pagina):
    """A guarda de re-entrância segue valendo para um fluxo AINDA em andamento."""
    sessao = abrir_pagina(_mocks_analise("rodando"))
    _analisar_url(sessao)
    sessao.esperar_requisicao("GET", "/api/status/an-1")  # polling ativo

    status = _iniciar_scan_local(sessao)

    assert _MSG_BLOQUEIO in status
    assert ("POST", "/api/reversa/scan_local") not in sessao.requisicoes
