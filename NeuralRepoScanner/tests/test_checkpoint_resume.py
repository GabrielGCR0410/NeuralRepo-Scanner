"""Regressão H-2 — checkpoint envenenado / re-execução de fase falha no resume.

Bug (H-2): no `except` de `_executar_fase_core`, a fase que FALHOU era marcada
ao mesmo tempo em `phase_errors[nome]` E em `completed_phases`. Na RETOMADA, o
guard inicial `if nome in completed: return` pulava a fase falha para sempre —
o erro ficava congelado no `state.json` e nunca era re-tentado.

Correção (em `backend/reversa_orchestrator.py`):
  1. O `except` NÃO adiciona mais a fase a `completed` (só a `phase_errors`).
  2. No início de `execute_full_pipeline`, após carregar o checkpoint, podamos
     de `completed` toda fase presente em `phase_errors` (compat com state.json
     já envenenado por versões antigas) — só a interseção (fases REALMENTE com
     erro), nunca fases OK.
  3. Resultado: a fase falha RE-EXECUTA no resume; o gate de status já era
     honesto (n_errors==0 exigido para 'Sucesso'), então uma run fresca com 1
     fase falha continua não sendo 'Sucesso'.

Determinísticos e SEM rede/LLM: todos os agentes são stubs; o WriterAgent é um
stub que LEVANTA exceção para exercitar o ramo de erro.
"""
from __future__ import annotations

import json

import pytest

from backend.reversa_orchestrator import ReversaOrchestrator
import backend.reversa_orchestrator as orch_mod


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
    class _StubAgent:
        def __init__(self, *args, **kwargs):
            pass

        def run(self):
            return dict(retorno)

    return _StubAgent


def _make_raising_agent(msg: str):
    """Agente cujo .run() levanta — para exercitar o except de _executar_fase_core."""

    class _RaisingAgent:
        def __init__(self, *args, **kwargs):
            pass

        def run(self):
            raise RuntimeError(msg)

    return _RaisingAgent


@pytest.fixture
def orchestrator(tmp_path):
    return ReversaOrchestrator(
        workspace_dir=tmp_path / "ws",
        sdd_base=tmp_path / "sdd",
        state_base=tmp_path / "state",
    )


@pytest.fixture
def repo_local(tmp_path):
    repo = tmp_path / "projeto_fake"
    repo.mkdir()
    (repo / "main.py").write_text("print('ola')\n", encoding="utf-8")
    return repo


def _patch_agentes(monkeypatch, *, writer):
    """Stubs vazios para todos os agentes; WriterAgent definido pelo chamador."""
    for nome in _AGENTES:
        monkeypatch.setattr(orch_mod, nome, _make_stub_agent({}))
    monkeypatch.setattr(orch_mod, "WriterAgent", writer)


# ---------------------------------------------------------------------
# (1) O except NÃO marca a fase falha como concluída
# ---------------------------------------------------------------------

def test_fase_falha_nao_entra_em_completed(monkeypatch, orchestrator, repo_local):
    """WriterAgent levanta → 'writer' fica em phase_errors e NÃO em completed."""
    _patch_agentes(monkeypatch, writer=_make_raising_agent("boom no writer"))

    result = orchestrator.execute_full_pipeline(
        repo_url="",
        local_path=str(repo_local),
        doc_level="blueprint_only",
        skip_independent=True,
    )

    assert "writer" in result["phase_errors"], "writer deveria estar em phase_errors"
    assert "writer" not in result["completed_phases"], (
        "REGRESSÃO H-2: fase falha NÃO pode ser marcada como concluída"
    )
    # Gate honesto: run fresca com 1 fase falha não vira 'Sucesso'.
    assert result["status"] != "Sucesso"

    # O state.json persistido também reflete isso (base para o resume).
    state_file = orchestrator._state_file(result["repo_name"])
    assert state_file.exists()
    persisted = json.loads(state_file.read_text(encoding="utf-8"))
    assert "writer" in persisted.get("phase_errors", {})
    assert "writer" not in persisted.get("completed_phases", [])


