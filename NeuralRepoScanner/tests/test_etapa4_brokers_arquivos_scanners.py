"""Etapa 4 (brokers_arquivos) — github_scanner (rede sempre falsa).

Achados cobertos:

  * vcs-sources#16 — o laço manual de redirects do `safe_get` reenviava o MESMO
    dict de headers a cada salto: um 30x de api.github.com/huggingface.co para
    outro host recebia o `Authorization` (GITHUB_TOKEN/HF_TOKEN). O `requests`
    tira o Authorization quando o host muda; o laço manual perdia essa proteção.
"""
from __future__ import annotations

import pytest

from backend import github_scanner as gs


class _Resp:
    def __init__(self, status_code=200, headers=None, body=b"{}"):
        self.status_code = status_code
        self.headers = headers or {}
        self._body = body

    def iter_content(self, chunk_size=65536):
        yield self._body

    def close(self):
        pass


@pytest.fixture
def get_falso(monkeypatch):
    """`requests.get` roteirizado: cada chamada consome a próxima resposta."""
    chamadas = []
    roteiro = []

    def _get(url, headers=None, **kw):
        chamadas.append((url, dict(headers or {})))
        return roteiro.pop(0)

    monkeypatch.setattr(gs.requests, "get", _get)
    return chamadas, roteiro


_TOKEN = {"Accept": "application/json", "Authorization": "token ghp_SECRETO", "Cookie": "s=1"}


# ---------------------------------------------------------------------
# vcs-sources#16 — Authorization não segue redirect para outro host
# ---------------------------------------------------------------------
def test_redirect_para_outro_host_nao_leva_o_token(get_falso):
    chamadas, roteiro = get_falso
    roteiro += [
        _Resp(301, {"Location": "https://evil.example.net/steal"}),
        _Resp(200),
    ]
    resp = gs.safe_get("https://api.github.com/repos/o/r", max_bytes=1024, headers=dict(_TOKEN))
    assert resp is not None and resp.status_code == 200
    assert chamadas[0][1]["Authorization"] == "token ghp_SECRETO"
    destino, headers = chamadas[1]
    assert destino == "https://evil.example.net/steal"
    assert "Authorization" not in headers and "Cookie" not in headers
    assert headers["Accept"] == "application/json"  # o resto dos headers segue


def test_token_nao_volta_depois_de_sair_do_host(get_falso):
    chamadas, roteiro = get_falso
    roteiro += [
        _Resp(302, {"Location": "https://cdn.example.org/x"}),
        _Resp(302, {"Location": "https://api.github.com/repos/o/r2"}),
        _Resp(200),
    ]
    gs.safe_get("https://api.github.com/repos/o/r", max_bytes=1024, headers=dict(_TOKEN))
    assert ["Authorization" in h for _, h in chamadas] == [True, False, False]


def test_redirect_no_mesmo_host_mantem_o_token(get_falso):
    # Repositório renomeado: o GitHub redireciona dentro de api.github.com.
    chamadas, roteiro = get_falso
    roteiro += [
        _Resp(301, {"Location": "/repositories/123"}),
        _Resp(200),
    ]
    gs.safe_get("https://api.github.com/repos/o/r", max_bytes=1024, headers=dict(_TOKEN))
    assert chamadas[1] == ("https://api.github.com/repositories/123", _TOKEN)


def test_rebaixamento_para_http_nao_leva_o_token(get_falso):
    chamadas, roteiro = get_falso
    roteiro += [_Resp(301, {"Location": "http://api.github.com/repos/o/r"}), _Resp(200)]
    gs.safe_get("https://api.github.com/repos/o/r", max_bytes=1024, headers=dict(_TOKEN))
    assert "Authorization" not in chamadas[1][1]


def test_dict_de_headers_do_chamador_nao_e_alterado(get_falso):
    chamadas, roteiro = get_falso
    roteiro += [_Resp(301, {"Location": "https://evil.example.net/"}), _Resp(200)]
    meus = dict(_TOKEN)
    gs.safe_get("https://api.github.com/x", max_bytes=1024, headers=meus)
    assert meus == _TOKEN


# ---------------------------------------------------------------------
# vcs-sources#15 — default_branch do repositório volta nos detalhes
# ---------------------------------------------------------------------
class _RespJson:
    def __init__(self, dados, status_code=200, texto=""):
        self._dados = dados
        self.status_code = status_code
        self.text = texto
        self.headers = {}

    def json(self):
        return self._dados


@pytest.fixture
def api_falsa(monkeypatch):
    """`_request_with_retry` falso: responde por sufixo de URL e registra as URLs."""
    pedidas = []
    respostas = {}

    def _req(url, headers=None, max_retries=2, max_bytes=None):
        pedidas.append(url)
        for sufixo, resp in respostas.items():
            if sufixo in url:
                return resp
        return _RespJson({}, status_code=404)

    monkeypatch.setattr(gs, "_request_with_retry", _req)
    return pedidas, respostas


def test_github_devolve_a_branch_padrao_real(api_falsa):
    pedidas, respostas = api_falsa
    respostas["/git/trees/"] = _RespJson({"tree": [{"type": "blob", "path": "main.cpp"}]})
    respostas["/readme"] = _RespJson({}, status_code=404)
    respostas["/repos/ggml-org/llama.cpp"] = _RespJson(
        {"name": "llama.cpp", "default_branch": "master", "stargazers_count": 1})
    det = gs.get_repo_details("https://github.com/ggml-org/llama.cpp")
    assert det["default_branch"] == "master"
    assert any(u.endswith("/git/trees/master?recursive=1") for u in pedidas)


def test_github_sem_default_branch_na_api_assume_main(api_falsa):
    _pedidas, respostas = api_falsa
    respostas["/repos/o/r"] = _RespJson({"name": "r"})
    assert gs.get_repo_details("https://github.com/o/r")["default_branch"] == "main"


def test_gitlab_e_bitbucket_tambem_devolvem_a_branch(api_falsa):
    _pedidas, respostas = api_falsa
    respostas["/repository/"] = _RespJson([], status_code=404)
    respostas["gitlab.com/api/v4/projects/g%2Fp"] = _RespJson({"name": "p", "default_branch": "develop"})
    respostas["api.bitbucket.org/2.0/repositories/o/b"] = _RespJson(
        {"name": "b", "mainbranch": {"name": "trunk"}})
    assert gs.get_repo_details("https://gitlab.com/g/p")["default_branch"] == "develop"
    assert gs.get_repo_details("https://bitbucket.org/o/b")["default_branch"] == "trunk"


# ---------------------------------------------------------------------
# vcs-sources#8 — '.git' só sai como SUFIXO do nome (GitLab/Bitbucket)
# ---------------------------------------------------------------------
@pytest.mark.parametrize("url,esperada", [
    ("https://bitbucket.org/o/my.github.io", "https://api.bitbucket.org/2.0/repositories/o/my.github.io"),
    ("https://bitbucket.org/o/repo.git", "https://api.bitbucket.org/2.0/repositories/o/repo"),
    ("https://gitlab.com/user/user.gitlab.io", "https://gitlab.com/api/v4/projects/user%2Fuser.gitlab.io"),
    ("https://gitlab.com/user/proj.git", "https://gitlab.com/api/v4/projects/user%2Fproj"),
])
def test_git_so_sai_como_sufixo(api_falsa, url, esperada):
    pedidas, _respostas = api_falsa
    gs.get_repo_details(url)
    assert pedidas[0] == esperada
