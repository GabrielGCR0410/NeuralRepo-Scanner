import pytest
import os
import shutil
from unittest.mock import patch, MagicMock
import json

# The module doesn't exist yet, but TDD dictates we import it and see it fail.
try:
    from backend.reversa_orchestrator import ReversaOrchestrator
except ImportError:
    ReversaOrchestrator = None

@pytest.fixture
def temp_workspace(tmp_path):
    workspace = tmp_path / "reversa_workspace"
    workspace.mkdir()
    yield workspace
    shutil.rmtree(workspace, ignore_errors=True)

def test_reversa_clone_isolates_repository(temp_workspace):
    """
    Verifica se o orquestrador isola um repositório em diretório temporário para análise
    sem corromper a raiz.
    """
    if ReversaOrchestrator is None:
        pytest.fail("ReversaOrchestrator not implemented yet")

    orchestrator = ReversaOrchestrator(workspace_dir=str(temp_workspace))
    repo_url = "https://github.com/sandeco/reversa"

    # Mocking run_command to not actually clone during test, or we can just mock the whole clone function
    with patch("backend.reversa_orchestrator.subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(returncode=0)
        target_path = orchestrator.clone_target_repository(repo_url)

        assert mock_run.called
        assert "git" in mock_run.call_args[0][0]
        assert "clone" in mock_run.call_args[0][0]
        assert str(temp_workspace) in target_path

def test_reversa_scout_phase(temp_workspace):
    """
    Verifica se o orquestrador dispara a Fase 1 (Reconhecimento) e gera com sucesso o mapeamento.
    """
    if ReversaOrchestrator is None:
        pytest.fail("ReversaOrchestrator not implemented yet")

    orchestrator = ReversaOrchestrator(workspace_dir=str(temp_workspace))

    # Simula um repositório clonado
    repo_dir = temp_workspace / "mock_repo"
    repo_dir.mkdir()
    (repo_dir / "package.json").write_text('{"name": "mock"}')
    (repo_dir / "index.js").write_text('console.log("hello");')

    # A Fase 1 (Scout) deve gerar um arquivo surface.json na subpasta context
    result = orchestrator.run_scout_phase(str(repo_dir))

    assert result is True

    surface_file = repo_dir / ".reversa" / "context" / "surface.json"
    assert surface_file.exists()

    data = json.loads(surface_file.read_text())
    assert "architecture" in data or "files" in data
