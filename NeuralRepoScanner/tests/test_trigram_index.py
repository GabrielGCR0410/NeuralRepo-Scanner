"""Testes TDD para Sprint 16 — Trigram Index e Busca Cross-Repo.

Cobre: extração de trigramas, literais de regex, build, search com filtros
por fonte, update incremental, stats e endpoints HTTP.
"""
import re
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from backend.trigram_index import (
    _literals_of_regex,
    _trigrams_of,
    build_trigram_index,
    get_index_stats,
    search_index,
    update_index_for_repo,
)


# ---------------------------------------------------------------------
# Helpers compartilhados
# ---------------------------------------------------------------------

def _make_blueprint(sdd_base: Path, repo: str, content: str) -> Path:
    """Cria um Blueprint_Reversa_<repo>.md em sdd_base/repo/."""
    d = sdd_base / repo
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"Blueprint_Reversa_{repo}.md"
    f.write_text(content, encoding="utf-8")
    return f


@pytest.fixture
def sdd_base(tmp_path: Path) -> Path:
    """Cria um diretório _reversa_sdd/ sintético com 3 Blueprints distintos."""
    base = tmp_path / "_reversa_sdd"
    base.mkdir()
    _make_blueprint(base, "repo-auth", """
# Blueprint Reversa — repo-auth

## 5. Arquitetura
Este sistema usa JWT (jsonwebtoken) para autenticação.
A classe UserAuthService faz validação de tokens.

## 7. Endpoints
- POST /login — recebe credenciais e retorna JWT.
- GET /me — valida JWT do header.
""")
    _make_blueprint(base, "repo-payment", """
# Blueprint Reversa — repo-payment

## 5. Arquitetura
Sistema de pagamentos via Stripe. Sem autenticação interna.
Usa PostgreSQL para persistência de transações.
""")
    _make_blueprint(base, "repo-frontend", """
# Blueprint Reversa — repo-frontend

## 5. Arquitetura
SPA em React com integração ao backend via fetch.
Armazena JWT no localStorage após login.
""")
    return base


@pytest.fixture
def index_dir(tmp_path: Path) -> Path:
    return tmp_path / "trigram_index"


# ---------------------------------------------------------------------
# Tests: helpers internos
# ---------------------------------------------------------------------

def test_trigrams_of_extrai_janelas_de_3():
    """`_trigrams_of` extrai todas as janelas de 3 chars de cada token."""
    tgs = _trigrams_of("hello world")
    assert "hel" in tgs
    assert "ell" in tgs
    assert "llo" in tgs
    assert "wor" in tgs
    assert "orl" in tgs
    assert "rld" in tgs


def test_trigrams_of_ignora_tokens_curtos():
    """Tokens com menos de 3 chars não geram trigramas."""
    tgs = _trigrams_of("ab cd ef")
    assert tgs == set()


def test_literals_of_regex_pega_palavras_alfanum_3plus():
    """`_literals_of_regex` extrai apenas literais alfanuméricos 3+.

    `_` separa literais (etapa 2, search#0): o índice só guarda trigramas de
    `[a-z0-9]`, então `jwt_decode` inteiro nunca bateria com o índice.
    """
    lits = _literals_of_regex(r"JWT|jsonwebtoken|jwt_decode")
    assert "JWT" in lits
    assert "jsonwebtoken" in lits
    assert "jwt" in lits and "decode" in lits
    assert "jwt_decode" not in lits


def test_literals_of_regex_descarta_curtos_e_metachars():
    """Tokens com < 3 chars e metacharacters não devem entrar."""
    lits = _literals_of_regex(r"a.*\d+ ok123")
    # "a" e "d" são curtos demais; "ok123" entra
    assert "ok123" in lits
    assert "a" not in lits


# ---------------------------------------------------------------------
# Tests: build + search
# ---------------------------------------------------------------------

