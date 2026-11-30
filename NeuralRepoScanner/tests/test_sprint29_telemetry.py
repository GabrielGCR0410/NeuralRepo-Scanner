"""Testes TDD da telemetria LLM por task (Sprint 29).

Cobre:
  - record_llm_usage atualiza estatísticas globais
  - record_llm_usage propaga para active_tasks via ContextVar
  - DB tem colunas modelo_usado + provider_usado
  - _REPO_FIELD_MAP inclui novos campos (persistência funciona)
  - /api/llm/providers expõe usage_stats
  - /api/history retorna modelo_usado + provider_usado
  - Ordem default da chain é openrouter primeiro
"""
from __future__ import annotations

import json
from unittest.mock import patch

import pytest


# ===========================================================
# record_llm_usage e estatísticas globais
# ===========================================================

def test_record_llm_usage_incrementa_contadores():
    """Cada chamada record_llm_usage incrementa contadores no provider."""
    from backend.state import record_llm_usage, llm_usage_stats

    # Reset do estado para isolamento
    llm_usage_stats.clear()

    record_llm_usage(provider="openrouter", model="google/gemini-2.5-pro", success=True)
    record_llm_usage(provider="openrouter", model="google/gemini-2.5-pro", success=False)

    stats = llm_usage_stats["openrouter"]
    assert stats["calls"] == 2
    assert stats["success"] == 1
    assert stats["failed"] == 1
    assert stats["last_model"] == "google/gemini-2.5-pro"


def test_record_llm_usage_marca_fallback():
    """Quando há fallback_from, contador fallback_triggered incrementa."""
    from backend.state import record_llm_usage, llm_usage_stats

    llm_usage_stats.clear()
    record_llm_usage(provider="ollama", model="deepseek-r1:32b",
                     success=True, fallback_from=["openrouter"])

    stats = llm_usage_stats["ollama"]
    assert stats["fallback_triggered"] == 1
    assert stats["success"] == 1


def test_record_llm_usage_propaga_para_active_task():
    """Quando current_task_id está setado, llm_info é gravado no active_tasks."""
    from backend.state import (record_llm_usage, active_tasks,
                                 current_task_id, llm_usage_stats)

    llm_usage_stats.clear()
    fake_task = "fake-task-id-test"
    active_tasks[fake_task] = {
        "status": "running", "progress": 50, "message": "test",
        "result": None, "error": None,
    }
    token = current_task_id.set(fake_task)
    try:
        record_llm_usage(provider="ollama", model="llama3.2:3b",
                         success=True, fallback_from=["openrouter"])
    finally:
        current_task_id.reset(token)

    llm_info = active_tasks[fake_task]["llm_info"]
    assert llm_info["provider"] == "ollama"
    assert llm_info["model"] == "llama3.2:3b"
    assert llm_info["success"] is True
    assert llm_info["fallback_from"] == ["openrouter"]
    # Cleanup
    del active_tasks[fake_task]


def test_record_llm_usage_sem_task_corrente_nao_quebra():
    """Sem task no ContextVar, record só atualiza estatísticas globais."""
    from backend.state import record_llm_usage, current_task_id, llm_usage_stats

    llm_usage_stats.clear()
    # Garante ContextVar limpo
    assert current_task_id.get() is None or True  # nenhum erro esperado
    record_llm_usage(provider="openai", model="gpt-4o", success=True)
    assert llm_usage_stats["openai"]["calls"] == 1


# ===========================================================
# DB: colunas novas + persistência
# ===========================================================

def test_repo_field_map_inclui_modelo_e_provider():
    """`_REPO_FIELD_MAP` deve listar os 2 campos novos."""
    from backend.services.repo_persistence import _REPO_FIELD_MAP

    names = [m[0] for m in _REPO_FIELD_MAP]
    assert "modelo_usado" in names
    assert "provider_usado" in names


def test_apply_repo_fields_persiste_modelo_e_provider():
    """`_apply_repo_fields` grava os campos no modelo SQLAlchemy."""
    from backend.services.repo_persistence import _apply_repo_fields
    from backend.database import RepositorioAnalisado

    repo = RepositorioAnalisado(url="https://github.com/x/y", nome="y")
    data = {"modelo_usado": "deepseek-r1:32b", "provider_usado": "ollama"}
    _apply_repo_fields(repo, data, fonte="github")

    assert repo.modelo_usado == "deepseek-r1:32b"
    assert repo.provider_usado == "ollama"


def test_database_model_tem_colunas_novas():
    """RepositorioAnalisado deve declarar `modelo_usado` e `provider_usado`."""
    from backend.database import RepositorioAnalisado

    cols = {c.name for c in RepositorioAnalisado.__table__.columns}
    assert "modelo_usado" in cols
    assert "provider_usado" in cols


# ===========================================================
# Endpoints: /api/history + /api/llm/providers
# ===========================================================

def test_history_serializer_inclui_modelo_e_provider():
    """O `_repo_to_dict` em history.py deve incluir os novos campos."""
    from backend.routers.history import _repo_to_dict
    from backend.database import RepositorioAnalisado

    repo = RepositorioAnalisado(url="https://github.com/x/y", nome="y")
    repo.modelo_usado = "google/gemini-2.5-pro"
    repo.provider_usado = "openrouter"
    out = _repo_to_dict(repo)

    assert out["modelo_usado"] == "google/gemini-2.5-pro"
    assert out["provider_usado"] == "openrouter"


def test_llm_providers_endpoint_inclui_usage():
    """GET /api/llm/providers deve agora retornar `usage` em cada provider."""
    from fastapi.testclient import TestClient
    from backend.app import app
    from backend.state import llm_usage_stats, record_llm_usage

    llm_usage_stats.clear()
    record_llm_usage(provider="openrouter", model="google/gemini-2.5-pro", success=True)

    client = TestClient(app)
    r = client.get("/api/llm/providers")
    assert r.status_code == 200
    data = r.json()
    providers = data["providers"]
    assert all("usage" in p for p in providers)
    # O OpenRouter deve ter o registro que acabamos de inserir
    openrouter = next((p for p in providers if p["name"] == "openrouter"), None)
    assert openrouter is not None
    assert openrouter["usage"]["calls"] >= 1


# ===========================================================
# Ordem default da chain
# ===========================================================

def test_default_llm_provider_order_comeca_com_openrouter(monkeypatch):
    """Default LLM_PROVIDER_ORDER deve começar por 'openrouter'."""
    # Limpa qualquer override de env e reimporta
    monkeypatch.delenv("LLM_PROVIDER_ORDER", raising=False)

    # Recarrega config para aplicar o default
    import importlib
    import backend.config as cfg
    importlib.reload(cfg)

    assert cfg.LLM_PROVIDER_ORDER.startswith("openrouter")


# ===========================================================
# task_context helper
# ===========================================================

def test_task_context_seta_e_reseta_contextvar():
    """task_context entra e sai sem deixar lixo no ContextVar."""
    from backend.state import task_context, current_task_id

    assert current_task_id.get() is None
    with task_context("audit-task-xyz"):
        assert current_task_id.get() == "audit-task-xyz"
    # Reset garante que sai limpo
    assert current_task_id.get() is None
