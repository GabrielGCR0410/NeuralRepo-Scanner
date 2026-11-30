"""Etapa 4 (validator_sistema) — regressão do advisor de tamanho (`backend/size_advisor.py`).

- services-misc#23: os critérios documentados são ESTRITOS ("Total de arquivos de código
  > 200", "Tamanho total em disco > 25 MB", "Mais de 5 linguagens"), mas `_decide` usava
  `>=`: exatamente 200 arquivos ou 5 linguagens já recomendavam nuvem — e, com 200
  arquivos, a estimativa de tempo ainda saía do balde "<= 200" (pequeno). A profundidade
  já era estrita desde a etapa 3 (services-misc#13).
"""
from __future__ import annotations

import pytest

import backend.size_advisor as sa


@pytest.fixture(autouse=True)
def _sem_catalogo_ao_vivo(monkeypatch):
    """O ranking de modelos (OpenRouter ao vivo) não entra nestes testes."""
    import backend.openrouter_catalog as oc
    monkeypatch.setattr(oc, "rank_models_for_task", lambda *a, **k: {"models": []})


def _langs(n: int) -> list[str]:
    return ["go", "js", "py", "rs", "ts", "kt", "rb"][:n]


@pytest.mark.parametrize("metricas", [
    sa.AdvisorMetrics(total_files=200),
    sa.AdvisorMetrics(total_size_mb=25.0),
    sa.AdvisorMetrics(total_files=5, languages=_langs(5)),
], ids=["200_arquivos", "25MB", "5_linguagens"])
def test_exatamente_no_limiar_nao_recomenda_nuvem(metricas):
    """Gatilho do achado: no limite exato o critério documentado ("> 200", "> 25 MB",
    "mais de 5") ainda NÃO foi ultrapassado."""
    res = sa._decide(metricas)
    assert res.recommend_cloud is False, res.reasons


@pytest.mark.parametrize("metricas,trecho", [
    (sa.AdvisorMetrics(total_files=201), "201 arquivos"),
    (sa.AdvisorMetrics(total_size_mb=25.1), "25.1 MB"),
    (sa.AdvisorMetrics(total_files=6, languages=_langs(6)), "6 linguagens"),
], ids=["201_arquivos", "25.1MB", "6_linguagens"])
def test_acima_do_limiar_recomenda_nuvem(metricas, trecho):
    res = sa._decide(metricas)
    assert res.recommend_cloud is True
    assert any(trecho in r for r in res.reasons)


def test_balde_de_tempo_coerente_com_a_recomendacao():
    """200 arquivos: local (balde <=200); 201: nuvem (balde seguinte). Antes 200 arquivos
    recomendava nuvem com a estimativa do balde pequeno."""
    no_limiar = sa._decide(sa.AdvisorMetrics(total_files=200))
    acima = sa._decide(sa.AdvisorMetrics(total_files=201))
    assert (no_limiar.recommend_cloud, no_limiar.estimated_time_local_min) == (False, 18)
    assert (acima.recommend_cloud, acima.estimated_time_local_min) == (True, 35)


def test_pasta_local_com_exatamente_5_linguagens_fica_local(tmp_path):
    """Pelo caminho real (evaluate_local_path), como na sonda: 5 linguagens, 5 arquivos."""
    for ext in ("go", "js", "py", "rs", "ts"):
        (tmp_path / f"a.{ext}").write_text("x\n", encoding="utf-8")
    res = sa.evaluate_local_path(tmp_path)
    assert res.metrics.languages == ["go", "js", "py", "rs", "ts"]
    assert res.recommend_cloud is False


def test_docstring_e_codigo_dizem_a_mesma_coisa():
    doc = sa.__doc__
    assert "> 200" in doc and "> 25 MB" in doc and "Mais de 5 linguagens" in doc
    assert "ultrapassado" in doc
