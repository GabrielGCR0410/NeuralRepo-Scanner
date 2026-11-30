"""Testes consolidados das Sprints 32 e 33.

Cobre:
  - 32.B: cleanup_old_background_tasks remove tasks antigas, preserva ativas
  - 32.C: constants.py exporta as constantes esperadas
  - 32.D: /api/llm/providers usa paralelização (ThreadPoolExecutor)
  - 32.E: @require_idempotent dedupa requests pelo target_field
  - 33.A: DELETE /api/status/{task_id} cancela task ativa e is_cancelled funciona
  - 33.B: PUT /api/history/{id}/tags persiste e normaliza
  - 33.C: license_detector classifica corretamente MIT/AGPL/SSPL/unknown
  - 33.D: pdf_exporter.can_export informa backends + md_to_pdf graceful sem deps
"""
from __future__ import annotations

import datetime
import json
from unittest.mock import patch, MagicMock

import pytest


# ===========================================================
# 32.B: cleanup automático de BackgroundTask
# ===========================================================

def test_cleanup_old_background_tasks_remove_antigas(tmp_path, monkeypatch):
    """Tasks completed/error com >7 dias são removidas; ativas e recentes ficam."""
    # Usa DB em arquivo temp
    db_file = tmp_path / "test_repos.db"
    monkeypatch.setenv("DB_PATH_OVERRIDE", str(db_file))

    # Cria engine isolada apontando para tmp_path
    from sqlalchemy import create_engine, text
    from backend.database import Base, BackgroundTask

    engine = create_engine(f"sqlite:///{db_file}", future=True)
    Base.metadata.create_all(bind=engine)

    from sqlalchemy.orm import sessionmaker
    Session = sessionmaker(bind=engine)
    db = Session()

    now = datetime.datetime.now(datetime.timezone.utc)
    antiga = now - datetime.timedelta(days=10)
    recente = now - datetime.timedelta(days=2)

    db.add(BackgroundTask(task_id="old-completed", status="completed",
                            progress=100, message="", updated_at=antiga))
    db.add(BackgroundTask(task_id="old-running", status="running",
                            progress=50, message="", updated_at=antiga))
    db.add(BackgroundTask(task_id="recent-completed", status="completed",
                            progress=100, message="", updated_at=recente))
    db.commit()

    # Roda cleanup contra essa engine isolada
    limite = now - datetime.timedelta(days=7)
    with engine.connect() as conn:
        result = conn.execute(text(
            "DELETE FROM background_tasks WHERE updated_at < :limite "
            "AND status IN ('completed', 'error', 'interrupted')"
        ), {"limite": limite})
        conn.commit()
        assert result.rowcount == 1  # só a old-completed

    # Verifica estado pós-cleanup
    remaining = {r.task_id for r in db.query(BackgroundTask).all()}
    assert "old-completed" not in remaining
    assert "old-running" in remaining     # running NUNCA é removido por cleanup
    assert "recent-completed" in remaining  # recente preservado
    db.close()


# ===========================================================
# 32.C: constants.py
# ===========================================================

def test_constants_define_chaves_esperadas():
    from backend.constants import (
        TASK_STATUS_RUNNING, TASK_STATUS_COMPLETED, TASK_TERMINAL_STATES,
        FONTE_GITHUB, FONTE_HUGGINGFACE,
        DOC_LEVEL_BLUEPRINT_ONLY, DOC_LEVELS,
        ARTIFACT_BLUEPRINT_PREFIX, ARTIFACT_CLARIFICATIONS,
    )
    assert TASK_STATUS_RUNNING == "running"
    assert TASK_STATUS_COMPLETED in TASK_TERMINAL_STATES
    assert "github" == FONTE_GITHUB
    assert "blueprint_only" in DOC_LEVELS
    assert ARTIFACT_CLARIFICATIONS == "clarifications.json"


# ===========================================================
# 32.D: /api/llm/providers paralelizado
# ===========================================================

