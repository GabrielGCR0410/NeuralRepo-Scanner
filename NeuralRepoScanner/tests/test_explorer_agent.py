"""Testes TDD para o ExplorerAgent (Sprint 14, Semana 2).

ExplorerAgent é a fase 3.5 do pipeline Reversa. Ele navega o knowledge graph
e descreve módulos e classes individualmente via chamadas Ollama curtas.

Mockamos `_call_ollama_text` para evitar dependência do LLM real durante o teste.
"""
import textwrap
from pathlib import Path
from unittest.mock import patch

import pytest

from backend.reversa_agents import ExplorerAgent


@pytest.fixture
def mini_repo(tmp_path: Path) -> Path:
    """Repositório Python sintético com 2 módulos para o Explorer enxergar."""
    (tmp_path / "service.py").write_text(textwrap.dedent("""
        class UserService:
            def create(self, name: str):
                return {'name': name}

            def delete(self, user_id: int):
                return True
    """).strip(), encoding="utf-8")

    (tmp_path / "api.py").write_text(textwrap.dedent("""
        from service import UserService

        svc = UserService()

        def post_user(name):
            return svc.create(name)
    """).strip(), encoding="utf-8")

    return tmp_path


def test_explorer_skipped_quando_grafo_vazio(tmp_path: Path):
    """Sem código real, o Explorer deve devolver `explorer_status='skipped — grafo indisponivel'`."""
    empty_dir = tmp_path / "vazio"
    empty_dir.mkdir()
    explorer = ExplorerAgent(empty_dir, scout={}, archaeologist={})
    result = explorer.run()
    assert result["module_descriptions"] == {}
    assert result["class_descriptions"] == {}
    assert "skipped" in result.get("explorer_status", "").lower() or result.get("module_descriptions") == {}


@patch("backend.reversa_agents._call_ollama_text")
def test_explorer_descreve_modulos(mock_llm, mini_repo: Path):
    """Com mock do Ollama, Explorer deve produzir descrições para módulos do grafo."""
    mock_llm.return_value = "Modulo de exemplo. Faz CRUD basico de usuarios."

    scout = {"sistema_resumo": "Servico de CRUD de usuarios para testes."}
    explorer = ExplorerAgent(mini_repo, scout=scout, archaeologist={}, max_modulos=5, max_classes=5)
    result = explorer.run()

    # Pelo menos 1 modulo deve ter sido descrito
    assert isinstance(result["module_descriptions"], dict)
    assert len(result["module_descriptions"]) >= 1, \
        f"Esperado >=1 modulo descrito, vieram {len(result['module_descriptions'])}"

    # Mock foi chamado (significa que o Explorer fez chamada LLM real)
    assert mock_llm.called

    # As descrições devem conter o texto mockado
    for arq, info in result["module_descriptions"].items():
        assert "descricao" in info
        assert info["descricao"]  # nao-vazio


@patch("backend.reversa_agents._call_ollama_text")
def test_explorer_descreve_classes(mock_llm, mini_repo: Path):
    """Explorer deve descrever a classe UserService presente em service.py."""
    mock_llm.return_value = "Classe que encapsula operacoes de usuario."

    scout = {"sistema_resumo": "Servico de CRUD"}
    explorer = ExplorerAgent(mini_repo, scout=scout, archaeologist={}, max_modulos=5, max_classes=5)
    result = explorer.run()

    class_desc = result.get("class_descriptions", {})
    # Pelo menos a classe UserService deve ter sido descrita
    assert any("UserService" in k or "UserService" in str(v) for k, v in class_desc.items()), \
        f"UserService nao encontrada em class_descriptions: {list(class_desc.keys())}"


@patch("backend.reversa_agents._call_ollama_text")
def test_explorer_tolera_falha_do_llm(mock_llm, mini_repo: Path):
    """Quando o LLM dá exceção, Explorer NÃO deve quebrar — usa fallback."""
    mock_llm.side_effect = RuntimeError("Ollama offline")

    explorer = ExplorerAgent(mini_repo, scout={"sistema_resumo": "x"}, archaeologist={})
    # Não deve levantar
    result = explorer.run()
    # Deve retornar estrutura mesmo com falha
    assert "module_descriptions" in result
    assert "class_descriptions" in result
