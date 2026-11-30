"""Regressao: force_model end-to-end (escolha do usuario no advisor).

Pedido do usuario: poder ESCOLHER o modelo entre os top-5 E tambem INDICAR um
modelo livre (fora da lista) para Analise e Reversa.

Contrato:
- active_tasks[tid]["force_model"] sobrepoe o `model` da chamada LLM...
- ...SO no provider remoto escolhido (force_provider) ou em qualquer provider
  remoto se force_provider nao foi setado;
- NUNCA no Ollama (os ids OpenRouter nao existem la — quebraria a chamada local).

Testes batem direto em _call_llm_with_fallback com providers fake (sem rede).
"""
from __future__ import annotations

from unittest.mock import patch, MagicMock

import pytest

from backend import llm_analyzer as L
from backend.state import active_tasks, current_task_id


@pytest.fixture
def _task_ctx():
    """Cria uma task corrente isolada e limpa no fim."""
    tid = "test-force-model-task"
    active_tasks[tid] = {"status": "running"}
    token = current_task_id.set(tid)
    try:
        yield tid
    finally:
        current_task_id.reset(token)
        active_tasks.pop(tid, None)


def _fake_provider(name, capture):
    p = MagicMock()
    p.is_configured.return_value = True
    def _call_json(prompt, model=None, num_predict=1536):
        capture["model"] = model
        capture["provider"] = name
        return {"success": True, "provider": name, "data": {"ok": 1}, "model": model}
    p.call_json.side_effect = _call_json
    p.call_text.side_effect = lambda prompt, model=None, num_predict=3000: {
        "success": True, "provider": name, "text": "ok", "model": model}
    return p


class TestForceModel:
    def test_force_model_aplica_no_provider_remoto_escolhido(self, _task_ctx):
        active_tasks[_task_ctx]["force_provider"] = "openrouter"
        active_tasks[_task_ctx]["force_model"] = "anthropic/claude-opus-4"
        cap = {}
        with patch.object(L, "_resolve_provider_chain", return_value=["openrouter"]), \
             patch("backend.llm_providers.get_provider", return_value=_fake_provider("openrouter", cap)), \
             patch.object(L, "check_context_size", return_value={"limit": 200000, "estimated_input_tokens": 10, "reserved_output_tokens": 100}):
            res = L._call_llm_with_fallback("prompt", model="gpt-x", mode="json")
        assert res["success"] is True
        # O modelo efetivo foi o escolhido pelo usuario, nao o `model=` original
        assert cap["model"] == "anthropic/claude-opus-4"

    def test_force_model_NAO_aplica_no_ollama(self, _task_ctx):
        """Ollama nunca recebe um id OpenRouter — usaria o model original."""
        active_tasks[_task_ctx]["force_provider"] = "openrouter"
        active_tasks[_task_ctx]["force_model"] = "anthropic/claude-opus-4"
        cap = {}
        with patch.object(L, "_resolve_provider_chain", return_value=["ollama"]), \
             patch("backend.llm_providers.get_provider", return_value=_fake_provider("ollama", cap)), \
             patch.object(L, "check_context_size", return_value={"limit": 128000, "estimated_input_tokens": 10, "reserved_output_tokens": 100}):
            res = L._call_llm_with_fallback("prompt", model="deepseek-r1:32b", mode="json")
        assert res["success"] is True
        # Ollama manteve o modelo original (NAO o id OpenRouter)
        assert cap["model"] == "deepseek-r1:32b"

    def test_sem_force_model_usa_o_model_original(self, _task_ctx):
        cap = {}
        with patch.object(L, "_resolve_provider_chain", return_value=["openrouter"]), \
             patch("backend.llm_providers.get_provider", return_value=_fake_provider("openrouter", cap)), \
             patch.object(L, "check_context_size", return_value={"limit": 200000, "estimated_input_tokens": 10, "reserved_output_tokens": 100}):
            res = L._call_llm_with_fallback("prompt", model="modelo-original", mode="json")
        assert res["success"] is True
        assert cap["model"] == "modelo-original"

    def test_force_model_modelo_livre_arbitrario(self, _task_ctx):
        """Um modelo digitado livre (fora do top-5) tambem e respeitado."""
        active_tasks[_task_ctx]["force_provider"] = "openrouter"
        active_tasks[_task_ctx]["force_model"] = "x-ai/grok-4-fast"
        cap = {}
        with patch.object(L, "_resolve_provider_chain", return_value=["openrouter"]), \
             patch("backend.llm_providers.get_provider", return_value=_fake_provider("openrouter", cap)), \
             patch.object(L, "check_context_size", return_value={"limit": 200000, "estimated_input_tokens": 10, "reserved_output_tokens": 100}):
            res = L._call_llm_with_fallback("prompt", model=None, mode="json")
        assert cap["model"] == "x-ai/grok-4-fast"


class TestForceModelRequestModels:
    def test_analyze_request_aceita_force_model(self):
        from backend.routers.analyze import AnalyzeRequest
        r = AnalyzeRequest(url="https://github.com/x/y", force_model="anthropic/claude-opus-4")
        assert r.force_model == "anthropic/claude-opus-4"

    def test_reversa_requests_aceitam_force_model(self):
        from backend.routers.reversa import ReversaAnalyzeRequest, ReversaLocalRequest
        a = ReversaAnalyzeRequest(url="https://github.com/x/y", force_model="openai/gpt-5")
        assert a.force_model == "openai/gpt-5"
        b = ReversaLocalRequest(path="d:/Projetos/x", force_model="x-ai/grok-4")
        assert b.force_model == "x-ai/grok-4"


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
