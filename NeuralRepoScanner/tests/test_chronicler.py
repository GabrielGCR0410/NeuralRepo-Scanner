"""Testes TDD para ChroniclerAgent (Sprint 27, Bloco 2).

Cobre: classificação heurística de subjects, geração de markdown com
Mermaid timeline, tratamento de repo sem VCS, agrupamento por mês.
"""
from __future__ import annotations

from unittest.mock import patch
from pathlib import Path

import pytest


@pytest.fixture
def fake_commits():
    """Fixture com 6 commits cobrindo diversos temas."""
    return [
        {"hash": "abc1", "subject": "feat: add auction state machine", "mes": "2026-05"},
        {"hash": "abc2", "subject": "fix: race condition in bidding", "mes": "2026-05"},
        {"hash": "abc3", "subject": "refactor: extract auth middleware", "mes": "2026-04"},
        {"hash": "abc4", "subject": "docs: update README", "mes": "2026-04"},
        {"hash": "abc5", "subject": "test: add coverage for users", "mes": "2026-03"},
        {"hash": "abc6", "subject": "chore: bump fastapi to 0.110", "mes": "2026-03"},
    ]


# ---------------------------------------------------------------------
# Classificação de subjects
# ---------------------------------------------------------------------

def test_chronicler_classifica_subjects():
    """Cada subject vai para a categoria correta via heurística."""
    from backend.reversa_agents import ChroniclerAgent

    agent = ChroniclerAgent(Path("."))
    assert agent._classificar("feat: add new endpoint") == "feat"
    assert agent._classificar("fix bug in login") == "fix"
    assert agent._classificar("refactor user module") == "refactor"
    assert agent._classificar("docs: update README") == "docs"
    assert agent._classificar("test: add coverage") == "test"
    assert agent._classificar("chore: bump deps") == "chore"
    assert agent._classificar("breaking change: rename API") == "breaking"
    assert agent._classificar("subject sem padrão claro") == "outros"


def test_chronicler_perf_e_style_capturados():
    """Heurística cobre perf e style."""
    from backend.reversa_agents import ChroniclerAgent

    agent = ChroniclerAgent(Path("."))
    assert agent._classificar("perf: optimize query") == "perf"
    assert agent._classificar("style: format with black") == "style"


# ---------------------------------------------------------------------
# Run completo (com mock do _fetch_full_log)
# ---------------------------------------------------------------------

def test_chronicler_run_gera_markdown_com_tabela(fake_commits):
    """run() agrupa commits e renderiza markdown com tabela e mermaid timeline."""
    from backend.reversa_agents import ChroniclerAgent

    agent = ChroniclerAgent(Path("."))
    with patch.object(agent, "_fetch_full_log", return_value=fake_commits):
        result = agent.run()

    assert result["total_commits"] == 6
    # Pelo menos 4 categorias com commits (feat, fix, refactor, docs)
    cl = result["commits_classificados"]
    assert cl["feat"] == 1
    assert cl["fix"] == 1
    assert cl["refactor"] == 1
    assert cl["docs"] == 1
    # Markdown tem header e tabela
    md = result["timeline_md"]
    assert "## Linha do Tempo" in md
    assert "| Tema | Quantidade |" in md
    # Mermaid timeline gerado
    assert "```mermaid" in md
    assert "timeline" in md


def test_chronicler_agrupa_por_mes(fake_commits):
    """Cada mês tem contagem própria por tema."""
    from backend.reversa_agents import ChroniclerAgent

    agent = ChroniclerAgent(Path("."))
    with patch.object(agent, "_fetch_full_log", return_value=fake_commits):
        result = agent.run()

    assert "2026-05" in result["por_mes"]
    assert result["por_mes"]["2026-05"]["feat"] == 1
    assert result["por_mes"]["2026-05"]["fix"] == 1
    assert result["por_mes"]["2026-05"]["total"] == 2


def test_chronicler_marcos_no_markdown(fake_commits):
    """Markdown destaca primeira feat, primeiro fix, primeiro refactor."""
    from backend.reversa_agents import ChroniclerAgent

    agent = ChroniclerAgent(Path("."))
    with patch.object(agent, "_fetch_full_log", return_value=fake_commits):
        md = agent.run()["timeline_md"]

    assert "Primeira feature" in md
    assert "Primeiro bugfix" in md
    assert "Primeiro refactor" in md


# ---------------------------------------------------------------------
# Cenários degenerados
# ---------------------------------------------------------------------

def test_chronicler_sem_vcs_devolve_lacuna(tmp_path):
    """Pasta sem .git, .hg, .svn, .bzr → devolve markdown com LACUNA."""
    from backend.reversa_agents import ChroniclerAgent

    agent = ChroniclerAgent(tmp_path)
    result = agent.run()

    assert result["total_commits"] == 0
    assert "LACUNA" in result["timeline_md"]


def test_chronicler_classifica_so_outros_se_nada_bate():
    """Commits genéricos sem keywords → todos viram 'outros'."""
    from backend.reversa_agents import ChroniclerAgent

    commits = [
        {"hash": "x1", "subject": "alguma coisa qualquer", "mes": "2026-01"},
        {"hash": "x2", "subject": "tudo bem aqui", "mes": "2026-01"},
    ]
    agent = ChroniclerAgent(Path("."))
    with patch.object(agent, "_fetch_full_log", return_value=commits):
        result = agent.run()

    assert result["commits_classificados"]["outros"] == 2
    assert result["commits_classificados"]["feat"] == 0
