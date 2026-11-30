"""Etapa 4 (busca) — busca unificada (`services/repo_search.search_repos`).

search#17: um 'motivo' não-string do LLM (número, lista, objeto) fazia o `_llm_refine`
levantar AttributeError NO MEIO do laço: os candidatos anteriores já tinham o score
reescalado (0-1000) e a relevância gravada, o `search_repos` engolia o erro e a lista
saía com escalas misturadas e sem motivos.
search#18: consulta de texto longa (> ~180 chars) pulava os Blueprints (re.escape +
cap anti-ReDoS) — resolvido na etapa 3 (modo texto do search_index); aqui o teste.

LLM, embeddings e banco mockados; Blueprints REAIS de amostra num índice em tmp.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend import trigram_index as ti
from backend.services import repo_search as RS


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
                return rows[0] if rows else None
        return _Q()

    def close(self):
        pass


# ---------------------------------------------------------------------------
# search#17 — 'motivo' não-string do LLM no refino
# ---------------------------------------------------------------------------

def _rows_agentes() -> list[_Row]:
    # Scores léxicos distintos para 'agent': nome (50+50*2) > tags (30) > descrição (25).
    return [
        _Row(id=1, url="https://github.com/x/agent", nome="agent", descricao="framework"),
        _Row(id=2, url="https://github.com/x/agentic-ai", nome="agentic-ai", descricao="agentes"),
        _Row(id=3, url="https://github.com/x/crew", nome="crew", tags="agent, llm"),
        _Row(id=4, url="https://github.com/x/flow", nome="flow", descricao="multi agent flows"),
        _Row(id=5, url="https://github.com/x/tools", nome="tools", descricao="agent tools"),
    ]


@pytest.fixture
def busca_refinada(monkeypatch):
    monkeypatch.setattr("backend.database.SessionLocal", lambda: _Session(_rows_agentes()))
    monkeypatch.setattr("backend.trigram_index.search_index", lambda **kw: [])
    monkeypatch.setattr("backend.embed_index.model_disponivel", lambda *a, **k: False)

    def _com_resposta(data):
        monkeypatch.setattr("backend.llm_analyzer._call_llm_with_fallback",
                            lambda *a, **k: {"success": True, "data": data})
        return RS.search_repos("agent", refine=True, semantic=False, max_results=50)
    return _com_resposta


def _esperado(lexico: dict[str, int], notas: dict[int, float]) -> dict[str, int]:
    """Blend do refino: 0.7*score/max + 0.3*(nota/10, ou 0.5 sem nota), x1000."""
    ordem = sorted(lexico, key=lambda n: (-lexico[n], n))
    teto = max(lexico.values())
    return {n: int((lexico[n] / teto * 0.7 + (notas[i] / 10 if i in notas else 0.5) * 0.3) * 1000)
            for i, n in enumerate(ordem)}


@pytest.mark.parametrize("motivo, texto", [
    (123, "123"), (4.5, "4.5"), (["util", " rapido "], "util; rapido"), ({"a": 1}, ""),
    (None, ""), (True, ""), ("  ok  ", "ok"),
])
def test_motivo_nao_string_nao_aborta_o_refino(busca_refinada, monkeypatch, motivo, texto):
    monkeypatch.setattr("backend.llm_analyzer._call_llm_with_fallback",
                        lambda *a, **k: {"success": False})
    lexico = {r["nome"]: r["score"] for r in RS.search_repos(
        "agent", refine=True, semantic=False)["results"]}   # LLM falhou: scores léxicos
    assert len(lexico) == 5 and len(set(lexico.values())) >= 3

    out = busca_refinada([{"i": 0, "relevancia": 9, "motivo": "serve"},
                          {"i": 1, "relevancia": 1, "motivo": motivo}])

    por_nome = {r["nome"]: r for r in out["results"]}
    assert {n: r["score"] for n, r in por_nome.items()} == _esperado(lexico, {0: 9.0, 1: 1.0})
    ordem = sorted(lexico, key=lambda n: (-lexico[n], n))
    assert [por_nome[n]["relevancia"] for n in ordem] == [9.0, 1.0, None, None, None]
    assert [por_nome[n]["motivo"] for n in ordem] == ["serve", texto, "", "", ""]


def test_falha_no_meio_do_refino_nao_deixa_escala_misturada(busca_refinada, monkeypatch):
    """Qualquer erro no meio do refino: a lista volta INTEIRA na escala léxica (nada
    parcialmente reescalado) — o `search_repos` só registra o erro."""
    monkeypatch.setattr("backend.llm_analyzer._call_llm_with_fallback",
                        lambda *a, **k: {"success": False})
    lexico = {r["nome"]: (r["score"], r["relevancia"], r["motivo"]) for r in RS.search_repos(
        "agent", refine=True, semantic=False)["results"]}

    class _NotaQuebrada:
        def __float__(self):
            raise RuntimeError("nota ilegível")

    out = busca_refinada([{"i": 0, "relevancia": 9, "motivo": "ok"},
                          {"i": 1, "relevancia": _NotaQuebrada(), "motivo": "x"}])

    assert {r["nome"]: (r["score"], r["relevancia"], r["motivo"]) for r in out["results"]} == lexico


# ---------------------------------------------------------------------------
# search#18 — consulta de texto longa (já corrigido na etapa 3 — search#7)
# ---------------------------------------------------------------------------

def _sdd_real() -> Path:
    from backend.config import APP_ROOT
    return Path(APP_ROOT) / "_reversa_sdd"


def _blueprints_reais() -> list[Path]:
    return sorted(p for p in _sdd_real().glob("*/Blueprint_Reversa_*.md")
                  if not p.name.endswith(".candidate.md"))


def _frase_longa() -> tuple[str, str]:
    """(pasta, frase) — 1ª linha de Blueprint real com 190-400 chars, espaços e pontuação,
    cujo re.escape passa de MAX_PATTERN_LEN (o que fazia a busca pular os Blueprints)."""
    for bp in _blueprints_reais():
        for linha in bp.read_text(encoding="utf-8", errors="ignore").split("\n"):
            frase = " ".join(linha.split())
            if (190 <= len(frase) <= 400 and frase == linha.strip() and re.search(r"[,.;:]", frase)
                    and len(re.escape(frase)) > ti.MAX_PATTERN_LEN):
                return bp.parent.name, frase
    pytest.skip("nenhuma frase longa nos Blueprints de amostra")


@pytest.fixture
def indice_real(tmp_path, monkeypatch):
    sdd = _sdd_real()
    if not _blueprints_reais():
        pytest.skip("sem Blueprints reais de amostra nesta instalação")
    idx = tmp_path / "idx_real"
    monkeypatch.setattr(ti, "_fonte_por_repo", lambda _nome: "github")
    ti.build_trigram_index(sdd_base=sdd, index_dir=idx)
    monkeypatch.setattr(ti, "_DEFAULT_INDEX_DIR", idx)
    monkeypatch.setattr(ti, "_DEFAULT_SDD_BASE", sdd)
    monkeypatch.setattr("backend.embed_index.model_disponivel", lambda *a, **k: False)
    monkeypatch.setattr("backend.llm_analyzer._call_llm_with_fallback",
                        lambda *a, **k: {"success": False, "error": "mock"})
    rows = [_Row(id=i, url=f"https://github.com/x/{bp.parent.name}", nome=bp.parent.name)
            for i, bp in enumerate(_blueprints_reais(), 1)]
    monkeypatch.setattr("backend.database.SessionLocal", lambda: _Session(rows))
    return sdd


def _bruto_texto(consulta: str) -> set[str]:
    termos = consulta.lower().split()
    return {bp.parent.name for bp in _blueprints_reais()
            if all(t in bp.read_text(encoding="utf-8", errors="ignore").lower() for t in termos)}


def test_consulta_de_texto_longa_acha_o_blueprint(indice_real):
    pasta, frase = _frase_longa()

    out = RS.search_repos(frase, max_results=500, refine=False, semantic=False)

    com_bp = {r["nome"] for r in out["results"] if r["blueprint"]}
    assert pasta in com_bp
    assert com_bp == _bruto_texto(frase)
    item = next(r for r in out["results"] if r["nome"] == pasta)
    linhas = (_sdd_real() / pasta / item["blueprint"]["arquivo"]).read_text(encoding="utf-8").split("\n")
    assert " ".join(linhas[item["blueprint"]["linha"] - 1].split()) == frase


def test_endpoint_repos_texto_longo(indice_real):
    pasta, frase = _frase_longa()
    from backend.app import app

    res = TestClient(app).post("/api/search/repos", json={
        "query": frase, "max_results": 50, "fontes": ["github", "huggingface", "local"],
        "status": None, "regex": False})

    assert res.status_code == 200
    assert pasta in {r["nome"] for r in res.json()["results"] if r["blueprint"]}
