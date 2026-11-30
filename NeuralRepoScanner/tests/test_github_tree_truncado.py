"""Bug-to-test (Regra 5a.7) — árvore GitHub truncada em 2 MiB quebrava o card.

BUG: repo grande (ex.: aipoch/medical-research-skills) tem a árvore recursiva
`GET /git/trees/{branch}?recursive=1` (JSON minificado de UMA linha) maior que
MAX_BYTES_RAW (2*1024*1024 = 2097152). `_request_with_retry` capava TODA chamada
de API em 2 MiB; `safe_get`/`_read_capped` truncava o corpo; `tree_res.json()` em
`_get_github_details` chamava json.loads no JSON cortado e levantava
JSONDecodeError "Unterminated string ... (char 2097142)" — exceção NÃO capturada,
propagada verbatim ao card (update_all_runner / analyze_file_runner).

FIX esperado: (1) cap dedicado MAX_BYTES_TREE > MAX_BYTES_RAW para a árvore; (2)
parse defensivo (`_safe_json`) em TODOS os `.json()` -> degrada para file_tree
vazio em vez de levantar. Determinístico/air-gapped: `requests.get` mockado.
"""
from __future__ import annotations

import json
import os
import sys

import pytest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from backend import github_scanner


class _FakeResp:
    """Imita o suficiente de requests.Response p/ safe_get + .json() (que lê _content)."""

    def __init__(self, body: bytes, status_code: int = 200):
        self.status_code = status_code
        self.headers = {}
        self._content = body  # safe_get reescreve com o corpo capado; idêntico aqui
        self.closed = False

    def iter_content(self, chunk_size=64 * 1024):
        step = chunk_size or 65536
        for i in range(0, len(self._content), step):
            yield self._content[i:i + step]

    def json(self):
        # Espelha requests.Response.json(): json.loads sobre o corpo materializado.
        return json.loads(self._content)

    @property
    def text(self):
        return self._content.decode("utf-8", "ignore")

    def close(self):
        self.closed = True


# Corpo de árvore TRUNCADO: JSON de uma linha com uma string aberta no fim
# (exatamente o que a truncação no cap produz). json.loads levanta JSONDecodeError.
_TREE_TRUNCADO = (
    b'{"tree":[{"path":"a.py","type":"blob"},{"path":"src/b.js","type":"blob"},'
    b'{"path":"docs/big_unter'
)
_REPO_OK = (
    b'{"name":"medical-research-skills","description":"skills repo",'
    b'"default_branch":"main","stargazers_count":7}'
)
_README_OK = b'{"encoding":"base64","content":"IyBIaQo="}'  # base64("# Hi\\n")


def _fake_get_router(*args, **kwargs):
    """Substituto de requests.get roteado por URL (sem rede)."""
    url = args[0] if args else kwargs.get("url", "")
    if "/git/trees/" in url:
        return _FakeResp(_TREE_TRUNCADO)
    if url.endswith("/readme"):
        return _FakeResp(_README_OK)
    return _FakeResp(_REPO_OK)


def test_dado_arvore_truncada_quando_get_github_details_entao_degrada_sem_levantar(monkeypatch):
    # Arrange — toda chamada à API GitHub passa pelo fake; a árvore vem truncada.
    monkeypatch.setattr(github_scanner.requests, "get", _fake_get_router)

    # Act — NÃO deve levantar JSONDecodeError (o bug fazia exatamente isso).
    result = github_scanner._get_github_details("https://github.com/aipoch/medical-research-skills")

    # Assert — degrada com file_tree vazio, preservando metadados/README.
    assert "error" not in result, f"degradação deveria evitar erro; veio {result.get('error')!r}"
    assert result["file_tree"] == [], "árvore truncada deve degradar para lista vazia"
    assert result["name"] == "medical-research-skills"
    assert result["description"] == "skills repo"


def test_dado_cap_da_arvore_quando_modulo_carregado_entao_maior_que_raw():
    # O cap dedicado da árvore precisa ser MAIOR que o cap RAW de 2 MiB, senão
    # repos grandes legítimos continuariam truncados.
    assert hasattr(github_scanner, "MAX_BYTES_TREE"), "esperava constante MAX_BYTES_TREE"
    assert github_scanner.MAX_BYTES_TREE > github_scanner.MAX_BYTES_RAW


# --- Regressões da revisão adversarial (achados confirmados) ------------------

def test_dado_readme_base64_sem_content_quando_get_github_details_entao_nao_levanta(monkeypatch):
    """Achado #1: JSON de README com encoding=base64 mas SEM 'content' levantava
    KeyError cru. Deve degradar para readme vazio, nunca crash."""
    def _fake_get(*args, **kwargs):
        url = args[0] if args else kwargs.get("url", "")
        if "/git/trees/" in url:
            return _FakeResp(b'{"tree":[]}')
        if url.endswith("/readme"):
            return _FakeResp(b'{"encoding":"base64"}')  # SEM 'content'
        return _FakeResp(_REPO_OK)

    monkeypatch.setattr(github_scanner.requests, "get", _fake_get)
    result = github_scanner._get_github_details("https://github.com/a/b")
    assert "error" not in result
    assert result["readme"] == ""  # degradou, não levantou KeyError
    assert result["name"] == "medical-research-skills"


def test_dado_arvore_gitlab_quando_requisita_entao_usa_cap_dedicado(monkeypatch):
    """Achado #2: a árvore recursiva do GitLab herdava o cap de 2 MiB; deve usar
    MAX_BYTES_TREE como o GitHub (senão file_tree some silenciosamente)."""
    chamadas = {}

    def _fake_rwr(url, headers=None, max_retries=2, max_bytes=github_scanner.MAX_BYTES_RAW):
        chamadas[url] = max_bytes
        if "/repository/tree" in url:
            return _FakeResp(b'[{"path":"a.py","type":"blob"}]')
        if "/repository/files/" in url:
            return _FakeResp(b"# readme")
        return _FakeResp(b'{"name":"proj","default_branch":"main","star_count":1}')

    monkeypatch.setattr(github_scanner, "_request_with_retry", _fake_rwr)
    github_scanner._get_gitlab_details("https://gitlab.com/grp/proj")

    tree_url = next(u for u in chamadas if "/repository/tree" in u)
    assert chamadas[tree_url] == github_scanner.MAX_BYTES_TREE, (
        "árvore do GitLab deve usar o cap dedicado MAX_BYTES_TREE, não o RAW de 2 MiB"
    )
