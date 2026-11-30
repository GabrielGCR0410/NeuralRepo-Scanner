"""Testes TDD para routers/history.py e routers/skills.py (Sprint 24, Lote E1).

Cobre os 8 endpoints CRUD desses routers sem depender de LLM, GitHub ou Ollama.
"""
from __future__ import annotations

import datetime

import pytest
from fastapi.testclient import TestClient


# ---------------------------------------------------------------------
# Fixture compartilhada
# ---------------------------------------------------------------------

@pytest.fixture
def client():
    from backend.app import app
    return TestClient(app)


@pytest.fixture
def db_isolado(monkeypatch, tmp_path):
    """Cria um SQLite temporário e re-aponta SessionLocal para ele.

    Cada teste fica isolado do banco real — não mexe em `repos.db`.
    """
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from backend import database as db_module

    test_db_path = tmp_path / "test_repos.db"
    test_engine = create_engine(
        f"sqlite:///{test_db_path}",
        connect_args={"check_same_thread": False},
    )
    TestSession = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)

    # Cria tabelas do schema no banco temporário
    db_module.Base.metadata.create_all(bind=test_engine)

    # Aponta SessionLocal e get_db do módulo database para o engine de teste
    monkeypatch.setattr(db_module, "SessionLocal", TestSession)
    monkeypatch.setattr(db_module, "engine", test_engine)

    def get_db_test():
        d = TestSession()
        try:
            yield d
        finally:
            d.close()

    monkeypatch.setattr(db_module, "get_db", get_db_test)

    # Sobrescreve dependency override no FastAPI
    from backend.app import app
    app.dependency_overrides[db_module.get_db] = get_db_test

    yield TestSession

    app.dependency_overrides.clear()


# ---------------------------------------------------------------------
# routers/history.py
# ---------------------------------------------------------------------

def test_history_vazio(client, db_isolado):
    """GET /api/history em banco vazio retorna lista vazia."""
    r = client.get("/api/history")
    assert r.status_code == 200
    assert r.json() == []


def test_history_listagem_apos_insert(client, db_isolado):
    """Insere um repo no banco e confirma que aparece em GET /api/history."""
    from backend.database import RepositorioAnalisado
    db = db_isolado()
    db.add(RepositorioAnalisado(
        url="https://github.com/foo/bar",
        nome="bar",
        descricao="Repo de teste",
        seguro="Sim",
        nivel_risco="Baixo",
        fonte="github",
    ))
    db.commit()
    db.close()

    r = client.get("/api/history")
    assert r.status_code == 200
    items = r.json()
    assert len(items) == 1
    assert items[0]["nome"] == "bar"
    assert items[0]["fonte"] == "github"
    # Campos canônicos exigidos pelo frontend
    for k in ("id", "url", "nome", "descricao", "seguro", "nivel_risco",
              "c4_mermaid_diagram", "reversa_status"):
        assert k in items[0]


def test_history_pagination_envelope(client, db_isolado):
    """Sprint 24 (Lote D1): com ?limit=10&offset=0 retorna envelope {total, limit, offset, items}."""
    from backend.database import RepositorioAnalisado
    db = db_isolado()
    for i in range(15):
        db.add(RepositorioAnalisado(url=f"https://github.com/x/r{i:02d}", nome=f"r{i:02d}", fonte="github"))
    db.commit()
    db.close()

    r = client.get("/api/history?limit=10&offset=0")
    assert r.status_code == 200
    body = r.json()
    assert isinstance(body, dict)
    assert body["total"] == 15
    assert body["limit"] == 10
    assert body["offset"] == 0
    assert len(body["items"]) == 10


def test_history_sem_paginacao_retorna_lista_pura(client, db_isolado):
    """Retrocompat: sem query params, devolve lista pura (sem envelope)."""
    from backend.database import RepositorioAnalisado
    db = db_isolado()
    db.add(RepositorioAnalisado(url="https://github.com/x/y", nome="y", fonte="github"))
    db.commit()
    db.close()

    r = client.get("/api/history")
    body = r.json()
    assert isinstance(body, list)
    assert len(body) == 1


def test_history_delete_inexistente_404(client, db_isolado):
    """DELETE /api/history/999 em banco vazio retorna 404."""
    r = client.delete("/api/history/999")
    assert r.status_code == 404


def test_history_delete_real(client, db_isolado):
    """DELETE com ID válido remove o registro."""
    from backend.database import RepositorioAnalisado
    db = db_isolado()
    repo = RepositorioAnalisado(url="https://github.com/x/y", nome="y", fonte="github")
    db.add(repo)
    db.commit()
    repo_id = repo.id
    db.close()

    r = client.delete(f"/api/history/{repo_id}")
    assert r.status_code == 200

    r2 = client.get("/api/history")
    assert len(r2.json()) == 0