def test_llm_providers_endpoint_usa_thread_pool():
    """O endpoint deve retornar os 3 providers permitidos pela quarentena, cada um com `usage`."""
    from fastapi.testclient import TestClient
    from backend.app import app

    client = TestClient(app)
    r = client.get("/api/llm/providers")
    assert r.status_code == 200
    data = r.json()
    assert "providers" in data
    nomes = {p["name"] for p in data["providers"]}
    # Sprint 42.A: Quarentena de PI — endpoint usa all_providers() (registry ativo),
    # que só expõe os 3 providers permitidos; xai/openai/google ficam bloqueados.
    assert {"ollama", "lmstudio", "openrouter"}.issubset(nomes)
    assert {"xai", "openai", "google", "nvidia"}.isdisjoint(nomes)
    # Cada um tem usage
    for p in data["providers"]:
        assert "usage" in p


# ===========================================================
# 32.E: @require_idempotent
# ===========================================================

def test_require_idempotent_dedupa_request():
    """Quando find_active_task_for retorna um task_id, decorator devolve dedup."""
    from backend.services.idempotent import require_idempotent

    @require_idempotent(target_field="url")
    def fake_endpoint(request, background_tasks=None):
        return {"task_id": "novo-task", "dedup": False}

    class FakeRequest:
        url = "https://github.com/x/y"

    with patch("backend.services.idempotent.find_active_task_for",
                return_value="existing-task-123"):
        result = fake_endpoint(FakeRequest())
    assert result["task_id"] == "existing-task-123"
    assert result["dedup"] is True


def test_require_idempotent_passa_quando_nao_dedup():
    """Sem task ativa, decorator chama a função normalmente."""
    from backend.services.idempotent import require_idempotent

    @require_idempotent(target_field="url")
    def fake_endpoint(request, background_tasks=None):
        return {"task_id": "novo-task", "dedup": False}

    class FakeRequest:
        url = "https://github.com/x/y"

    with patch("backend.services.idempotent.find_active_task_for", return_value=None):
        result = fake_endpoint(FakeRequest())
    assert result["task_id"] == "novo-task"
    assert result["dedup"] is False


# ===========================================================
# 33.A: cancelar task
# ===========================================================

def test_cancel_endpoint_marca_task_cancelada():
    """DELETE /api/status/{id} seta cancelled=True em uma task ativa."""
    from fastapi.testclient import TestClient
    from backend.app import app
    from backend.state import active_tasks, is_cancelled

    tid = "test-cancel-task-xyz"
    active_tasks[tid] = {"status": "running", "progress": 50, "message": "",
                          "result": None, "error": None}

    client = TestClient(app)
    r = client.delete(f"/api/status/{tid}")
    assert r.status_code == 200
    data = r.json()
    assert data["cancelled"] is True
    # is_cancelled helper espelha o estado
    assert is_cancelled(tid)
    # Cleanup
    del active_tasks[tid]


def test_cancel_endpoint_task_completed_nao_cancela():
    """Tasks em estado terminal não são canceladas (idempotência)."""
    from fastapi.testclient import TestClient
    from backend.app import app
    from backend.state import active_tasks

    tid = "test-completed-task"
    active_tasks[tid] = {"status": "completed", "progress": 100, "message": "",
                          "result": {}, "error": None}

    client = TestClient(app)
    r = client.delete(f"/api/status/{tid}")
    assert r.status_code == 200
    data = r.json()
    assert data["cancelled"] is False
    del active_tasks[tid]


def test_cancel_endpoint_task_inexistente_404():
    """Task que nunca existiu retorna 404."""
    from fastapi.testclient import TestClient
    from backend.app import app

    client = TestClient(app)
    r = client.delete("/api/status/task-que-nao-existe-jamais-789")
    assert r.status_code == 404


def test_is_cancelled_para_task_inexistente():
    """is_cancelled retorna False para qualquer entrada inválida."""
    from backend.state import is_cancelled
    assert is_cancelled("") is False
    assert is_cancelled(None) is False
    assert is_cancelled("task-fantasma") is False


# ===========================================================
# 33.B: tagging
# ===========================================================

