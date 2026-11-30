"""Busca SEMÂNTICA por intenção (Sprint 45) — embeddings + refino LLM.

A busca deixou de ser "ctrl+F": agora recupera por SIGNIFICADO (embeddings +
cosseno) e uma passada de LLM reordena por relevância à intenção, anexando o
'motivo' (por que serve) e descartando o ruído. Cobertura (tudo mockado):

  - cosseno e search_semantic (ordena por similaridade);
  - search_repos(semantic=True) usa embeddings -> modo 'semantico';
  - fallback léxico quando o modelo de embedding não está disponível;
  - _llm_refine reordena por relevância, descarta <2 e anexa motivo;
  - falha do LLM no refino preserva os resultados (não zera a busca).
"""
from __future__ import annotations

from backend import embed_index as EI
from backend.services import repo_search as RS


class _Row:
    def __init__(self, **kw):
        d = dict(
            url="", nome="", descricao="", observacoes_seguranca="",
            aplicabilidade="", cuidados="", tags="", fonte="github",
            seguro="Sim", nivel_risco="Baixo",
            sdd_spec_md="", c4_mermaid_diagram="", reversa_artifacts_dir="",
            domain_md="", reconstruction_plan_md="",
        )
        d.update(kw)
        for k, v in d.items():
            setattr(self, k, v)


class _Session:
    def __init__(self, rows): self._rows = rows
    def query(self, _m):
        rows = self._rows
        class _Q:
            def all(self_):
                return rows
        return _Q()
    def close(self): pass


# ===================== embed_index =====================
def test_cosine_basico():
    assert EI._cosine([1.0, 0.0], [1.0, 0.0]) == 1.0
    assert EI._cosine([1.0, 0.0], [0.0, 1.0]) == 0.0
    assert EI._cosine([], [1.0]) == 0.0


def test_search_semantic_ordena_por_cosseno(monkeypatch):
    idx = {"model": "m", "dim": 2, "items": [
        {"url": "a", "fonte": "github", "vec": [1.0, 0.0]},
        {"url": "b", "fonte": "github", "vec": [0.1, 1.0]},   # similaridade baixa (>0)
        {"url": "c", "fonte": "github", "vec": [0.9, 0.1]},
    ]}
    monkeypatch.setattr(EI, "_load_index", lambda: idx)
    monkeypatch.setattr(EI, "embed_text", lambda *a, **k: [1.0, 0.0])  # query ~ 'a'
    res = EI.search_semantic("q", top_n=3)
    urls = [u for u, _ in res]
    assert urls[0] == "a"
    assert urls.index("c") < urls.index("b")  # 'c' mais próximo que 'b'


def test_search_semantic_vazio_sem_indice(monkeypatch):
    monkeypatch.setattr(EI, "_load_index", lambda: {"items": []})
    assert EI.search_semantic("q") == []


def test_search_semantic_filtra_fonte(monkeypatch):
    idx = {"model": "m", "dim": 2, "items": [
        {"url": "a", "fonte": "github", "vec": [1.0, 0.0]},
        {"url": "b", "fonte": "huggingface", "vec": [1.0, 0.0]},
    ]}
    monkeypatch.setattr(EI, "_load_index", lambda: idx)
    monkeypatch.setattr(EI, "embed_text", lambda *a, **k: [1.0, 0.0])
    res = EI.search_semantic("q", fontes={"huggingface"})
    assert [u for u, _ in res] == ["b"]


# ===================== search_repos semântico =====================
def test_search_semantico_usa_embeddings(monkeypatch):
    rows = [_Row(url="u1", nome="VS Code", descricao="editor de código"),
            _Row(url="u2", nome="random", descricao="nada a ver")]
    monkeypatch.setattr("backend.database.SessionLocal", lambda: _Session(rows))
    monkeypatch.setattr("backend.trigram_index.search_index", lambda **k: [])
    monkeypatch.setattr("backend.embed_index.model_disponivel", lambda *a, **k: True)
    monkeypatch.setattr("backend.embed_index.search_semantic",
                        lambda q, top_n=60, fontes=None: [("u1", 0.92)])
    out = RS.search_repos("criar IDE", semantic=True, refine=False)
    assert out["modo"] == "semantico"
    assert out["total"] == 1 and out["results"][0]["url"] == "u1"


