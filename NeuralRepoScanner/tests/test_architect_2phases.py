"""Testes TDD para ArchitectAgent em 2 fases (Sprint 26, Bloco 2).

Cobre: Fase A (topologia) gerada via LLM mockado, fallback heurístico de
topologia, e orquestração final do run() que retorna chaves C4/ERD + topology_md.
"""
from __future__ import annotations

from unittest.mock import patch

import pytest


@pytest.fixture
def scout_data():
    return {
        "sistema_resumo": "Sistema de auctions com leilões em tempo real.",
        "tech_stack": ["Python 3.11", "FastAPI", "PostgreSQL"],
        "_graph": {
            "nodes": [
                {"id": "backend/auctions", "tipo": "module", "nome": "auctions", "arquivo": "backend/auctions.py"},
                {"id": "backend/bidding", "tipo": "module", "nome": "bidding", "arquivo": "backend/bidding.py"},
                {"id": "backend/users", "tipo": "module", "nome": "users", "arquivo": "backend/users.py"},
                {"id": "frontend/app", "tipo": "module", "nome": "app", "arquivo": "frontend/app.js"},
            ],
            "edges": [
                {"source": "backend/auctions", "target": "backend/bidding", "tipo": "imports"},
                {"source": "frontend/app", "target": "backend/auctions", "tipo": "imports"},
            ],
        },
    }


@pytest.fixture
def excavation_data():
    return {
        "entidades": [{"nome": "Auction"}, {"nome": "Bid"}, {"nome": "User"}],
        "modules": [
            {"nome": "auctions", "responsabilidade": "CRUD de auctions e state machine"},
            {"nome": "bidding", "responsabilidade": "Lock de concorrência em lances"},
            {"nome": "users", "responsabilidade": "Autenticação JWT + RBAC"},
        ],
        "regras_negocio": ["Lance só aceito se maior que o atual"],
        "adrs": ["Redis para cache de top bids"],
    }


# ---------------------------------------------------------------------
# Fase A — Topologia
# ---------------------------------------------------------------------

def test_topology_gera_md_quando_llm_responde(scout_data, excavation_data):
    """Fase A do Designer 2 fases: LLM responde com Markdown válido de topologia."""
    from backend.reversa_agents import ArchitectAgent

    topology_mock = """## Topologia

### 1. Camadas / Containers
- **backend** — lógica de domínio (Python/FastAPI)
- **frontend** — UI (JavaScript)

### 2. Fluxos Principais
- frontend → backend → DB (fluxo CRUD)

### 3. Padrões Arquiteturais
- Repository pattern em backend/auctions.py
- State Machine para Auctions

### 4. Pontos de Extensão
- Hooks de pre/post bid em backend/bidding.py
"""

    with patch("backend.reversa_agents._call_ollama_text", return_value=topology_mock):
        agent = ArchitectAgent(excavation_data, scout_data)
        result = agent._run_topology()

    assert "topology_md" in result
    assert "Topologia" in result["topology_md"]
    assert "Camadas" in result["topology_md"]
    assert "Repository pattern" in result["topology_md"]


def test_topology_fallback_quando_llm_retorna_vazio(scout_data, excavation_data):
    """Fase A: LLM retornando string vazia → ativa fallback heurístico."""
    from backend.reversa_agents import ArchitectAgent

    with patch("backend.reversa_agents._call_ollama_text", return_value=""):
        agent = ArchitectAgent(excavation_data, scout_data)
        result = agent._run_topology()

    # Fallback é determinístico: usa clusters extraídos do _graph
    assert "topology_md" in result
    assert "Topologia" in result["topology_md"]
    # Clusters reais (backend, frontend) aparecem
    assert "backend" in result["topology_md"]
    assert "frontend" in result["topology_md"]
    # Marca lacuna em "Pontos de Extensão"
    assert "🔴 LACUNA" in result["topology_md"] or "Stack detectada" in result["topology_md"]


# ---------------------------------------------------------------------
# Orquestração: run() chama Fase A + Fase B
# ---------------------------------------------------------------------

def test_run_retorna_topology_e_chaves_c4(scout_data, excavation_data):
    """run() orquestra Fase A → Fase B e devolve chaves antigas + topology_md."""
    from backend.reversa_agents import ArchitectAgent

    topology_mock = "## Topologia\n### 1. Camadas\n- backend\n"
    c4_json = '{"c4_context": "graph TD\\n  A-->B", "c4_containers": "graph LR\\n  X-->Y", "c4_components": "graph TD\\n  C1-->C2"}'
    erd_json = '{"erd_mermaid": "erDiagram\\n  Auction ||--o{ Bid : has", "spec_impact_matrix_md": "| Mod | Ent |\\n|---|---|\\n| auctions | Auction |"}'

    def fake_text(prompt, **kwargs):
        # Apenas Fase A usa _call_ollama_text na topologia
        if "TOPOLOGIA" in prompt or "Topologia macro" in prompt or "Arquiteto Sênior" in prompt:
            return topology_mock
        return ""

    def fake_json(prompt, **kwargs):
        # Fase B faz 2 chamadas: C4 e ERD
        import json as _json
        if "C4" in prompt or "c4_context" in prompt:
            return {"success": True, "data": _json.loads(c4_json)}
        if "ERD" in prompt or "erd_mermaid" in prompt or "Arquiteto de Dados" in prompt:
            return {"success": True, "data": _json.loads(erd_json)}
        return {"success": False, "data": {}, "error": "unknown prompt"}

    with patch("backend.reversa_agents._call_ollama_text", side_effect=fake_text), \
         patch("backend.reversa_agents._call_ollama", side_effect=fake_json):
        agent = ArchitectAgent(excavation_data, scout_data)
        result = agent.run()

    # Chaves antigas preservadas (retrocompat)
    assert "c4_context" in result
    assert "c4_containers" in result
    assert "c4_components" in result
    assert "erd_mermaid" in result
    assert "spec_impact_matrix_md" in result
    # Nova chave da Fase A
    assert "topology_md" in result
    assert "Topologia" in result["topology_md"]
    # Conteúdos da Fase B vieram do JSON mockado
    assert "graph TD" in result["c4_context"]
    assert "Auction" in result["erd_mermaid"]
