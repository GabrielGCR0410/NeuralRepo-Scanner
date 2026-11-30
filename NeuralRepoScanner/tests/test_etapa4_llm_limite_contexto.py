"""Etapa 4 (llm-analyzer#8) — _resolve_context_limit pegava o 1º prefixo do dict.

ACHADO: 'llama3.3:70b' casava a chave 'llama3' (Llama 3.0 = 8K) e 'gpt-4.1' casava
'gpt-4' (8K), embora as janelas reais sejam 128K e ~1M; IDs com 'vendor/' do
OpenRouter nunca casavam nada (32K). A guarda R1 de _call_llm_with_fallback
devolvia context_overflow para prompts de ~6.5K tokens nesses modelos, e o
escalonamento os pulava.

Air-gapped: provider dublado.
"""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from backend import llm_analyzer as A
from backend import llm_providers as P


@pytest.mark.parametrize("modelo, limite", [
    ("llama3.3:70b", 128000),
    ("llama3.3", 128000),
    ("gpt-4.1", 1000000),
    ("gpt-4.1-mini", 1000000),
    ("openai/gpt-4.1", 1000000),
    ("meta-llama/llama-3.3-70b-instruct", 128000),
    ("meta-llama/llama-3.1-8b-instruct", 128000),
    ("meta-llama/llama-3-8b-instruct", 8000),  # Llama 3.0 via OpenRouter
    ("openai/gpt-4o", 128000),
    ("google/gemini-2.5-flash", 1000000),
    ("anthropic/claude-sonnet-4.5", 200000),
    ("deepseek/deepseek-r1", 128000),
])
def test_limite_real_da_familia(modelo, limite):
    assert A._resolve_context_limit(modelo) == limite


@pytest.mark.parametrize("modelo, limite", [
    ("llama3:8b", 8000),                   # Llama 3.0 continua 8K
    ("llama3-instruct-8b:latest", 8000),
    ("gpt-4", 8000),
    ("gpt-4-0613", 8000),
    ("gpt-4o-mini", 128000),
    ("qwen2.5-coder:14b", 128000),         # empate de prefixo: ordem do dict (como antes)
    ("qwen2.5-coder:3b", 32000),
    ("deepseek-r1:14b", 128000),
    ("claude-3-opus-20240229", 200000),
    ("modelo-desconhecido-xyz:1b", A._DEFAULT_CTX),
    ("vendor/modelo-inexistente", A._DEFAULT_CTX),
    (None, A._DEFAULT_CTX),
])
def test_resultados_anteriores_preservados(modelo, limite):
    assert A._resolve_context_limit(modelo) == limite


def test_prompt_que_cabe_no_llama33_nao_e_bloqueado(monkeypatch):
    """Cenário do achado: 'x'*40000 (~11.5K tokens com a reserva) em llama3.3:70b."""
    fake = MagicMock()
    fake.is_configured.return_value = True
    fake.call_json.return_value = {"success": True, "provider": "ollama",
                                   "data": {"ok": 1}, "model": "llama3.3:70b"}
    monkeypatch.setattr(P, "get_provider", lambda n: fake)
    monkeypatch.setattr(A, "_resolve_provider_chain", lambda local_model_hint=False: ["ollama"])
    monkeypatch.setattr(A, "warn_if_model_on_cpu", lambda *a, **k: [])
    res = A._call_llm_with_fallback("x" * 40000, model="llama3.3:70b", mode="json")
    assert res.get("success") is True, res
    assert not res.get("context_overflow")
    fake.call_json.assert_called_once()
