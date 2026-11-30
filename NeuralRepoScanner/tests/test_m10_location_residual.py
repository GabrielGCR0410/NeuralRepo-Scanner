"""Regressao M-10 (residual #3c) — endurecimento do header `Location` nos scanners.

`_location_is_safe` (`backend/github_scanner.py`) ja rejeitava Location com IP
literal privado/loopback/metadata (parse puro). Esta suite cobre os dois
residuos:

  3c.1 (MUST) ESQUEMA do Location: antes, `file://`, `gopher://`, `dict://`,
       `ldap://` passavam quando o host nao casava um IP bloqueado — um redirect
       HTTP podia apontar para leitura de filesystem/servico interno. Agora so
       `http`/`https` passam; qualquer outro esquema e rejeitado (None) e o
       redirect NAO e seguido.

  3c.2 (by-name) HOST por NOME que resolve para interno: hook de resolucao
       OPCIONAL espelhando `url_guard` — parametro `resolver=None`; quando um
       resolver e injetado (testes) OU `REVERSA_CLONE_RESOLVE_DNS` esta ligada,
       o host do Location e resolvido e rejeitado se QUALQUER IP for
       privado/loopback (reusa `url_guard._is_blocked_ip`). Default (sem DNS)
       mantem o comportamento parse-puro air-gapped: subdominios publicos do
       GitHub (objects.githubusercontent.com, codeload.github.com) seguem
       normalmente.

Tudo determinISTICO e air-gapped: `requests.get` e monkeypatchado e o resolver
DNS e um stub injetado — nenhuma rede real, nenhuma resolucao DNS de verdade.

Cobre tanto o caminho central (`safe_get` em github_scanner) quanto o
hf_scanner, que delega 100% das suas requisicoes a `safe_get`.

Roda: python -m pytest tests/test_m10_location_residual.py -p no:randomly -q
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

    @property
    def ok(self):
        return 200 <= self.status_code < 400

    def iter_content(self, chunk_size=64 * 1024):
        step = chunk_size or self._chunk
        for i in range(0, len(self._body), step):
            yield self._body[i:i + step]

    def json(self):
        import json
        return json.loads(bytes(self._content).decode("utf-8")) if hasattr(self, "_content") else []

    def close(self):
        self.closed = True


def _make_get(script):
    """Substituto de `requests.get` guiado por uma lista de respostas.

    Registra as URLs visitadas em `.state["calls"]` para asserts de
    (nao-)re-emissao de redirect. Garante allow_redirects=False e stream=True.
    """
    state = {"i": 0, "calls": []}

    def fake_get(url, **kwargs):
        state["calls"].append(url)
        item = script[min(state["i"], len(script) - 1)]
        state["i"] += 1
        assert kwargs.get("allow_redirects") is False, "safe_get deve usar allow_redirects=False"
        assert kwargs.get("stream") is True, "safe_get deve usar stream=True"
        return item(url) if callable(item) else item

    fake_get.state = state
    return fake_get


def _resolver_para(ip: str):
    """Stub determinISTICO de `socket.getaddrinfo`: resolve QUALQUER host para `ip`."""
    def _stub(host, port, *args, **kwargs):
        # Formato getaddrinfo: (family, type, proto, canonname, sockaddr)
        return [(2, 1, 6, "", (ip, 0))]
    return _stub


# ===========================================================================
# 3c.1 — ESQUEMA do Location: nao-HTTP(S) e rejeitado (file/gopher/dict/...).
#         30x cenarios via parametrize × validador puro + caminho do safe_get.
# ===========================================================================
_ESQUEMAS_PERIGOSOS = [
    "file:///etc/passwd",
    "file://localhost/etc/shadow",
    "file:///C:/Windows/win.ini",
    "gopher://attacker.example/_",
    "gopher://127.0.0.1:6379/_INFO",
    "dict://attacker.example:11211/stats",
    "dict://127.0.0.1:11211/",
    "ldap://attacker.example/o=top",
    "ldaps://attacker.example/o=top",
    "ftp://attacker.example/secret",
    "ftps://attacker.example/secret",
    "tftp://attacker.example/x",
    "data:text/plain;base64,SGVsbG8=",
    "javascript:alert(1)",
    "blob:https://x/uuid",
    "smb://server/share",
    "cifs://server/share",
    "view-source:https://x/",
    "jar:file:///etc/passwd!/",
    "php://filter/resource=/etc/passwd",
]


@pytest.mark.parametrize("loc", _ESQUEMAS_PERIGOSOS)
def test_location_esquema_perigoso_rejeitado_validador(loc):
    """Validador puro: esquema != http/https → inseguro (False), sem rede."""
    assert _location_is_safe(loc) is False, f"esquema de {loc!r} deveria ser rejeitado"


@pytest.mark.parametrize("loc", _ESQUEMAS_PERIGOSOS)
def test_safe_get_nao_segue_redirect_esquema_perigoso(monkeypatch, loc):
    """safe_get: 302 Location com esquema perigoso → None e NAO re-emite o GET."""
    redirect = FakeResponse(status_code=302, headers={"Location": loc})
    fake_get = _make_get([redirect])
    monkeypatch.setattr(github_scanner.requests, "get", fake_get)

    res = safe_get("https://api.github.com/repos/x/y", max_bytes=MAX_BYTES_JSON)

    assert res is None, f"Location {loc!r} deveria ser rejeitado"
    # Apenas a primeira requisicao foi feita; o redirect NAO foi seguido.
    assert fake_get.state["calls"] == ["https://api.github.com/repos/x/y"]


def test_hf_nao_segue_redirect_esquema_perigoso(monkeypatch):
    """hf_scanner (via safe_get) tambem nao segue Location file:// — degrada vazio."""
    redirect = FakeResponse(status_code=302, headers={"Location": "file:///etc/passwd"})
    calls = []

    def fake_get(url, **kwargs):
        calls.append(url)
        assert kwargs.get("allow_redirects") is False
        assert kwargs.get("stream") is True
        return redirect

    monkeypatch.setattr(hf_scanner.requests, "get", fake_get)
    resultado = hf_scanner.search_huggingface("nlp", limit=5)
    assert resultado == []
    # Nenhuma re-emissao para o esquema perigoso (so as URLs de busca iniciais).
    assert all(c.startswith("https://huggingface.co/") for c in calls)


