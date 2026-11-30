"""Etapa 3 (busca) — search#5: índice trigram desatualizado/recriado.

A parte de caminhos absolutos foi resolvida na etapa 1 (caminhos relativos ao
sdd_base + `abs_path`). Restava: `update_index_for_repo` num índice AUSENTE criava um
índice só com aquele repo (os demais Blueprints sumiam da busca); entradas cujo
Blueprint não existe mais (pasta renomeada/apagada) ficavam no índice, puladas em
silêncio pela busca e contadas pelas estatísticas; e nada reconstruía o índice.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend import trigram_index as ti


def _bp(sdd: Path, repo: str, texto: str) -> Path:
    (sdd / repo).mkdir(parents=True, exist_ok=True)
    f = sdd / repo / f"Blueprint_Reversa_{repo}.md"
    f.write_text(f"# {repo}\n{texto}\n", encoding="utf-8")
    return f


@pytest.fixture
def sdd(tmp_path, monkeypatch):
    monkeypatch.setattr(ti, "_fonte_por_repo", lambda _nome: "github")
    base = tmp_path / "sdd"
    _bp(base, "gamma", "usa Kafka streams")
    _bp(base, "delta", "Kafka consumer group")
    _bp(base, "eps", "nada a ver")
    return base


def _repos(hits) -> set[str]:
    return {h.repo_name for h in hits}


def test_update_em_indice_ausente_reconstroi_tudo(sdd, tmp_path):
    idx = tmp_path / "idx_novo"
    n = ti.update_index_for_repo("gamma", sdd_base=sdd, index_dir=idx)

    assert n > 0
    assert _repos(ti.search_index("Kafka", index_dir=idx)) == {"gamma", "delta"}
    assert ti.get_index_stats(index_dir=idx).total_docs == 3


def test_update_remove_entrada_de_pasta_renomeada(sdd, tmp_path):
    """Rename de identidade (routers/reversa.py) move a pasta e reindexa só o nome
    NOVO: a entrada do nome antigo ficava para sempre no índice."""
    idx = tmp_path / "idx"
    ti.build_trigram_index(sdd_base=sdd, index_dir=idx)
    (sdd / "gamma").rename(sdd / "zeta")
    (sdd / "zeta" / "Blueprint_Reversa_gamma.md").rename(sdd / "zeta" / "Blueprint_Reversa_zeta.md")

    ti.update_index_for_repo("zeta", sdd_base=sdd, index_dir=idx)

    _tg, docs = ti._load_index(idx)
    assert sorted(m["repo_name"] for m in docs.values()) == ["delta", "eps", "zeta"]
    assert _repos(ti.search_index("Kafka", index_dir=idx)) == {"delta", "zeta"}
    assert ti.get_index_stats(index_dir=idx).docs_ausentes == 0


def test_estatisticas_informam_documentos_ausentes(sdd, tmp_path):
    idx = tmp_path / "idx"
    ti.build_trigram_index(sdd_base=sdd, index_dir=idx)
    (sdd / "delta" / "Blueprint_Reversa_delta.md").unlink()

    st = ti.get_index_stats(index_dir=idx)
    assert (st.total_docs, st.docs_ausentes) == (3, 1)


@pytest.fixture
def indice_padrao(sdd, tmp_path, monkeypatch):
    """O índice PADRÃO da instalação (o que a aba Busca e o /cross_repo usam)."""
    idx = tmp_path / "idx_padrao"
    monkeypatch.setattr(ti, "_DEFAULT_SDD_BASE", sdd)
    monkeypatch.setattr(ti, "_DEFAULT_INDEX_DIR", idx)
    return idx


def test_indice_padrao_ausente_e_construido_na_busca(sdd, indice_padrao):
    assert not indice_padrao.exists()

    assert _repos(ti.search_index("Kafka")) == {"gamma", "delta"}
    assert _repos(ti.search_index("kafka", texto=True)) == {"gamma", "delta"}
    assert ti.get_index_stats().total_docs == 3


def test_indice_padrao_com_blueprint_sumido_e_reconstruido(sdd, indice_padrao):
    ti.build_trigram_index()
    shutil.rmtree(sdd / "delta")          # apagado fora do pipeline
    _bp(sdd, "novo", "também usa Kafka")  # e um Blueprint novo, ainda fora do índice

    assert _repos(ti.search_index("Kafka")) == {"gamma", "novo"}
    st = ti.get_index_stats()
    assert (st.total_docs, st.docs_ausentes) == (3, 0)


def test_indice_padrao_de_formato_antigo_e_reconstruido(sdd, indice_padrao):
    """Índice gravado por versão anterior (sem `meta.json`): fonte por substring /
    'unknown', caminhos absolutos. É refeito na 1ª busca, sem clicar em 'Reconstruir'."""
    ti.build_trigram_index()
    (indice_padrao / "meta.json").unlink()
    docs = json.loads((indice_padrao / "docs.json").read_text(encoding="utf-8"))
    for m in docs.values():
        m["fonte"] = "unknown"
    (indice_padrao / "docs.json").write_text(json.dumps(docs), encoding="utf-8")

    assert _repos(ti.search_index("Kafka", fontes=["github"])) == {"gamma", "delta"}
    assert json.loads((indice_padrao / "meta.json").read_text(encoding="utf-8"))["versao"] >= 2


def test_update_em_indice_de_formato_antigo_reconstroi_tudo(sdd, tmp_path):
    idx = tmp_path / "idx"
    ti.build_trigram_index(sdd_base=sdd, index_dir=idx)
    (idx / "meta.json").unlink()
    docs = json.loads((idx / "docs.json").read_text(encoding="utf-8"))
    docs.pop("Blueprint_Reversa_delta")   # um repo que o índice antigo não tinha
    (idx / "docs.json").write_text(json.dumps(docs), encoding="utf-8")

    ti.update_index_for_repo("gamma", sdd_base=sdd, index_dir=idx)

    assert _repos(ti.search_index("Kafka", index_dir=idx)) == {"gamma", "delta"}


def test_indice_de_outro_diretorio_nao_e_reconstruido_sozinho(sdd, tmp_path, monkeypatch):
    """Só o índice PADRÃO se auto-repara: um índice próprio (ex.: orquestrador com
    sdd_base de teste) segue como está — a busca apenas pula o Blueprint sumido."""
    idx = tmp_path / "idx_proprio"
    ti.build_trigram_index(sdd_base=sdd, index_dir=idx)
    (sdd / "delta" / "Blueprint_Reversa_delta.md").unlink()
    chamadas = []
    monkeypatch.setattr(ti, "build_trigram_index", lambda *a, **k: chamadas.append(a))

    assert _repos(ti.search_index("Kafka", index_dir=idx)) == {"gamma"}
    assert chamadas == []


def test_endpoint_cross_repo_com_indice_ausente(sdd, indice_padrao):
    from backend.app import app
    res = TestClient(app).post("/api/search/cross_repo", json={"regex": "Kafka"})
    assert res.status_code == 200
    assert {h["repo_name"] for h in res.json()["hits"]} == {"gamma", "delta"}
    stats = TestClient(app).get("/api/search/index_stats").json()
    assert stats["total_docs"] == 3 and stats["docs_ausentes"] == 0
