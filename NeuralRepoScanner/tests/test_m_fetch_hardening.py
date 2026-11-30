"""Regressao M-10 — endurecimento de FETCH nos scanners (SSRF redirect + corpo sem cap).

Grupo FETCH. Cobre as duas falhas corrigidas em
`backend/github_scanner.py` e `backend/hf_scanner.py`:

  1. SSRF por redirect: antes, `requests.get` seguia 30x automaticamente
     (`allow_redirects` default = True), entao um servidor publico podia
     responder `302 Location: http://127.0.0.1/` ou
     `302 Location: http://169.254.169.254/` (metadados de cloud) e o cliente
     re-emitia o GET contra o alvo interno. Agora `safe_get` usa
     `allow_redirects=False` e valida o header `Location` (parse PURO, sem DNS)
     contra os helpers de `backend.vcs.url_guard`; host privado/loopback/
     link-local/metadata e rejeitado (retorna None).

  2. Corpo sem cap: antes, `.text`/`.json()` materializavam o corpo inteiro na
     memoria — um servidor hostil podia devolver gigabytes e estourar o
     processo. Agora `safe_get` usa `stream=True` + leitura em chunks capada a
     `max_bytes`, truncando acima do limite.

Tudo determinISTICO e air-gapped: `requests.get` e monkeypatchado, nenhuma
rede real e nenhuma resolucao DNS (a validacao de Location e parse puro).
"""
from __future__ import annotations

import os
import sys

import pytest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from backend import github_scanner
from backend import hf_scanner
from backend.github_scanner import (
    safe_get,
    MAX_BYTES_JSON,
    MAX_BYTES_RAW,
    _location_is_safe,
)


# ---------------------------------------------------------------------------
# Fake Response — imita o suficiente da API de `requests.Response` usada por
# `safe_get` (status_code, headers, iter_content, close).
# ---------------------------------------------------------------------------
class FakeResponse:
    def __init__(self, status_code=200, headers=None, body=b"", chunk=64 * 1024):
        self.status_code = status_code
        self.headers = headers or {}
        self._body = body
        self._chunk = chunk
        self.closed = False

    def iter_content(self, chunk_size=64 * 1024):
        step = chunk_size or self._chunk
        for i in range(0, len(self._body), step):
            yield self._body[i:i + step]

    def close(self):
        self.closed = True


def _make_get(script):
    """Fabrica um substituto de `requests.get` guiado por uma lista de respostas.

    `script` e uma lista de `FakeResponse` (ou callables que recebem a url e
    devolvem uma FakeResponse). Cada chamada consome o proximo item; registra
    as URLs visitadas em `.calls` para asserts de re-emissao de redirect.
    """
    state = {"i": 0, "calls": []}

    def fake_get(url, **kwargs):
        state["calls"].append(url)
        item = script[min(state["i"], len(script) - 1)]
        state["i"] += 1
        # Garante que NUNCA seguimos redirect automaticamente.
        assert kwargs.get("allow_redirects") is False, "safe_get deve usar allow_redirects=False"
        assert kwargs.get("stream") is True, "safe_get deve usar stream=True"
        return item(url) if callable(item) else item

    fake_get.state = state
    return fake_get


# ===========================================================================
# 1) SSRF por redirect — Location interno e rejeitado
# ===========================================================================
@pytest.mark.parametrize("alvo", [
    "http://127.0.0.1/",
    "http://127.0.0.1:8003/admin",
    "http://169.254.169.254/latest/meta-data/",
    "http://localhost/secret",
    "http://10.0.0.5/internal",
    "http://192.168.1.1/",
    "http://[::1]/",
    "http://2130706433/",       # 127.0.0.1 em decimal inteiro
    "http://0x7f000001/",       # 127.0.0.1 em hexadecimal
])
def test_safe_get_rejeita_redirect_para_host_interno(monkeypatch, alvo):
    """302 com Location apontando para host interno/metadata retorna None.

    Sem o fix, `requests` seguiria o 302 e bateria no alvo interno (SSRF).
    """
    redirect = FakeResponse(status_code=302, headers={"Location": alvo})
    fake_get = _make_get([redirect])
    monkeypatch.setattr(github_scanner.requests, "get", fake_get)

    res = safe_get("https://api.github.com/repos/x/y", max_bytes=MAX_BYTES_JSON)

    assert res is None, f"Location interno {alvo!r} deveria ser rejeitado"
    # Apenas a primeira requisicao foi feita; o redirect NAO foi re-emitido.
    assert fake_get.state["calls"] == ["https://api.github.com/repos/x/y"]