# ---------------------------------------------------------------------
# (2) Resume com state.json ENVENENADO (writer em completed E phase_errors)
# ---------------------------------------------------------------------

def test_resume_poda_fase_falha_de_completed(monkeypatch, orchestrator, repo_local):
    """Estado antigo/envenenado: 'writer' aparece em completed E em phase_errors.

    Após a poda no início de execute_full_pipeline, 'writer' NÃO deve constar em
    completed → seria re-executada. Aqui o WriterAgent (agora) tem sucesso, logo
    na retomada 'writer' deve sair de phase_errors e entrar em completed.
    """
    repo_name = repo_local.name

    # Forja um checkpoint envenenado no disco, no formato da versão antiga.
    poisoned = {
        "version": "1.3.0",
        "repo_name": repo_name,
        "doc_level": "blueprint_only",
        "completed_phases": ["scout", "writer"],  # writer marcado como concluído (bug)
        "phase_errors": {"writer": "falha antiga congelada"},  # e também como erro
        "artifacts": {"scout": {}, "writer": {"_error": "falha antiga congelada"}},
    }
    state_file = orchestrator._state_file(repo_name)
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(json.dumps(poisoned, ensure_ascii=False), encoding="utf-8")

    blueprint_real = (
        "# Blueprint Reversa do Projeto\n\n"
        "## Alma do Projeto\nConteúdo estratégico real e suficientemente longo.\n\n"
        "## Arquitetura\nDescrição detalhada o bastante para passar na validação."
    )
    _patch_agentes(monkeypatch, writer=_make_stub_agent({"blueprint_md": blueprint_real}))

    result = orchestrator.execute_full_pipeline(
        repo_url="",
        local_path=str(repo_local),
        doc_level="blueprint_only",
        skip_independent=True,
    )

    # A poda removeu 'writer' de completed → foi re-executada com sucesso.
    assert "writer" not in result["phase_errors"], (
        "writer deveria ter sido re-executado e saído de phase_errors"
    )
    assert "writer" in result["completed_phases"], (
        "após re-execução bem-sucedida, writer deve constar em completed"
    )
    assert result.get("blueprint_ok") is True
    assert result["status"] != "Falha"


def test_resume_refaz_fase_que_continua_falhando(monkeypatch, orchestrator, repo_local):
    """Resume de checkpoint envenenado onde o WriterAgent CONTINUA falhando.

    A fase deve RE-EXECUTAR (não ser pulada) e o erro deve ser reportado de novo
    — provando que a poda força a re-tentativa em vez de congelar o estado.
    """
    repo_name = repo_local.name

    poisoned = {
        "version": "1.3.0",
        "repo_name": repo_name,
        "doc_level": "blueprint_only",
        "completed_phases": ["scout", "writer"],
        "phase_errors": {"writer": "falha antiga congelada"},
        "artifacts": {"scout": {}, "writer": {"_error": "falha antiga congelada"}},
    }
    state_file = orchestrator._state_file(repo_name)
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(json.dumps(poisoned, ensure_ascii=False), encoding="utf-8")

    # Marcador novo para provar que .run() foi de fato re-executado nesta run.
    _patch_agentes(monkeypatch, writer=_make_raising_agent("falha NOVA na retomada"))

    result = orchestrator.execute_full_pipeline(
        repo_url="",
        local_path=str(repo_local),
        doc_level="blueprint_only",
        skip_independent=True,
    )

    # Re-executou (não pulou) e voltou a falhar → continua em phase_errors,
    # com a mensagem NOVA (prova de re-execução), e fora de completed.
    assert "writer" in result["phase_errors"]
    assert "falha NOVA na retomada" in result["phase_errors"]["writer"]
    assert "writer" not in result["completed_phases"]
    assert result["status"] != "Sucesso"
