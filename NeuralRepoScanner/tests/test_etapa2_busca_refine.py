"""Etapa 2 — search#1: o refino por LLM não pode cortar a busca no tamanho do pool.

`refine=True` é o default do router e a UI nunca o desliga. O `_llm_refine`
devolvia SÓ os `pool=24` candidatos que mandou ao LLM — inclusive quando o LLM
falhava (contrariando a própria docstring: "Em qualquer falha, devolve `itens`
intacto"). Assim toda busca da aba Busca voltava no máximo 24 resultados, fosse
qual fosse o "Máx" (25/50/100/250), e o filtro de status (aplicado DEPOIS do
refino) só enxergava o que sobrou desses 24.

Tudo mockado: banco (SessionLocal), índice trigram, embeddings e LLM.
"""
from __future__ import annotations

import copy

import pytest
from fastapi.testclient import TestClient

from backend.services import repo_search as RS


class _Row:
    def __init__(self, **kw):
        d = dict(url="", nome="", descricao="", observacoes_seguranca="",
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
        return _Q()

    def close(self):
        pass


def _llm_falha(*_a, **_k):
    return {"success": False, "error": "mock"}


def _llm_nota_por_posicao(capturados: list | None = None):
    """LLM fake: dá nota a todos os itens do catálogo (nota decrescente por i)."""
    import json
    import re

    def _fake(prompt, **_kw):
        if capturados is not None:
            capturados.append(prompt)
        catalogo = json.loads(re.search(r"FERRAMENTAS \(JSON\): (\[.*\])\n", prompt).group(1))
        return {"success": True, "data": [
            {"i": c["i"], "relevancia": (c["i"] * 7) % 11, "motivo": f"motivo {c['i']}"}
            for c in catalogo
        ]}
    return _fake


def _itens(n: int) -> dict:
    """n itens com score estritamente decrescente (u00 é o melhor)."""
    return {
        f"u{i:02d}": {"url": f"u{i:02d}", "nome": f"repo-{i:02d}", "descricao": "d",
                      "score": 1000 - i * 10, "relevancia": None, "motivo": "",
                      "status": "escaneado", "blueprint": None}
        for i in range(n)
    }


def _ordem(itens: dict) -> list[str]:
    return [it["url"] for it in sorted(itens.values(), key=lambda x: (-x["score"], x["nome"]))]


# ---------------------------------------------------------------------
# _llm_refine
# ---------------------------------------------------------------------

def test_llm_refine_falha_devolve_itens_intactos(monkeypatch):
    monkeypatch.setattr("backend.llm_analyzer._call_llm_with_fallback", _llm_falha)
    itens = _itens(30)
    antes = copy.deepcopy(itens)
    out = RS._llm_refine("q", itens)
    assert out == antes  # nada cortado, nenhum score reescalado


def test_llm_refine_sem_notas_utilizaveis_devolve_itens_intactos(monkeypatch):
    monkeypatch.setattr("backend.llm_analyzer._call_llm_with_fallback",
                        lambda *a, **k: {"success": True, "data": "não é uma lista"})
    itens = _itens(30)
    antes = copy.deepcopy(itens)
    assert RS._llm_refine("q", itens) == antes


def test_llm_refine_mantem_a_cauda_abaixo_do_pool_na_ordem_original(monkeypatch):
    monkeypatch.setattr("backend.llm_analyzer._call_llm_with_fallback", _llm_nota_por_posicao())
    itens = _itens(30)
    cauda_antes = {u: copy.deepcopy(itens[u]) for u in [f"u{i:02d}" for i in range(24, 30)]}
    out = RS._llm_refine("q", itens, pool=24)

    assert set(out) == set(itens)                       # nada descartado
    pool = [out[f"u{i:02d}"] for i in range(24)]
    cauda = [out[u] for u in cauda_antes]
    assert all(p["relevancia"] is not None for p in pool)
    # a cauda não passou pelo LLM: continua intacta (score, relevância, motivo)
    assert cauda == list(cauda_antes.values())
    # e fica inteira ABAIXO do pool, na ordem original
    assert min(p["score"] for p in pool) > max(c["score"] for c in cauda)
    assert _ordem(out)[24:] == list(cauda_antes)


# ---------------------------------------------------------------------
# search_repos (modo léxico, refine=True como na UI)
# ---------------------------------------------------------------------

def _patch_busca(monkeypatch, rows, llm=_llm_falha):
    monkeypatch.setattr("backend.database.SessionLocal", lambda: _Session(rows))
    monkeypatch.setattr("backend.trigram_index.search_index", lambda **kw: [])
    monkeypatch.setattr("backend.embed_index.model_disponivel", lambda *a, **k: False)
    monkeypatch.setattr("backend.llm_analyzer._call_llm_with_fallback", llm)


def _rows_agent(n: int) -> list[_Row]:
    return [_Row(url=f"https://github.com/o/agent-{i:03d}", nome=f"agent-{i:03d}",
                 descricao="an agent") for i in range(n)]


@pytest.mark.parametrize("max_results,esperado", [(25, 25), (50, 50), (100, 100), (250, 120)])
def test_refine_com_llm_falhando_respeita_max_results(monkeypatch, max_results, esperado):
    _patch_busca(monkeypatch, _rows_agent(120))
    out = RS.search_repos("agent", max_results=max_results, refine=True)
    assert out["total"] == esperado


@pytest.mark.parametrize("max_results,esperado", [(50, 50), (250, 60)])
def test_refine_com_llm_ok_respeita_max_results(monkeypatch, max_results, esperado):
    _patch_busca(monkeypatch, _rows_agent(60), llm=_llm_nota_por_posicao())
    out = RS.search_repos("agent", max_results=max_results, refine=True)
    assert out["total"] == esperado
    assert sum(1 for r in out["results"] if r["relevancia"] is not None) == 24  # pool


def _rows_status() -> list[_Row]:
    # 40 'escaneado' casando no NOME (score alto) + 10 'reversa' só na descrição.
    esc = [_Row(url=f"https://github.com/o/agent-esc-{i:02d}", nome=f"agent-esc-{i:02d}",
                descricao="x") for i in range(40)]
    rev = [_Row(url=f"https://github.com/o/rev-{i:02d}", nome=f"rev-{i:02d}",
                descricao="an agent framework", sdd_spec_md="# SDD") for i in range(10)]
    return esc + rev


@pytest.mark.parametrize("llm_ok", [False, True])
def test_filtro_de_status_vem_antes_do_refino(monkeypatch, llm_ok):
    prompts: list[str] = []
    llm = _llm_nota_por_posicao(prompts) if llm_ok else _llm_falha
    _patch_busca(monkeypatch, _rows_status(), llm=llm)
    out = RS.search_repos("agent", max_results=50, status="reversa", refine=True)
    assert out["total"] == 10
    assert {r["nome"] for r in out["results"]} == {f"rev-{i:02d}" for i in range(10)}
    if llm_ok:
        # o pool do LLM é gasto só com itens do status pedido
        assert prompts and all("agent-esc" not in p for p in prompts)


def test_endpoint_repos_corpo_da_ui_nao_para_em_24(monkeypatch):
    """Corpo exato que a UI manda (sem `refine` → default True)."""
    _patch_busca(monkeypatch, _rows_agent(120))
    from backend.app import app
    res = TestClient(app).post("/api/search/repos", json={
        "query": "agent", "max_results": 250,
        "fontes": ["github", "huggingface", "local"], "status": None, "regex": False,
    })
    assert res.status_code == 200
    assert res.json()["total"] == 120