def test_search_semantico_fallback_lexico_sem_modelo(monkeypatch):
    rows = [_Row(url="u1", nome="VS Code", descricao="editor de código")]
    monkeypatch.setattr("backend.database.SessionLocal", lambda: _Session(rows))
    monkeypatch.setattr("backend.trigram_index.search_index", lambda **k: [])
    monkeypatch.setattr("backend.embed_index.model_disponivel", lambda *a, **k: False)
    out = RS.search_repos("editor", semantic=True, refine=False)
    assert out["modo"] == "lexico"
    assert out["total"] == 1 and out["results"][0]["url"] == "u1"


# ===================== _llm_refine =====================
def _itens():
    return {
        "u1": {"url": "u1", "nome": "A", "descricao": "x", "score": 50,
               "relevancia": None, "motivo": "", "status": "escaneado", "blueprint": None},
        "u2": {"url": "u2", "nome": "B", "descricao": "y", "score": 40,
               "relevancia": None, "motivo": "", "status": "escaneado", "blueprint": None},
        "u3": {"url": "u3", "nome": "C", "descricao": "z", "score": 30,
               "relevancia": None, "motivo": "", "status": "escaneado", "blueprint": None},
    }


def test_llm_refine_blend_reordena_sem_descartar(monkeypatch):
    # Blend cosseno-dominante: NÃO descarta; o LLM anota + dá nudge.
    def fake_llm(prompt, mode="json", num_predict=1000, **kw):
        return {"success": True, "data": [
            {"i": 0, "relevancia": 9, "motivo": "serve muito"},
            {"i": 1, "relevancia": 1, "motivo": "quase nada"},
            {"i": 2, "relevancia": 6, "motivo": "ajuda"},
        ]}
    monkeypatch.setattr("backend.llm_analyzer._call_llm_with_fallback", fake_llm)
    out = RS._llm_refine("preciso de A", _itens())
    assert set(out.keys()) == {"u1", "u2", "u3"}   # nada descartado
    assert out["u1"]["relevancia"] == 9
    assert out["u1"]["motivo"] == "serve muito"
    # u1 (cosseno alto + rel alta) no topo; u3 (rel 6) acima de u2 (rel 1) pelo nudge
    assert out["u1"]["score"] > out["u3"]["score"] > out["u2"]["score"]


def test_llm_refine_preserva_em_falha(monkeypatch):
    monkeypatch.setattr("backend.llm_analyzer._call_llm_with_fallback",
                        lambda *a, **k: {"success": False, "error": "x"})
    itens = _itens()
    out = RS._llm_refine("q", itens)
    # Falha do LLM: mantém todos os candidatos (anotados com rel=None), sem zerar.
    assert set(out.keys()) == {"u1", "u2", "u3"}
    assert all(out[u]["relevancia"] is None for u in out)


def test_llm_refine_nao_descarta_mantem_cosseno(monkeypatch):
    # Tudo com relevância baixa: mantém todos, ordem ~ cosseno (recuperação).
    monkeypatch.setattr("backend.llm_analyzer._call_llm_with_fallback",
                        lambda *a, **k: {"success": True, "data": [
                            {"i": 0, "relevancia": 0, "motivo": ""},
                            {"i": 1, "relevancia": 1, "motivo": ""},
                            {"i": 2, "relevancia": 0, "motivo": ""},
                        ]})
    out = RS._llm_refine("q", _itens())
    assert set(out.keys()) == {"u1", "u2", "u3"}
    assert out["u1"]["score"] >= out["u2"]["score"] >= out["u3"]["score"]


