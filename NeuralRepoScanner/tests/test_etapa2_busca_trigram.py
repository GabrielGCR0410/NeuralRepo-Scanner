"""Etapa 2 — search#0: o pré-filtro trigram NUNCA pode gerar falso-negativo.

O índice guarda trigramas de tokens `[a-z0-9]+`, mas os literais do padrão eram
extraídos por uma varredura textual `[A-Za-z0-9_]{3,}`. Resultado:
  * `_` colava no literal (`API_KEY`, `__init__`, `node_modules`) e gerava
    trigramas (`i_k`) que NUNCA existem no índice → zero candidatos;
  * escapes grudavam no literal (`\\bJWT\\b` → `bJWT`, `\\sFastAPI` →
    `sFastAPI`, `\\x41PI` → `x41PI`);
  * conteúdo de classe virava literal obrigatório (`[TtJj]WT` → `TtJj`).

A referência de verdade aqui é a busca BRUTA: rodar a mesma regex (mesmo motor)
em todos os documentos. O índice só pode podar documentos que não casariam.
"""
from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from hypothesis import given, settings, strategies as st

from backend import trigram_index as ti


def _make_blueprint(sdd_base: Path, repo: str, content: str) -> Path:
    d = sdd_base / repo
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"Blueprint_Reversa_{repo}.md"
    f.write_text(content, encoding="utf-8")
    return f


_DOCS = {
    "repo-auth": (
        "# Blueprint Reversa — repo-auth\n\n"
        "## 5. Arquitetura\n"
        "Este sistema usa JWT para autenticação (auth) de usuários.\n"
        "A chave API_KEY é lida do ambiente; o pacote tem __init__.py e node_modules/.\n"
        " FastAPI expõe a API REST.\n"
        "Erro 7 no episode 42.\n"
    ),
    "repo-pagamento": (
        "# Blueprint Reversa — repo-pagamento\n\n"
        "Sistema de pagamentos via Stripe. Usa PostgreSQL.\n"
        "Nenhum token de sessão aqui.\n"
    ),
    "repo-docs": (
        "# Blueprint Reversa — repo-docs\n\n"
        "Documentação: ver a seção api_key_rotation e o módulo auth_utils.\n"
        "Classe HttpClient do pacote http_client.\n"
    ),
}

# Padrões "espinhosos": escapes, `_`, classes, grupos, POSIX (motor `regex`).
_PADROES = [
    r"\bJWT\b", r"\bauth\b", r"\bAPI\b", r"\sFastAPI", r"API_KEY", r"__init__",
    r"node_modules", r"\x41PI", r"\101PI", r"[TtJj]WT", r"\Bode", r"(JW)T",
    re.escape("__init__.py"), re.escape("API_KEY"), r"API\_KEY", r"auth_utils",
    r"\bhttp_client\b", r"[a[:digit:]abc]", r"[A]PI", r"\d\d", r"JWT",
]


