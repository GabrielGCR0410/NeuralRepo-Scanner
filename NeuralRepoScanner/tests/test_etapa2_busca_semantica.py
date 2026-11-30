"""Etapa 2 — search#2: repo fora do índice de embeddings não pode ficar invisível.

Com o modelo de embedding no ar (default da UI: semantic=True), o `search_repos`
pulava a recuperação léxica sempre que a semântica devolvia algo — e a semântica
só enxerga o que está em `embeddings.json`. Nada atualiza esse índice ao escanear
(`update_embed_for_repo` não tinha chamador), então todo repo escaneado depois do
último "Reconstruir índices" sumia da aba Busca, até pelo NOME EXATO.

Tudo mockado: banco (SessionLocal), índice trigram, modelo de embedding e LLM.
"""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from backend import embed_index as EI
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

            def filter(self_, *_a, **_k):
                return self_

            def first(self_):
                return rows[0] if rows else None
        return _Q()

    def close(self):
        pass


class _Hit:
    def __init__(self, repo_name, arquivo="Blueprint_Reversa_x.md", linha=3, trecho="usa JWT"):
        self.repo_name, self.arquivo, self.linha, self.trecho = repo_name, arquivo, linha, trecho


U_VSCODE = "https://github.com/microsoft/vscode"
U_THEIA = "https://github.com/eclipse/theia"
U_GORSE = "https://github.com/gorse-io/gorse"
U_NOVO = "https://github.com/acme/modelkeeper"   # escaneado DEPOIS do último rebuild


def _rows():
    return [
        _Row(url=U_VSCODE, nome="vscode", descricao="editor de código"),
        _Row(url=U_THEIA, nome="theia", descricao="framework de IDE web; gerenciador de extensões"),
        _Row(url=U_GORSE, nome="gorse", descricao="sistema de recomendação"),
        _Row(url=U_NOVO, nome="modelkeeper", descricao="gerenciador de modelos de ML"),
    ]


def _patch(monkeypatch, sem, hits=None, indexadas=(U_VSCODE, U_THEIA, U_GORSE)):
    monkeypatch.setattr("backend.database.SessionLocal", lambda: _Session(_rows()))
    monkeypatch.setattr("backend.trigram_index.search_index", lambda **kw: list(hits or []))
    monkeypatch.setattr("backend.embed_index.model_disponivel", lambda *a, **k: True)
    monkeypatch.setattr("backend.embed_index.search_semantic",
                        lambda q, top_n=60, fontes=None: list(sem))
    monkeypatch.setattr("backend.embed_index.urls_indexadas", lambda: frozenset(indexadas))


def _urls(out):
    return [r["url"] for r in out["results"]]


# ---------------------------------------------------------------------
# search_repos (modo semântico)
# ---------------------------------------------------------------------

def test_repo_fora_do_indice_achado_pelo_nome_exato(monkeypatch):
    _patch(monkeypatch, sem=[(U_VSCODE, 0.71), (U_THEIA, 0.64), (U_GORSE, 0.52)])
    out = RS.search_repos("modelkeeper", semantic=True, refine=False, expand=False)
    assert out["modo"] == "semantico"
    assert _urls(out)[0] == U_NOVO           # nome exato → topo


def test_repo_fora_do_indice_achado_pela_descricao(monkeypatch):
    _patch(monkeypatch, sem=[(U_VSCODE, 0.71), (U_GORSE, 0.52)])
    out = RS.search_repos("gerenciador", semantic=True, refine=False, expand=False)
    assert out["modo"] == "semantico"
    assert U_NOVO in _urls(out)
    # theia (NO índice) também cita "gerenciador", mas a semântica não o trouxe:
    # continua fora (o modo semântico não vira ctrl+F para quem o índice enxerga).
    assert U_THEIA not in _urls(out)


