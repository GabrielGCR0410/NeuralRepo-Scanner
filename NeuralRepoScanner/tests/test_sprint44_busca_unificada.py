"""Busca unificada de repositórios (Sprint 44).

A aba Busca passou a incluir os repos ESCANEADOS (não só os com Engenharia
Reversa) e a marcar o status de cada um. Estes testes cobrem, sem rede/DB real
(SessionLocal e o índice trigram mockados):

  - acha repo escaneado por texto simples (status 'escaneado');
  - status 'reversa' quando há artefatos no banco;
  - match SÓ no conteúdo do Blueprint CRIA o resultado e marca 'reversa';
  - ranking: match no nome > match na descrição;
  - AND multi-termo (todos os termos precisam casar);
  - filtros de fonte e status;
  - modo regex.
"""
from __future__ import annotations

import pytest

from backend.services import repo_search as RS


class _Row:
    """Stand-in de RepositorioAnalisado com defaults para todos os campos usados."""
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


class _Query:
    def __init__(self, rows): self._rows = rows
    def all(self): return self._rows


class _Session:
    def __init__(self, rows): self._rows = rows
    def query(self, _model): return _Query(self._rows)
    def close(self): pass


class _Hit:
    def __init__(self, repo_name, arquivo="Blueprint_Reversa_x.md", linha=10, trecho="trecho"):
        self.repo_name = repo_name
        self.arquivo = arquivo
        self.linha = linha
        self.trecho = trecho


def _patch(monkeypatch, rows, hits=None):
    monkeypatch.setattr("backend.database.SessionLocal", lambda: _Session(rows))
    monkeypatch.setattr("backend.trigram_index.search_index", lambda **kw: list(hits or []))


# =========================================================
def test_acha_repo_escaneado_por_nome(monkeypatch):
    rows = [_Row(url="u1", nome="PDF Parser", descricao="parse pdfs"),
            _Row(url="u2", nome="Outro", descricao="nada a ver")]
    _patch(monkeypatch, rows)
    out = RS.search_repos("pdf")
    assert out["total"] == 1
    r = out["results"][0]
    assert r["nome"] == "PDF Parser"
    assert r["status"] == "escaneado"
    assert out["total_escaneados"] == 1 and out["total_reversa"] == 0


def test_status_reversa_quando_tem_sdd(monkeypatch):
    rows = [_Row(url="u1", nome="Cool Repo", descricao="x", sdd_spec_md="# SDD\nconteúdo")]
    _patch(monkeypatch, rows)
    out = RS.search_repos("cool")
    assert out["results"][0]["status"] == "reversa"
    assert out["total_reversa"] == 1


def test_blueprint_so_conteudo_cria_resultado(monkeypatch):
    # DB não casa "jwt" (nome/descrição não têm), mas o Blueprint sim.
    rows = [_Row(url="u1", nome="aider-desk", descricao="um IDE")]
    hits = [_Hit(repo_name="aider-desk", trecho="usa JWT no login", linha=42)]
    _patch(monkeypatch, rows, hits)
    out = RS.search_repos("jwt")
    assert out["total"] == 1
    r = out["results"][0]
    assert r["status"] == "reversa"
    assert r["blueprint"] and r["blueprint"]["linha"] == 42


def test_blueprint_enriquece_repo_ja_casado(monkeypatch):
    rows = [_Row(url="u1", nome="jwt-lib", descricao="biblioteca jwt")]
    hits = [_Hit(repo_name="jwt-lib", trecho="impl JWT", linha=7)]
    _patch(monkeypatch, rows, hits)
    out = RS.search_repos("jwt")
    r = out["results"][0]
    assert r["status"] == "reversa"
    assert r["blueprint"]["linha"] == 7


def test_ranking_nome_acima_de_descricao(monkeypatch):
    rows = [
        _Row(url="u1", nome="só descrição", descricao="fala de docker aqui"),
        _Row(url="u2", nome="docker tools", descricao="utilitários"),
    ]
    _patch(monkeypatch, rows)
    out = RS.search_repos("docker")
    assert out["total"] == 2
    assert out["results"][0]["nome"] == "docker tools"  # match no nome ranqueia 1º


def test_and_multitermo_exige_todos(monkeypatch):
    rows = [
        _Row(url="u1", nome="pdf parser", descricao="rápido"),       # só "pdf"
        _Row(url="u2", nome="pdf table extractor", descricao="ml"),  # "pdf" + "table"
    ]
    _patch(monkeypatch, rows)
    out = RS.search_repos("pdf table")
    assert out["total"] == 1
    assert out["results"][0]["url"] == "u2"


def test_filtro_fonte(monkeypatch):
    rows = [
        _Row(url="u1", nome="repo alfa", fonte="github"),
        _Row(url="u2", nome="repo alfa hf", fonte="huggingface"),
    ]
    _patch(monkeypatch, rows)
    out = RS.search_repos("alfa", fontes=["huggingface"])
    assert out["total"] == 1 and out["results"][0]["fonte"] == "huggingface"


def test_filtro_status_escaneado(monkeypatch):
    rows = [
        _Row(url="u1", nome="repo x", descricao="comum"),                  # escaneado
        _Row(url="u2", nome="repo x rev", descricao="comum", sdd_spec_md="SDD"),  # reversa
    ]
    _patch(monkeypatch, rows)
    out = RS.search_repos("repo", status="escaneado")
    assert out["total"] == 1 and out["results"][0]["status"] == "escaneado"


def test_modo_regex(monkeypatch):
    rows = [
        _Row(url="u1", nome="auth-service", descricao="usa OAuth2 e JWT"),
        _Row(url="u2", nome="static-site", descricao="html puro"),
    ]
    _patch(monkeypatch, rows)
    out = RS.search_repos(r"JWT|OAuth\d", regex=True)
    assert out["total"] == 1 and out["results"][0]["url"] == "u1"


def test_regex_invalida_levanta_valueerror(monkeypatch):
    _patch(monkeypatch, [])
    with pytest.raises(ValueError):
        RS.search_repos("[abc", regex=True)


def test_query_vazia_retorna_vazio(monkeypatch):
    _patch(monkeypatch, [_Row(url="u1", nome="x")])
    out = RS.search_repos("   ")
    assert out["total"] == 0 and out["results"] == []
