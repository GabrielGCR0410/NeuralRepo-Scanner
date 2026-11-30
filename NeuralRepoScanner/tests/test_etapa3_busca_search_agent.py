"""Etapa 3 (busca) — search#14: saída malformada (mas plausível) do LLM derrubava a
busca proativa/direcionada inteira em vez de cair nas queries de fallback.

`generate_search_queries`/`directed_search` devolviam `data["queries"]` sem validar:
`{"queries": null}` → TypeError em `queries[:2]`; lista de objetos + filtro de
linguagem → TypeError no `+=` do `search_github`; string → busca letra por letra.
"""
from __future__ import annotations

import pytest

import backend.search_agent as SA

_FALLBACK_PROATIVO = ["AI project tools", "awesome-ai-repositories", "machine learning python",
                      "python automation scripts"]


class _Resp:
    status_code = 200

    def __init__(self, url: str):
        self._url = url

    def json(self):
        return {"items": [{"name": "x", "full_name": "o/x", "html_url": "https://github.com/o/x?" + self._url,
                           "description": "d", "stargazers_count": 1, "language": "Python"}]}


@pytest.fixture
def github_falso(monkeypatch):
    """Captura as queries enviadas ao GitHub (sem rede) e desliga o Hugging Face."""
    enviadas: list[str] = []

    def _get(url, params=None, headers=None, timeout=None):
        # Etapa 4 (search#21): a query vai em `params` (codificada pelo requests), não
        # mais interpolada crua na URL — lê o `q` da URL final, como o requests a monta.
        from urllib.parse import parse_qs, urlsplit
        import requests
        final = requests.Request("GET", url, params=params).prepare().url
        enviadas.append(parse_qs(urlsplit(final).query)["q"][0])
        return _Resp(final)

    monkeypatch.setattr(SA, "USE_GITHUB", True)
    monkeypatch.setattr(SA.requests, "get", _get)
    monkeypatch.setattr(SA, "search_huggingface", lambda q, limit=5: [])
    return enviadas


def _llm_devolve(monkeypatch, data, success=True):
    monkeypatch.setattr(SA, "_call_ollama", lambda prompt, model=None: {"success": success, "data": data})


@pytest.mark.parametrize("data, esperado", [
    ({"queries": None}, _FALLBACK_PROATIVO),
    ({"queries": "llm tools, rag pipelines"}, ["llm tools", "rag pipelines"]),
    ("llm tools\nrag pipelines", ["llm tools", "rag pipelines"]),
    ([{"query": "llm tools"}, {"q": "rag"}, {"x": 1}], ["llm tools", "rag"]),
    (["a", "", None, 3, "  b  ", "a"], ["a", "b"]),
    ([], _FALLBACK_PROATIVO),
    ({"other": 1}, _FALLBACK_PROATIVO),
    ({"termos": ["vector db", "embeddings"]}, ["vector db", "embeddings"]),
    (["llm tools", "rag"], ["llm tools", "rag"]),          # formato correto: inalterado
    ({"queries": ["x", "y"]}, ["x", "y"]),                 # formato correto: inalterado
])
def test_generate_search_queries_normaliza_saida_do_llm(monkeypatch, data, esperado):
    _llm_devolve(monkeypatch, data)
    assert SA.generate_search_queries("ctx") == esperado


def test_generate_search_queries_llm_falhou_usa_fallback(monkeypatch):
    _llm_devolve(monkeypatch, None, success=False)
    assert SA.generate_search_queries("ctx") == _FALLBACK_PROATIVO


def test_discover_com_queries_null_nao_quebra_e_usa_fallback(monkeypatch, github_falso):
    _llm_devolve(monkeypatch, {"queries": None})

    res = SA.discover_new_resources("ctx", language="python")

    assert res
    assert sorted(github_falso) == sorted(f"{q} language:python" for q in _FALLBACK_PROATIVO[:2])


def test_discover_com_lista_de_objetos_e_linguagem_nao_quebra(monkeypatch, github_falso):
    _llm_devolve(monkeypatch, [{"query": "llm tools"}, {"query": "rag"}])

    SA.discover_new_resources("ctx", language="python")

    assert sorted(github_falso) == ["llm tools language:python", "rag language:python"]


def test_discover_com_string_nao_busca_letra_por_letra(monkeypatch, github_falso):
    _llm_devolve(monkeypatch, {"queries": "llm tools"})

    SA.discover_new_resources("ctx", language="python")

    assert github_falso == ["llm tools language:python"]


@pytest.mark.parametrize("data, esperado", [
    ({"queries": None}, ["preciso de parser pdf"]),
    ({"queries": "llm tools"}, ["llm tools"]),
    ([{"query": "pdf parser"}, {"query": "ocr"}], ["pdf parser", "ocr"]),
    ([], ["preciso de parser pdf"]),
])
def test_directed_search_normaliza_saida_do_llm(monkeypatch, github_falso, data, esperado):
    _llm_devolve(monkeypatch, data)

    SA.directed_search("preciso de parser pdf", "geral", "", "python", 0)

    assert sorted(github_falso) == sorted(f"{q} language:python" for q in esperado)


def test_runner_proativo_conclui_com_saida_malformada(monkeypatch, github_falso):
    """Ponta a ponta: a task não vira 'error' por causa da saída do LLM."""
    from backend.routers.search_proactive import proactive_task_runner, directed_search_runner
    from backend.state import active_tasks

    _llm_devolve(monkeypatch, {"queries": None})
    proactive_task_runner("etapa3-busca-proativa", language="python")
    assert active_tasks["etapa3-busca-proativa"]["status"] == "completed"
    assert active_tasks["etapa3-busca-proativa"]["result"]["suggestions"]

    active_tasks["etapa3-busca-direcionada"] = {"status": "running", "progress": 0}
    _llm_devolve(monkeypatch, [{"query": "pdf parser"}])
    directed_search_runner("etapa3-busca-direcionada", "parser pdf", "geral", "python", 0)
    assert active_tasks["etapa3-busca-direcionada"]["status"] == "completed"
    active_tasks.pop("etapa3-busca-proativa", None)
    active_tasks.pop("etapa3-busca-direcionada", None)