def test_safe_get_segue_redirect_para_host_publico(monkeypatch):
    """302 com Location publico e re-emitido manualmente e a resposta final volta."""
    final_body = b'{"ok": true}'
    redirect = FakeResponse(status_code=302, headers={"Location": "https://cdn.example.com/raw"})
    final = FakeResponse(status_code=200, body=final_body)
    fake_get = _make_get([redirect, final])
    monkeypatch.setattr(github_scanner.requests, "get", fake_get)

    res = safe_get("https://api.github.com/repos/x/y", max_bytes=MAX_BYTES_JSON)

    assert res is not None
    assert res.status_code == 200
    assert res._content == final_body
    # Re-emitiu manualmente contra o Location publico.
    assert fake_get.state["calls"] == [
        "https://api.github.com/repos/x/y",
        "https://cdn.example.com/raw",
    ]


def test_safe_get_rejeita_redirect_relativo_para_loopback(monkeypatch):
    """Location relativo resolve contra a URL atual; se cair em loopback, rejeita."""
    # A URL base e loopback (cenario hipotetico); o Location relativo herda o host.
    redirect = FakeResponse(status_code=302, headers={"Location": "/internal"})
    fake_get = _make_get([redirect])
    monkeypatch.setattr(github_scanner.requests, "get", fake_get)

    res = safe_get("http://127.0.0.1/start", max_bytes=MAX_BYTES_JSON)
    assert res is None


def test_safe_get_rejeita_redirect_sem_location(monkeypatch):
    """30x sem header Location e tratado como falha (None), nunca loop infinito."""
    redirect = FakeResponse(status_code=301, headers={})
    fake_get = _make_get([redirect])
    monkeypatch.setattr(github_scanner.requests, "get", fake_get)

    res = safe_get("https://api.github.com/repos/x/y", max_bytes=MAX_BYTES_JSON)
    assert res is None


def test_safe_get_aborta_cadeia_longa_de_redirects(monkeypatch):
    """Cadeia de redirects publicos alem do limite retorna None (fail-closed)."""
    # Sempre devolve um 302 para outro host publico — loop que excede _MAX_REDIRECTS.
    def always_redirect(url):
        return FakeResponse(status_code=302, headers={"Location": "https://a.example.com/next"})

    fake_get = _make_get([always_redirect])
    monkeypatch.setattr(github_scanner.requests, "get", fake_get)

    res = safe_get("https://api.github.com/repos/x/y", max_bytes=MAX_BYTES_JSON)
    assert res is None


# ===========================================================================
# 2) Corpo sem cap — leitura em streaming e truncada
# ===========================================================================
def test_safe_get_trunca_corpo_gigante(monkeypatch):
    """Corpo muito maior que max_bytes e truncado exatamente no cap."""
    cap = 1024  # 1 KiB para o teste ser rapido
    gigante = b"A" * (cap * 50)  # 50 KiB
    resp = FakeResponse(status_code=200, body=gigante)
    fake_get = _make_get([resp])
    monkeypatch.setattr(github_scanner.requests, "get", fake_get)

    res = safe_get("https://raw.example.com/big", max_bytes=cap)

    assert res is not None
    assert len(res._content) == cap, "corpo deveria ser truncado no cap exato"
    assert res._content == b"A" * cap
    assert resp.closed is True, "a resposta deve ser fechada apos a leitura"


