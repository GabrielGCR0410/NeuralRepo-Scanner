"""Etapa 3 (busca) — search#4: o teto anti-ReDoS (M-5) era POR documento/campo.

Sem prazo para a busca inteira e sem parar no 1º estouro, um padrão catastrófico de 9
caracteres custava REGEX_TIMEOUT_S × nº de Blueprints (≈12 min nos 376 da spec) e mais
REGEX_TIMEOUT_S por campo de cada repo do banco, prendendo um worker do servidor.
Agora: prazo único por busca (Blueprints + banco) e aborto no 1º estouro, com
PatternTimeoutError (ValueError) → HTTP 400 nos dois endpoints.
"""
from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend import trigram_index as ti
from backend.services import repo_search as RS

_CATASTROFICO = r"(a+)+$"
_DOC_CATASTROFICO = "a" * 5000 + "!"


class _Row:
    def __init__(self, **kw):
        d = dict(id=None, url="", nome="", descricao="", observacoes_seguranca="",
                 aplicabilidade="", cuidados="", tags="", fonte="github",
                 seguro="Sim", nivel_risco="Baixo", sdd_spec_md="",
                 c4_mermaid_diagram="", reversa_artifacts_dir="", domain_md="",
                 reconstruction_plan_md="")
        d.update(kw)
        for k, v in d.items():
            setattr(self, k, v)


class _Session:
    def __init__(self, rows):
        self._rows = rows

    def query(self, _m):
        rows = self._rows

        class _Q:
            def all(self_):
                return rows

            def filter(self_, *_a, **_k):
                return self_

            def first(self_):
                return None
        return _Q()

    def close(self):
        pass


@pytest.fixture
def indice_catastrofico(tmp_path, monkeypatch):
    """6 Blueprints que disparam backtracking exponencial em `(a+)+$`."""
    monkeypatch.setattr(ti, "_fonte_por_repo", lambda _nome: "github")
    sdd = tmp_path / "sdd"
    for i in range(6):
        (sdd / f"repo{i}").mkdir(parents=True)
        (sdd / f"repo{i}" / f"Blueprint_Reversa_repo{i}.md").write_text(
            f"# repo{i}\n{_DOC_CATASTROFICO}\n", encoding="utf-8")
    idx = tmp_path / "idx"
    ti.build_trigram_index(sdd_base=sdd, index_dir=idx)
    monkeypatch.setattr(ti, "REGEX_TIMEOUT_S", 0.3)
    return sdd, idx


def test_search_index_aborta_no_primeiro_estouro(indice_catastrofico):
    _sdd, idx = indice_catastrofico
    t0 = time.monotonic()
    with pytest.raises(ti.PatternTimeoutError):
        ti.search_index(_CATASTROFICO, index_dir=idx)
    assert time.monotonic() - t0 < 1.5    # antes: 6 docs × 0.3 s, e devolvia [] em silêncio


def test_search_index_respeita_o_prazo_total_da_busca(indice_catastrofico, monkeypatch):
    """Mesmo sem nenhum doc estourar o teto POR documento, a busca inteira tem prazo."""
    _sdd, idx = indice_catastrofico
    relogio = iter(i * 0.1 for i in range(1000))           # cada consulta = +0,1 s
    monkeypatch.setattr(ti, "_agora", lambda: next(relogio))
    monkeypatch.setattr(ti, "REGEX_PRAZO_TOTAL_S", 0.35)
    lidos = []
    monkeypatch.setattr(ti, "_finditer_com_timeout",
                        lambda rx, text, timeout=None: lidos.append(timeout) or [])

    with pytest.raises(ti.PatternTimeoutError):
        ti.search_index("a", index_dir=idx)
    assert 0 < len(lidos) < 6
    assert all(t <= 0.35 for t in lidos)                  # o timeout por doc encolhe com o prazo


def test_busca_normal_nao_e_afetada(indice_catastrofico):
    _sdd, idx = indice_catastrofico
    hits = ti.search_index(r"repo\d", index_dir=idx, max_results=None)
    assert {h.repo_name for h in hits} == {f"repo{i}" for i in range(6)}


def test_search_repos_regex_aborta_no_primeiro_campo_que_estoura(monkeypatch):
    """Lado do banco: antes, cada campo de cada repo tinha o seu próprio teto."""
    rows = [_Row(id=i, url=f"https://github.com/x/r{i}", nome=f"r{i}", descricao=_DOC_CATASTROFICO)
            for i in range(20)]
    monkeypatch.setattr("backend.database.SessionLocal", lambda: _Session(rows))
    monkeypatch.setattr("backend.trigram_index.search_index", lambda **kw: [])
    monkeypatch.setattr(ti, "REGEX_TIMEOUT_S", 0.3)

    t0 = time.monotonic()
    with pytest.raises(ValueError, match="anti-ReDoS"):
        RS.search_repos(_CATASTROFICO, regex=True, refine=False, semantic=False)
    assert time.monotonic() - t0 < 1.5    # antes: 20 repos × 0.3 s e resultado vazio


def test_search_repos_banco_e_blueprints_dividem_o_mesmo_prazo(monkeypatch):
    """O prazo nasce uma vez por busca e vai ao search_index (Blueprints)."""
    rows = [_Row(id=1, url="https://github.com/x/r1", nome="r1", descricao="nada")]
    monkeypatch.setattr("backend.database.SessionLocal", lambda: _Session(rows))
    recebido = {}
    monkeypatch.setattr("backend.trigram_index.search_index",
                        lambda **kw: recebido.update(kw) or [])
    t0 = time.monotonic()
    RS.search_repos("nad[ao]", regex=True, refine=False, semantic=False)
    assert t0 < recebido["prazo"] <= time.monotonic() + ti.REGEX_PRAZO_TOTAL_S


def test_endpoints_devolvem_400_rapido(indice_catastrofico, monkeypatch):
    _sdd, idx = indice_catastrofico
    monkeypatch.setattr(ti, "_DEFAULT_INDEX_DIR", idx)
    monkeypatch.setattr(ti, "_DEFAULT_SDD_BASE", _sdd)
    rows = [_Row(id=i, url=f"https://github.com/x/r{i}", nome=f"r{i}", descricao=_DOC_CATASTROFICO)
            for i in range(20)]
    monkeypatch.setattr("backend.database.SessionLocal", lambda: _Session(rows))
    from backend.app import app
    cliente = TestClient(app)

    t0 = time.monotonic()
    res = cliente.post("/api/search/cross_repo", json={"regex": _CATASTROFICO})
    assert res.status_code == 400 and "anti-ReDoS" in res.json()["detail"]
    res = cliente.post("/api/search/repos", json={"query": _CATASTROFICO, "regex": True,
                                                   "refine": False, "semantic": False})
    assert res.status_code == 400 and "anti-ReDoS" in res.json()["detail"]
    assert time.monotonic() - t0 < 3.0