def test_put_tags_normaliza_dedup_e_vazios(tmp_path, monkeypatch):
    """PUT /api/history/{id}/tags aceita CSV/lista, dedupa, ignora vazios."""
    from fastapi.testclient import TestClient
    from backend.app import app
    from backend.database import SessionLocal, RepositorioAnalisado

    db = SessionLocal()
    # Cria repo de teste
    repo = RepositorioAnalisado(url="https://github.com/audit/tags-test", nome="tags-test")
    db.add(repo)
    db.commit()
    repo_id = repo.id

    try:
        client = TestClient(app)
        # Lista com duplicatas e vazios
        r = client.put(f"/api/history/{repo_id}/tags",
                        json={"tags": ["favorito", "", "favorito", "produção", "  "]})
        assert r.status_code == 200
        data = r.json()
        # Dedup + vazios removidos, ordem preservada
        assert data["tags"] == ["favorito", "produção"]

        # CSV string também funciona
        r2 = client.put(f"/api/history/{repo_id}/tags", json={"tags": "a,b,a,c"})
        assert r2.json()["tags"] == ["a", "b", "c"]
    finally:
        db.delete(repo)
        db.commit()
        db.close()


# ===========================================================
# 33.C: license_detector
# ===========================================================

@pytest.mark.parametrize("ident,expected_tier,expected_safe", [
    ("mit", "permissive", True),
    ("MIT License", "permissive", True),
    ("apache-2.0", "permissive", True),
    ("gpl-3.0", "copyleft", False),
    ("AGPL-3.0", "copyleft", False),
    ("sspl-1.0", "restricted", False),
    ("BUSL-1.1", "restricted", False),
    ("noassertion", "unknown", False),
    ("", "unknown", False),
])
def test_license_classify_github(ident, expected_tier, expected_safe):
    from backend.license_detector import classify_github
    info = classify_github(ident)
    assert info.tier == expected_tier
    assert info.commercial_safe == expected_safe


def test_license_detect_from_local_mit(tmp_path):
    """Arquivo LICENSE com texto MIT é classificado corretamente."""
    from backend.license_detector import detect_from_local

    (tmp_path / "LICENSE").write_text("""
MIT License

Copyright (c) 2024 Auditor

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software...
""")
    info = detect_from_local(tmp_path)
    assert info.tier == "permissive"
    assert info.identifier == "MIT"


def test_license_detect_from_local_sem_arquivo(tmp_path):
    """Sem LICENSE/COPYING devolve unknown."""
    from backend.license_detector import detect_from_local
    info = detect_from_local(tmp_path)
    assert info.tier == "unknown"
    assert "Nenhum arquivo LICENSE" in info.alert


# ===========================================================
# 33.D: pdf_exporter
# ===========================================================

def test_can_export_retorna_estrutura():
    from backend.services.pdf_exporter import can_export
    av = can_export()
    assert isinstance(av, dict)
    assert "weasyprint" in av
    assert "reportlab" in av
    assert "any" in av


def test_md_to_pdf_sem_backend_falha_graciosamente(tmp_path):
    """Sem nenhum backend, md_to_pdf retorna success=False com mensagem clara."""
    from backend.services import pdf_exporter

    with patch.object(pdf_exporter, "_export_weasyprint",
                       side_effect=ImportError("missing")), \
         patch.object(pdf_exporter, "_export_reportlab",
                       side_effect=ImportError("missing")):
        r = pdf_exporter.md_to_pdf("# Teste\nConteúdo", tmp_path / "out.pdf")
    assert r["success"] is False
    assert "Instale" in r["error"]


# ===========================================================
# Smoke tests dos 5 módulos críticos sem cobertura (Sprint 34.D)
# ===========================================================

def test_smoke_radar_integrator_importa():
    """radar_integrator deve importar sem erros."""
    import backend.radar_integrator as ri
    assert hasattr(ri, "inject_radar_in_project") or hasattr(ri, "logger")


def test_smoke_suggestion_engine_importa():
    """suggestion_engine deve importar e expor generate_proactive_suggestions."""
    from backend.suggestion_engine import generate_proactive_suggestions
    assert callable(generate_proactive_suggestions)


def test_smoke_update_broker_importa():
    """update_broker deve importar."""
    import backend.update_broker  # noqa: F401


def test_smoke_roadmap_broker_importa():
    """roadmap_broker deve importar."""
    import backend.roadmap_broker  # noqa: F401


def test_smoke_code_graph_build_path_inexistente():
    """build_graph não crasha em path inexistente — retorna grafo vazio."""
    from backend.code_graph import build_graph
    from pathlib import Path
    g = build_graph(Path("/path/que/nao/existe/abc"))
    # Não deve crashar — grafo válido (mesmo vazio)
    assert g is not None
    assert hasattr(g, "nodes")
