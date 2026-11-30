"""Etapa 4 (llm-providers#14) — GET /api/llm/cost_stats com window_minutes absurdo.

ACHADO: window_minutes sem limite -> `now - timedelta(minutes=w)` estoura
(OverflowError, HTTP 500) para w >= ~1e9 (data antes do ano 1) ou ~1e13.

Sem rede: só o buffer em memória (o log JSONL vai para o tmp da suíte hermética).
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend.services import cost_telemetry as T


@pytest.fixture(autouse=True)
def _buffer_limpo():
    T.reset_for_tests()
    yield
    T.reset_for_tests()


def _paga(custo_tokens_prompt: int, modelo="google/gemini-2.5-pro"):
    return T.record_call("openrouter", modelo, custo_tokens_prompt, 0)


# ---------------------------------------------------------------------------
# llm-providers#14
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("janela", [2_000_000_000, 10_000_000_000_000, -2_000_000_000])
def test_janela_absurda_nao_derruba_o_endpoint(janela):
    from backend.app import app
    _paga(1000)
    r = TestClient(app, raise_server_exceptions=False).get(
        f"/api/llm/cost_stats?window_minutes={janela}")
    assert r.status_code == 200, r.text
    assert 0 <= r.json()["window_minutes"] <= T._JANELA_MAX_MIN


def test_janela_enorme_e_limitada_e_ainda_conta_as_chamadas():
    _paga(1000)
    stats = T.cost_stats(window_minutes=10 ** 13)
    assert stats["window_minutes"] == T._JANELA_MAX_MIN
    assert stats["total_calls"] == 1


def test_janela_normal_inalterada():
    assert T.cost_stats(window_minutes=42)["window_minutes"] == 42
