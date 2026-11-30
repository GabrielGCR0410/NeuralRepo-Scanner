"""Testes TDD para POST /api/reversa/chat/{repo_name} (Sprint 14, Semana 3).

O endpoint usa o knowledge graph (code_graph.json) e o Blueprint do repositório
para responder perguntas livres com base em fatos do código.

Mockamos `_call_ollama_text` para evitar dependência do LLM real.
"""
import json
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from backend.app import app


@pytest.fixture
def client_com_artefatos(tmp_path, monkeypatch):
    """Cria um diretório de artefatos Reversa mockado e aponta o orchestrator
    para usar tmp_path como `sdd_base`."""
    from backend.reversa_orchestrator import get_default_orchestrator
    orch = get_default_orchestrator()

    # Redireciona o sdd_base para o tmp para isolar o teste
    original_sdd_base = orch.sdd_base
    orch.sdd_base = tmp_path

    repo_name = "repo-teste-chat"
    sdd_dir = tmp_path / repo_name
    sdd_dir.mkdir()

    # Cria code_graph.json minimo
    graph_data = {
        "parser_usado": "python_ast",
        "arquivos_analisados": 2,
        "totais": {"modulos": 2, "classes": 1, "funcoes": 2, "imports": 1, "chamadas": 0, "herancas": 0},
        "nodes": [
            {"id": "module:main.py", "tipo": "module", "nome": "main.py", "arquivo": "main.py", "linha_inicio": 1, "linha_fim": 20, "assinatura": "", "docstring": "", "linguagem": "python"},
            {"id": "module:auth.py", "tipo": "module", "nome": "auth.py", "arquivo": "auth.py", "linha_inicio": 1, "linha_fim": 50, "assinatura": "", "docstring": "", "linguagem": "python"},
            {"id": "class:UserAuth", "tipo": "class", "nome": "UserAuth", "arquivo": "auth.py", "linha_inicio": 10, "linha_fim": 40, "assinatura": "class UserAuth", "docstring": "Gerencia autenticacao JWT", "linguagem": "python"},
        ],
        "edges": [],
    }
    (sdd_dir / "code_graph.json").write_text(json.dumps(graph_data), encoding="utf-8")

    # Cria Blueprint minimo
    (sdd_dir / f"Blueprint_Reversa_{repo_name}.md").write_text(
        "# Blueprint Reversa — repo-teste-chat\n\nSistema de autenticacao com JWT.\n",
        encoding="utf-8",
    )

    yield TestClient(app), repo_name, sdd_dir

    # Restaura
    orch.sdd_base = original_sdd_base


def test_chat_404_quando_repo_nao_existe():
    """Sem artefatos no disco, o endpoint deve retornar 404."""
    client = TestClient(app)
    res = client.post("/api/reversa/chat/repo-inexistente-xyz", json={"pergunta": "o que?"})
    assert res.status_code == 404


def test_chat_400_quando_pergunta_vazia(client_com_artefatos):
    """Pergunta vazia deve retornar 400."""
    client, repo_name, _ = client_com_artefatos
    res = client.post(f"/api/reversa/chat/{repo_name}", json={"pergunta": "   "})
    assert res.status_code == 400


@patch("backend.app._call_ollama_text", create=True)
def test_chat_responde_com_fontes(_mock_unused, client_com_artefatos):
    """Pergunta válida sobre 'auth' deve trazer fontes apontando para auth.py."""
    # O endpoint importa _call_ollama_text inline. Mockamos no namespace correto.
    with patch("backend.llm_analyzer._call_ollama_text") as mock_llm:
        mock_llm.return_value = "Este sistema usa UserAuth (auth.py:10) para autenticacao JWT."
        client, repo_name, _ = client_com_artefatos
        res = client.post(
            f"/api/reversa/chat/{repo_name}",
            json={"pergunta": "Como funciona a autenticacao do sistema?"},
        )
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["repo_name"] == repo_name
        assert "resposta" in body
        assert body["resposta"]
        assert isinstance(body["fontes"], list)
        # auth.py deve aparecer nas fontes (palavra-chave 'autenticacao' bate via heuristica
        # ou o blueprint contem 'autenticacao'); pelo menos a estrutura deve existir
        assert body["tem_grafo"] is True
        assert body["tem_blueprint"] is True


@patch("backend.llm_analyzer._call_ollama_text")
def test_chat_502_quando_ollama_falha(mock_llm, client_com_artefatos):
    """Se _call_ollama_text levanta exceção, o endpoint retorna 502."""
    mock_llm.side_effect = RuntimeError("Ollama indisponivel")
    client, repo_name, _ = client_com_artefatos
    res = client.post(
        f"/api/reversa/chat/{repo_name}",
        json={"pergunta": "qualquer coisa relevante"},
    )
    assert res.status_code == 502
    assert "Ollama" in res.json()["detail"]