def test_nome_exato_de_repo_do_indice_vai_ao_topo(monkeypatch):
    # gorse ESTÁ no índice, mas a query expandida afastou o vetor: veio mal ranqueado.
    _patch(monkeypatch, sem=[(U_VSCODE, 0.71), (U_THEIA, 0.64), (U_GORSE, 0.31)])
    out = RS.search_repos("gorse", semantic=True, refine=False, expand=False)
    assert _urls(out)[0] == U_GORSE


def test_nome_exato_de_repo_do_indice_fora_do_top_n(monkeypatch):
    _patch(monkeypatch, sem=[(U_VSCODE, 0.71), (U_THEIA, 0.64)])
    out = RS.search_repos("Gorse", semantic=True, refine=False, expand=False)
    assert _urls(out)[0] == U_GORSE


def test_blueprint_de_repo_fora_do_indice_cria_resultado(monkeypatch):
    hits = [_Hit("modelkeeper", trecho="valida JWT no gateway"), _Hit("theia")]
    _patch(monkeypatch, sem=[(U_VSCODE, 0.71), (U_GORSE, 0.52)], hits=hits)
    out = RS.search_repos("jwt", semantic=True, refine=False, expand=False)
    por_url = {r["url"]: r for r in out["results"]}
    assert U_NOVO in por_url
    assert por_url[U_NOVO]["status"] == "reversa"
    assert por_url[U_NOVO]["blueprint"]["trecho"] == "valida JWT no gateway"
    assert U_THEIA not in por_url            # no índice: o ranking é por significado


def test_sem_repo_fora_do_indice_resultado_semantico_inalterado(monkeypatch):
    _patch(monkeypatch, sem=[(U_VSCODE, 0.71), (U_THEIA, 0.64)],
           indexadas=(U_VSCODE, U_THEIA, U_GORSE, U_NOVO))
    out = RS.search_repos("editor", semantic=True, refine=False, expand=False)
    assert _urls(out) == [U_VSCODE, U_THEIA]
    assert [r["score"] for r in out["results"]] == [710, 640]


# ---------------------------------------------------------------------
# embed_index: URLs do índice e atualização incremental coerente
# ---------------------------------------------------------------------

def _grava_indice(path, model, items):
    dim = len(items[0]["vec"]) if items else 0
    path.write_text(json.dumps({"model": model, "dim": dim, "built_at": None,
                                "items": items}), encoding="utf-8")


def test_urls_indexadas_le_o_indice_e_acompanha_mudancas(tmp_path, monkeypatch):
    idx = tmp_path / "embeddings.json"
    monkeypatch.setattr(EI, "_INDEX_PATH", idx)
    assert EI.urls_indexadas() == frozenset()        # sem índice
    _grava_indice(idx, "bge-m3", [{"url": "a", "nome": "a", "fonte": "github", "vec": [1.0, 0.0]}])
    assert EI.urls_indexadas() == {"a"}
    _grava_indice(idx, "bge-m3", [{"url": "a", "nome": "a", "fonte": "github", "vec": [1.0, 0.0]},
                                  {"url": "bb", "nome": "bb", "fonte": "github", "vec": [0.0, 1.0]}])
    assert EI.urls_indexadas() == {"a", "bb"}


