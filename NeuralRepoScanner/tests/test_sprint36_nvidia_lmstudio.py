"""Testes TDD para NvidiaProvider + LMStudioProvider (Sprint 36).

Cobre:
  - Registro dos 2 novos providers em all_providers()
  - NVIDIA: configurado quando NVIDIA_API_KEY existe, default_model correto,
    payload Bearer token, herda circuit-breaker
  - LM Studio: is_configured() valida via HTTP GET /models (não chave),
    _ping não consome tokens, base_url customizável via env
  - LLM_PROVIDER_ORDER default inclui ambos
  - Cadeia ativa filtra LM Studio quando o servidor está offline
"""
from __future__ import annotations

from unittest.mock import patch, MagicMock

import pytest


# ===========================================================
# Registro
# ===========================================================

def test_all_providers_inclui_lmstudio_quarentena():
    # Sprint 42.A: Quarentena de PI — all_providers() expõe só os 3 permitidos
    # (ollama, lmstudio, openrouter). NVIDIA fica fora do registry ATIVO, mas
    # continua acessível via all_providers_unfiltered() (registry COMPLETO).
    from backend.llm_providers import all_providers, all_providers_unfiltered

    ps = all_providers()
    assert "lmstudio" in ps
    assert "nvidia" not in ps  # Sprint 42.A: Quarentena de PI — bloqueado no registry ativo
    # Total permitido após a quarentena
    assert len(ps) == 3  # Sprint 42.A: Quarentena de PI — antes 7, agora só ollama/lmstudio/openrouter
    # A classe NVIDIA ainda existe no registry completo (não-filtrado)
    assert "nvidia" in all_providers_unfiltered()  # Sprint 42.A: Quarentena de PI


def test_get_provider_resolve_lmstudio_e_bloqueia_nvidia():
    # Sprint 42.A: Quarentena de PI — get_provider() resolve só os permitidos.
    # lmstudio segue resolvendo; nvidia (fora da allowlist) retorna None.
    from backend.llm_providers import (
        get_provider,
        all_providers_unfiltered,
        NvidiaProvider,
        LMStudioProvider,
    )

    assert isinstance(get_provider("lmstudio"), LMStudioProvider)
    # Case-insensitive (provider permitido)
    assert isinstance(get_provider("LMStudio"), LMStudioProvider)

    # Sprint 42.A: Quarentena de PI — NVIDIA proibido → get_provider devolve None
    assert get_provider("nvidia") is None
    assert get_provider("NVIDIA") is None
    # A classe ainda existe no registry completo (não-filtrado)
    assert isinstance(all_providers_unfiltered()["nvidia"], NvidiaProvider)  # Sprint 42.A: Quarentena de PI


# ===========================================================
# NvidiaProvider
# ===========================================================

def test_nvidia_default_model_e_base_url(monkeypatch):
    # Comportamento de CLASSE — instancia direto (a classe ainda existe).
    import backend.llm_providers as llmp
    from backend.llm_providers import NvidiaProvider

    p = NvidiaProvider()
    assert p.base_url == "https://integrate.api.nvidia.com/v1"

    # Sprint 42.A: Quarentena de PI — sem fallback hardcoded; default_model
    # agora reflete NVIDIA_MODEL (vazio por default, sem 'meta/llama-3.1-405b').
    monkeypatch.setattr(llmp, "NVIDIA_MODEL", "")
    assert NvidiaProvider().default_model == ""  # Sprint 42.A: Quarentena de PI — default vazio
    # Quando NVIDIA_MODEL é setado no .env, vira o default_model
    monkeypatch.setattr(llmp, "NVIDIA_MODEL", "meta/llama-3.1-405b-instruct")
    assert "llama-3.1-405b" in NvidiaProvider().default_model  # Sprint 42.A: Quarentena de PI


def test_nvidia_is_configured_segue_api_key(monkeypatch):
    # Comportamento de CLASSE — instancia direto (a classe ainda existe).
    import backend.llm_providers as llmp
    from backend.llm_providers import NvidiaProvider

    # Sprint 42.A: Quarentena de PI — gate de allowlist tem precedência: mesmo
    # com chave válida, NVIDIA fora da allowlist nunca conta como configurado.
    monkeypatch.setattr(llmp, "QUARANTINE_ALLOWED_PROVIDERS", {"ollama", "lmstudio", "openrouter"})  # Sprint 42.A: Quarentena de PI
    monkeypatch.setattr(llmp, "NVIDIA_API_KEY", "nvapi-fake-123")
    assert NvidiaProvider().is_configured() is False  # bloqueado pelo gate, ignora a chave

    # Com NVIDIA reativada na allowlist, volta a seguir a presença da chave (lógica original)
    monkeypatch.setattr(llmp, "QUARANTINE_ALLOWED_PROVIDERS", {"ollama", "lmstudio", "openrouter", "nvidia"})  # Sprint 42.A: Quarentena de PI
    # Sem chave
    monkeypatch.setattr(llmp, "NVIDIA_API_KEY", "")
    assert NvidiaProvider().is_configured() is False

    # Com chave
    monkeypatch.setattr(llmp, "NVIDIA_API_KEY", "nvapi-fake-123")
    assert NvidiaProvider().is_configured() is True


