"""Etapa 3 (llm-providers#8) — quality_score dava nota de flagship a variantes pequenas.

ACHADO: no snapshot do Arena só o gpt-5 BASE tinha lookahead contra mini/nano (o
próprio comentário diz que é para evitar esse "vazamento"). As regras versionadas
`gpt-5[.-]?1/2/4/5` e `gpt-4[.-]?1(?!.*mini)` não excluíam nano/mini; a regra da
Camada 2 `o[34](?:-|$|\\b)` dava 97 a TODO o3/o4 (inclusive o3-mini/o4-mini, acima
do GPT-5 = 90); o catch-all `claude.*opus` dava 94 ao claude-3-opus (acima do Opus
4 = 92) e `deepseek.*r1` dava 82 ao destilado de 1.5B. rank_models_for_task ordena
só por essa nota: o top-5 do advisor (e o suggested_model, pré-selecionado na UI)
punha o4-mini à frente do GPT-5 e o gpt-4.1-nano à frente do gpt-4.1.

Sem rede: catálogo e câmbio injetados; cache do Arena limpo por teste.
"""
from __future__ import annotations

import pytest

from backend import openrouter_catalog as C


@pytest.fixture(autouse=True)
def _snapshot_puro():
    C.reset_cache_for_tests()
    yield
    C.reset_cache_for_tests()


@pytest.mark.parametrize("pequeno, flagship", [
    ("openai/gpt-4.1-nano", "openai/gpt-4.1"),
    ("openai/gpt-5.4-nano", "openai/gpt-5.4"),
    ("openai/gpt-5.5-mini", "openai/gpt-5.5"),
    ("openai/gpt-5.1-codex-mini", "openai/gpt-5.1"),
    ("openai/gpt-5.2-nano", "openai/gpt-5.2"),
    ("openai/o3-mini", "openai/o3"),
    ("openai/o4-mini", "openai/o3"),
    ("openai/o4-mini-high", "openai/o3"),
    ("deepseek/deepseek-r1-distill-qwen-1.5b", "deepseek/deepseek-r1"),
    ("anthropic/claude-3-opus", "anthropic/claude-opus-4"),
])
def test_variante_pequena_ou_antiga_fica_abaixo_do_flagship(pequeno, flagship):
    assert C.quality_score(pequeno) < C.quality_score(flagship), (pequeno, flagship)


@pytest.mark.parametrize("pequeno", ["openai/o3-mini", "openai/o4-mini", "openai/o4-mini-high",
                                     "openai/gpt-5.4-nano", "openai/gpt-5.1-codex-mini"])
def test_variante_pequena_nao_passa_do_gpt5_base(pequeno):
    assert C.quality_score(pequeno) < C.quality_score("openai/gpt-5")


@pytest.mark.parametrize("modelo, nota", [
    ("openai/gpt-5", 90.0), ("openai/gpt-5.4", 95.0), ("openai/gpt-5.1", 91.0),
    ("openai/gpt-4.1", 72.0), ("openai/o3", 97.0), ("openai/o4", 97.0),
    ("anthropic/claude-opus-4", 92.0), ("anthropic/claude-opus-4.6", 99.0),
    ("deepseek/deepseek-r1", 82.0), ("openai/gpt-5-mini", 76.0), ("openai/gpt-4o-mini", 75.0),
])
def test_flagships_e_notas_existentes_nao_mudam(modelo, nota):
    assert C.quality_score(modelo) == nota


def _m(mid, preco=1e-6):
    return {"id": mid, "name": mid, "context_length": 200000, "price_in": preco, "price_out": preco}


def test_top5_do_advisor_nao_poe_mini_na_frente_do_gpt5():
    catalogo = [_m("openai/o4-mini", 0.5e-6), _m("openai/o3-mini", 0.5e-6),
                _m("openai/o4-mini-high", 0.5e-6), _m("openai/gpt-5", 5e-6),
                _m("openai/gpt-4.1", 2e-6), _m("openai/gpt-4.1-nano", 0.1e-6)]
    ids = [m["id"] for m in C.rank_models_for_task(1000, 1000, models=catalogo, usd_brl=5.0,
                                                   top_n=6)["models"]]
    assert ids[0] == "openai/gpt-5"
    assert ids.index("openai/gpt-4.1") < ids.index("openai/gpt-4.1-nano")