# ===========================================================================
# 3c.2 — HOST por NOME que resolve para interno: resolver injetado → rejeita.
#         30x via parametrize de nomes que "resolvem" para 127.0.0.1/interno.
# ===========================================================================
_NOMES_INTERNOS = [
    "nome-que-resolve-interno",
    "intranet.corp.example",
    "metadata.google.internal",
    "db.internal",
    "redis.local.svc",
    "api-interna.example",
    "rebind.attacker.example",
    "evil-rebinding.test",
    "objects.githubusercontent.com",   # nome publico, mas resolver malicioso aponta p/ interno
    "codeload.github.com",
]

_IPS_INTERNOS = ["127.0.0.1", "10.0.0.5", "169.254.169.254", "192.168.1.1", "172.16.0.9"]


@pytest.mark.parametrize("nome", _NOMES_INTERNOS)
@pytest.mark.parametrize("ip_interno", _IPS_INTERNOS)
def test_location_nome_resolve_interno_rejeitado(nome, ip_interno):
    """Validador com resolver injetado: nome que resolve p/ IP interno → False."""
    loc = f"https://{nome}/path"
    assert _location_is_safe(loc, resolver=_resolver_para(ip_interno)) is False


def test_safe_get_nome_resolve_interno_rejeitado(monkeypatch):
    """safe_get com resolver injetado: 302 p/ nome que resolve interno → None."""
    redirect = FakeResponse(
        status_code=302,
        headers={"Location": "https://nome-que-resolve-interno/x"},
    )
    fake_get = _make_get([redirect])
    monkeypatch.setattr(github_scanner.requests, "get", fake_get)

    res = safe_get(
        "https://api.github.com/repos/x/y",
        max_bytes=MAX_BYTES_JSON,
        resolver=_resolver_para("127.0.0.1"),
    )

    assert res is None
    # NAO seguiu o redirect para o nome interno.
    assert fake_get.state["calls"] == ["https://api.github.com/repos/x/y"]


