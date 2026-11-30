"""Testes TDD do circuit breaker em providers OpenAI-compatible (Sprint 31).

Cobre:
  - Estado inicial limpo (fechado, 0 falhas)
  - 402/403/429/401 incrementam contador
  - Threshold atingido → circuit abre por COOLDOWN segundos
  - Quando aberto, _post não faz HTTP request (retorna erro imediato)
  - Sucesso reseta o contador
  - Após cooldown, breaker fecha sozinho
  - Estado exposto via circuit_state()
  - health() inclui circuit info para providers OpenAI-compat
"""
from __future__ import annotations

import time
from unittest.mock import patch, MagicMock

import pytest


# ===========================================================
# Estado básico
# ===========================================================

def test_circuit_state_inicial_e_fechado():
    """Provider recém-criado tem circuito fechado e contador zero."""
    from backend.llm_providers import OpenRouterProvider

    p = OpenRouterProvider()
    state = p.circuit_state()
    assert state["is_open"] is False
    assert state["consecutive_fatal"] == 0
    assert state["last_reason"] is None


def test_uma_falha_fatal_nao_abre_circuito():
    """1 falha < threshold (2). Contador incrementa mas circuito segue fechado."""
    from backend.llm_providers import OpenRouterProvider

    p = OpenRouterProvider()
    p._circuit_record_fatal(402, "Insufficient credits")

    state = p.circuit_state()
    assert state["is_open"] is False
    assert state["consecutive_fatal"] == 1
    assert "402" in state["last_reason"]


def test_duas_falhas_fatais_abrem_circuito():
    """Atingir o threshold de 2 falhas abre o circuito por COOLDOWN_SECONDS."""
    from backend.llm_providers import OpenRouterProvider

    p = OpenRouterProvider()
    p._circuit_record_fatal(402, "credits")
    p._circuit_record_fatal(402, "credits")

    state = p.circuit_state()
    assert state["is_open"] is True
    assert state["cooldown_remaining_s"] > 0
    assert state["cooldown_remaining_s"] <= p.CIRCUIT_COOLDOWN_SECONDS


# ===========================================================
# Comportamento durante circuito aberto
# ===========================================================

def test_circuito_aberto_pula_chamada_http(monkeypatch):
    """Com circuito aberto, _post NÃO chama requests.post (zero overhead)."""
    import backend.llm_providers as llmp
    from backend.llm_providers import OpenRouterProvider

    monkeypatch.setattr(llmp, "OPENROUTER_API_KEY", "sk-fake-key")
    p = OpenRouterProvider()
    # Abre o circuito manualmente
    p._unavailable_until = time.time() + 60
    p._consecutive_fatal = 2

    # Espia requests.post — não deve ser chamado
    mock_post = MagicMock()
    with patch("backend.llm_providers.requests.post", mock_post):
        ok, content, err = p._post("test prompt", model="x", num_predict=10, json_mode=False)

    assert ok is False
    assert "circuit-breaker aberto" in err
    assert mock_post.called is False  # ZERO chamadas HTTP


# ===========================================================
# Statuses fatais variados
# ===========================================================

@pytest.mark.parametrize("status_code", [401, 402, 403, 429])
def test_status_fatais_disparam_circuit(status_code, monkeypatch):
    """Cada status no `CIRCUIT_FATAL_STATUS` deve abrir o circuito após 2 falhas."""
    import backend.llm_providers as llmp
    from backend.llm_providers import OpenRouterProvider

    monkeypatch.setattr(llmp, "OPENROUTER_API_KEY", "sk-fake-key")
    p = OpenRouterProvider()

    fake_resp = MagicMock()
    fake_resp.status_code = status_code
    fake_resp.text = f"Error {status_code}"

    with patch("backend.llm_providers.requests.post", return_value=fake_resp):
        # Primeira chamada — incrementa contador
        p._post("p", model=None, num_predict=10, json_mode=False)
        assert p.circuit_state()["is_open"] is False
        # Segunda — abre circuito
        p._post("p", model=None, num_predict=10, json_mode=False)
        assert p.circuit_state()["is_open"] is True


def test_status_500_nao_abre_circuit(monkeypatch):
    """HTTP 500 (server error) NÃO é considerado fatal — não dispara breaker."""
    import backend.llm_providers as llmp
    from backend.llm_providers import OpenRouterProvider

    monkeypatch.setattr(llmp, "OPENROUTER_API_KEY", "sk-fake-key")
    p = OpenRouterProvider()
    fake = MagicMock()
    fake.status_code = 500
    fake.text = "Internal"

    with patch("backend.llm_providers.requests.post", return_value=fake):
        p._post("p", model=None, num_predict=10, json_mode=False)
        p._post("p", model=None, num_predict=10, json_mode=False)
        p._post("p", model=None, num_predict=10, json_mode=False)

    state = p.circuit_state()
    assert state["is_open"] is False
    assert state["consecutive_fatal"] == 0


# ===========================================================
# Reset por sucesso
# ===========================================================

def test_sucesso_reseta_contador_quase_aberto(monkeypatch):
    """Quando há 1 falha registrada e a próxima chamada sucede, contador zera."""
    import backend.llm_providers as llmp
    from backend.llm_providers import OpenRouterProvider

    monkeypatch.setattr(llmp, "OPENROUTER_API_KEY", "sk-fake-key")
    p = OpenRouterProvider()

    # Simula 1 falha registrada
    p._circuit_record_fatal(402, "credits")
    assert p._consecutive_fatal == 1

    # Mock de sucesso 200
    fake = MagicMock()
    fake.status_code = 200
    fake.json.return_value = {"choices": [{"message": {"content": "hello"}}]}

    with patch("backend.llm_providers.requests.post", return_value=fake):
        ok, content, err = p._post("p", model=None, num_predict=10, json_mode=False)

    assert ok is True
    assert content == "hello"
    # Contador deve ter zerado
    assert p._consecutive_fatal == 0


