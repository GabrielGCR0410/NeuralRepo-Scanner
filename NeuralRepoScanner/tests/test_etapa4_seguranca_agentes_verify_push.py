"""Etapa 4 (security#7) — backend/verify_push.py sempre dava FALHA e mexia no portfólio real.

BUG: depois de `generate_proactive_suggestions` (que já tinha anexado sugestões
ao Roadmap de TODOS os projetos do PROJECTS_PATH real e criado
Roadmap_de_Necessidades.md onde não havia), o script só conferia o caminho fixo
PROJECTS_PATH/Projeto_Audio/Roadmap_de_Necessidades.md — que não existe no
portfólio real e nem é o nome v3 (Roadmap_de_Necessidades_<Projeto>.md) em que o
motor grava. Resultado: FALHA/exit 1 sempre, com ~25 pastas reais alteradas.

FIX: a validação roda num PROJECTS_PATH TEMPORÁRIO com um projeto-fixture (o
portfólio real não é tocado) e confere os Roadmap_de_Necessidades*.md desse
projeto (glob), não um nome fixo. LLM e banco dublados aqui — sem rede.
"""
from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import backend.config
from backend import suggestion_engine


@pytest.fixture
def portfolio_real(tmp_path, monkeypatch):
    """Um 'portfólio real' que a validação NÃO pode alterar."""
    real = tmp_path / "portfolio_real"
    proj = real / "Projeto_Alpha"
    proj.mkdir(parents=True)
    (proj / "README.md").write_text("# Alpha\n\nAPI de pedidos em FastAPI.\n", encoding="utf-8")
    roadmap = proj / "Roadmap_de_Necessidades_Projeto_Alpha.md"
    roadmap.write_text("# Roadmap\n\n- item\n", encoding="utf-8")
    (real / "Projeto_Beta").mkdir()
    (real / "Projeto_Beta" / "README.md").write_text("# Beta\n\nCLI.\n", encoding="utf-8")
    monkeypatch.setattr(backend.config, "PROJECTS_PATH", str(real))
    monkeypatch.setattr(suggestion_engine, "PROJECTS_PATH", str(real))
    return real


@pytest.fixture
def banco_com_repo_seguro():
    db = MagicMock()
    consulta = db.query.return_value.filter.return_value.order_by.return_value.limit.return_value
    consulta.all.return_value = [SimpleNamespace(nome="RepoX", descricao_funcional="Lib de áudio")]
    with patch.object(suggestion_engine, "SessionLocal", return_value=db):
        yield db


def _instantaneo(pasta):
    return {os.path.relpath(os.path.join(r, f), pasta): open(os.path.join(r, f), "rb").read()
            for r, _, fs in os.walk(pasta) for f in fs}


def test_validacao_passa_e_nao_toca_no_portfolio_real(portfolio_real, banco_com_repo_seguro):
    from backend import verify_push

    antes = _instantaneo(portfolio_real)
    resposta = {"success": True, "data": [{"nome": "RepoX", "justificativa": "DSP"}]}
    with patch.object(suggestion_engine, "_call_ollama", return_value=resposta) as llm:
        assert verify_push.test_push_model() is True
    assert llm.called
    assert _instantaneo(portfolio_real) == antes
    # Nenhum Roadmap novo foi criado no portfólio real.
    assert not (portfolio_real / "Projeto_Beta" / "Roadmap_de_Necessidades.md").exists()
    # O PROJECTS_PATH do motor foi restaurado depois da validação.
    assert suggestion_engine.PROJECTS_PATH == str(portfolio_real)


def test_validacao_sem_sugestao_injetada_da_falha(portfolio_real, banco_com_repo_seguro):
    from backend import verify_push

    with patch.object(suggestion_engine, "_call_ollama", return_value={"success": True, "data": []}):
        assert verify_push.test_push_model() is False


def test_validacao_confere_roadmap_v3_por_glob(tmp_path):
    from backend import verify_push

    proj = tmp_path / "Projeto_Audio"
    proj.mkdir()
    assert verify_push._roadmaps_com_sugestoes(str(proj)) == []
    (proj / "Roadmap_de_Necessidades_Projeto_Audio.md").write_text(
        "# R\n\n## Sugestões de Melhoria Proativas [01/01/2026 10:00]\n- **RepoX**: y\n",
        encoding="utf-8")
    assert verify_push._roadmaps_com_sugestoes(str(proj)) == ["Roadmap_de_Necessidades_Projeto_Audio.md"]
