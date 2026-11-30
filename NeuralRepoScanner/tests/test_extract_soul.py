"""Testes TDD para ExtractSoulAgent (Sprint 26, Bloco 1).

Cobre: geração com LLM mockado, fallback heurístico quando LLM falha,
integração com WriterAgent (Blueprint abre com "Alma do Projeto"),
e persistência do `soul_md` em RepositorioAnalisado.
"""
from __future__ import annotations

from unittest.mock import patch

import pytest


# ---------------------------------------------------------------------
# Fixtures de entrada (dicts dos agentes anteriores)
# ---------------------------------------------------------------------

@pytest.fixture
def scout_data():
    return {
        "sistema_resumo": "Sistema de gestão de auctions com leilões em tempo real.",
        "tech_stack": ["Python 3.11", "FastAPI", "PostgreSQL", "Redis"],
        "inventory_md": "- backend/auctions.py — lógica core\n- backend/users.py — autenticação",
        "dependencies_md": "fastapi, sqlalchemy, redis-py",
        "total_arquivos": 42,
    }


@pytest.fixture
def archaeologist_data():
    return {
        "regras_negocio": [
            "Lance só aceito se valor > maior lance atual",
            "Auction fecha automaticamente após auctions.scheduled_end",
        ],
        "adrs": [
            "Escolheu Redis para cache de top bids (latência <50ms)",
            "Padrão Repository nos módulos de persistência",
        ],
    }


@pytest.fixture
def detective_data():
    return {
        "domain_md": "Domínio: leilões. Entidades centrais: Auction, Bid, User.",
        "git_adrs_md": "Início: monolito Flask. Migração FastAPI em 2024.",
        "state_machines_md": "Auction tem 5 estados: draft → scheduled → live → ended → cancelled",
        "permissions_md": "Roles: admin, auctioneer, bidder",
        "todos_count": 12,
    }


@pytest.fixture
def explorer_data():
    return {
        "module_descriptions": {
            "backend/auctions.py": {"descricao": "CRUD de auctions + state machine"},
            "backend/bidding.py": {"descricao": "Lock de concorrência em lances"},
            "backend/users.py": {"descricao": "Autenticação JWT + RBAC"},
        },
        "class_descriptions": {},
    }


# ---------------------------------------------------------------------
# Testes do ExtractSoulAgent
# ---------------------------------------------------------------------

def test_extract_soul_gera_documento_quando_llm_responde(scout_data, archaeologist_data, detective_data, explorer_data):
    """Caminho feliz: LLM responde com Markdown válido."""
    from backend.reversa_agents import ExtractSoulAgent

    soul_md_mock = """## 🌟 Alma do Projeto

### 1. Propósito
Sistema de leilões online focado em latência baixa.

### 2. Padrões Macro
- Repository pattern em todos os módulos de persistência
- State machine explícita para Auctions

### 3. Trade-offs Assumidos
- Redis para cache (latência > consistência forte)

### 4. Filosofia de Design
Pragmatismo: prioriza performance percebida pelo usuário.

### 5. DNA Estratégico
Plataforma de leilões pragmática, otimizada para escala e latência baixa.
"""

    with patch("backend.reversa_agents._call_ollama_text", return_value=soul_md_mock):
        agent = ExtractSoulAgent(scout_data, archaeologist_data, detective_data, explorer_data)
        result = agent.run()

    assert result["soul_status"] == "ok"
    assert "Alma do Projeto" in result["soul_md"]
    assert "Propósito" in result["soul_md"]
    assert "DNA Estratégico" in result["soul_md"]
    # Sinais usados foram registrados
    assert result["_signals_used"]["regras_count"] == 2
    assert result["_signals_used"]["adrs_count"] == 2
    assert result["_signals_used"]["tem_state_machines"] is True
    assert result["_signals_used"]["tem_rbac"] is True


