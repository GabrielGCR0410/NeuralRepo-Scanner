"""Etapa 4 (llm-analyzer#9) — force_model sem force_provider chegava ao LM Studio.

ACHADO: o contrato (tests/test_force_model.py) diz que o modelo escolhido no
advisor vale só no provider remoto escolhido, ou em QUALQUER provider REMOTO se
force_provider não foi setado. A guarda só excluía 'ollama': com
POST /api/analyze {force_model: 'anthropic/claude-sonnet-4.5'} (sem
force_provider), o LM Studio — provider LOCAL — recebia o id do OpenRouter.

Air-gapped: providers dublados (MagicMock) e chain fixa.
"""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from backend import llm_analyzer as A
from backend import llm_providers as P
from backend.state import active_tasks, current_task_id

FORCADO = "anthropic/claude-sonnet-4.5"


@pytest.fixture
def task():
    tid = "etapa4-force-model-local"
    active_tasks[tid] = {"status": "running"}
    token = current_task_id.set(tid)
    try:
        yield tid
    finally:
        current_task_id.reset(token)
        active_tasks.pop(tid, None)


def _providers(monkeypatch, chain, falham=()):
    recebidos = {}

    def _fake(nome):
        p = MagicMock()
        p.is_configured.return_value = True

        def _call_json(prompt, model=None, num_predict=1536):
            recebidos[nome] = model
            if nome in falham:
                return {"success": False, "provider": nome, "error": "falhou"}
            return {"success": True, "provider": nome, "data": {"ok": 1}, "model": model or "?"}

        p.call_json.side_effect = _call_json
        return p

    fakes = {n: _fake(n) for n in chain}
    monkeypatch.setattr(P, "get_provider", lambda n: fakes.get(n))
    monkeypatch.setattr(A, "_resolve_provider_chain", lambda local_model_hint=False: list(chain))
    return recebidos


def test_force_model_sem_provider_nao_vai_ao_lmstudio(monkeypatch, task):
    active_tasks[task]["force_model"] = FORCADO
    recebidos = _providers(monkeypatch, ["ollama", "lmstudio"], falham=("ollama",))
    res = A._call_llm_with_fallback("p", model="llama3.1:8b", mode="json")
    assert res["success"] is True and res["provider"] == "lmstudio"
    assert recebidos == {"ollama": "llama3.1:8b", "lmstudio": "llama3.1:8b"}


def test_force_model_sem_provider_continua_valendo_no_remoto(monkeypatch, task):
    active_tasks[task]["force_model"] = FORCADO
    recebidos = _providers(monkeypatch, ["openrouter"])
    A._call_llm_with_fallback("p", model="llama3.1:8b", mode="json")
    assert recebidos == {"openrouter": FORCADO}


def test_lmstudio_escolhido_explicitamente_recebe_o_modelo(monkeypatch, task):
    """force_provider='lmstudio' é escolha explícita do usuário: vale o modelo dele."""
    active_tasks[task].update({"force_model": "qwen2.5-7b-instruct", "force_provider": "lmstudio"})
    recebidos = _providers(monkeypatch, ["lmstudio", "ollama"])
    A._call_llm_with_fallback("p", model="llama3.1:8b", mode="json")
    assert recebidos == {"lmstudio": "qwen2.5-7b-instruct"}
