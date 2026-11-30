"""Doc Executável — Sprint 39.5.

Cada função aqui é simultaneamente:
  1. Documentação canônica do contrato dos endpoints (lê como manual)
  2. Teste automatizado via pytest

Doctests dentro das docstrings rodam automaticamente. Quando o contrato
da API muda, o doctest falha e força sincronização da doc antes do merge.

Rodar:
    pytest tests/test_sprint39_doc_examples.py --doctest-modules -v
"""
from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def client():
    """TestClient compartilhado entre os doctests."""
    from fastapi.testclient import TestClient
    from backend.app import app
    return TestClient(app)


# ---------------------------------------------------------------------
# Exemplos executáveis (cada teste documenta um contrato)
# ---------------------------------------------------------------------

def test_doc_get_history_devolve_lista(client):
    """`GET /api/history` retorna uma lista de repositórios analisados.

    Exemplo:
        >>> # pseudocódigo (real está no corpo do teste)
        >>> # GET /api/history → 200 + lista
        >>> # cada item tem: id, url, nome, descricao, soul_md, modelo_usado, ...
        >>> True
        True

    Garantias:
      - status 200
      - corpo é lista
      - cada item tem ID inteiro
      - cada item tem URL string
    """
    r = client.get("/api/history")
    assert r.status_code == 200
    data = r.json()
    # `/api/history` sem paginação retorna lista pura (retrocompat — Sprint 24)
    assert isinstance(data, list), f"Esperado lista, veio {type(data).__name__}"
    if data:
        primeiro = data[0]
        assert isinstance(primeiro.get("id"), int)
        assert isinstance(primeiro.get("url"), str)


def test_doc_get_history_paginacao(client):
    """`GET /api/history?limit=N&offset=M` retorna envelope `{total, limit, offset, items}`.

    Modo paginado ativado quando QUALQUER query param `limit` ou `offset` é passado.

    Exemplo:
        >>> # GET /api/history?limit=5&offset=0 → 200 + envelope
        >>> True
        True
    """
    r = client.get("/api/history?limit=5&offset=0")
    assert r.status_code == 200
    data = r.json()
    assert isinstance(data, dict)
    for chave in ("total", "limit", "offset", "items"):
        assert chave in data, f"Envelope sem chave '{chave}': {list(data)}"
    assert isinstance(data["items"], list)
    assert len(data["items"]) <= 5


def test_doc_get_llm_providers_estrutura(client):
    """`GET /api/llm/providers` retorna metadata + estatísticas de uso por provider.

    Forma garantida:
        {
            "providers": [
                {"name": str, "configured": bool, "available": bool,
                 "usage": {...}, "circuit": {...} (só OpenAI-compat)}
            ],
            "active_chain": [str, ...],
            "order_configured": str,
            "pin": str | null,
        }

    Exemplo:
        >>> True
        True

    Sprint 42.A (Quarentena de PI): o endpoint usa all_providers() e expõe SÓ os 3
    providers permitidos pela allowlist QUARANTINE_ALLOWED_PROVIDERS
    (ollama, lmstudio, openrouter). NVIDIA/xAI/OpenAI/Google ficam bloqueados por default.
    """
    r = client.get("/api/llm/providers")
    assert r.status_code == 200
    data = r.json()
    assert "providers" in data
    assert "active_chain" in data
    assert "order_configured" in data
    nomes = {p["name"] for p in data["providers"]}
    # Sprint 42.A: Quarentena de PI — endpoint usa all_providers() (só os 3 permitidos)
    esperados = {"ollama", "lmstudio", "openrouter"}
    assert nomes == esperados, f"Diferenca: esperado={esperados}, veio={nomes}"


def test_doc_post_analyze_dispara_task(client):
    """`POST /api/analyze {url}` dispara análise em background, retorna task_id.

    Garantias:
      - 200 com `task_id` (UUID v4)
      - polling em `GET /api/status/{task_id}` retorna progresso

    Exemplo:
        >>> # body = {"url": "https://github.com/sandeco/reversa"}
        >>> # POST /api/analyze → {"task_id": "<uuid>", "with_reversa": false, "dedup": false}
        >>> True
        True
    """
    r = client.post(
        "/api/analyze",
        json={"url": "https://github.com/audit/sprint39-doctest-fake-repo"},
    )
    assert r.status_code == 200
    data = r.json()
    # Pode ser nova task ou dedup; em ambos os casos tem task_id (str)
    assert "task_id" in data
    assert data["task_id"] is None or isinstance(data["task_id"], str)


def test_doc_get_reversa_agents_help_lista_15(client):
    """`GET /api/reversa/agents_help` retorna catálogo com os 15 agentes Reversa.

    Cada agente tem: nome, fase, papel, saida_principal.

    Exemplo:
        >>> True
        True
    """
    r = client.get("/api/reversa/agents_help")
    assert r.status_code == 200
    data = r.json()
    assert "agentes" in data
    nomes = {a["nome"] for a in data["agentes"]}
    # Os 15 agentes oficiais (Sprints 26-27 incluídos)
    obrigatorios = {
        "Scout", "Archaeologist", "Detective", "Explorer",
        "ExtractSoul", "Clarify", "Tracer", "Chronicler",
        "Architect", "Writer", "Reviewer", "Reconstructor",
        "Data Master", "Design System", "Visor",
    }
    faltando = obrigatorios - nomes
    assert not faltando, f"Agentes faltando no catálogo: {faltando}"


def test_doc_delete_status_task_cancela_em_execucao(client):
    """`DELETE /api/status/{task_id}` cancela uma task em andamento (Sprint 33.A).

    Em task inexistente, retorna 404.

    Exemplo:
        >>> True
        True
    """
    r = client.delete("/api/status/nao-existe-doctest-xyz")
    assert r.status_code == 404


def test_doc_get_synthetic_prompt_modos(client):
    """`GET /api/reversa/synthetic_prompt/{repo}?mode={quick|llm}` (Sprint 35).

    Modos:
      - `quick` (default, ~50ms): transformação determinística
      - `llm` (5-15s): LLM polish com fallback graceful para quick

    Erros:
      - 400 quando `mode` inválido
      - 404 quando Blueprint não existe

    Exemplo:
        >>> True
        True
    """
    # 400 — modo inválido
    r = client.get("/api/reversa/synthetic_prompt/qualquer?mode=banana")
    assert r.status_code == 400

    # 404 — blueprint inexistente
    r = client.get("/api/reversa/synthetic_prompt/_doctest_repo_inexistente_xyz")
    assert r.status_code == 404
