"""Etapa 4 (busca) — índice trigram (`backend/trigram_index.py`) sobre os Blueprints
REAIS de amostra (`_reversa_sdd/`), sempre comparado com a busca BRUTA nos arquivos.

search#15: o glob `Blueprint_Reversa_*.md` também pegava o rascunho parqueado
`Blueprint_Reversa_<repo>.candidate.md` (a versão MENOS completa que o orquestrador
guarda para merge manual quando preserva o Blueprint existente): cada rascunho virava
um segundo documento do repo — hits duplicados e termos que só existem no rascunho
rejeitado apareciam como do repo.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend import trigram_index as ti


def _sdd_real() -> Path:
    from backend.config import APP_ROOT
    return Path(APP_ROOT) / "_reversa_sdd"


def _eh_rascunho(p: Path) -> bool:
    return p.name.endswith(".candidate.md")


def _blueprints() -> list[Path]:
    """Os Blueprints de verdade (sem os rascunhos `.candidate.md`)."""
    return sorted(p for p in _sdd_real().glob("*/Blueprint_Reversa_*.md") if not _eh_rascunho(p))


def _rascunhos() -> list[Path]:
    return sorted(p for p in _sdd_real().glob("*/Blueprint_Reversa_*.md") if _eh_rascunho(p))


pytestmark = pytest.mark.skipif(not _blueprints(), reason="sem Blueprints reais de amostra nesta instalação")


def _bruto(pattern: str) -> Counter:
    rx, _ = ti._compile_timeoutable(pattern)
    achados: Counter = Counter()
    for bp in _blueprints():
        texto = bp.read_text(encoding="utf-8", errors="ignore")
        for m in rx.finditer(texto):
            achados[(bp.parent.name, bp.name, texto.count("\n", 0, m.start()) + 1)] += 1
    return achados


@pytest.fixture
def indice_real(tmp_path, monkeypatch):
    monkeypatch.setattr(ti, "_fonte_por_repo", lambda _nome: "github")
    idx = tmp_path / "idx_real"
    ti.build_trigram_index(sdd_base=_sdd_real(), index_dir=idx)
    return idx


def _termo_so_do_rascunho() -> tuple[str, str]:
    """(pasta, termo) — palavra de um rascunho que NÃO está em nenhum Blueprint."""
    corpus = " ".join(bp.read_text(encoding="utf-8", errors="ignore").lower() for bp in _blueprints())
    for rasc in _rascunhos():
        for termo in sorted(set(re.findall(r"[a-z][a-z0-9]{6,}", rasc.read_text(encoding="utf-8").lower()))):
            if termo not in corpus:
                return rasc.parent.name, termo
    pytest.skip("nenhum termo exclusivo de rascunho nas amostras")


# ---------------------------------------------------------------------------
# search#15 — rascunhos `.candidate.md` fora do índice
# ---------------------------------------------------------------------------

def test_rascunho_candidate_nao_e_indexado(indice_real):
    assert _rascunhos(), "as amostras deveriam ter rascunhos (cutter, Awesome-Reversing)"
    _tg, docs = ti._load_index(indice_real)

    assert not [d for d in docs if d.endswith(".candidate")]
    assert sorted(m["abs_path"] for m in docs.values()) == sorted(str(p) for p in _blueprints())


def test_hits_so_dos_blueprints_de_verdade_igual_a_busca_bruta(indice_real):
    for pattern in ("Cutter", "radareorg", r"\bFunctions?\b", "Awesome"):
        hits = ti.search_index(pattern, max_results=None, index_dir=indice_real)
        obtido = Counter((h.repo_name, h.arquivo, h.linha) for h in hits)
        assert obtido == _bruto(pattern), pattern
        assert not [h for h in hits if h.arquivo.endswith(".candidate.md")]


def test_termo_que_so_existe_no_rascunho_nao_aparece(indice_real):
    pasta, termo = _termo_so_do_rascunho()
    assert ti.search_index(termo, max_results=None, index_dir=indice_real) == []
    assert ti.search_index(termo, max_results=None, index_dir=indice_real, texto=True) == []


def test_update_do_repo_nao_indexa_o_rascunho(tmp_path, monkeypatch):
    monkeypatch.setattr(ti, "_fonte_por_repo", lambda _nome: "github")
    sdd = tmp_path / "sdd"
    (sdd / "loja").mkdir(parents=True)
    (sdd / "loja" / "Blueprint_Reversa_loja.md").write_text("# Blueprint\nmotor principal\n", encoding="utf-8")
    (sdd / "loja" / "Blueprint_Reversa_loja.candidate.md").write_text(
        "# Rascunho\nmotor rejeitadoxyz\n", encoding="utf-8")
    (sdd / "outro").mkdir()
    (sdd / "outro" / "Blueprint_Reversa_outro.md").write_text("# Blueprint\noutro motor\n", encoding="utf-8")
    idx = tmp_path / "idx"
    ti.build_trigram_index(sdd_base=sdd, index_dir=idx)

    ti.update_index_for_repo("loja", sdd_base=sdd, index_dir=idx)

    _tg, docs = ti._load_index(idx)
    assert sorted(docs) == ["Blueprint_Reversa_loja", "Blueprint_Reversa_outro"]
    assert ti.search_index("rejeitadoxyz", index_dir=idx) == []
    assert [(h.repo_name, h.arquivo) for h in ti.search_index("motor", index_dir=idx)] == [
        ("loja", "Blueprint_Reversa_loja.md"), ("outro", "Blueprint_Reversa_outro.md")]


def test_indice_padrao_antigo_com_rascunhos_e_reconstruido(tmp_path, monkeypatch):
    """O índice real atual (gravado antes desta correção) tem os docs `.candidate`:
    na 1ª busca ele é reconstruído sozinho (versão do formato) e os rascunhos saem."""
    monkeypatch.setattr(ti, "_fonte_por_repo", lambda _nome: "github")
    sdd = _sdd_real()
    idx = tmp_path / "idx_padrao"
    # Índice como o código anterior gravava: rascunhos incluídos, meta.json versão 2.
    trigramas: dict[str, set[str]] = {}
    docs = {}
    for bp in sorted(sdd.glob("*/Blueprint_Reversa_*.md")):
        texto = bp.read_text(encoding="utf-8", errors="ignore")
        for tg in ti._trigrams_of(texto):
            trigramas.setdefault(tg, set()).add(bp.stem)
        docs[bp.stem] = {"path": bp.relative_to(sdd).as_posix(), "abs_path": str(bp),
                         "repo_name": bp.parent.name, "fonte": "github", "size": bp.stat().st_size,
                         "indexed_at": "2026-09-01T00:00:00+00:00"}
    idx.mkdir()
    (idx / "index.json").write_text(json.dumps({k: sorted(v) for k, v in trigramas.items()}), encoding="utf-8")
    (idx / "docs.json").write_text(json.dumps(docs), encoding="utf-8")
    (idx / "meta.json").write_text(json.dumps({"versao": 2}), encoding="utf-8")
    monkeypatch.setattr(ti, "_DEFAULT_INDEX_DIR", idx)
    monkeypatch.setattr(ti, "_DEFAULT_SDD_BASE", sdd)

    hits = ti.search_index("Cutter", max_results=None)

    assert Counter((h.repo_name, h.arquivo, h.linha) for h in hits) == _bruto("Cutter")
    assert not [d for d in ti._load_index(idx)[1] if d.endswith(".candidate")]


def test_endpoint_cross_repo_sem_rascunhos(indice_real, monkeypatch):
    monkeypatch.setattr(ti, "_DEFAULT_INDEX_DIR", indice_real)
    monkeypatch.setattr(ti, "_DEFAULT_SDD_BASE", _sdd_real())
    from backend.app import app

    res = TestClient(app).post("/api/search/cross_repo", json={"regex": "Cutter", "max_results": 500})

    assert res.status_code == 200
    hits = res.json()["hits"]
    assert hits and not [h for h in hits if h["arquivo"].endswith(".candidate.md")]
    assert len(hits) == min(500, sum(_bruto("Cutter").values()))


# ---------------------------------------------------------------------------
# search#6 — fonte do Blueprint pela 1ª linha cujo nome CONTÉM o da pasta (LIKE sem
# escape: '_' era curinga). Já corrigido na etapa 3 (search#10); aqui o teste.
# ---------------------------------------------------------------------------

@pytest.fixture
def banco_em_memoria(monkeypatch):
    """SQLite em memória com o schema real: as consultas SQL rodam de verdade."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    from backend.database import Base, RepositorioAnalisado

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    fabrica = sessionmaker(bind=engine)
    monkeypatch.setattr("backend.database.SessionLocal", fabrica)

    def _inserir(**kw):
        with fabrica() as s:
            s.add(RepositorioAnalisado(**kw))
            s.commit()
    yield _inserir
    engine.dispose()