def test_safe_get_corpo_dentro_do_cap_intacto(monkeypatch):
    """Corpo abaixo do cap volta integral (sem truncamento)."""
    body = b"conteudo pequeno do README"
    resp = FakeResponse(status_code=200, body=body)
    fake_get = _make_get([resp])
    monkeypatch.setattr(github_scanner.requests, "get", fake_get)

    res = safe_get("https://raw.example.com/readme", max_bytes=MAX_BYTES_RAW)

    assert res is not None
    assert res._content == body


def test_safe_get_timeout_retorna_none(monkeypatch):
    """Timeout de rede vira None (sem propagar excecao ao chamador)."""
    def boom(url, **kwargs):
        raise github_scanner.requests.exceptions.Timeout("estourou")

    monkeypatch.setattr(github_scanner.requests, "get", boom)
    res = safe_get("https://api.github.com/repos/x/y", max_bytes=MAX_BYTES_JSON)
    assert res is None


# ===========================================================================
# 3) Validador puro de Location (sem rede / sem DNS)
# ===========================================================================
@pytest.mark.parametrize("url,esperado", [
    ("https://github.com/owner/repo", True),
    ("https://cdn-lfs.huggingface.co/x", True),
    ("http://127.0.0.1/", False),
    ("http://169.254.169.254/", False),
    ("http://localhost:11434/", False),
    ("http://10.1.2.3/", False),
    ("http://172.16.0.1/", False),
    ("http://192.168.0.1/", False),
    ("http://[::1]/", False),
    ("http://2130706433/", False),   # 127.0.0.1 decimal
    ("http://0x7f000001/", False),   # 127.0.0.1 hex
    ("", False),                     # vazio → fail-closed
    ("not a url", False),            # host indeterminado → fail-closed
])
def test_location_is_safe(url, esperado):
    assert _location_is_safe(url) is esperado


# ===========================================================================
# 4) Integracao nos scanners — github_scanner._request_with_retry e hf_scanner
# ===========================================================================
def test_request_with_retry_rejeita_redirect_interno(monkeypatch):
    """_request_with_retry (GitHub) nao segue 302 para host interno."""
    # max_retries default = 2 → tenta 3x; todas devolvem o mesmo redirect interno.
    redirect = FakeResponse(status_code=302, headers={"Location": "http://169.254.169.254/"})
    fake_get = _make_get([redirect])
    monkeypatch.setattr(github_scanner.requests, "get", fake_get)
    # Evita os sleeps de retry deixarem o teste lento.
    monkeypatch.setattr(github_scanner.time, "sleep", lambda *_: None)

    res = github_scanner._request_with_retry("https://api.github.com/repos/x/y", {})
    assert res is None


def test_hf_search_ignora_redirect_interno(monkeypatch):
    """search_huggingface degrada para lista vazia quando o HF responde redirect interno."""
    redirect = FakeResponse(status_code=302, headers={"Location": "http://127.0.0.1/"})

    def fake_get(url, **kwargs):
        assert kwargs.get("allow_redirects") is False
        assert kwargs.get("stream") is True
        return redirect

    monkeypatch.setattr(hf_scanner.requests, "get", fake_get)
    resultado = hf_scanner.search_huggingface("nlp", limit=5)
    assert resultado == []


def test_hf_search_trunca_corpo_gigante(monkeypatch):
    """search_huggingface usa o cap JSON — corpo gigante nao estoura a memoria.

    Mesmo que o JSON truncado vire invalido, o erro e engolido (lista vazia),
    nunca um OOM por carregar gigabytes.
    """
    gigante = b'[{"id":"a/b"}' + b" " * (MAX_BYTES_JSON * 3) + b"]"
    resp = FakeResponse(status_code=200, body=gigante)

    captured = {}

    def fake_get(url, **kwargs):
        captured["stream"] = kwargs.get("stream")
        return resp

    monkeypatch.setattr(hf_scanner.requests, "get", fake_get)
    resultado = hf_scanner.search_huggingface("nlp", limit=5)
    # O corpo foi lido em streaming e truncado; nao houve OOM.
    assert captured["stream"] is True
    assert resp.closed is True
    assert isinstance(resultado, list)
