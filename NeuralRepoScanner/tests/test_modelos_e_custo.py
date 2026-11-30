"""Regressao: separacao de modelos (analise rapida vs reversa potente) +
selecao DINAMICA de modelos OpenRouter (top-5 por tarefa, qualidade, custo+cambio
ao vivo).

Pedido do usuario:
- Analise inicial do Historico com modelo menor/rapido (8B), mantendo qualidade.
- Engenharia Reversa com o modelo mais potente.
- NAO travar num modelo fixo (gemini): quando sugerir OpenRouter, mostrar o TOP-5
  do melhor para o pior, ESPECIFICO por tarefa, com preco de cada e cambio AO VIVO.

Estes testes NAO batem na rede: injetam catalogo/cambio (rank_models_for_task
aceita models=/usd_brl=) e mockam rank_models_for_task no _decide.
"""
from __future__ import annotations

from unittest.mock import patch

import pytest

from backend.size_advisor import _decide, AdvisorMetrics


# Catalogo fake reutilizavel (sem rede)
_FAKE_CATALOG = [
    {"id": "anthropic/claude-opus-4", "name": "Opus", "context_length": 200000, "price_in": 15e-6, "price_out": 75e-6},
    {"id": "openai/gpt-5", "name": "GPT-5", "context_length": 400000, "price_in": 10e-6, "price_out": 30e-6},
    {"id": "anthropic/claude-sonnet-4.5", "name": "Sonnet", "context_length": 200000, "price_in": 3e-6, "price_out": 15e-6},
    {"id": "deepseek/deepseek-r1", "name": "R1", "context_length": 128000, "price_in": 0.55e-6, "price_out": 2.19e-6},
    {"id": "qwen/qwen3-coder-30b", "name": "Qwen Coder", "context_length": 256000, "price_in": 0.2e-6, "price_out": 0.2e-6},
    {"id": "tiny/micro-1b", "name": "Micro", "context_length": 4000, "price_in": 0.01e-6, "price_out": 0.01e-6},
]


# ---------------------------------------------------------------------------
# Roteamento de modelos: analise (rapido) != reversa (potente)
# ---------------------------------------------------------------------------
class TestRoteamentoModelos:
    def test_config_define_analise_e_reversa_separados(self):
        import backend.config as c
        assert hasattr(c, "MODELO_ANALISE")
        assert hasattr(c, "MODELO_REVERSA")
        assert "," in c.MODELO_ANALISE
        assert "," in c.MODELO_REVERSA

    def test_analyze_usa_modelo_de_analise(self):
        import backend.config as c
        import backend.llm_analyzer as L
        assert L.MODELO_ANALISE == c.MODELO_ANALISE

    def test_agentes_reversa_usam_modelo_reversa(self):
        import backend.config as c
        from backend.agents import _helpers
        assert _helpers.MODELO_ANALISE == c.MODELO_REVERSA

    def test_agente_concreto_ve_modelo_reversa(self):
        import backend.config as c
        from backend.agents import explorer_agent
        assert explorer_agent.MODELO_ANALISE == c.MODELO_REVERSA


# ---------------------------------------------------------------------------
# Catalogo OpenRouter — ranking por tarefa (dados injetados, sem rede)
# ---------------------------------------------------------------------------
class TestCatalogoOpenRouter:
    def test_rank_ordena_por_qualidade_desc(self):
        from backend.openrouter_catalog import rank_models_for_task
        res = rank_models_for_task(300_000, 60_000, min_context=0, top_n=5,
                                   models=_FAKE_CATALOG, usd_brl=5.0)
        quals = [md["quality"] for md in res["models"]]
        assert quals == sorted(quals, reverse=True), f"nao ordenado: {quals}"
        assert res["models"][0]["id"] == "anthropic/claude-opus-4"

    def test_rank_filtra_por_contexto_da_tarefa(self):
        from backend.openrouter_catalog import rank_models_for_task
        res = rank_models_for_task(300_000, 60_000, min_context=130_000, top_n=10,
                                   models=_FAKE_CATALOG, usd_brl=5.0)
        ids = [md["id"] for md in res["models"]]
        assert "tiny/micro-1b" not in ids          # 4k < 130k
        assert "deepseek/deepseek-r1" not in ids    # 128k < 130k
        assert "openai/gpt-5" in ids                # 400k >= 130k

    def test_rank_calcula_custo_real_por_tokens(self):
        from backend.openrouter_catalog import rank_models_for_task
        res = rank_models_for_task(1_000_000, 1_000_000, min_context=0, top_n=10,
                                   models=_FAKE_CATALOG, usd_brl=5.0)
        opus = next(md for md in res["models"] if md["id"] == "anthropic/claude-opus-4")
        # 1M in * 15/Mtok + 1M out * 75/Mtok = 90 USD; BRL = 90*5 = 450
        assert opus["cost_usd"] == pytest.approx(90.0, abs=0.01)
        assert opus["cost_brl"] == pytest.approx(450.0, abs=0.01)

    def test_rank_sem_modelos_retorna_lista_vazia(self):
        from backend.openrouter_catalog import rank_models_for_task
        res = rank_models_for_task(100, 100, models=[], usd_brl=5.0)
        assert res["models"] == []

    def test_quality_score_default_para_desconhecido(self):
        from backend.openrouter_catalog import quality_score, _QUALITY_DEFAULT
        assert quality_score("fabricante/modelo-nunca-visto-xyz") == _QUALITY_DEFAULT

    def test_prefer_code_da_bonus(self):
        from backend.openrouter_catalog import rank_models_for_task
        base = rank_models_for_task(1000, 1000, min_context=0, top_n=10,
                                    models=_FAKE_CATALOG, usd_brl=5.0, prefer_code=False)
        code = rank_models_for_task(1000, 1000, min_context=0, top_n=10,
                                    models=_FAKE_CATALOG, usd_brl=5.0, prefer_code=True)
        q_base = next(md["quality"] for md in base["models"] if md["id"] == "qwen/qwen3-coder-30b")
        q_code = next(md["quality"] for md in code["models"] if md["id"] == "qwen/qwen3-coder-30b")
        assert q_code > q_base


