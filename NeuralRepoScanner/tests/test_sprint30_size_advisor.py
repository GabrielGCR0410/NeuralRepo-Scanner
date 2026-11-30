"""Testes TDD do size_advisor + integração nos endpoints (Sprint 30).

Cobre:
  - evaluate_local_path mede pasta corretamente
  - Decisão recommend_cloud bate com os limiares
  - evaluate_github_url usa a API (mockada)
  - Endpoint /api/reversa/analyze retorna `advisor` para repo grande
  - Endpoint /api/reversa/analyze_local retorna `advisor` para pasta grande
  - acknowledged_size_warning=True pula o advisor
  - force_provider configura active_tasks corretamente
  - _resolve_provider_chain respeita force_provider por task
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest


# ===========================================================
# Avaliação de pasta local
# ===========================================================

def test_evaluate_local_path_pasta_pequena_nao_recomenda_cloud(tmp_path):
    """Pasta com 2 arquivos minúsculos não deve recomendar cloud."""
    from backend.size_advisor import evaluate_local_path

    (tmp_path / "a.py").write_text("print('hi')")
    (tmp_path / "b.js").write_text("console.log('hi')")
    result = evaluate_local_path(tmp_path)

    assert result.recommend_cloud is False
    assert result.metrics.total_files == 2
    assert "py" in result.metrics.languages
    assert "js" in result.metrics.languages


def test_evaluate_local_path_caminho_inexistente_retorna_falso():
    """Path inexistente devolve estrutura coerente sem crash."""
    from backend.size_advisor import evaluate_local_path

    result = evaluate_local_path("/path/que/nao/existe/abc123xyz")
    assert result.recommend_cloud is False
    assert "não existe" in " ".join(result.reasons).lower() or "não é um diret" in " ".join(result.reasons).lower()


def test_evaluate_local_path_recomenda_cloud_acima_limiar(tmp_path, monkeypatch):
    """Acima do limite de arquivos → recomenda cloud."""
    from backend import size_advisor as sa

    # Limiar baixo só para o teste
    monkeypatch.setattr(sa, "THRESHOLD_FILES", 3)
    # Cria 5 arquivos .py
    for i in range(5):
        (tmp_path / f"mod{i}.py").write_text(f"# module {i}\n")
    result = sa.evaluate_local_path(tmp_path)

    assert result.recommend_cloud is True
    assert any("arquivos" in r for r in result.reasons)


def test_evaluate_local_path_ignora_node_modules(tmp_path):
    """Pastas como node_modules/.git devem ser excluídas."""
    from backend.size_advisor import evaluate_local_path

    (tmp_path / "real.py").write_text("x = 1")
    nm = tmp_path / "node_modules" / "fake-lib"
    nm.mkdir(parents=True)
    for i in range(100):
        (nm / f"f{i}.js").write_text("// noise")

    result = evaluate_local_path(tmp_path)
    # Só deve contar o real.py — node_modules excluído
    assert result.metrics.total_files == 1


# ===========================================================
# Avaliação GitHub (mock da API)
# ===========================================================

def test_evaluate_github_url_extrai_owner_repo():
    """URL canônica deve ser parseada corretamente."""
    from backend.size_advisor import evaluate_github_url

    fake_repo = MagicMock()
    fake_repo.status_code = 200
    fake_repo.json.return_value = {"size": 1024}  # 1 MB em KB

    fake_langs = MagicMock()
    fake_langs.status_code = 200
    fake_langs.json.return_value = {"Python": 1000, "JavaScript": 500}

    with patch("backend.size_advisor.requests.get", side_effect=[fake_repo, fake_langs]):
        result = evaluate_github_url("https://github.com/sandeco/reversa")

    assert result.metrics.source == "github_api"
    assert result.metrics.total_size_mb == 1.0
    assert "JavaScript" in result.metrics.languages or "Python" in result.metrics.languages


def test_evaluate_github_url_invalida_retorna_falso():
    """URL fora de github.com devolve estrutura vazia sem chamar API."""
    from backend.size_advisor import evaluate_github_url

    result = evaluate_github_url("https://gitlab.com/owner/repo")
    assert result.recommend_cloud is False
    assert "github" in " ".join(result.reasons).lower()


def test_evaluate_github_url_api_falha_nao_crasha():
    """Quando GitHub API responde !200, devolve estrutura vazia."""
    from backend.size_advisor import evaluate_github_url

    fake = MagicMock()
    fake.status_code = 404

    with patch("backend.size_advisor.requests.get", return_value=fake):
        result = evaluate_github_url("https://github.com/owner/repo-fake")

    assert result.recommend_cloud is False
    assert "404" in " ".join(result.reasons)


# ===========================================================
# Integração com endpoints
# ===========================================================

def test_endpoint_reversa_analyze_retorna_advisor_para_repo_grande():
    """POST /api/reversa/analyze sem `acknowledged_size_warning` em repo grande
    deve retornar advisor sem disparar task."""
    from fastapi.testclient import TestClient
    from backend.app import app
    from backend.size_advisor import AdvisorResult, AdvisorMetrics

    fake_advisor = AdvisorResult(
        recommend_cloud=True,
        reasons=["Muitos arquivos"],
        metrics=AdvisorMetrics(total_files=500, total_size_mb=80, source="github_api"),
        estimated_time_local_min=35,
        estimated_time_cloud_min=10,
    )

    client = TestClient(app)
    with patch("backend.size_advisor.evaluate", return_value=fake_advisor):
        r = client.post("/api/reversa/analyze", json={"url": "https://github.com/big/repo"})

    assert r.status_code == 200
    data = r.json()
    assert data.get("task_id") is None  # task NÃO foi disparada
    assert "advisor" in data
    assert data["advisor"]["recommend_cloud"] is True


def test_endpoint_reversa_analyze_ack_pula_advisor():
    """Com `acknowledged_size_warning=True`, advisor é pulado e task é disparada."""
    from fastapi.testclient import TestClient
    from backend.app import app

    client = TestClient(app)
    # Mesmo que o advisor recomendaria, o ack pula ele
    r = client.post("/api/reversa/analyze", json={
        "url": "https://github.com/big/repo",
        "acknowledged_size_warning": True,
    })
    assert r.status_code == 200
    data = r.json()
    # Task foi disparada (task_id presente)
    assert data.get("task_id") is not None


def test_endpoint_reversa_analyze_local_advisor_para_pasta_grande(tmp_path, monkeypatch):
    """POST /api/reversa/analyze_local sem ack em pasta grande retorna advisor.

    Sprint 38: `_validate_local_path` agora exige path dentro de `PROJECTS_PATH`.
    Para o teste passar, mockamos `PROJECTS_PATH` para `tmp_path`.
    """
    from fastapi.testclient import TestClient
    from backend.app import app
    from backend import size_advisor as sa
    from backend.routers import reversa as reversa_mod

    # Cria 10 arquivos com limiar baixo
    for i in range(10):
        (tmp_path / f"f{i}.py").write_text("x = 1")
    monkeypatch.setattr(sa, "THRESHOLD_FILES", 5)
    # Sprint 38: sandbox check exige path dentro de PROJECTS_PATH
    monkeypatch.setenv("PROJECTS_PATH", str(tmp_path))
    # Recarrega config para refletir env atualizado
    import importlib
    from backend import config as cfg
    importlib.reload(cfg)
    # E reapontar a referência usada por reversa.py
    monkeypatch.setattr("backend.config.PROJECTS_PATH", str(tmp_path))

    client = TestClient(app)
    r = client.post("/api/reversa/analyze_local", json={"path": str(tmp_path)})

    assert r.status_code == 200
    data = r.json()
    assert "advisor" in data
    assert data.get("task_id") is None


# ===========================================================
# force_provider e chain dinâmica
# ===========================================================

def test_force_provider_move_para_primeiro_na_chain():
    """Quando force_provider está em active_tasks, ele vira o primeiro da chain."""
    from backend.llm_analyzer import _resolve_provider_chain
    from backend.state import active_tasks, current_task_id

    fake_task = "force-provider-test"
    active_tasks[fake_task] = {
        "status": "running", "progress": 0, "message": "test",
        "result": None, "error": None, "force_provider": "openrouter",
    }
    token = current_task_id.set(fake_task)
    try:
        # Mocka all_providers no módulo onde é definido (llm_providers)
        from unittest.mock import MagicMock
        fake_ollama = MagicMock(); fake_ollama.is_configured.return_value = True
        fake_or = MagicMock(); fake_or.is_configured.return_value = True
        with patch("backend.llm_providers.all_providers",
                    return_value={"ollama": fake_ollama, "openrouter": fake_or}):
            chain = _resolve_provider_chain()
        assert chain[0] == "openrouter", f"chain={chain}"
        # Os outros providers continuam disponíveis como fallback
        assert "ollama" in chain
    finally:
        current_task_id.reset(token)
        del active_tasks[fake_task]


def test_advisor_com_estimativas_tempo_coerentes():
    """As estimativas de tempo devem aumentar com o número de arquivos."""
    from backend.size_advisor import _decide, AdvisorMetrics

    small = _decide(AdvisorMetrics(total_files=10))
    medium = _decide(AdvisorMetrics(total_files=300))
    large = _decide(AdvisorMetrics(total_files=1000))

    assert small.estimated_time_local_min < medium.estimated_time_local_min
    assert medium.estimated_time_local_min < large.estimated_time_local_min
    # Cloud sempre menor que local na mesma classe
    assert small.estimated_time_cloud_min < small.estimated_time_local_min
    assert large.estimated_time_cloud_min < large.estimated_time_local_min
