"""Testes TDD para Sprint 18 — Modo Focus em Subpasta."""
from __future__ import annotations

import textwrap
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from backend.reversa_orchestrator import _focus_slug, _safe_repo_name


# ---------------------------------------------------------------------
# _focus_slug
# ---------------------------------------------------------------------

@pytest.mark.parametrize("input_path,expected", [
    ("cli/src/", "cli_src"),
    ("/cli/src/", "cli_src"),
    ("packages/auth", "packages_auth"),
    ("", ""),
    (None, ""),
    ("a/b/c", "a_b_c"),
    ("with spaces/foo", "with_spaces_foo"),
    ("./relative/", "._relative"),  # slugificação preserva caracteres seguros
    ("clean", "clean"),
])
def test_focus_slug(input_path, expected):
    assert _focus_slug(input_path or "") == expected


def test_focus_slug_remove_caracteres_inseguros():
    """Caracteres especiais ($, |, ?, etc.) devem ser removidos do slug."""
    assert _focus_slug("a$b|c?d") == "abcd"


# ---------------------------------------------------------------------
# execute_full_pipeline com focus_path (mockado para evitar LLM real)
# ---------------------------------------------------------------------

def test_focus_path_inexistente_levanta_excecao(tmp_path: Path):
    """Quando focus_path não existe dentro do repo, o pipeline deve falhar com mensagem clara."""
    from backend.reversa_orchestrator import ReversaOrchestrator

    fake_repo = tmp_path / "fake_repo"
    fake_repo.mkdir()
    (fake_repo / "README.md").write_text("teste", encoding="utf-8")

    orch = ReversaOrchestrator(
        workspace_dir=tmp_path / "ws",
        sdd_base=tmp_path / "sdd",
        state_base=tmp_path / "state",
    )

    result = orch.execute_full_pipeline(
        repo_url=str(fake_repo),
        doc_level="completo",
        local_path=str(fake_repo),
        focus_path="pasta/inexistente",
        skip_independent=True,
    )

    # Pipeline deve reportar erro (não levantar — _write_artifacts roda em finally)
    assert result["status"] == "Erro"
    assert "focus_path" in result.get("error", "").lower() or "inexistente" in result.get("error", "").lower()


def test_focus_path_aceito_quando_subpasta_existe(tmp_path: Path):
    """Pipeline com focus_path válido deve usar nome `<repo>__<slug>`."""
    from backend.reversa_orchestrator import ReversaOrchestrator

    # Cria estrutura: fake_repo/cli/src/main.py
    fake_repo = tmp_path / "fake_repo"
    sub = fake_repo / "cli" / "src"
    sub.mkdir(parents=True)
    (sub / "main.py").write_text("def x(): pass", encoding="utf-8")
    (fake_repo / "README.md").write_text("# Fake", encoding="utf-8")

    orch = ReversaOrchestrator(
        workspace_dir=tmp_path / "ws",
        sdd_base=tmp_path / "sdd",
        state_base=tmp_path / "state",
    )

    # Mocka todas as chamadas LLM dos agentes para não depender de Ollama real
    with patch("backend.reversa_agents._call_ollama", return_value={"success": True, "data": {}, "provider": "fake"}), \
         patch("backend.reversa_agents._call_ollama_text", return_value="texto sintético"):
        result = orch.execute_full_pipeline(
            repo_url=str(fake_repo),
            doc_level="essencial",
            local_path=str(fake_repo),
            focus_path="cli/src",
            skip_independent=True,
        )

    # repo_name deve ter sufixo __cli_src
    assert result.get("repo_name", "").endswith("__cli_src"), \
        f"Esperado __cli_src no repo_name, veio: {result.get('repo_name')}"
    # Pasta de artefatos deve refletir o focus
    assert "cli_src" in result.get("artifacts_dir", "")


# ---------------------------------------------------------------------
# Endpoint /api/reversa/analyze com focus_path
# ---------------------------------------------------------------------