def test_search_semantico_com_refine(monkeypatch):
    rows = [_Row(url="u1", nome="VS Code", descricao="editor de código"),
            _Row(url="u2", nome="Theia", descricao="framework de IDE web"),
            _Row(url="u3", nome="ruido", descricao="sem relação")]
    monkeypatch.setattr("backend.database.SessionLocal", lambda: _Session(rows))
    monkeypatch.setattr("backend.trigram_index.search_index", lambda **k: [])
    monkeypatch.setattr("backend.embed_index.model_disponivel", lambda *a, **k: True)
    monkeypatch.setattr("backend.embed_index.search_semantic",
                        lambda q, top_n=60, fontes=None: [("u1", 0.9), ("u2", 0.85), ("u3", 0.6)])

    def fake_llm(prompt, mode="json", num_predict=1000, **kw):
        # ordem por score de recuperação: u1(900),u2(850),u3(600) -> i=0,1,2
        return {"success": True, "data": [
            {"i": 0, "relevancia": 8, "motivo": "editor/IDE pronto"},
            {"i": 1, "relevancia": 9, "motivo": "framework para construir IDE"},
            {"i": 2, "relevancia": 0, "motivo": "irrelevante"},
        ]}
    monkeypatch.setattr("backend.llm_analyzer._call_llm_with_fallback", fake_llm)

    out = RS.search_repos("criar uma IDE", semantic=True, refine=True)
    assert out["modo"] == "semantico"
    urls = [r["url"] for r in out["results"]]
    assert set(urls) == {"u1", "u2", "u3"}   # blend não descarta
    assert urls[-1] == "u3"                   # ruído (rel 0 + cosseno menor) fica por último
    assert out["results"][0]["motivo"]        # o topo traz o "por que serve" do LLM


# ===================== expansão de query =====================
def test_expand_query_anexa_termos(monkeypatch):
    monkeypatch.setattr("backend.llm_analyzer._call_llm_with_fallback",
                        lambda *a, **k: {"success": True, "text": "editor de código, IDE, VS Code"})
    out = RS._expand_query("criar uma IDE")
    assert out.startswith("criar uma IDE.")
    assert "editor de código" in out


def test_expand_query_fallback_em_falha(monkeypatch):
    monkeypatch.setattr("backend.llm_analyzer._call_llm_with_fallback",
                        lambda *a, **k: {"success": False, "error": "x"})
    assert RS._expand_query("criar uma IDE") == "criar uma IDE"


def test_search_semantico_usa_query_expandida(monkeypatch):
    rows = [_Row(url="u1", nome="VS Code", descricao="editor de código")]
    monkeypatch.setattr("backend.database.SessionLocal", lambda: _Session(rows))
    monkeypatch.setattr("backend.trigram_index.search_index", lambda **k: [])
    monkeypatch.setattr("backend.embed_index.model_disponivel", lambda *a, **k: True)
    captured = {}

    def fake_sem(q, top_n=60, fontes=None):
        captured["q"] = q
        return [("u1", 0.9)]

    monkeypatch.setattr("backend.embed_index.search_semantic", fake_sem)
    monkeypatch.setattr("backend.services.repo_search._expand_query",
                        lambda q: q + ". editor de código, IDE")
    out = RS.search_repos("criar uma IDE", semantic=True, refine=False, expand=True)
    assert "editor de código" in captured["q"]   # buscou com a query EXPANDIDA
    assert out["results"][0]["url"] == "u1"


def test_search_sem_expand_usa_query_crua(monkeypatch):
    rows = [_Row(url="u1", nome="x", descricao="y")]
    monkeypatch.setattr("backend.database.SessionLocal", lambda: _Session(rows))
    monkeypatch.setattr("backend.trigram_index.search_index", lambda **k: [])
    monkeypatch.setattr("backend.embed_index.model_disponivel", lambda *a, **k: True)
    captured = {}
    monkeypatch.setattr("backend.embed_index.search_semantic",
                        lambda q, top_n=60, fontes=None: captured.update(q=q) or [("u1", 0.5)])
    out = RS.search_repos("minha busca", semantic=True, refine=False, expand=False)
    assert captured["q"] == "minha busca"   # sem expand -> query crua
