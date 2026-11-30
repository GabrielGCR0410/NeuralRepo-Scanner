"""Regressão D-4 — status honesto quando o Blueprint principal está ausente.

Contexto do débito (D-4, baixo): cada fase do pipeline Reversa tem um
try/except próprio que grava um stub `{'_error': ...}` e segue adiante. Antes
do fix, o pipeline podia terminar com status 'Parcial' (tratado como sucesso
pelos runners) MESMO quando o WriterAgent falhava e o Blueprint principal
(`Blueprint_Reversa_<repo>.md`) NÃO era escrito.

A correção (em `backend/reversa_orchestrator.py`):
  1. `_conteudo_blueprint_valido()` decide se o conteúdo do Blueprint é real
     (não vazio, não stub de erro);
  2. `_write_artifacts` grava `state['blueprint_ok']` conforme isso;
  3. `execute_full_pipeline` rebaixa o status para 'Falha' quando
     `blueprint_ok` é False (sem mascarar erro de clone, que é mais grave) e
     expõe `blueprint_ok` no dict de retorno.

Estes testes simulam um WriterAgent que retorna vazio/erro e verificam que o
pipeline NÃO reporta sucesso enganoso. São independentes de LLM/git: todos os
agentes são monkeypatchados por stubs determinísticos.
"""
from __future__ import annotations

import pytest

from backend.reversa_orchestrator import (
    ReversaOrchestrator,
    _conteudo_blueprint_valido,
)
import backend.reversa_orchestrator as orch_mod


# Nomes dos agentes importados em backend.reversa_orchestrator que precisam ser
# substituídos por stubs para o pipeline rodar sem LLM/git real.
_AGENTES = [
    "ScoutAgent",
    "ArchaeologistAgent",
    "DetectiveAgent",
    "ExplorerAgent",
    "ExtractSoulAgent",
    "ClarifyAgent",
    "TracerAgent",
    "ChroniclerAgent",
    "ArchitectAgent",
    "ReviewerAgent",
    "ReconstructorAgent",
    "DataMasterAgent",
    "DesignSystemAgent",
    "VisorAgent",
]


def _make_stub_agent(retorno: dict):
    """Cria uma classe-agente fake cujo .run() devolve `retorno`.

    Aceita qualquer combinação de args/kwargs no construtor (os agentes reais
    têm assinaturas variadas) — só nos interessa que `.run()` seja chamável.
    """

    class _StubAgent:
        def __init__(self, *args, **kwargs):
            pass

        def run(self):
            return dict(retorno)

    return _StubAgent


@pytest.fixture
def orchestrator(tmp_path):
    """Orchestrator isolado em tmp_path (não toca nos diretórios reais)."""
    return ReversaOrchestrator(
        workspace_dir=tmp_path / "ws",
        sdd_base=tmp_path / "sdd",
        state_base=tmp_path / "state",
    )


@pytest.fixture
def repo_local(tmp_path):
    """Diretório local mínimo para o pipeline analisar (sem clone)."""
    repo = tmp_path / "projeto_fake"
    repo.mkdir()
    (repo / "main.py").write_text("print('ola')\n", encoding="utf-8")
    return repo


def _patch_agentes(monkeypatch, *, writer_retorno: dict):
    """Substitui todos os agentes por stubs vazios e o WriterAgent pelo
    `writer_retorno` informado (cenário de falha)."""
    for nome in _AGENTES:
        monkeypatch.setattr(orch_mod, nome, _make_stub_agent({}))
    monkeypatch.setattr(orch_mod, "WriterAgent", _make_stub_agent(writer_retorno))


# ---------------------------------------------------------------------------
# Testes unitários do helper (rápidos, sem pipeline)
# ---------------------------------------------------------------------------

def test_helper_rejeita_vazio_e_none():
    assert _conteudo_blueprint_valido("") is False
    assert _conteudo_blueprint_valido(None) is False
    assert _conteudo_blueprint_valido("   \n  ") is False


def test_helper_rejeita_stub_de_erro():
    assert _conteudo_blueprint_valido("_Sem conteúdo gerado._") is False
    assert _conteudo_blueprint_valido("_error") is False
    assert _conteudo_blueprint_valido("erro: x") is False


def test_helper_aceita_conteudo_real():
    real = "# Blueprint Reversa\n\nDocumento consolidado com várias seções reais e descrições."
    assert _conteudo_blueprint_valido(real) is True


# ---------------------------------------------------------------------------
# Testes de integração do pipeline — o coração do D-4
# ---------------------------------------------------------------------------

def test_writer_vazio_nao_reporta_sucesso(monkeypatch, orchestrator, repo_local):
    """WriterAgent retorna {} (sem blueprint_md/sdd_md): pipeline NÃO pode
    reportar sucesso e blueprint_ok deve ser False."""
    _patch_agentes(monkeypatch, writer_retorno={})

    result = orchestrator.execute_full_pipeline(
        repo_url="",
        local_path=str(repo_local),
        doc_level="blueprint_only",
        skip_independent=True,
    )

    # blueprint_ok explícito e honesto
    assert result.get("blueprint_ok") is False
    # NÃO pode aparecer como sucesso (nem o legado 'Parcial', que os runners
    # tratavam como aceitável)
    assert result["status"] not in ("Sucesso", "Parcial")
    assert result["status"] == "Falha"

    # O arquivo principal NÃO deve ter sido gravado
    blueprint = orchestrator.sdd_base / result["repo_name"] / f"Blueprint_Reversa_{result['repo_name']}.md"
    assert not blueprint.exists()


def test_writer_com_erro_nao_reporta_sucesso(monkeypatch, orchestrator, repo_local):
    """WriterAgent devolve um stub de erro: mesmo comportamento honesto."""
    _patch_agentes(monkeypatch, writer_retorno={"_error": "falha simulada do writer"})

    result = orchestrator.execute_full_pipeline(
        repo_url="",
        local_path=str(repo_local),
        doc_level="blueprint_only",
        skip_independent=True,
    )

    assert result.get("blueprint_ok") is False
    assert result["status"] not in ("Sucesso", "Parcial")


def test_writer_ok_reporta_blueprint_ok(monkeypatch, orchestrator, repo_local):
    """Sanidade: quando o WriterAgent produz Blueprint real, blueprint_ok=True
    e o arquivo principal é gravado (garante que o fix não quebra o caso feliz)."""
    blueprint_real = (
        "# Blueprint Reversa do Projeto\n\n"
        "## Alma do Projeto\nConteúdo estratégico real.\n\n"
        "## Arquitetura\nDescrição detalhada o suficiente para passar na validação."
    )
    _patch_agentes(monkeypatch, writer_retorno={"blueprint_md": blueprint_real})

    result = orchestrator.execute_full_pipeline(
        repo_url="",
        local_path=str(repo_local),
        doc_level="blueprint_only",
        skip_independent=True,
    )

    assert result.get("blueprint_ok") is True
    assert result["status"] != "Falha"

    blueprint = orchestrator.sdd_base / result["repo_name"] / f"Blueprint_Reversa_{result['repo_name']}.md"
    assert blueprint.exists()
    assert "Blueprint Reversa do Projeto" in blueprint.read_text(encoding="utf-8")
