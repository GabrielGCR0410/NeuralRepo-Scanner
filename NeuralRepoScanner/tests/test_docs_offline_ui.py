"""/docs (Swagger UI) abre sem internet e respeitando a CSP do app.

Antes, o /docs padrão do FastAPI carregava swagger-ui-bundle.js e o CSS do
jsdelivr. A CSP do app (script-src 'self') bloqueava, e a página ficava em
branco, com ou sem internet. Agora os arquivos vêm de frontend/vendor/.

O teste abre a página no Chromium com toda requisição para fora da origem
registrada e abortada, e as da origem respondidas pelo app real (TestClient),
com os cabeçalhos dele, inclusive a CSP.
"""
from __future__ import annotations

import re
from urllib.parse import urlsplit

from tests.test_etapa2_router_frontend_ui import ORIGEM, cliente_app, navegador  # noqa: F401 — fixtures

_DESCARTADOS = {"content-length", "content-encoding", "transfer-encoding"}


def test_docs_so_referencia_arquivos_locais(cliente_app):  # noqa: F811
    html = cliente_app.get("/docs").text
    externos = re.findall(r'(?:src|href)="(https?://[^"]+)"', html)
    assert externos == [], externos
    assert "jsdelivr" not in html and "validatorUrl" in html
    for arquivo in re.findall(r'"(/vendor/swagger-ui-dist-[^"]+)"', html):
        r = cliente_app.get(arquivo)
        assert r.status_code == 200 and r.content, arquivo
    assert cliente_app.get("/redoc").status_code == 404  # também buscava CDN


def test_docs_renderiza_sem_rede_externa(navegador, cliente_app):  # noqa: F811
    externas: list[str] = []
    erros: list[str] = []
    ctx = navegador.new_context()
    page = ctx.new_page()

    def _rotear(route, request):
        if not request.url.startswith(ORIGEM + "/"):
            externas.append(request.url)
            return route.abort()
        partes = urlsplit(request.url)
        alvo = partes.path + (f"?{partes.query}" if partes.query else "")
        resp = cliente_app.request(request.method, alvo)
        cabecalhos = {k: v for k, v in resp.headers.items() if k.lower() not in _DESCARTADOS}
        route.fulfill(status=resp.status_code, headers=cabecalhos, body=resp.content)

    page.route("**/*", _rotear)
    page.on("console", lambda msg: erros.append(msg.text) if msg.type == "error" else None)
    page.on("pageerror", lambda exc: erros.append(str(exc)))
    try:
        page.goto(ORIGEM + "/docs")
        page.wait_for_selector("#swagger-ui .opblock", timeout=20000)
        assert page.locator("#swagger-ui .opblock").count() > 10
        assert "NeuralRepo Scanner API" in page.inner_text("#swagger-ui")
        assert externas == [], externas
        assert not [e for e in erros if "Content Security Policy" in e], erros
    finally:
        ctx.close()