def test_history_stats_estrutura(client, db_isolado):
    """GET /api/history/stats retorna a estrutura canônica."""
    r = client.get("/api/history/stats")
    assert r.status_code == 200
    body = r.json()
    for k in ("total_repositorios", "com_reversa", "sem_reversa_pendentes",
              "por_fonte", "total_skills"):
        assert k in body
    assert "github" in body["por_fonte"]
    assert "huggingface" in body["por_fonte"]


def test_history_cleanup_dry_run(client, db_isolado):
    """POST /api/history/cleanup sem delete só lista — não remove."""
    from backend.database import RepositorioAnalisado
    db = db_isolado()
    db.add(RepositorioAnalisado(url="", nome="vazio", fonte="github"))
    db.add(RepositorioAnalisado(url="https://github.com/x/y", nome="y", fonte="github"))
    db.commit()
    db.close()

    r = client.post("/api/history/cleanup", json={"delete": False})
    assert r.status_code == 200
    body = r.json()
    assert body["delete_aplicado"] is False
    assert body["removidos"] == 0
    # O repo com url vazia deve ser detectado como suspeita
    assert body["total_suspeitas"] >= 1


def test_history_cleanup_delete_true(client, db_isolado):
    """POST com `delete: true` remove suspeitas e retorna contagem."""
    from backend.database import RepositorioAnalisado
    db = db_isolado()
    db.add(RepositorioAnalisado(url="", nome="vazio", fonte="github"))
    db.add(RepositorioAnalisado(url="https://github.com/x/y", nome="y", fonte="github"))
    db.commit()
    db.close()

    r = client.post("/api/history/cleanup", json={"delete": True})
    assert r.status_code == 200
    body = r.json()
    assert body["delete_aplicado"] is True
    assert body["removidos"] >= 1


# ---------------------------------------------------------------------
# routers/skills.py
# ---------------------------------------------------------------------

def test_skills_history_vazio(client, db_isolado):
    """GET /api/skills/history em banco vazio retorna lista vazia."""
    r = client.get("/api/skills/history")
    assert r.status_code == 200
    assert r.json() == []


def test_skills_history_com_registros(client, db_isolado):
    """Insere skills e confirma que aparecem."""
    from backend.database import SkillAnalisada
    db = db_isolado()
    db.add(SkillAnalisada(
        caminho="D:/Projetos/foo/SKILL.md",
        nome="foo-skill",
        projeto="foo",
        descricao="skill teste",
        seguro="Sim",
        nivel_risco="Baixo",
    ))
    db.commit()
    db.close()

    r = client.get("/api/skills/history")
    assert r.status_code == 200
    items = r.json()
    assert len(items) == 1
    assert items[0]["nome"] == "foo-skill"
    assert items[0]["projeto"] == "foo"


def test_skills_delete_inexistente_404(client, db_isolado):
    """DELETE /api/skills/999 em banco vazio retorna 404."""
    r = client.delete("/api/skills/999")
    assert r.status_code == 404


def test_skills_delete_real(client, db_isolado):
    """DELETE com ID válido remove a skill."""
    from backend.database import SkillAnalisada
    db = db_isolado()
    skill = SkillAnalisada(
        caminho="D:/Projetos/foo/SKILL.md",
        nome="foo",
        projeto="foo",
    )
    db.add(skill)
    db.commit()
    skill_id = skill.id
    db.close()

    r = client.delete(f"/api/skills/{skill_id}")
    assert r.status_code == 200

    r2 = client.get("/api/skills/history")
    assert len(r2.json()) == 0


# ---------------------------------------------------------------------
# routers/analyze.py — endpoints síncronos sem LLM
# ---------------------------------------------------------------------

def test_analyze_aceita_with_reversa_false_default(client):
    """POST /api/analyze sem with_reversa retorna with_reversa=False."""
    r = client.post("/api/analyze", json={"url": "https://github.com/test/repo"})
    assert r.status_code == 200
    body = r.json()
    assert "task_id" in body
    assert body.get("with_reversa") is False


def test_analyze_aceita_with_reversa_true(client):
    """POST /api/analyze com with_reversa=true propaga o flag."""
    r = client.post("/api/analyze", json={
        "url": "https://github.com/test/repo",
        "with_reversa": True,
    })
    assert r.status_code == 200
    assert r.json().get("with_reversa") is True


def test_status_404_quando_inexistente(client):
    """GET /api/status/<uuid-fake> retorna 404."""
    r = client.get("/api/status/uuid-totalmente-inexistente-xyz-999")
    assert r.status_code == 404
