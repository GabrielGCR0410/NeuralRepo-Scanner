"""Etapa 4 (busca) — `backend/search_agent.py`.

search#21: `search_github` interpolava a query crua na URL. '&' partia a query num
parâmetro falso, '#' virava fragmento (nunca enviado: o GitHub recebia `q=C` e perdia
sort/order/per_page e os filtros) e '+' virava espaço. As queries vêm do LLM
('C# roslyn analyzer', 'R&D notebook', 'c++ parser') ou da descrição do usuário.

A URL final é montada como o `requests` montaria (PreparedRequest) — sem rede.
"""
from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

import pytest
import requests

from backend import search_agent as SA


class _Resp:
    status_code = 200

    @staticmethod
    def json():
        return {"items": [{"name": "r", "full_name": "o/r", "html_url": "https://github.com/o/r",
                           "description": "", "stargazers_count": 7, "language": "C#"}]}


@pytest.fixture
def urls_enviadas(monkeypatch):
    enviadas: list[str] = []

    def _get(url, params=None, headers=None, timeout=None, **_k):
        enviadas.append(requests.Request("GET", url, params=params, headers=headers).prepare().url)
        return _Resp()

    monkeypatch.setattr(SA, "USE_GITHUB", True)
    monkeypatch.setattr(SA.requests, "get", _get)
    return enviadas


@pytest.mark.parametrize("query", ["C# roslyn analyzer", "R&D notebook", "c++ parser",
                                   "path=/x?y", "50% off", "ação #1 + teste"])
def test_query_do_github_e_codificada(urls_enviadas, query):
    res = SA.search_github(query, limit=5, language="C#", min_stars=10)

    assert res and res[0]["query_used"] == query
    partes = urlsplit(urls_enviadas[-1])
    assert (partes.scheme, partes.netloc, partes.path) == ("https", "api.github.com", "/search/repositories")
    assert partes.fragment == ""
    assert parse_qs(partes.query) == {
        "q": [f"{query} language:C# stars:>10"],
        "sort": ["stars"], "order": ["desc"], "per_page": ["5"],
    }


def test_query_sem_filtros(urls_enviadas):
    SA.search_github("R&D", limit=3)
    assert parse_qs(urlsplit(urls_enviadas[-1]).query) == {
        "q": ["R&D"], "sort": ["stars"], "order": ["desc"], "per_page": ["3"]}