def test_safe_get_nome_resolve_interno_via_env(monkeypatch):
    """Sem resolver injetado, REVERSA_CLONE_RESOLVE_DNS=true tambem ativa a checagem."""
    monkeypatch.setenv("REVERSA_CLONE_RESOLVE_DNS", "true")
    # Stub de getaddrinfo no proprio modulo (resolucao via socket).
    monkeypatch.setattr(github_scanner.socket, "getaddrinfo", _resolver_para("10.1.2.3"))

    redirect = FakeResponse(
        status_code=302,
        headers={"Location": "https://host-arbitrario.example/x"},
    )
    fake_get = _make_get([redirect])
    monkeypatch.setattr(github_scanner.requests, "get", fake_get)

    res = safe_get("https://api.github.com/repos/x/y", max_bytes=MAX_BYTES_JSON)
    assert res is None


def test_location_resolver_falha_fail_closed():
    """Resolver que levanta excecao → fail-closed (False), nunca passa por engano."""
    def _boom(host, port, *args, **kwargs):
        raise OSError("resolucao falhou")

    assert _location_is_safe("https://desconhecido.example/x", resolver=_boom) is False


# ===========================================================================
# 3c REGRESSAO — Location publico (github) SEGUE normalmente (parse-puro).
#         30x via parametrize: subdominios publicos do GitHub/HF.
# ===========================================================================
_LOCATIONS_PUBLICOS = [
    "https://objects.githubusercontent.com/github-production-release/abc",
    "https://codeload.github.com/owner/repo/tar.gz/main",
    "https://raw.githubusercontent.com/owner/repo/main/README.md",
    "https://cdn-lfs.huggingface.co/repos/x/y/file",
    "https://cdn-lfs-us-1.huggingface.co/repos/x/y/file",
    "https://huggingface.co/owner/model/resolve/main/file",
    "https://github.com/owner/repo/releases/download/v1/asset",
    "https://avatars.githubusercontent.com/u/123",
    "https://api.github.com/repos/owner/repo/tarball",
    "https://cdn.example.com/raw",
]


@pytest.mark.parametrize("loc", _LOCATIONS_PUBLICOS)
def test_location_publico_segue_validador_parse_puro(loc):
    """Validador parse-puro (sem resolver): Location publico HTTP(S) → True."""
    assert _location_is_safe(loc) is True, f"Location publico {loc!r} deveria passar"


@pytest.mark.parametrize("loc", _LOCATIONS_PUBLICOS)
def test_safe_get_segue_redirect_publico(monkeypatch, loc):
    """safe_get: 302 p/ Location publico e re-emitido e a resposta final volta (regressao)."""
    final_body = b'{"ok": true}'
    redirect = FakeResponse(status_code=302, headers={"Location": loc})
    final = FakeResponse(status_code=200, body=final_body)
    fake_get = _make_get([redirect, final])
    monkeypatch.setattr(github_scanner.requests, "get", fake_get)

    res = safe_get("https://api.github.com/repos/x/y", max_bytes=MAX_BYTES_JSON)

    assert res is not None
    assert res.status_code == 200
    assert res._content == final_body
    # Re-emitiu manualmente contra o Location publico.
    assert fake_get.state["calls"] == ["https://api.github.com/repos/x/y", loc]


@pytest.mark.parametrize("loc", _LOCATIONS_PUBLICOS)
def test_location_publico_resolve_publico_com_resolver(loc):
    """Com resolver apontando p/ IP publico, Location publico ainda passa (by-name OK)."""
    # 140.82.112.3 e um IP publico do GitHub (nao bloqueado). Resolver injetado
    # forca o caminho by-name, que deve aprovar.
    assert _location_is_safe(loc, resolver=_resolver_para("140.82.112.3")) is True


def test_location_default_air_gapped_nao_resolve(monkeypatch):
    """Default (sem resolver, env off): nome publico passa SEM tocar DNS."""
    # Sabota getaddrinfo: se for chamado, o teste quebra — provando que o caminho
    # default e parse-puro (nao resolve).
    def _nunca(*a, **k):
        raise AssertionError("getaddrinfo NAO deveria ser chamado no caminho default")

    monkeypatch.delenv("REVERSA_CLONE_RESOLVE_DNS", raising=False)
    monkeypatch.setattr(github_scanner.socket, "getaddrinfo", _nunca)
    assert _location_is_safe("https://objects.githubusercontent.com/x") is True