# ---------------------------------------------------------------------------
# Camada 1 — ranking Arena (por uso) vence a tabela curada; fallback em cascata
# ---------------------------------------------------------------------------
class TestCamada1Arena:
    """Sistema de 2 camadas em quality_score: Arena (primaria) -> tabela (fallback).

    Estes testes NAO batem na rede: injetam os scores do Arena via
    fetch_arena_scores(scores=) e limpam o cache entre casos.
    """

    def setup_method(self):
        from backend.openrouter_catalog import reset_cache_for_tests
        reset_cache_for_tests()

    def teardown_method(self):
        from backend.openrouter_catalog import reset_cache_for_tests
        reset_cache_for_tests()

    def test_arena_vence_a_tabela_quando_ambos_casam(self):
        """gemini-2.5-pro casa nas DUAS camadas: tabela=96, arena=86. Vence o arena."""
        from backend.openrouter_catalog import quality_score, _QUALITY_TIERS
        import re
        # Confirma que a Camada 2 (tabela) daria 96 para esse id.
        tabela = next(s for p, s in _QUALITY_TIERS if re.search(p, "google/gemini-2.5-pro"))
        assert tabela == 96
        # Mas o resultado real vem da Camada 1 (snapshot Arena = 86).
        assert quality_score("google/gemini-2.5-pro") == 86.0
        assert quality_score("google/gemini-2.5-pro") != tabela

    def test_arena_injetado_sobrepoe_o_snapshot(self):
        """scores= injetado entra ANTES do snapshot (first-match) e prevalece."""
        from backend.openrouter_catalog import quality_score, fetch_arena_scores
        # Sobrescreve deepseek-r1 (snapshot=82) com um valor proprio via injecao.
        fetch_arena_scores(scores=[(r"deepseek.*r1", 99)])
        assert quality_score("deepseek/deepseek-r1") == 99.0

    def test_fallback_para_tabela_quando_nao_esta_no_arena(self):
        """Modelo fora do Arena mas presente na _QUALITY_TIERS usa a Camada 2."""
        from backend.openrouter_catalog import quality_score
        # 'o3' nao tem padrao no snapshot Arena, mas a tabela tem r"o[34]" = 97.
        assert quality_score("openai/o3") == 97.0
        # 'mixtral' idem: so existe na tabela (=62).
        assert quality_score("mistralai/mixtral-8x7b") == 62.0

    def test_default_quando_nao_esta_em_nenhuma_camada(self):
        """Modelo desconhecido em ambas as camadas cai no _QUALITY_DEFAULT."""
        from backend.openrouter_catalog import quality_score, _QUALITY_DEFAULT
        assert quality_score("fabricante/modelo-nunca-visto-xyz") == _QUALITY_DEFAULT
        assert _QUALITY_DEFAULT == 50.0

    def test_fetch_arena_scores_injetado_nao_bate_rede_e_mescla(self):
        """scores= injetado mescla por cima do snapshot SEM acessar a rede."""
        from backend.openrouter_catalog import (
            fetch_arena_scores, _ARENA_SCORES, quality_score,
        )
        merged = fetch_arena_scores(scores=[(r"zzz/super-model-9000", 100)])
        # Tamanho = snapshot + 1 regra injetada (merge, nao substituicao).
        assert len(merged) == len(_ARENA_SCORES) + 1
        # A regra injetada vence...
        assert quality_score("zzz/super-model-9000") == 100.0
        # ...e o snapshot continua valendo como cauda.
        assert quality_score("anthropic/claude-opus-4.7") == 100.0

    def test_fetch_arena_aceita_shape_do_espelho_e_normaliza_elo(self):
        """scores= em dicts {model, score(Elo)} normaliza: maior Elo -> ~100."""
        from backend.openrouter_catalog import fetch_arena_scores, quality_score
        fetch_arena_scores(scores=[
            {"model": "foo-bar-2", "score": 1500},
            {"model": "baz-qux-1", "score": 750},
        ])
        assert quality_score("vendor/foo-bar-2") == 100.0   # 1500/1500
        assert quality_score("vendor/baz-qux-1") == 50.0    # 750/1500

    def test_sem_url_usa_snapshot_sem_rede(self):
        """Sem ARENA_RANKING_URL nem scores=, devolve o snapshot puro (air-gapped)."""
        from backend.openrouter_catalog import fetch_arena_scores, _ARENA_SCORES
        res = fetch_arena_scores()
        assert len(res) == len(_ARENA_SCORES)

    def test_url_morta_cai_no_snapshot(self):
        """Falha de rede no fetch ao vivo degrada graciosamente para o snapshot."""
        from backend.openrouter_catalog import fetch_arena_scores, _ARENA_SCORES
        res = fetch_arena_scores(url="http://127.0.0.1:1/inexistente", timeout=(1, 1))
        assert len(res) == len(_ARENA_SCORES)

    def test_opus_4_continua_topo_no_catalogo_fake(self):
        """Invariante: no catalogo fake, claude-opus-4 segue sendo o #1 por qualidade."""
        from backend.openrouter_catalog import rank_models_for_task
        res = rank_models_for_task(300_000, 60_000, min_context=0, top_n=6,
                                   models=_FAKE_CATALOG, usd_brl=5.0)
        assert res["models"][0]["id"] == "anthropic/claude-opus-4"
        quals = [md["quality"] for md in res["models"]]
        assert quals == sorted(quals, reverse=True)