@pytest.fixture
def corpus(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(ti, "_fonte_por_repo", lambda _nome: "github")
    sdd = tmp_path / "sdd"
    for repo, texto in _DOCS.items():
        _make_blueprint(sdd, repo, texto)
    idx = tmp_path / "idx"
    ti.build_trigram_index(sdd_base=sdd, index_dir=idx)
    return sdd, idx


def _bruto(sdd: Path, pattern: str) -> Counter:
    """Busca bruta: a MESMA regex (mesmo motor do search_index) em todos os docs.

    Etapa 4 (search#15): o rascunho parqueado `.candidate.md` não é documento (não é
    indexado) — fica fora também da busca bruta."""
    rx, _ = ti._compile_timeoutable(pattern)
    achados: Counter = Counter()
    for bp in sorted(sdd.glob("*/Blueprint_Reversa_*.md")):
        if bp.name.endswith(".candidate.md"):
            continue
        texto = bp.read_text(encoding="utf-8", errors="ignore")
        for m in rx.finditer(texto):
            achados[(bp.parent.name, texto.count("\n", 0, m.start()) + 1)] += 1
    return achados


def _pelo_indice(idx: Path, pattern: str) -> Counter:
    hits = ti.search_index(pattern, max_results=10**6, index_dir=idx)
    return Counter((h.repo_name, h.linha) for h in hits)


# ---------------------------------------------------------------------
# Índice x busca bruta
# ---------------------------------------------------------------------

@pytest.mark.parametrize("pattern", _PADROES)
def test_indice_igual_a_busca_bruta(corpus, pattern):
    sdd, idx = corpus
    esperado = _bruto(sdd, pattern)
    assert esperado, f"caso de teste inútil: {pattern!r} não casa em nenhum doc"
    assert _pelo_indice(idx, pattern) == esperado


def test_prefiltro_continua_podando_com_escapes_e_underscore(corpus, monkeypatch):
    """A correção não pode virar full scan: `\\bJWT\\b` e `API_KEY` ainda podam."""
    _sdd, idx = corpus
    lidos: list[str] = []
    original = ti._resolver_caminho_doc

    def _espiao(meta, sdd_base):
        lidos.append(meta.get("repo_name"))
        return original(meta, sdd_base)

    monkeypatch.setattr(ti, "_resolver_caminho_doc", _espiao)

    ti.search_index(r"\bJWT\b", index_dir=idx)
    assert lidos == ["repo-auth"]

    lidos.clear()
    ti.search_index("API_KEY", index_dir=idx)
    assert "repo-pagamento" not in lidos  # sem 'api'/'key' → podado
    assert "repo-auth" in lidos


def test_blueprint_truncado_no_indice_continua_candidato(tmp_path, monkeypatch):
    """Blueprint > _MAX_FILE_BYTES é indexado truncado; a cauda não pode sumir."""
    monkeypatch.setattr(ti, "_fonte_por_repo", lambda _nome: "github")
    monkeypatch.setattr(ti, "_MAX_FILE_BYTES", 200)
    sdd = tmp_path / "sdd"
    _make_blueprint(sdd, "repo-grande", "linha comum de texto\n" * 40 + "ZEBRAFINAL aqui\n")
    idx = tmp_path / "idx"
    ti.build_trigram_index(sdd_base=sdd, index_dir=idx)
    hits = ti.search_index("ZEBRAFINAL", index_dir=idx)
    assert [h.repo_name for h in hits] == ["repo-grande"]


# ---------------------------------------------------------------------
# _literals_of_regex: literais vêm da árvore do parser, não do texto cru
# ---------------------------------------------------------------------

@pytest.mark.parametrize("pattern,esperado", [
    (r"\bJWT\b", ["JWT"]),
    (r"\sFastAPI", ["FastAPI"]),
    (r"\x41PI", ["API"]),
    (r"\101PI", ["API"]),
    ("API_KEY", ["API", "KEY"]),
    ("__init__", ["init"]),
    ("node_modules", ["node", "modules"]),
    ("[TtJj]WT", []),
    (r"\Bode", ["ode"]),
    ("(JW)T", ["JWT"]),
    ("[A]PI", ["API"]),
    ("(?i)jwt", []),                 # IGNORECASE: ſ/ı/İ casam s/i e o índice não normaliza
    ("(?i:jwt)x", []),
    ("[a[:digit:]abc]", []),         # classe POSIX: o motor `regex` lê diferente do `re`
    ("JWT{e<=1}", []),               # `regex`: busca aproximada (fuzzy)
    ("[unclosed", []),               # inválido → sem literais (full scan)
])
def test_literals_of_regex_pela_arvore(pattern, esperado):
    assert ti._literals_of_regex(pattern) == esperado


# ---------------------------------------------------------------------
# Blueprints reais de amostra (`_reversa_sdd/` da instalação), se presentes
# ---------------------------------------------------------------------

def _sdd_real() -> Path:
    from backend.config import APP_ROOT
    return Path(APP_ROOT) / "_reversa_sdd"


@pytest.mark.skipif(not any(_sdd_real().glob("*/Blueprint_Reversa_*.md")),
                    reason="sem Blueprints reais de amostra nesta instalação")
def test_blueprints_reais_sem_falso_negativo(tmp_path, monkeypatch):
    """Índice (tmp) sobre os Blueprints reais = busca bruta, para padrões reais.

    Mede ausência de falso-negativo, não tempo: `[a[:digit:]abc]` rende centenas de
    milhares de hits com max_results=10**6 e, sob carga, estourava o prazo anti-ReDoS
    por requisição (REGEX_PRAZO_TOTAL_S, search#4) — o prazo fica folgado aqui."""
    monkeypatch.setattr(ti, "REGEX_PRAZO_TOTAL_S", 600.0)
    monkeypatch.setattr(ti, "_fonte_por_repo", lambda _nome: "github")
    sdd = _sdd_real()
    idx = tmp_path / "idx_real"
    ti.build_trigram_index(sdd_base=sdd, index_dir=idx)
    padroes = _PADROES + [r"\bauth\b", r"\bAPI\b", r"README\.md", r"\.py\b",
                          re.escape("claude-code"), re.escape("Next.js"), r"(?i)fastapi"]
    divergentes = {}
    for p in padroes:
        esperado, obtido = _bruto(sdd, p), _pelo_indice(idx, p)
        if obtido != esperado:
            divergentes[p] = (sum(obtido.values()), sum(esperado.values()))
    assert not divergentes, f"falso-negativo (índice, bruto): {divergentes}"


# ---------------------------------------------------------------------
# Propriedade: para padrões montados com peças "espinhosas", índice == bruto
# ---------------------------------------------------------------------

_PECAS = ["JWT", "API", "KEY", "auth", "init", "node", "modules", "FastAPI", "ode",
          "_", "__", " ", "-", ".", r"\.", r"\b", r"\B", r"\s", r"\S", r"\w", r"\d",
          r"\x41", r"\x5f", r"\101", "[TtJj]", "[_]", "[A]", "[a-z]", "[^x]",
          "[[:alpha:]]", "[a[:digit:]b]", "(", ")", "(JW)", "(?:PI)"]


@pytest.fixture(scope="module")
def corpus_modulo(tmp_path_factory):
    sdd = tmp_path_factory.mktemp("sdd_prop")
    for repo, texto in _DOCS.items():
        _make_blueprint(sdd, repo, texto)
    idx = tmp_path_factory.mktemp("idx_prop")
    original = ti._fonte_por_repo
    ti._fonte_por_repo = lambda _nome: "github"
    try:
        ti.build_trigram_index(sdd_base=sdd, index_dir=idx)
    finally:
        ti._fonte_por_repo = original
    return sdd, idx


@settings(max_examples=150, deadline=None)
@given(pecas=st.lists(st.sampled_from(_PECAS), min_size=1, max_size=6))
def test_propriedade_indice_nunca_perde_match(corpus_modulo, pecas):
    sdd, idx = corpus_modulo
    pattern = "".join(pecas)
    try:
        ti._compile_timeoutable(pattern)
    except re.error:
        return  # peças formaram regex inválida (ex.: parêntese solto)
    assert _pelo_indice(idx, pattern) == _bruto(sdd, pattern)


# ---------------------------------------------------------------------
# Pelos endpoints (o que a UI e o /cross_repo realmente chamam)
# ---------------------------------------------------------------------

def test_endpoint_cross_repo_acha_regex_com_escape(corpus, monkeypatch):
    _sdd, idx = corpus
    monkeypatch.setattr(ti, "_DEFAULT_INDEX_DIR", idx)
    from backend.app import app
    res = TestClient(app).post("/api/search/cross_repo", json={"regex": r"\bJWT\b"})
    assert res.status_code == 200
    body = res.json()
    assert body["total"] == 1
    assert body["hits"][0]["repo_name"] == "repo-auth"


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


@pytest.mark.parametrize("query", ["API_KEY", "__init__", "node_modules"])
def test_endpoint_repos_texto_acha_identificador_no_blueprint(corpus, monkeypatch, query):
    """Corpo que a UI manda (modo texto): o trecho do Blueprint tem de aparecer."""
    _sdd, idx = corpus
    monkeypatch.setattr(ti, "_DEFAULT_INDEX_DIR", idx)
    rows = [_Row(url="https://github.com/x/repo-auth", nome="repo-auth", descricao="login"),
            _Row(url="https://github.com/x/repo-pagamento", nome="repo-pagamento",
                 descricao="pagamentos")]
    monkeypatch.setattr("backend.database.SessionLocal", lambda: _Session(rows))
    monkeypatch.setattr("backend.embed_index.model_disponivel", lambda *a, **k: False)
    monkeypatch.setattr("backend.llm_analyzer._call_llm_with_fallback",
                        lambda *a, **k: {"success": False, "error": "mock"})
    from backend.app import app
    res = TestClient(app).post("/api/search/repos", json={
        "query": query, "max_results": 50,
        "fontes": ["github", "huggingface", "local"], "status": None, "regex": False,
    })
    assert res.status_code == 200
    body = res.json()
    com_bp = {r["nome"]: r for r in body["results"] if r.get("blueprint")}
    assert com_bp["repo-auth"]["status"] == "reversa"
    # Etapa 3 (search#7/#10): no modo texto 'api_key_rotation' (repo-docs) também
    # casa 'API_KEY' (sem caixa) e, sem linha no banco, o Blueprint vira resultado
    # próprio. Nunca o trecho de um Blueprint anexado a OUTRO repo:
    assert all(r["blueprint"]["arquivo"] == f"Blueprint_Reversa_{nome}.md" for nome, r in com_bp.items())
