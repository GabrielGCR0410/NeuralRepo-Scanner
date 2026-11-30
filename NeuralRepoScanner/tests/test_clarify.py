"""Testes TDD para ClarifyAgent + endpoints (Sprint 26, Bloco 3).

Cobre: detecção determinística de lacunas, reaproveitamento de respostas
anteriores, persistência em `_reversa_sdd/<repo>/clarifications.json` e
endpoints GET/POST `/api/reversa/clarify/{repo_name}`.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest


# ---------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------

@pytest.fixture
def scout_with_modules():
    return {
        "_graph": {
            "nodes": [
                {"id": f"backend/mod{i}", "tipo": "module", "nome": f"mod{i}", "arquivo": f"backend/mod{i}.py"}
                for i in range(8)
            ],
            "edges": [],
        },
    }


@pytest.fixture
def empty_archaeologist():
    return {"regras_negocio": [], "adrs": [], "entidades": []}


@pytest.fixture
def empty_detective():
    return {"domain_md": "", "state_machines_md": "", "permissions_md": ""}


# ---------------------------------------------------------------------
# Testes unitários do ClarifyAgent
# ---------------------------------------------------------------------

def test_clarify_detecta_regras_ausentes(scout_with_modules, empty_archaeologist, empty_detective):
    """Sem regras de negócio inferidas → pergunta de alta prioridade."""
    from backend.reversa_agents import ClarifyAgent

    agent = ClarifyAgent(scout_with_modules, empty_archaeologist, empty_detective, {})
    result = agent.run()

    ids = [c["id"] for c in result["clarifications"]]
    assert "regras_ausentes" in ids
    regras_q = next(c for c in result["clarifications"] if c["id"] == "regras_ausentes")
    assert regras_q["priority"] == "alta"
    assert regras_q["category"] == "regras"


def test_clarify_detecta_state_machines_e_rbac_ausentes(scout_with_modules, empty_archaeologist, empty_detective):
    """Detective sem state machines nem permissions → 2 perguntas de média prioridade."""
    from backend.reversa_agents import ClarifyAgent

    agent = ClarifyAgent(scout_with_modules, empty_archaeologist, empty_detective, {})
    result = agent.run()

    ids = [c["id"] for c in result["clarifications"]]
    assert "state_machines_ausentes" in ids
    assert "rbac_ausente" in ids


def test_clarify_nao_gera_pergunta_quando_tudo_presente():
    """Artefatos completos → zero perguntas."""
    from backend.reversa_agents import ClarifyAgent

    scout = {
        "_graph": {
            "nodes": [
                {"id": "a/m1", "tipo": "module", "nome": "m1", "arquivo": "backend/m1.py"},
                {"id": "b/m2", "tipo": "module", "nome": "m2", "arquivo": "frontend/m2.py"},
            ],
            "edges": [],
        },
    }
    archeo = {"regras_negocio": ["R1", "R2", "R3", "R4"], "adrs": ["A1"], "entidades": [{"nome": "User"}]}
    detective = {
        "domain_md": "Sistema robusto com domínio bem definido " * 10,
        "state_machines_md": "Auction: draft → live → ended " * 5,
        "permissions_md": "Roles: admin, user; ações: ler/escrever " * 5,
    }

    agent = ClarifyAgent(scout, archeo, detective, {})
    result = agent.run()

    assert result["total"] == 0
    assert result["clarifications"] == []


def test_clarify_reaplica_respostas_anteriores(scout_with_modules, empty_archaeologist, empty_detective):
    """Respostas anteriores são mescladas no novo run sem perder a info."""
    from backend.reversa_agents import ClarifyAgent

    previous = {
        "regras_ausentes": "Regra principal: pagamento só processa após confirmação.",
        "_regras_ausentes_at": "2026-05-13T10:00:00+00:00",
    }
    agent = ClarifyAgent(scout_with_modules, empty_archaeologist, empty_detective, {}, previous_answers=previous)
    result = agent.run()

    regras_q = next(c for c in result["clarifications"] if c["id"] == "regras_ausentes")
    assert regras_q["answer"] == "Regra principal: pagamento só processa após confirmação."
    assert regras_q["answered_at"] == "2026-05-13T10:00:00+00:00"
    assert result["answered"] >= 1


# ---------------------------------------------------------------------
# Persistência via orchestrator
# ---------------------------------------------------------------------

def test_apply_clarifications_persiste_no_disco(tmp_path):
    """`apply_clarifications` lê o JSON, mescla respostas e regrava."""
    from backend.reversa_orchestrator import ReversaOrchestrator

    repo_name = "_test_repo_clarify"
    orch = ReversaOrchestrator(workspace_dir=tmp_path / "ws", sdd_base=tmp_path / "sdd",
                                state_base=tmp_path / "state")
    sdd_dir = orch.sdd_base / repo_name
    sdd_dir.mkdir(parents=True, exist_ok=True)
    clarif_file = sdd_dir / "clarifications.json"
    initial = {
        "clarifications": [
            {"id": "regras_ausentes", "category": "regras", "question": "Q?", "context": "ctx",
             "priority": "alta", "answer": "", "answered_at": None},
            {"id": "rbac_ausente", "category": "rbac", "question": "Q2?", "context": "ctx2",
             "priority": "media", "answer": "", "answered_at": None},
        ],
        "total": 2, "answered": 0, "pending": 2,
    }
    clarif_file.write_text(json.dumps(initial), encoding="utf-8")

    result = orch.apply_clarifications(repo_name, {"regras_ausentes": "minha resposta"})

    assert result["updated_count"] == 1
    assert result["answered"] == 1
    assert result["pending"] == 1
    # Verifica disco
    saved = json.loads(clarif_file.read_text(encoding="utf-8"))
    regras = next(c for c in saved["clarifications"] if c["id"] == "regras_ausentes")
    assert regras["answer"] == "minha resposta"
    assert regras["answered_at"]
    rbac = next(c for c in saved["clarifications"] if c["id"] == "rbac_ausente")
    assert rbac["answer"] == ""


def test_get_clarifications_arquivo_ausente_retorna_vazio(tmp_path):
    """Quando o JSON não existe, retorna estrutura vazia em vez de erro."""
    from backend.reversa_orchestrator import ReversaOrchestrator

    orch = ReversaOrchestrator(workspace_dir=tmp_path / "ws", sdd_base=tmp_path / "sdd",
                                state_base=tmp_path / "state")
    result = orch.get_clarifications("repo_inexistente")
    assert result["total"] == 0
    assert result["clarifications"] == []


def test_apply_clarifications_repo_inexistente_retorna_erro(tmp_path):
    """Quando o JSON não existe, apply retorna erro claro (não cria stub)."""
    from backend.reversa_orchestrator import ReversaOrchestrator

    orch = ReversaOrchestrator(workspace_dir=tmp_path / "ws", sdd_base=tmp_path / "sdd",
                                state_base=tmp_path / "state")
    result = orch.apply_clarifications("repo_inexistente", {"x": "y"})
    assert "error" in result


# ---------------------------------------------------------------------
# Endpoints HTTP (FastAPI TestClient)
# ---------------------------------------------------------------------

def test_endpoint_clarify_get_retorna_vazio_para_repo_novo(tmp_path, monkeypatch):
    """GET /api/reversa/clarify/{repo} devolve estrutura vazia se nada gravado."""
    from fastapi.testclient import TestClient
    from backend.reversa_orchestrator import ReversaOrchestrator
    import backend.reversa_orchestrator as orch_mod

    isolated = ReversaOrchestrator(workspace_dir=tmp_path / "ws", sdd_base=tmp_path / "sdd",
                                    state_base=tmp_path / "state")
    monkeypatch.setattr(orch_mod, "get_default_orchestrator", lambda: isolated)
    from backend.app import app
    client = TestClient(app)
    r = client.get("/api/reversa/clarify/foo")
    assert r.status_code == 200
    assert r.json()["total"] == 0


def test_endpoint_clarify_post_persiste_respostas(tmp_path, monkeypatch):
    """POST /api/reversa/clarify/{repo} salva respostas e devolve JSON atualizado."""
    from fastapi.testclient import TestClient
    from backend.reversa_orchestrator import ReversaOrchestrator
    import backend.reversa_orchestrator as orch_mod

    isolated = ReversaOrchestrator(workspace_dir=tmp_path / "ws", sdd_base=tmp_path / "sdd",
                                    state_base=tmp_path / "state")
    # Pré-cria o JSON com 1 pergunta pendente
    sdd_dir = isolated.sdd_base / "foo"
    sdd_dir.mkdir(parents=True, exist_ok=True)
    (sdd_dir / "clarifications.json").write_text(json.dumps({
        "clarifications": [{"id": "regras_ausentes", "category": "regras", "question": "Q?",
                            "context": "c", "priority": "alta", "answer": "", "answered_at": None}],
        "total": 1, "answered": 0, "pending": 1,
    }), encoding="utf-8")

    monkeypatch.setattr(orch_mod, "get_default_orchestrator", lambda: isolated)
    from backend.app import app
    client = TestClient(app)

    r = client.post("/api/reversa/clarify/foo", json={"answers": {"regras_ausentes": "resposta usuário"}})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["answered"] == 1
    assert data["clarifications"][0]["answer"] == "resposta usuário"
