"""Testes TDD do synthetic prompt (Sprint 35).

Cobre:
  - generate_quick: extração determinística de seções do Blueprint
  - _extract_tech_stack, _extract_rules, _extract_purpose, _extract_patterns
  - generate_llm com mock — sucesso e fallback para quick
  - Endpoint GET /api/reversa/synthetic_prompt/{repo}
  - Modo inválido → 400, Blueprint inexistente → 404
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest


# ===========================================================
# Fixture: Blueprint exemplo
# ===========================================================

SAMPLE_BLUEPRINT = """## 🌟 Alma do Projeto

### 1. Propósito
Sistema de leilões em tempo real com lances assíncronos e auditoria contínua.

### 2. Padrões Macro
- Repository pattern em todos os módulos de persistência
- State machine explícita para Auctions (5 estados)
- CQRS para separar leituras e escritas

### 3. Trade-offs Assumidos
- Redis para cache (latência > consistência forte)

### 4. Filosofia de Design
Pragmatismo: prioriza performance percebida pelo usuário.

### 5. DNA Estratégico
Plataforma de leilões pragmática, otimizada para escala e latência baixa.

---

## Visão Geral

**Stack:** Python 3.11, FastAPI, PostgreSQL, Redis, Pytest

---

## Regras de Negócio

1. Lance só aceito se valor for maior que o maior lance atual do Auction
2. Auction fecha automaticamente em `scheduled_end`
3. Usuário precisa estar autenticado para fazer bidding
4. Admin pode fechar auction antes do prazo
5. Bid duplicado do mesmo usuário no mesmo segundo é rejeitado
6. Esta regra extra não deve aparecer no top-5

---

## Outras coisas