def test_nvidia_envia_bearer_no_header(monkeypatch):
    """Chamada call_text deve incluir `Authorization: Bearer <NVIDIA_API_KEY>`.

    Comportamento INTERNO de classe (header Bearer + base_url) — a classe ainda
    existe. Sprint 42.A: como _post curto-circuita em is_configured(), reativamos
    NVIDIA na allowlist via monkeypatch para exercer o caminho HTTP real.
    """
    import backend.llm_providers as llmp
    from backend.llm_providers import NvidiaProvider

    # Sprint 42.A: Quarentena de PI — reativa NVIDIA só neste teste de classe
    monkeypatch.setattr(llmp, "QUARANTINE_ALLOWED_PROVIDERS", {"ollama", "lmstudio", "openrouter", "nvidia"})  # Sprint 42.A: Quarentena de PI
    monkeypatch.setattr(llmp, "NVIDIA_API_KEY", "nvapi-test-token")
    # Sprint 42.A: Quarentena de PI — default_model agora vem de NVIDIA_MODEL (sem hardcode)
    monkeypatch.setattr(llmp, "NVIDIA_MODEL", "meta/llama-3.1-405b-instruct")

    captured = {}
    fake = MagicMock()
    fake.status_code = 200
    fake.json.return_value = {"choices": [{"message": {"content": "hello"}}]}

    def fake_post(url, headers=None, json=None, **kwargs):
        captured["url"] = url
        captured["headers"] = headers
        captured["payload"] = json
        return fake

    with patch("backend.llm_providers.requests.post", side_effect=fake_post):
        result = NvidiaProvider().call_text("hi", num_predict=10)

    assert result["success"] is True
    assert captured["headers"]["Authorization"] == "Bearer nvapi-test-token"
    assert "integrate.api.nvidia.com" in captured["url"]
    assert captured["payload"]["model"]  # algum modelo default


def test_nvidia_usa_modelo_customizado_via_env(monkeypatch):
    """NVIDIA_MODEL no .env vira default_model do provider."""
    import backend.llm_providers as llmp
    from backend.llm_providers import NvidiaProvider

    monkeypatch.setattr(llmp, "NVIDIA_MODEL", "deepseek-ai/deepseek-r1")
    assert NvidiaProvider().default_model == "deepseek-ai/deepseek-r1"


def test_nvidia_herda_circuit_breaker():
    """NVIDIA usa o _OpenAICompatibleProvider — circuit-breaker da Sprint 31 funciona."""
    from backend.llm_providers import NvidiaProvider

    p = NvidiaProvider()
    state = p.circuit_state()
    assert state["is_open"] is False
    p._circuit_record_fatal(402, "no credits")
    p._circuit_record_fatal(402, "no credits")
    assert p.circuit_state()["is_open"] is True


# ===========================================================
# LMStudioProvider
# ===========================================================

def test_lmstudio_base_url_padrao():
    from backend.llm_providers import LMStudioProvider
    assert "1234" in LMStudioProvider().base_url


def test_lmstudio_base_url_customizavel_via_env(monkeypatch):
    import backend.llm_providers as llmp
    from backend.llm_providers import LMStudioProvider

    monkeypatch.setattr(llmp, "LM_STUDIO_URL", "http://10.0.0.5:8080/v1")
    assert LMStudioProvider().base_url == "http://10.0.0.5:8080/v1"


def test_lmstudio_is_configured_valida_servidor_via_http():
    """is_configured() faz GET /models — não checa apenas chave."""
    from backend.llm_providers import LMStudioProvider

    # Servidor respondendo 200
    fake_ok = MagicMock()
    fake_ok.status_code = 200
    with patch("backend.llm_providers.requests.get", return_value=fake_ok):
        assert LMStudioProvider().is_configured() is True

    # Servidor offline (conexão recusada)
    with patch("backend.llm_providers.requests.get",
                side_effect=Exception("connection refused")):
        assert LMStudioProvider().is_configured() is False

    # Servidor com 500 (deve ser interpretado como não OK)
    fake_err = MagicMock()
    fake_err.status_code = 500
    with patch("backend.llm_providers.requests.get", return_value=fake_err):
        assert LMStudioProvider().is_configured() is False


