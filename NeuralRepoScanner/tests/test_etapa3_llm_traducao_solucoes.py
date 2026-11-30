"""Etapa 3 (llm-analyzer#4) — tradução em lote casava nome/descrição só pela posição.

ACHADO: `traduzir_solucoes_para_ptbr` gravava `nomes[i]`/`descricoes[i]` em
`solucoes[i]` checando apenas `i < len(...)`. Se o LLM pulava um item, todas as
soluções seguintes recebiam o nome do vizinho — e o roadmap_broker grava pares
'Nome: X ... Link: Y' TROCADOS no Roadmap .md do usuário. 'nomes' como string
virava um caractere por nome; lista de objetos gravava um dict como nome; null
levantava TypeError e abortava o processamento do Radar/Roadmap. E o nome do
repositório (identificador, o prompt manda mantê-lo) era sobrescrito mesmo assim.

CORREÇÃO: a tradução só é aplicada quando 'nomes' e 'descricoes' são listas de
strings com EXATAMENTE um item por solução; cada descrição só entra se for texto
não vazio; o 'nome' (identificador ao lado da URL) nunca é sobrescrito.

Air-gapped: `_call_ollama` dublado.
"""
from __future__ import annotations

import copy

import pytest

from backend import llm_analyzer as A

SOLUCOES = [
    {"nome": f"repo{i}", "descricao": f"desc {i}", "url": f"https://github.com/o/repo{i}", "stars": i}
    for i in range(3)
]


def _traduzir(monkeypatch, data):
    monkeypatch.setattr(A, "_call_ollama", lambda *a, **k: {"success": True, "data": data})
    return A.traduzir_solucoes_para_ptbr(copy.deepcopy(SOLUCOES))


def _pares(sols):
    return [(s["nome"], s["url"].rsplit("/", 1)[-1], s["descricao"]) for s in sols]


def test_resposta_bem_formada_traduz_as_descricoes_e_preserva_os_nomes(monkeypatch):
    res = _traduzir(monkeypatch, {"nomes": ["repositorio0", "repo1", "repo2"],
                                  "descricoes": ["d0", "d1", "d2"]})
    assert _pares(res) == [("repo0", "repo0", "d0"), ("repo1", "repo1", "d1"),
                           ("repo2", "repo2", "d2")]


def test_item_pulado_nao_desalinha_nome_e_url(monkeypatch):
    res = _traduzir(monkeypatch, {"nomes": ["repo0", "repo2"], "descricoes": ["d0", "d2"]})
    assert _pares(res) == _pares(SOLUCOES)  # nada aplicado: não dá para saber qual sumiu


@pytest.mark.parametrize("data", [
    {"nomes": "repo0, repo1, repo2", "descricoes": ["d0", "d1", "d2"]},
    {"nomes": None, "descricoes": None},
    {"nomes": [{"nome": "repo0"}, {"nome": "repo1"}, {"nome": "repo2"}],
     "descricoes": ["d0", "d1", "d2"]},
    {"nomes": ["repo0", "repo1", "repo2"], "descricoes": "d0 d1 d2"},
    {"descricoes": ["d0", "d1", "d2"]},
    {},
])
def test_formato_errado_mantem_os_originais_sem_quebrar(monkeypatch, data):
    res = _traduzir(monkeypatch, data)
    assert _pares(res) == _pares(SOLUCOES)


def test_descricao_vazia_mantem_a_original_daquele_item(monkeypatch):
    res = _traduzir(monkeypatch, {"nomes": ["repo0", "repo1", "repo2"],
                                  "descricoes": ["d0", "  ", "d2"]})
    assert [s["descricao"] for s in res] == ["d0", "desc 1", "d2"]


def test_falha_do_llm_devolve_a_lista_original(monkeypatch):
    monkeypatch.setattr(A, "_call_ollama", lambda *a, **k: {"error": "offline"})
    sols = copy.deepcopy(SOLUCOES)
    assert A.traduzir_solucoes_para_ptbr(sols) == SOLUCOES