Lorem ipsum.
"""


@pytest.fixture
def blueprint_file(tmp_path: Path) -> Path:
    f = tmp_path / "Blueprint_Reversa_audit-sample.md"
    f.write_text(SAMPLE_BLUEPRINT, encoding="utf-8")
    return f


# ===========================================================
# generate_quick
# ===========================================================

def test_quick_extrai_purpose(blueprint_file):
    from backend.services.synthetic_prompt import generate_quick

    result = generate_quick(blueprint_file, "audit-sample")
    assert result.mode == "quick"
    assert "leilões" in result.prompt.lower() or "leiloes" in result.prompt.lower()
    assert "propósito" in result.sections_used


def test_quick_extrai_tech_stack(blueprint_file):
    from backend.services.synthetic_prompt import generate_quick, _extract_tech_stack

    bp_text = blueprint_file.read_text(encoding="utf-8")
    tech = _extract_tech_stack(bp_text)
    assert "Python 3.11" in tech or "Python" in " ".join(tech)
    assert "FastAPI" in tech
    assert "PostgreSQL" in tech
    assert "Redis" in tech

    result = generate_quick(blueprint_file, "audit-sample")
    assert "FastAPI" in result.prompt


def test_quick_extrai_regras_top5(blueprint_file):
    from backend.services.synthetic_prompt import generate_quick, _extract_rules

    bp_text = blueprint_file.read_text(encoding="utf-8")
    rules = _extract_rules(bp_text, max_rules=5)
    assert len(rules) == 5
    # Garante que regra #6 (limite estourado) NÃO aparece
    assert not any("não deve aparecer" in r for r in rules)
    # Garante que regra principal aparece
    assert any("maior lance atual" in r for r in rules)


def test_quick_extrai_padroes(blueprint_file):
    from backend.services.synthetic_prompt import _extract_patterns

    bp_text = blueprint_file.read_text(encoding="utf-8")
    patterns = _extract_patterns(bp_text)
    assert any("Repository" in p for p in patterns)
    assert any("State machine" in p or "state machine" in p.lower() for p in patterns)


def test_quick_prompt_estrutura(blueprint_file):
    """Prompt final deve ter seções esperadas e ser parseável."""
    from backend.services.synthetic_prompt import generate_quick

    result = generate_quick(blueprint_file, "audit-sample")
    p = result.prompt
    assert "audit-sample" in p
    assert "Stack obrigatória" in p
    assert "Regras de negócio" in p
    assert "Padrões arquiteturais" in p
    assert "Como começar" in p
    assert result.char_count > 200
    assert result.char_count == len(p)


def test_quick_sem_blueprint_levanta_filenotfound(tmp_path):
    from backend.services.synthetic_prompt import generate_quick

    fake = tmp_path / "naoexiste.md"
    with pytest.raises(FileNotFoundError):
        generate_quick(fake, "x")


# ===========================================================
# generate_llm
# ===========================================================

def test_llm_chama_call_ollama_text_e_devolve_resposta(blueprint_file):
    """Modo LLM: chamada bem-sucedida devolve texto polido."""
    from backend.services.synthetic_prompt import generate_llm

    polished = ("Olá! Quero recriar o sistema audit-sample. Você é o engenheiro "
                "que vai me ajudar. A stack obrigatória é Python 3.11 + FastAPI + "
                "PostgreSQL + Redis. As regras importantes são: lance só aceito "
                "se maior que o atual, auction fecha em scheduled_end automaticamente, "
                "e usuário precisa estar autenticado para fazer bid. Comece pelo "
                "modelo de dados e me pergunte o que estiver ambíguo.")
    with patch("backend.llm_analyzer._call_ollama_text", return_value=polished):
        result = generate_llm(blueprint_file, "audit-sample")

    assert result.mode == "llm"
    assert "audit-sample" in result.prompt
    assert result.char_count > 200
    assert result.fallback_reason == ""


def test_llm_fallback_para_quick_quando_llm_vazio(blueprint_file):
    """LLM retornando vazio → resultado vira modo quick com fallback_reason."""
    from backend.services.synthetic_prompt import generate_llm

    with patch("backend.llm_analyzer._call_ollama_text", return_value=""):
        result = generate_llm(blueprint_file, "audit-sample")

    assert result.mode == "quick"
    assert result.fallback_reason != ""


def test_llm_fallback_quando_llm_exception(blueprint_file):
    """LLM levantando exceção → fallback para quick, sem propagar."""
    from backend.services.synthetic_prompt import generate_llm

    with patch("backend.llm_analyzer._call_ollama_text",
                side_effect=Exception("connection refused")):
        result = generate_llm(blueprint_file, "audit-sample")

    assert result.mode == "quick"
    assert "connection refused" in result.fallback_reason


# ===========================================================
# Dispatcher generate()
# ===========================================================

def test_generate_default_mode_quick(blueprint_file):
    from backend.services.synthetic_prompt import generate

    result = generate(blueprint_file, "audit-sample")
    assert result.mode == "quick"


def test_generate_invalid_mode_cai_em_quick(blueprint_file):
    """Modo desconhecido vai para quick (não levanta)."""
    from backend.services.synthetic_prompt import generate

    result = generate(blueprint_file, "audit-sample", mode="banana")
    assert result.mode == "quick"


# ===========================================================
# Endpoint HTTP
# ===========================================================

def test_endpoint_modo_invalido_retorna_400():
    from fastapi.testclient import TestClient
    from backend.app import app

    client = TestClient(app)
    r = client.get("/api/reversa/synthetic_prompt/foo?mode=xyz")
    assert r.status_code == 400


def test_endpoint_blueprint_inexistente_404():
    from fastapi.testclient import TestClient
    from backend.app import app

    client = TestClient(app)
    r = client.get("/api/reversa/synthetic_prompt/repo-inexistente-xyz-999")
    assert r.status_code == 404


def test_endpoint_blueprint_existe_retorna_prompt(tmp_path, monkeypatch):
    """Cria Blueprint fake no sdd_base real e chama endpoint."""
    from fastapi.testclient import TestClient
    from backend.app import app
    from backend.reversa_orchestrator import get_default_orchestrator

    orch = get_default_orchestrator()
    repo = "_test_synthetic_e2e"
    sdd = orch.sdd_base / repo
    sdd.mkdir(parents=True, exist_ok=True)
    bp = sdd / f"Blueprint_Reversa_{repo}.md"
    bp.write_text(SAMPLE_BLUEPRINT, encoding="utf-8")

    try:
        client = TestClient(app)
        r = client.get(f"/api/reversa/synthetic_prompt/{repo}?mode=quick")
        assert r.status_code == 200
        data = r.json()
        assert data["mode"] == "quick"
        assert data["repo_name"] == repo
        assert "FastAPI" in data["prompt"]
        assert data["char_count"] > 100
    finally:
        bp.unlink()
        sdd.rmdir()