def test_build_index_cria_arquivos(sdd_base: Path, index_dir: Path):
    """`build_trigram_index` deve criar index.json e docs.json."""
    stats = build_trigram_index(sdd_base=sdd_base, index_dir=index_dir)
    assert (index_dir / "index.json").exists()
    assert (index_dir / "docs.json").exists()
    assert stats.total_docs == 3
    assert stats.total_trigrams > 0


def test_search_encontra_jwt_em_dois_blueprints(sdd_base: Path, index_dir: Path):
    """Busca por 'JWT' deve achar repo-auth e repo-frontend (mas não repo-payment)."""
    build_trigram_index(sdd_base=sdd_base, index_dir=index_dir)
    hits = search_index(r"JWT", max_results=20, index_dir=index_dir)
    repos = {h.repo_name for h in hits}
    assert "repo-auth" in repos
    assert "repo-frontend" in repos
    assert "repo-payment" not in repos


def test_search_regex_complexa(sdd_base: Path, index_dir: Path):
    """Regex com alternativa: 'JWT|jsonwebtoken' deve casar em repo-auth (que tem ambos)."""
    build_trigram_index(sdd_base=sdd_base, index_dir=index_dir)
    hits = search_index(r"JWT|jsonwebtoken", max_results=20, index_dir=index_dir)
    repos = {h.repo_name for h in hits}
    assert "repo-auth" in repos


def test_search_sem_match_retorna_vazio(sdd_base: Path, index_dir: Path):
    """Pattern que não existe em nenhum doc deve retornar lista vazia."""
    build_trigram_index(sdd_base=sdd_base, index_dir=index_dir)
    hits = search_index(r"INEXISTENTE_TOKEN_XYZ_999", index_dir=index_dir)
    assert hits == []


def test_search_filtra_por_fonte(sdd_base: Path, index_dir: Path):
    """Filtro `fontes=['github']` deve restringir aos blueprints cuja fonte bate."""
    # Mocka _fonte_por_repo: repo-auth=github, payment=huggingface, frontend=local
    fontes_map = {"repo-auth": "github", "repo-payment": "huggingface", "repo-frontend": "local"}
    with patch("backend.trigram_index._fonte_por_repo",
               side_effect=lambda nome: fontes_map.get(nome, "unknown")):
        build_trigram_index(sdd_base=sdd_base, index_dir=index_dir)
        hits_gh = search_index(r"JWT", fontes=["github"], index_dir=index_dir)
        hits_local = search_index(r"JWT", fontes=["local"], index_dir=index_dir)
        repos_gh = {h.repo_name for h in hits_gh}
        repos_local = {h.repo_name for h in hits_local}
        assert "repo-auth" in repos_gh
        assert "repo-frontend" not in repos_gh
        assert "repo-frontend" in repos_local


def test_search_regex_invalida_levanta(sdd_base: Path, index_dir: Path):
    """Regex sintaticamente inválida deve levantar re.error."""
    build_trigram_index(sdd_base=sdd_base, index_dir=index_dir)
    with pytest.raises(re.error):
        search_index(r"[unclosed", index_dir=index_dir)


def test_search_retorna_linha_e_trecho(sdd_base: Path, index_dir: Path):
    """Cada hit deve ter `linha` (>0) e `trecho` (não-vazio)."""
    build_trigram_index(sdd_base=sdd_base, index_dir=index_dir)
    hits = search_index(r"JWT", index_dir=index_dir)
    assert len(hits) > 0
    for h in hits:
        assert h.linha > 0
        assert h.trecho
        assert h.fonte


def test_search_respeita_max_results(sdd_base: Path, index_dir: Path):
    """`max_results=1` deve limitar a resposta a 1 hit."""
    build_trigram_index(sdd_base=sdd_base, index_dir=index_dir)
    hits = search_index(r"Arquitetura", max_results=1, index_dir=index_dir)
    assert len(hits) == 1


# ---------------------------------------------------------------------
# Tests: update incremental e stats
# ---------------------------------------------------------------------