def test_lmstudio_ping_nao_gasta_tokens():
    """_ping usa GET /models em vez de call_text para não gerar inferência."""
    from backend.llm_providers import LMStudioProvider

    fake_ok = MagicMock()
    fake_ok.status_code = 200

    captured = {}
    def fake_get(url, **kwargs):
        captured["url"] = url
        return fake_ok

    p = LMStudioProvider()
    with patch("backend.llm_providers.requests.get", side_effect=fake_get):
        result = p._ping()

    assert result is True
    assert "/models" in captured["url"]


def test_lmstudio_default_model_segue_env(monkeypatch):
    import backend.llm_providers as llmp
    from backend.llm_providers import LMStudioProvider

    monkeypatch.setattr(llmp, "LM_STUDIO_MODEL", "")
    # Vazio → fallback "local-model"
    assert LMStudioProvider().default_model == "local-model"

    monkeypatch.setattr(llmp, "LM_STUDIO_MODEL", "llama-3.2-3b-instruct")
    assert LMStudioProvider().default_model == "llama-3.2-3b-instruct"


# ===========================================================
# Integração: cadeia ativa
# ===========================================================

def test_chain_default_inclui_lmstudio_em_ordem():
    """Default pós-Sprint 42.A (Quarentena de PI):
    apenas openrouter,ollama,lmstudio (NVIDIA/xAI/OpenAI/Google fora).

    Sprint 36 incluía NVIDIA na cadeia, mas a Quarentena
    do usuário removeu NVIDIA (LLM_PROVIDER_ORDER='openrouter,ollama,lmstudio').
    """
    from backend.config import LLM_PROVIDER_ORDER
    parts = [p.strip() for p in LLM_PROVIDER_ORDER.split(",")]
    assert "lmstudio" in parts
    assert "openrouter" in parts
    assert "ollama" in parts
    # Ordem: openrouter primeiro, depois locais
    assert parts.index("openrouter") < parts.index("ollama")


def test_resolve_chain_filtra_lmstudio_quando_offline(monkeypatch):
    """LM Studio fora do ar é removido da cadeia (is_configured retorna False)."""
    from backend.llm_analyzer import _resolve_provider_chain
    import backend.llm_providers as llmp

    # Mock: LM Studio offline (GET /models levanta exceção)
    monkeypatch.setattr(llmp, "NVIDIA_API_KEY", "")
    monkeypatch.setattr(llmp, "OPENROUTER_API_KEY", "")
    monkeypatch.setattr(llmp, "XAI_API_KEY", "")
    monkeypatch.setattr(llmp, "OPENAI_API_KEY", "")
    monkeypatch.setattr(llmp, "GOOGLE_GENERATIVE_AI_API_KEY", "")
    with patch("backend.llm_providers.requests.get",
                side_effect=Exception("conn refused")):
        chain = _resolve_provider_chain()

    # Sem nenhum remoto configurado e LM Studio offline → cai pra ollama
    assert "lmstudio" not in chain
    assert chain == ["ollama"]


def test_resolve_chain_inclui_lmstudio_quando_online(monkeypatch):
    """LM Studio respondendo → entra na cadeia na posição configurada."""
    from backend.llm_analyzer import _resolve_provider_chain
    import backend.llm_providers as llmp

    monkeypatch.setattr(llmp, "NVIDIA_API_KEY", "")
    monkeypatch.setattr(llmp, "OPENROUTER_API_KEY", "")
    monkeypatch.setattr(llmp, "XAI_API_KEY", "")
    monkeypatch.setattr(llmp, "OPENAI_API_KEY", "")
    monkeypatch.setattr(llmp, "GOOGLE_GENERATIVE_AI_API_KEY", "")

    fake_ok = MagicMock()
    fake_ok.status_code = 200
    with patch("backend.llm_providers.requests.get", return_value=fake_ok):
        chain = _resolve_provider_chain()

    assert "lmstudio" in chain
    # Ollama vem antes (posição da chain default)
    assert chain.index("ollama") < chain.index("lmstudio")


def test_endpoint_llm_providers_retorna_3_providers_quarentena():
    """GET /api/llm/providers expõe só os 3 providers permitidos (Quarentena de PI).

    Sprint 42.A: o endpoint usa all_providers() (registry ATIVO filtrado pela
    allowlist), então NVIDIA/xAI/OpenAI/Google não aparecem por default.
    """
    from fastapi.testclient import TestClient
    from backend.app import app

    client = TestClient(app)
    r = client.get("/api/llm/providers")
    assert r.status_code == 200
    nomes = {p["name"] for p in r.json()["providers"]}
    # Sprint 42.A: Quarentena de PI — antes 7 providers, agora só os permitidos
    assert nomes == {"ollama", "openrouter", "lmstudio"}