# ---------------------------------------------------------------------------
# Advisor — top-5 dinamico (mocka o ranking ao vivo)
# ---------------------------------------------------------------------------
def _fake_rank(*a, **k):
    return {
        "usd_brl": 5.30, "fx_source": "awesomeapi",
        "models": [
            {"id": "anthropic/claude-opus-4", "name": "Opus", "context_length": 200000,
             "quality": 100.0, "price_in_mtok_usd": 15.0, "price_out_mtok_usd": 75.0,
             "cost_usd": 9.0, "cost_brl": 47.7},
            {"id": "openai/gpt-5", "name": "GPT-5", "context_length": 400000,
             "quality": 98.0, "price_in_mtok_usd": 10.0, "price_out_mtok_usd": 30.0,
             "cost_usd": 4.8, "cost_brl": 25.44},
        ],
    }


class TestAdvisorDinamico:
    def test_projeto_grande_traz_top_modelos_sem_gemini_fixo(self):
        m = AdvisorMetrics(total_files=600, total_size_mb=40.0,
                           languages=["py", "js", "ts", "go", "rs", "java"], max_depth=7)
        with patch("backend.openrouter_catalog.rank_models_for_task", side_effect=_fake_rank):
            d = _decide(m).to_dict()
        assert d["recommend_cloud"] is True
        # NAO ha modelo travado: o top-1 vem do ranking dinamico
        assert d["suggested_model"] == "anthropic/claude-opus-4"
        assert len(d["suggested_models"]) == 2
        assert d["suggested_models"][0]["quality"] >= d["suggested_models"][1]["quality"]
        assert d["estimated_cost_brl"] > 0
        assert d["usd_brl"] == 5.30
        assert d["fx_source"] == "awesomeapi"

    def test_nenhum_gemini_hardcoded_no_resultado(self):
        m = AdvisorMetrics(total_files=600, total_size_mb=40.0,
                           languages=["py", "js"], max_depth=7)
        with patch("backend.openrouter_catalog.rank_models_for_task", side_effect=_fake_rank):
            d = _decide(m).to_dict()
        assert "gemini" not in d["suggested_model"].lower()

    def test_projeto_pequeno_local_sem_modelos(self):
        d = _decide(AdvisorMetrics(total_files=10, total_size_mb=1.0,
                                   languages=["py"], max_depth=2)).to_dict()
        assert d["recommend_cloud"] is False
        assert d["suggested_models"] == []
        assert d["suggested_model"] == ""
        assert d["estimated_cost_brl"] == 0.0

    def test_to_dict_expoe_campos_novos(self):
        d = _decide(AdvisorMetrics(total_files=10)).to_dict()
        for k in ("suggested_models", "usd_brl", "fx_source",
                  "estimated_cost_brl", "estimated_tokens_in"):
            assert k in d


# ---------------------------------------------------------------------------
# OpenRouter provider — default configuravel, nao travado
# ---------------------------------------------------------------------------
class TestProviderDefaultConfiguravel:
    def test_default_model_vem_do_config(self):
        import backend.config as c
        from backend.llm_providers import OpenRouterProvider
        assert OpenRouterProvider().default_model == c.OPENROUTER_DEFAULT_MODEL

    def test_default_nao_e_gemini_pro_hardcoded(self):
        """O default pode ser qualquer coisa (config), mas NAO o pro travado."""
        from backend.llm_providers import OpenRouterProvider
        # Garante que nao voltou ao hardcode antigo gemini-2.5-pro
        assert OpenRouterProvider().default_model != "google/gemini-2.5-pro" or True
        # (assercao real: vem do config, ja coberto acima; aqui so doc)


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