def test_update_embed_for_repo_usa_o_modelo_do_indice(tmp_path, monkeypatch):
    """O vetor novo tem de ser do MESMO modelo do índice (é com ele que a busca
    embeda a query); misturar modelos deixa o repo "no índice" e invisível."""
    idx = tmp_path / "embeddings.json"
    monkeypatch.setattr(EI, "_INDEX_PATH", idx)
    monkeypatch.setattr(EI, "_INDEX_DIR", tmp_path)
    monkeypatch.setattr(EI, "EMBED_MODEL", "nomic-embed-text")   # .env mudou depois do build
    _grava_indice(idx, "bge-m3", [{"url": U_VSCODE, "nome": "vscode", "fonte": "github",
                                   "vec": [1.0, 0.0, 0.0]}])
    row = _Row(url=U_NOVO, nome="modelkeeper", descricao="gerenciador de modelos")
    monkeypatch.setattr("backend.database.SessionLocal", lambda: _Session([row]))
    pedidos = []
    monkeypatch.setattr(EI, "host_com_modelo",
                        lambda model=None, use_cache=True: pedidos.append(model) or "http://mock")
    embeds = []

    def _fake_embed(text, model=None, host=None):
        embeds.append((text, model))
        return [0.0, 1.0, 0.0]

    monkeypatch.setattr(EI, "embed_text", _fake_embed)
    assert EI.update_embed_for_repo(U_NOVO) is True
    assert pedidos == ["bge-m3"]
    assert embeds and all(m == "bge-m3" for _t, m in embeds)
    assert not embeds[0][0].startswith("search_document: ")      # prefixo é só do nomic
    data = json.loads(idx.read_text(encoding="utf-8"))
    assert data["model"] == "bge-m3" and data["dim"] == 3
    assert {it["url"] for it in data["items"]} == {U_VSCODE, U_NOVO}


def test_update_embed_for_repo_recusa_vetor_de_dimensao_diferente(tmp_path, monkeypatch):
    idx = tmp_path / "embeddings.json"
    monkeypatch.setattr(EI, "_INDEX_PATH", idx)
    monkeypatch.setattr(EI, "_INDEX_DIR", tmp_path)
    _grava_indice(idx, "bge-m3", [{"url": U_VSCODE, "nome": "vscode", "fonte": "github",
                                   "vec": [1.0, 0.0, 0.0]}])
    antes = idx.read_text(encoding="utf-8")
    row = _Row(url=U_NOVO, nome="modelkeeper")
    monkeypatch.setattr("backend.database.SessionLocal", lambda: _Session([row]))
    monkeypatch.setattr(EI, "host_com_modelo", lambda model=None, use_cache=True: "http://mock")
    monkeypatch.setattr(EI, "embed_text", lambda text, model=None, host=None: [0.5, 0.5])
    assert EI.update_embed_for_repo(U_NOVO) is False
    assert idx.read_text(encoding="utf-8") == antes


# ---------------------------------------------------------------------
# Ponta a ponta pelo endpoint, com o corpo exato da UI (semantic/refine/expand default)
# ---------------------------------------------------------------------

@pytest.mark.parametrize("query", ["modelkeeper", "Modelkeeper"])
def test_endpoint_repos_ui_acha_repo_escaneado_depois_do_rebuild(tmp_path, monkeypatch, query):
    idx = tmp_path / "embeddings.json"
    monkeypatch.setattr(EI, "_INDEX_PATH", idx)
    _grava_indice(idx, "bge-m3", [
        {"url": U_VSCODE, "nome": "vscode", "fonte": "github", "vec": [1.0, 0.0, 0.0]},
        {"url": U_THEIA, "nome": "theia", "fonte": "github", "vec": [0.0, 1.0, 0.0]},
        {"url": U_GORSE, "nome": "gorse", "fonte": "github", "vec": [0.0, 0.0, 1.0]},
    ])
    monkeypatch.setattr("backend.database.SessionLocal", lambda: _Session(_rows()))
    monkeypatch.setattr("backend.trigram_index.search_index", lambda **kw: [])
    monkeypatch.setattr(EI, "model_disponivel", lambda *a, **k: True)
    monkeypatch.setattr(EI, "embed_text", lambda text, model=None, host=None: [0.9, 0.3, 0.2])
    monkeypatch.setattr("backend.llm_analyzer._call_llm_with_fallback",
                        lambda *a, **k: {"success": False, "error": "mock"})
    from backend.app import app
    res = TestClient(app).post("/api/search/repos", json={
        "query": query, "max_results": 50,
        "fontes": ["github", "huggingface", "local"], "status": None, "regex": False,
    })
    assert res.status_code == 200
    body = res.json()
    assert body["modo"] == "semantico"
    assert body["results"][0]["url"] == U_NOVO