def test_update_incremental_adiciona_novo_repo(sdd_base: Path, index_dir: Path):
    """Após build inicial, novo Blueprint indexado via update_index_for_repo é pesquisável."""
    build_trigram_index(sdd_base=sdd_base, index_dir=index_dir)
    _make_blueprint(sdd_base, "repo-novo", "Sistema usa GraphQL e Apollo Client.")
    n_tgs = update_index_for_repo("repo-novo", sdd_base=sdd_base, index_dir=index_dir)
    assert n_tgs > 0
    hits = search_index(r"GraphQL", index_dir=index_dir)
    assert any(h.repo_name == "repo-novo" for h in hits)


def test_update_remove_repo_sem_blueprint(sdd_base: Path, index_dir: Path):
    """Se o Blueprint do repo for removido e update for chamado, ele some do índice."""
    build_trigram_index(sdd_base=sdd_base, index_dir=index_dir)
    # Remove o blueprint de repo-auth
    bp = sdd_base / "repo-auth" / "Blueprint_Reversa_repo-auth.md"
    bp.unlink()
    update_index_for_repo("repo-auth", sdd_base=sdd_base, index_dir=index_dir)
    hits = search_index(r"jsonwebtoken", index_dir=index_dir)
    repos = {h.repo_name for h in hits}
    assert "repo-auth" not in repos


def test_stats_reporta_contagem_correta(sdd_base: Path, index_dir: Path):
    """`get_index_stats` retorna total_docs, total_trigrams, tamanho dos arquivos."""
    build_trigram_index(sdd_base=sdd_base, index_dir=index_dir)
    stats = get_index_stats(index_dir=index_dir)
    assert stats.total_docs == 3
    assert stats.total_trigrams > 100
    assert stats.index_size_bytes > 0
    assert stats.docs_size_bytes > 0
    assert stats.last_rebuild_iso is not None


# ---------------------------------------------------------------------
# Tests: endpoints HTTP
# ---------------------------------------------------------------------

def test_endpoint_cross_repo_400_quando_regex_vazia():
    from backend.app import app
    client = TestClient(app)
    res = client.post("/api/search/cross_repo", json={"regex": "  "})
    assert res.status_code == 400


def test_endpoint_cross_repo_400_quando_regex_invalida(sdd_base: Path, index_dir: Path, monkeypatch):
    """Regex sintaticamente inválida via endpoint deve retornar 400."""
    build_trigram_index(sdd_base=sdd_base, index_dir=index_dir)
    monkeypatch.setattr("backend.trigram_index._DEFAULT_INDEX_DIR", index_dir)
    from backend.app import app
    client = TestClient(app)
    res = client.post("/api/search/cross_repo", json={"regex": "[unclosed"})
    assert res.status_code == 400


def test_endpoint_cross_repo_retorna_hits(sdd_base: Path, index_dir: Path, monkeypatch):
    """Endpoint deve retornar lista de hits + elapsed_ms."""
    build_trigram_index(sdd_base=sdd_base, index_dir=index_dir)
    monkeypatch.setattr("backend.trigram_index._DEFAULT_INDEX_DIR", index_dir)
    from backend.app import app
    client = TestClient(app)
    res = client.post("/api/search/cross_repo", json={"regex": "JWT"})
    assert res.status_code == 200
    body = res.json()
    assert "hits" in body
    assert "elapsed_ms" in body
    assert body["total"] == len(body["hits"])
    repos = {h["repo_name"] for h in body["hits"]}
    assert "repo-auth" in repos


def test_endpoint_index_stats_retorna_estrutura():
    from backend.app import app
    client = TestClient(app)
    res = client.get("/api/search/index_stats")
    assert res.status_code == 200
    body = res.json()
    # Pelo menos os campos canônicos devem existir
    for k in ("total_docs", "total_trigrams", "index_size_bytes", "docs_size_bytes"):
        assert k in body
