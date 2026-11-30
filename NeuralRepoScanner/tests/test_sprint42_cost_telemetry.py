"""Sprint 42.A4 — Telemetria de custo.

Cobre:
- estimate_cost: tabela de preços vs OpenRouter, Ollama=0, fallback _default
- record_call: persiste no buffer + JSONL
- cost_stats: agregação na janela, percentis, attribution, anomalies
"""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _reset_cost_buffer():
    """Limpa buffer entre testes."""
    from backend.services.cost_telemetry import reset_for_tests
    reset_for_tests()
    yield
    reset_for_tests()


# ===========================================================
# estimate_cost
# ===========================================================

def test_dado_ollama_quando_estima_custo_entao_zero():
    """Provedores locais sempre custam $0."""
    from backend.services.cost_telemetry import estimate_cost
    assert estimate_cost("ollama", "llama3.2:3b", 10000, 5000) == 0.0
    assert estimate_cost("lmstudio", "anything", 10000, 5000) == 0.0


def test_dado_openrouter_gemini_quando_estima_custo_entao_calcula_correto():
    """Gemini 2.5 Pro: $1.25/M prompt, $5/M completion."""
    from backend.services.cost_telemetry import estimate_cost
    cost = estimate_cost("openrouter", "google/gemini-2.5-pro", 1_000_000, 1_000_000)
    # 1.25 + 5.00 = 6.25
    assert cost == 6.25


def test_dado_modelo_nao_cadastrado_quando_estima_custo_entao_usa_default():
    """Modelo fora da tabela usa preço `_default` (3 + 9 = 12 por 1M tokens cada)."""
    from backend.services.cost_telemetry import estimate_cost
    cost = estimate_cost("openrouter", "modelo/inexistente-999b", 1_000_000, 1_000_000)
    assert cost == 12.0


def test_dado_tokens_zero_quando_estima_custo_entao_zero():
    """0 tokens = 0 custo."""
    from backend.services.cost_telemetry import estimate_cost
    assert estimate_cost("openrouter", "google/gemini-2.5-pro", 0, 0) == 0.0


# ===========================================================
# record_call
# ===========================================================

def test_dado_record_call_quando_consultar_stats_entao_aparece():
    """Após registrar uma chamada, cost_stats retorna total=1."""
    from backend.services.cost_telemetry import record_call, cost_stats
    rec = record_call(
        provider="openrouter",
        model="google/gemini-2.5-pro",
        prompt_tokens=1000,
        completion_tokens=500,
        task_id="tid-test",
        endpoint="/api/analyze",
    )
    assert rec["cost_usd"] > 0
    stats = cost_stats(window_minutes=60)
    assert stats["total_calls"] == 1
    assert stats["cumulative_usd"] == rec["cost_usd"]


def test_dado_chamadas_em_multiplos_providers_quando_stats_entao_attribution_correta():
    """Attribution agrega corretamente por provider, modelo e endpoint."""
    from backend.services.cost_telemetry import record_call, cost_stats
    record_call(provider="openrouter", model="google/gemini-2.5-pro",
                prompt_tokens=10_000, completion_tokens=5_000, endpoint="/api/analyze")
    record_call(provider="openrouter", model="anthropic/claude-sonnet-4.5",
                prompt_tokens=10_000, completion_tokens=5_000, endpoint="/api/reversa/analyze")
    record_call(provider="ollama", model="llama3.2:3b",
                prompt_tokens=10_000, completion_tokens=5_000, endpoint="/api/analyze")

    stats = cost_stats(window_minutes=60)
    assert stats["total_calls"] == 3

    # Provider: openrouter > 0, ollama == 0
    assert stats["attribution"]["by_provider"]["openrouter"] > 0
    assert stats["attribution"]["by_provider"]["ollama"] == 0

    # Model: 2 modelos diferentes do openrouter + 1 ollama
    assert len(stats["attribution"]["by_model"]) == 3

    # Endpoint: 2 endpoints diferentes
    assert "/api/analyze" in stats["attribution"]["by_endpoint"]
    assert "/api/reversa/analyze" in stats["attribution"]["by_endpoint"]


def test_dado_janela_curta_quando_stats_entao_ignora_calls_antigas():
    """Calls fora da janela são ignoradas."""
    import datetime
    from backend.services.cost_telemetry import _calls, _lock, cost_stats

    # Injeta uma call antiga manualmente
    old_ts = (datetime.datetime.now(datetime.timezone.utc) -
              datetime.timedelta(hours=2)).isoformat()
    with _lock:
        _calls.append({
            "ts": old_ts, "provider": "openrouter", "model": "x",
            "prompt_tokens": 1000, "completion_tokens": 1000,
            "total_tokens": 2000, "cost_usd": 0.01,
            "task_id": None, "endpoint": None, "sprint": None,
        })

    # Janela de 60 min — não inclui a antiga
    stats_60 = cost_stats(window_minutes=60)
    assert stats_60["total_calls"] == 0

    # Janela de 180 min — inclui
    stats_180 = cost_stats(window_minutes=180)
    assert stats_180["total_calls"] == 1


# ===========================================================
# Anomaly Detection (19.f.4)
# ===========================================================

def test_dado_chamada_3x_acima_da_media_quando_stats_entao_aparece_em_anomalies():
    """Anomalias > mean + 3*stdev são listadas."""
    from backend.services.cost_telemetry import record_call, cost_stats

    # 10 chamadas normais (~$0.001 cada)
    for _ in range(10):
        record_call(provider="openrouter", model="google/gemini-2.5-flash",
                    prompt_tokens=100, completion_tokens=50)

    # 1 chamada GIGANTE
    record_call(provider="openrouter", model="anthropic/claude-opus-4",
                prompt_tokens=100_000, completion_tokens=50_000)

    stats = cost_stats(window_minutes=60)
    assert len(stats["anomalies"]) >= 1
    # A anomalia detectada deve ser a Opus
    anomaly = stats["anomalies"][0]
    assert "opus" in anomaly["model"].lower()


# ===========================================================
# Endpoint HTTP
# ===========================================================

def test_endpoint_cost_stats_responde_estrutura_correta():
    """GET /api/llm/cost_stats retorna o schema esperado."""
    from fastapi.testclient import TestClient
    from backend.app import app
    from backend.services.cost_telemetry import record_call

    record_call(provider="openrouter", model="google/gemini-2.5-pro",
                prompt_tokens=1000, completion_tokens=500)

    client = TestClient(app)
    r = client.get("/api/llm/cost_stats?window_minutes=60")
    assert r.status_code == 200
    data = r.json()
    assert "total_calls" in data
    assert "cumulative_usd" in data
    assert "per_request" in data
    assert "attribution" in data
    assert "anomalies" in data
    assert data["window_minutes"] == 60
