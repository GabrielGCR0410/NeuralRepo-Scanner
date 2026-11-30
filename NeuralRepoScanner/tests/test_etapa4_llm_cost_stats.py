"""Etapa 4 (llm-providers#5) — estatísticas de custo (services/cost_telemetry.cost_stats).

ACHADO: (1) percentis com índice floor-1 (n=2: p95 = p99 = mínimo; n=10:
p99 = 9º valor); (2) o limiar mean+3*stdev incluía a própria chamada candidata —
o z-score de um único outlier é no máximo (n-1)/sqrt(n) < 3 para n <= 10, então
nada era detectado com 5 a 10 chamadas; (3) chamadas locais (Ollama/LM Studio, $0)
entravam nas estatísticas "de providers pagos": com muitas locais, p50/p95 viravam
0 e uma chamada paga normal era marcada como anomalia.

Sem rede: só o buffer em memória (o log JSONL vai para o tmp da suíte hermética).
"""
from __future__ import annotations

import pytest

from backend.services import cost_telemetry as T


@pytest.fixture(autouse=True)
def _buffer_limpo():
    T.reset_for_tests()
    yield
    T.reset_for_tests()


def _paga(custo_tokens_prompt: int, modelo="google/gemini-2.5-pro"):
    return T.record_call("openrouter", modelo, custo_tokens_prompt, 0)


# ---------------------------------------------------------------------------
# llm-providers#5
# ---------------------------------------------------------------------------

def test_percentis_nearest_rank_com_duas_chamadas():
    _paga(1_000)
    _paga(1_000_000)
    pr = T.cost_stats()["per_request"]
    assert pr["p95_usd"] == pr["p99_usd"] == pr["max_usd"]


def test_percentis_nearest_rank_com_dez_chamadas():
    for i in range(1, 11):
        _paga(i * 100_000)
    pr = T.cost_stats()["per_request"]
    assert pr["p99_usd"] == pr["max_usd"]
    assert pr["p95_usd"] == pr["max_usd"]           # ceil(10*0.95) = 10º valor


def test_percentis_com_cem_chamadas_inalterados():
    for i in range(1, 101):
        _paga(i * 10_000)
    pr = T.cost_stats()["per_request"]
    custos = sorted(r["cost_usd"] for r in T._calls)
    assert pr["p95_usd"] == custos[94] and pr["p99_usd"] == custos[98]


@pytest.mark.parametrize("normais", [4, 9])
def test_outlier_e_detectado_com_poucas_chamadas(normais):
    for _ in range(normais):
        _paga(100)                                   # ~$0.000125
    T.record_call("openrouter", "anthropic/claude-opus-4", 10_000_000, 1_000_000)  # $225
    anomalias = T.cost_stats()["anomalies"]
    assert [a["model"] for a in anomalias] == ["anthropic/claude-opus-4"]


def test_chamadas_locais_nao_entram_nas_estatisticas_pagas():
    for _ in range(20):
        T.record_call("ollama", "llama3.2:latest", 5_000, 1_000)
    _paga(200)
    stats = T.cost_stats()
    assert stats["total_calls"] == 21                 # o total segue contando tudo
    assert stats["anomalies"] == []
    pr = stats["per_request"]
    assert pr["count"] == 1 and pr["p50_usd"] > 0


def test_limiar_exclui_a_propria_chamada():
    for _ in range(5):
        _paga(100)
    for _ in range(5):
        _paga(200)
    T.record_call("openrouter", "anthropic/claude-opus-4", 500_000, 200_000)
    anomalias = T.cost_stats()["anomalies"]
    assert len(anomalias) == 1
    import statistics
    outros = [r["cost_usd"] for r in T._calls if "opus" not in r["model"]]
    esperado = statistics.mean(outros) + 3 * max(statistics.stdev(outros),
                                                 T._DESVIO_MINIMO_REL * statistics.mean(outros))
    assert anomalias[0]["threshold_usd"] == round(esperado, 6)


def test_chamadas_iguais_seguem_sem_anomalia():
    for _ in range(10):
        _paga(1000)
    assert T.cost_stats()["anomalies"] == []