def test_fonte_por_repo_nome_exato_e_sem_curinga(banco_em_memoria):
    # A linha que só CONTÉM o nome vem ANTES (é a que o `.first()` do LIKE devolvia).
    banco_em_memoria(url="https://huggingface.co/x/node-embeddings", nome="node-embeddings", fonte="huggingface")
    banco_em_memoria(url="https://github.com/nodejs/node", nome="node", fonte="github")
    banco_em_memoria(url="https://github.com/y/ClaudeXbrain", nome="ClaudeXbrain", fonte="github")
    banco_em_memoria(url="https://github.com/0xquinto/bcherny-claude", nome="bcherny-claude", fonte="github")

    assert ti._fonte_por_repo("node") == "github"               # antes: huggingface
    assert ti._fonte_por_repo("Claude_brain") == "local"        # antes: github ('_' curinga)
    assert ti._fonte_por_repo("Claude") == "local"              # antes: github (bcherny-claude)
    assert ti._fonte_por_repo("node-embeddings") == "huggingface"
    assert ti._fonte_por_repo("NODE") == "github"               # sem caixa


def test_filtro_de_fonte_do_cross_repo_com_fonte_certa(tmp_path, banco_em_memoria):
    """Blueprints reais: o programa local 'Claude' (sem linha no banco) não vira 'github'
    por causa de 'bcherny-claude' — o filtro de fonte do /cross_repo acerta."""
    banco_em_memoria(url="https://github.com/0xquinto/bcherny-claude", nome="bcherny-claude", fonte="github")
    idx = tmp_path / "idx"
    ti.build_trigram_index(sdd_base=_sdd_real(), index_dir=idx)

    local = ti.search_index("ServicoWindows", fontes=["local"], max_results=None, index_dir=idx)
    github = ti.search_index("ServicoWindows", fontes=["github", "huggingface"], max_results=None, index_dir=idx)

    assert {h.repo_name for h in local} == {"Claude"} and {h.fonte for h in local} == {"local"}
    assert github == []
    assert Counter((h.repo_name, h.arquivo, h.linha) for h in local) == _bruto("ServicoWindows")