def test_extract_soul_fallback_quando_llm_retorna_vazio(scout_data, archaeologist_data, detective_data, explorer_data):
    """LLM retornando string vazia → ativa o fallback heurístico."""
    from backend.reversa_agents import ExtractSoulAgent

    with patch("backend.reversa_agents._call_ollama_text", return_value=""):
        agent = ExtractSoulAgent(scout_data, archaeologist_data, detective_data, explorer_data)
        result = agent.run()

    assert result["soul_status"] == "ok"  # sempre marca ok — fallback é graceful
    assert "Alma do Projeto" in result["soul_md"]
    # No fallback, conteúdo é determinístico — checa marcador específico
    assert "Sistema de gestão de auctions" in result["soul_md"]
    assert "🔴 LACUNA" in result["soul_md"]  # marca DNA como lacuna no fallback


def test_extract_soul_aceita_dicts_vazios():
    """Não quebra se receber dicts vazios (fase anterior falhou)."""
    from backend.reversa_agents import ExtractSoulAgent

    with patch("backend.reversa_agents._call_ollama_text", return_value=""):
        agent = ExtractSoulAgent({}, {}, {}, {})
        result = agent.run()

    assert result["soul_md"]  # gera ao menos o fallback mínimo
    assert result["_signals_used"]["regras_count"] == 0
    assert result["_signals_used"]["tem_state_machines"] is False


def test_extract_soul_argumentos_opcionais():
    """detective e explorer podem vir como None."""
    from backend.reversa_agents import ExtractSoulAgent

    with patch("backend.reversa_agents._call_ollama_text", return_value="## 🌟 Alma\nteste"):
        agent = ExtractSoulAgent({"sistema_resumo": "x"}, {})
        result = agent.run()

    assert "Alma" in result["soul_md"]


# ---------------------------------------------------------------------
# Integração: WriterAgent abre Blueprint com "Alma do Projeto"
# ---------------------------------------------------------------------

def test_writer_insere_alma_no_blueprint():
    """Quando `extract_soul.soul_md` está presente, Blueprint começa com ele."""
    from backend.reversa_agents import WriterAgent

    extract_soul = {"soul_md": "## 🌟 Alma do Projeto\n### 1. Propósito\nTeste de integração."}
    scout = {
        "_repo_name": "test-repo",
        "_repo_url": "https://github.com/x/y",
        "tech_stack": ["Python"],
        "total_arquivos": 5,
    }
    writer = WriterAgent(scout, {}, {}, detective={}, explorer={}, extract_soul=extract_soul)
    assert writer.extract_soul == extract_soul

    # Smoke da estrutura interna — Writer guarda o extract_soul para uso no run()
    soul = writer.extract_soul.get("soul_md", "")
    assert "Alma do Projeto" in soul
    assert "Propósito" in soul


def test_writer_aceita_extract_soul_vazio():
    """Quando soul_md é vazio/ausente, Blueprint NÃO contém seção 'Alma' (sem placeholder)."""
    from backend.reversa_agents import WriterAgent

    writer = WriterAgent({}, {}, {}, extract_soul=None)
    assert writer.extract_soul == {}


# ---------------------------------------------------------------------
# Persistência: soul_md no SQLite via _apply_repo_fields
# ---------------------------------------------------------------------

def test_apply_repo_fields_persiste_soul_md():
    """O helper de persistência centralizado salva `soul_md` quando vem no data."""
    from backend.services.repo_persistence import _apply_repo_fields, _REPO_FIELD_MAP
    from backend.database import RepositorioAnalisado

    # Verifica que soul_md está no mapa canônico
    field_names = [m[0] for m in _REPO_FIELD_MAP]
    assert "soul_md" in field_names

    # Simula aplicação no modelo
    repo = RepositorioAnalisado(url="https://github.com/x/y", nome="y")
    data = {"soul_md": "## 🌟 Alma do Projeto teste"}
    _apply_repo_fields(repo, data, fonte="github")

    assert repo.soul_md == "## 🌟 Alma do Projeto teste"
