"""Etapa 4 — provider OpenRouter (OpenAI-compatible).

llm-providers#10: 404 entrou no conjunto fatal do circuit-breaker por causa do
NVIDIA (o ÚNICO modelo configurado some da conta). No OpenRouter o 404 é POR
MODELO ('No endpoints found for X', modelo deslistado ou barrado pela política de
dados): dois 404 de um modelo escolhido no advisor abriam o breaker do provider
inteiro (singleton) e todas as outras tasks, com modelos válidos, caíam no
Ollama local por 5 minutos.

Air-gapped: requests.post dublado; chave falsa.
"""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

import backend.llm_providers as P


def _resp(status, corpo=None, texto=""):
    r = MagicMock()
    r.status_code = status
    r.text = texto
    r.json.return_value = corpo or {}
    return r


def _ok(conteudo="ok"):
    return _resp(200, {"choices": [{"message": {"content": conteudo}}],
                       "usage": {"prompt_tokens": 3, "completion_tokens": 1}})


@pytest.fixture
def openrouter(monkeypatch):
    monkeypatch.setattr(P, "OPENROUTER_API_KEY", "sk-or-falsa")
    return P.OpenRouterProvider()


def test_404_de_um_modelo_nao_bloqueia_os_outros(openrouter):
    enviados = []

    def fake_post(url, headers=None, json=None, **kw):
        enviados.append(json["model"])
        if json["model"] == "vendor/typo-model":
            return _resp(404, texto='{"error":{"message":"No endpoints found for vendor/typo-model"}}')
        return _ok()

    with patch("backend.llm_providers.requests.post", side_effect=fake_post):
        for _ in range(3):
            assert openrouter.call_text("p", model="vendor/typo-model")["success"] is False
        res = openrouter.call_text("p", model="google/gemini-2.5-flash")

    assert res["success"] is True, res
    assert enviados[-1] == "google/gemini-2.5-flash"
    assert openrouter.circuit_state()["is_open"] is False


def test_404_continua_fatal_no_nvidia():
    """O motivo original (Sprint 36) segue valendo para o NVIDIA."""
    assert 404 in P.NvidiaProvider.CIRCUIT_FATAL_STATUS
    assert 404 not in P.OpenRouterProvider.CIRCUIT_FATAL_STATUS
    assert {401, 402, 403, 429} <= set(P.OpenRouterProvider.CIRCUIT_FATAL_STATUS)


# ---------------------------------------------------------------------------
# llm-providers#9 — 'model' do resultado = o modelo que FOI enviado
# ---------------------------------------------------------------------------
# _post troca nomes estilo Ollama ('deepseek-r1:32b') pelo default_model antes de
# enviar, mas call_json/call_text devolviam o nome pedido: usage stats ('Último
# modelo') e a telemetria de custo registravam/precificavam o modelo errado
# (tarifa _default, ~30x a do gemini-2.5-flash).

def _captura_envios(monkeypatch):
    enviados = []

    def fake_post(url, headers=None, json=None, **kw):
        enviados.append(json["model"])
        return _ok('{"ok": 1}')

    monkeypatch.setattr(P.requests, "post", fake_post)
    return enviados


@pytest.mark.parametrize("modo", ["call_text", "call_json"])
def test_resultado_reporta_o_modelo_enviado(monkeypatch, openrouter, modo):
    enviados = _captura_envios(monkeypatch)
    res = getattr(openrouter, modo)("p", model="deepseek-r1:32b")
    assert res["success"] is True
    assert enviados == [openrouter.default_model]
    assert res["model"] == enviados[0]


def test_modelo_remoto_valido_continua_reportado_como_pedido(monkeypatch, openrouter):
    enviados = _captura_envios(monkeypatch)
    res = openrouter.call_text("p", model="anthropic/claude-sonnet-4.5")
    assert enviados == ["anthropic/claude-sonnet-4.5"] and res["model"] == enviados[0]


def test_telemetria_registra_e_precifica_o_modelo_enviado(monkeypatch, openrouter):
    """Integração: 'Usar nuvem' sem modelo sugerido (force_provider=openrouter, sem
    force_model) + chamada com nome local."""
    from backend import llm_analyzer as A
    from backend.services import cost_telemetry
    from backend.state import active_tasks, current_task_id, llm_usage_stats

    enviados = _captura_envios(monkeypatch)
    monkeypatch.setattr(P, "get_provider", lambda n: openrouter if n == "openrouter" else None)
    monkeypatch.setattr(A, "_resolve_provider_chain", lambda local_model_hint=False: ["openrouter"])
    cost_telemetry.reset_for_tests()
    tid = "etapa4-modelo-reportado"
    active_tasks[tid] = {"status": "running", "force_provider": "openrouter"}
    token = current_task_id.set(tid)
    try:
        res = A._call_llm_with_fallback("p", model="deepseek-r1:32b", mode="text")
    finally:
        current_task_id.reset(token)
        active_tasks.pop(tid, None)
    assert res["success"] is True
    assert res["model"] == enviados[0] == openrouter.default_model
    assert llm_usage_stats["openrouter"]["last_model"] == enviados[0]
    registro = list(cost_telemetry._calls)[-1]
    assert registro["model"] == enviados[0]
    cost_telemetry.reset_for_tests()