def test_endpoint_analyze_aceita_focus_path():
    """POST /api/reversa/analyze {focus_path: ...} retorna o campo no body."""
    from backend.app import app
    client = TestClient(app)
    res = client.post(
        "/api/reversa/analyze",
        json={
            "url": "https://github.com/owner/repo",
            "doc_level": "completo",
            "focus_path": "cli/src",
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["focus_path"] == "cli/src"
    assert "task_id" in body


def test_endpoint_analyze_path_param():
    """POST /api/reversa/analyze/owner/repo/focus/path aceita rota com focus na URL."""
    from backend.app import app
    client = TestClient(app)
    res = client.post(
        "/api/reversa/analyze/myorg/myrepo/cli/src",
        json={"url": "https://github.com/myorg/myrepo", "doc_level": "essencial"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["owner"] == "myorg"
    assert body["repo"] == "myrepo"
    assert body["focus_path"] == "cli/src"


def test_endpoint_analyze_local_aceita_focus_path(tmp_path: Path, monkeypatch):
    """POST /api/reversa/analyze_local com focus_path retorna o campo.

    Sprint 38: sandbox check exige path dentro de PROJECTS_PATH.
    """
    from backend.app import app
    monkeypatch.setattr("backend.config.PROJECTS_PATH", str(tmp_path))
    client = TestClient(app)
    res = client.post(
        "/api/reversa/analyze_local",
        json={"path": str(tmp_path), "focus_path": "packages/auth"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["focus_path"] == "packages/auth"


# ---------------------------------------------------------------------
# Chat enriquecido com link (Sprint 18 — integração com URL patterns)
# ---------------------------------------------------------------------

def test_chat_enriquece_fontes_com_link(tmp_path, monkeypatch):
    """POST /api/reversa/chat deve injetar `link` em cada fonte quando o repo tem URL."""
    import json
    from backend.reversa_orchestrator import get_default_orchestrator

    orch = get_default_orchestrator()
    original_sdd_base = orch.sdd_base
    orch.sdd_base = tmp_path

    repo_name = "repo-link-test"
    sdd_dir = tmp_path / repo_name
    sdd_dir.mkdir()

    graph_data = {
        "parser_usado": "python_ast",
        "arquivos_analisados": 1,
        "totais": {"modulos": 1, "classes": 1, "funcoes": 0, "imports": 0, "chamadas": 0, "herancas": 0},
        "nodes": [
            {"id": "class:UserAuth", "tipo": "class", "nome": "UserAuth", "arquivo": "auth.py",
             "linha_inicio": 10, "linha_fim": 40, "assinatura": "class UserAuth", "docstring": "Gerencia JWT", "linguagem": "python"},
        ],
        "edges": [],
    }
    (sdd_dir / "code_graph.json").write_text(json.dumps(graph_data), encoding="utf-8")
    (sdd_dir / f"Blueprint_Reversa_{repo_name}.md").write_text("# Blueprint sobre auth", encoding="utf-8")

    # Cadastra esse repo no banco com URL do GitHub para o enriquecimento funcionar
    from backend.database import SessionLocal, RepositorioAnalisado
    db = SessionLocal()
    try:
        db.add(RepositorioAnalisado(
            url="https://github.com/foo/repo-link-test",
            nome=repo_name,
            descricao="teste",
            fonte="github",
            default_branch="main",
        ))
        db.commit()

        from fastapi.testclient import TestClient
        from backend.app import app
        client = TestClient(app)

        with patch("backend.llm_analyzer._call_ollama_text",
                   return_value="Sistema usa UserAuth (auth.py:10) para JWT."):
            res = client.post(
                f"/api/reversa/chat/{repo_name}",
                # Inclui literal que existe no nó (auth.py) para casar com palavra-chave
                json={"pergunta": "Como funciona o UserAuth para autenticacao JWT?"},
            )

        assert res.status_code == 200, res.text
        body = res.json()
        assert body["fontes"]
        # Sprint 18: cada fonte deve ter o campo `link`
        for f in body["fontes"]:
            assert "link" in f, f"Fonte sem 'link': {f}"
            if f.get("arquivo"):
                assert f["link"].startswith("https://github.com/foo/repo-link-test/blob/main/")
    finally:
        # Limpa o registro de teste
        row = db.query(RepositorioAnalisado).filter(
            RepositorioAnalisado.url == "https://github.com/foo/repo-link-test"
        ).first()
        if row:
            db.delete(row)
            db.commit()
        db.close()
        orch.sdd_base = original_sdd_base