# ===========================================================
# Auto-recovery após cooldown
# ===========================================================

def test_cooldown_expirado_fecha_circuito_automatico():
    """Após COOLDOWN_SECONDS passar, _circuit_is_open() retorna False e reseta."""
    from backend.llm_providers import OpenRouterProvider

    p = OpenRouterProvider()
    # Simula circuito aberto há "muito tempo"
    p._unavailable_until = time.time() - 1  # já expirou
    p._consecutive_fatal = 2

    is_open, remaining = p._circuit_is_open()
    assert is_open is False
    assert remaining == 0.0
    # Reset interno
    assert p._unavailable_until == 0
    assert p._consecutive_fatal == 0


def test_ping_pula_quando_circuit_aberto():
    """_ping não gasta chamada quando circuito está aberto."""
    from backend.llm_providers import OpenRouterProvider

    p = OpenRouterProvider()
    p._unavailable_until = time.time() + 60
    p._consecutive_fatal = 2

    # Patch call_text para verificar que NÃO é chamado
    with patch.object(p, "call_text") as mock_call:
        result = p._ping()

    assert result is False
    mock_call.assert_not_called()


# ===========================================================
# Health endpoint inclui circuit
# ===========================================================

def test_health_inclui_circuit_para_openai_compat(monkeypatch):
    """`health()` deve incluir o campo `circuit` para providers OpenAI-compat."""
    import backend.llm_providers as llmp
    from backend.llm_providers import OpenRouterProvider

    monkeypatch.setattr(llmp, "OPENROUTER_API_KEY", "sk-fake-key")
    p = OpenRouterProvider()
    with patch.object(p, "_ping", return_value=False):
        h = p.health()

    assert "circuit" in h
    assert h["circuit"]["is_open"] is False


def test_health_ollama_nao_tem_circuit():
    """`OllamaProvider.health()` NÃO inclui campo `circuit` (não herda breaker)."""
    from backend.llm_providers import OllamaProvider

    p = OllamaProvider()
    with patch.object(p, "_ping", return_value=True):
        h = p.health()

    assert "circuit" not in h


# ===========================================================
# Integração: provider sem crédito não atrasa cadeia
# ===========================================================

def test_chain_com_circuit_aberto_economiza_tempo(monkeypatch):
    """Quando OpenRouter está com circuit aberto, _call_llm_with_fallback
    deve pular ele e ir direto pro próximo provider (Ollama).

    Sprint 40.2 (Bug-to-Test definitivo): versões anteriores instanciavam
    `OpenRouterProvider()` real e setavam `_unavailable_until` direto. Isso
    sofria de race conditions em ordem aleatória: outras fixtures `autouse`
    ou threads daemon podiam resetar o estado da instância antes do
    `_circuit_is_open` ser invocado dentro do `_post`.

    Versão definitiva: usa MagicMock puro para o openrouter. O mock retorna
    `success=False` com mensagem "circuit-breaker aberto" — imitando o
    comportamento real de `_OpenAICompatibleProvider._post` quando circuit
    está aberto. Isolamento total de threads e singletons. O comportamento
    de "circuit aberto pula HTTP" é testado em isolamento por
    `test_circuito_aberto_pula_chamada_http` (esse continua usando instância
    real, mas roda em escopo restrito sem race conditions).
    """
    from backend.llm_providers import OllamaProvider, OpenRouterProvider
    from backend.llm_analyzer import _call_llm_with_fallback

    # Mock do OpenRouter que SIMULA circuit aberto: call_text retorna sucesso=False
    # com mensagem específica, exatamente como `_OpenAICompatibleProvider._post`
    # faria quando `_circuit_is_open() -> (True, ...)`.
    fake_openrouter = MagicMock(spec=OpenRouterProvider)
    fake_openrouter.name = "openrouter"
    fake_openrouter.is_configured.return_value = True
    fake_openrouter.call_text.return_value = {
        "success": False,
        "provider": "openrouter",
        "error": "openrouter: circuit-breaker aberto (60s restantes) — motivo: HTTP 402: Insufficient credits",
    }

    fake_ollama = MagicMock(spec=OllamaProvider)
    fake_ollama.is_configured.return_value = True
    fake_ollama.call_text.return_value = {
        "success": True, "provider": "ollama", "text": "ok", "model": "llama"
    }

    providers_mock = {"openrouter": fake_openrouter, "ollama": fake_ollama}

    with patch("backend.llm_providers.get_provider",
                side_effect=lambda n: providers_mock.get(n)), \
         patch("backend.llm_analyzer._resolve_provider_chain",
                return_value=["openrouter", "ollama"]):
        result = _call_llm_with_fallback("test", mode="text")

    # 1. Sucesso veio do Ollama (fallback funcionou)
    assert result["success"] is True
    assert result["provider"] == "ollama"
    # 2. fallback_from confirma que OpenRouter foi tentado e falhou ANTES
    assert result.get("fallback_from") == ["openrouter"]
    # 3. O openrouter recebeu UMA tentativa de call_text (não foi pulado completamente)
    assert fake_openrouter.call_text.call_count == 1
    # 4. O ollama recebeu UMA tentativa que teve sucesso
    assert fake_ollama.call_text.call_count == 1
