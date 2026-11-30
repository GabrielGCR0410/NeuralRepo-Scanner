"""Telemetria de custo de provedores LLM externos.

Captura cada chamada paga para registrar:
- Cost per Request (19.f.1)
- Cumulative Cost por janela (19.f.2)
- Cost Attribution por endpoint/task (19.f.3)
- Anomaly Detection (19.f.4) — desvio padrão vs histórico

Provedores rastreados (Sprint 42.A):
- OpenRouter: cobrado por modelo, prices em https://openrouter.ai/models

Implementação: log estruturado em `.agent/llm_calls.log` (JSONL) + cache
em memória para `/api/llm/cost_stats`. Sem dependência de Prometheus
(projeto T2 — observabilidade básica conforme Regra 19 T2).

Custos por 1M tokens (prompt/completion) — tabela manual atualizada
2026-05-25. Atualizar quando OpenRouter mudar preços.
"""
from __future__ import annotations

import datetime
import json
import logging
import math
import os
import statistics
import threading
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# Tabela de preços (USD por 1M tokens) — Snapshot 2026-05-25
# Manter sincronizada com https://openrouter.ai/models
# Sprint 42.A: tabela conservadora, projeto T2 não precisa de billing API
_PRICE_TABLE: dict[str, tuple[float, float]] = {
    # OpenRouter — formato "provider/model"
    "google/gemini-2.5-pro":           (1.25, 5.00),
    "google/gemini-2.5-flash":         (0.075, 0.30),
    "anthropic/claude-sonnet-4.5":     (3.00, 15.00),
    "anthropic/claude-opus-4":         (15.00, 75.00),
    "openai/gpt-5":                    (10.00, 30.00),
    "openai/gpt-5-mini":               (0.40, 1.60),
    "meta-llama/llama-3.3-70b-instruct": (0.40, 0.40),
    "deepseek/deepseek-r1":            (0.55, 2.19),
    # Fallback genérico — usado quando modelo não está na tabela
    "_default":                        (3.00, 9.00),
}

# Estado em memória — protegido por lock
_lock = threading.Lock()
_calls: deque = deque(maxlen=10_000)  # últimas 10k chamadas (FIFO ring buffer)
# Default: <v1>/.agent/llm_calls.log. LLM_CALLS_LOG_PATH sobrescreve — a suíte de
# testes aponta para um tmp para não gravar chamadas FALSAS no log de produção.
_LOG_PATH = (
    Path(os.environ["LLM_CALLS_LOG_PATH"])
    if os.environ.get("LLM_CALLS_LOG_PATH", "").strip()
    else Path(__file__).resolve().parent.parent.parent / ".agent" / "llm_calls.log"
)


def _ensure_log_dir() -> None:
    try:
        _LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    except Exception as e:
        logger.debug(f"_ensure_log_dir falhou: {e}")


def estimate_cost(provider: str, model: str, prompt_tokens: int, completion_tokens: int) -> float:
    """Calcula custo estimado em USD.

    Args:
        provider: 'openrouter', 'openai', 'anthropic', etc.
        model: nome completo do modelo (ex: 'google/gemini-2.5-pro')
        prompt_tokens: tokens de entrada
        completion_tokens: tokens de saída

    Returns:
        custo estimado em USD. Se modelo não está na tabela, usa `_default`
        e loga warning.
    """
    if provider in ("ollama", "lmstudio"):
        return 0.0  # Local — sem custo de API
    price_in, price_out = _PRICE_TABLE.get(model, _PRICE_TABLE["_default"])
    if model not in _PRICE_TABLE:
        logger.debug(f"[cost_telemetry] preço de '{model}' não cadastrado — usando _default")
    cost = (prompt_tokens / 1_000_000) * price_in + (completion_tokens / 1_000_000) * price_out
    return round(cost, 6)


def record_call(
    provider: str,
    model: str,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    task_id: str | None = None,
    endpoint: str | None = None,
    sprint: str | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Registra uma chamada LLM externa.

    Custo é calculado automaticamente via `estimate_cost`. O registro entra
    no ring buffer (memória) E é appendado em `.agent/llm_calls.log` (JSONL).

    Returns:
        dict com os campos persistidos (incluindo `cost_usd`).
    """
    cost = estimate_cost(provider, model, prompt_tokens, completion_tokens)
    record = {
        "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "provider": provider,
        "model": model,
        "prompt_tokens": int(prompt_tokens),
        "completion_tokens": int(completion_tokens),
        "total_tokens": int(prompt_tokens + completion_tokens),
        "cost_usd": cost,
        "task_id": task_id,
        "endpoint": endpoint,
        "sprint": sprint,
    }
    if extra:
        record["extra"] = extra

    # Persistência síncrona em arquivo + buffer (rápido — JSONL append).
    # A escrita no arquivo fica DENTRO do mesmo lock que protege `_calls`
    # para serializar threads de background concorrentes e evitar que linhas
    # JSONL de threads distintas se intercalem/corrompam.
    with _lock:
        _calls.append(record)
        try:
            _ensure_log_dir()
            with _LOG_PATH.open("a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
        except Exception as e:
            logger.debug(f"record_call: falha ao persistir log: {e}")

    return record


# Providers locais (sempre $0): fora das estatísticas de chamadas PAGAS (Etapa 4,
# llm-providers#5) — mesmo conjunto de estimate_cost.
_PROVIDERS_LOCAIS = ("ollama", "lmstudio")
# Desvio mínimo da linha de base das anomalias, relativo à média (ver cost_stats).
_DESVIO_MINIMO_REL = 0.1

# Teto da janela de cost_stats (10 anos em minutos). O buffer só guarda as chamadas
# desde o boot; sem o teto, `now - timedelta(minutes=w)` estourava (OverflowError ->
# HTTP 500 em /api/llm/cost_stats) para w >= ~1e9 (Etapa 4, llm-providers#14).
_JANELA_MAX_MIN = 10 * 525_600


def cost_stats(window_minutes: int = 60) -> dict[str, Any]:
    """Retorna estatísticas agregadas das chamadas recentes.

    Implementa 19.f.1 (Cost per Request), 19.f.2 (Cumulative Cost),
    19.f.3 (Cost Attribution) e detecta anomalias (19.f.4).

    Args:
        window_minutes: janela de agregação (default 60), limitada a
            [0, _JANELA_MAX_MIN]; o `window_minutes` devolvido é o efetivo.

    Returns:
        dict com `cumulative`, `per_request`, `attribution`, `anomalies`,
        `total_calls`, `window_minutes`.
    """
    window_minutes = max(0, min(int(window_minutes), _JANELA_MAX_MIN))
    now = datetime.datetime.now(datetime.timezone.utc)
    cutoff = now - datetime.timedelta(minutes=window_minutes)

    with _lock:
        snapshot = list(_calls)

    in_window = []
    for r in snapshot:
        try:
            ts = datetime.datetime.fromisoformat(r["ts"])
            if ts >= cutoff:
                in_window.append(r)
        except (KeyError, ValueError):
            continue

    if not in_window:
        return {
            "total_calls": 0,
            "window_minutes": window_minutes,
            "cumulative_usd": 0.0,
            "per_request": {},
            "attribution": {},
            "anomalies": [],
        }

    cumulative = round(sum(r["cost_usd"] for r in in_window), 6)
    # Etapa 4 (llm-providers#5): per_request e anomalias descrevem as chamadas PAGAS.
    # Locais (Ollama/LM Studio, sempre $0) zeravam p50/p95 e faziam uma chamada paga
    # normal virar "anomalia". total_calls/cumulative/attribution seguem com todas.
    pagas = [r for r in in_window if (r.get("provider") or "") not in _PROVIDERS_LOCAIS]
    costs = [r["cost_usd"] for r in pagas]

    per_request: dict[str, Any] = {}
    if costs:
        per_request = {
            "count": len(costs),
            "min_usd": round(min(costs), 6),
            "max_usd": round(max(costs), 6),
            "mean_usd": round(statistics.mean(costs), 6),
            "p50_usd": round(statistics.median(costs), 6),
        }
    if len(costs) >= 2:
        try:
            sorted_costs = sorted(costs)
            # Nearest-rank: ceil(n*p)-1. Antes era int(n*p)-1, que com n pequeno
            # pegava valores baixos demais (n=2: p95 = p99 = o MÍNIMO).
            p95_idx = max(0, math.ceil(round(len(sorted_costs) * 0.95, 9)) - 1)
            p99_idx = max(0, math.ceil(round(len(sorted_costs) * 0.99, 9)) - 1)
            per_request["p95_usd"] = round(sorted_costs[p95_idx], 6)
            per_request["p99_usd"] = round(sorted_costs[p99_idx], 6)
            per_request["stdev_usd"] = round(statistics.stdev(costs), 6)
        except statistics.StatisticsError:
            per_request["p95_usd"] = per_request["max_usd"]
            per_request["p99_usd"] = per_request["max_usd"]
            per_request["stdev_usd"] = 0.0

    # 19.f.3 — Attribution (por endpoint, task_id, provider, model)
    by_provider: dict[str, float] = defaultdict(float)
    by_model: dict[str, float] = defaultdict(float)
    by_endpoint: dict[str, float] = defaultdict(float)
    for r in in_window:
        by_provider[r.get("provider") or "unknown"] += r["cost_usd"]
        by_model[r.get("model") or "unknown"] += r["cost_usd"]
        if r.get("endpoint"):
            by_endpoint[r["endpoint"]] += r["cost_usd"]

    attribution = {
        "by_provider": {k: round(v, 6) for k, v in by_provider.items()},
        "by_model": {k: round(v, 6) for k, v in by_model.items()},
        "by_endpoint": {k: round(v, 6) for k, v in by_endpoint.items()},
    }

    # 19.f.4 — Anomaly Detection (3 desvios padrão)
    # Etapa 4 (llm-providers#5): a linha de base de cada chamada são as OUTRAS
    # chamadas pagas (leave-one-out). Com a própria chamada na média/desvio, o
    # z-score de um único outlier fica <= (n-1)/sqrt(n) < 3 para n <= 10 — nada era
    # detectado com 5 a 10 chamadas, nem um custo 2.000.000x maior. Desvio mínimo de
    # _DESVIO_MINIMO_REL da média: com a base constante (desvio 0) qualquer centavo a
    # mais seria "anomalia". O(n) via somas (o buffer guarda até 10k chamadas).
    anomalies: list[dict[str, Any]] = []
    n = len(costs)
    if n >= 5:
        soma = math.fsum(costs)
        soma_q = math.fsum(c * c for c in costs)
        for r, custo in zip(pagas, costs):
            media = (soma - custo) / (n - 1)
            var = (soma_q - custo * custo - (n - 1) * media * media) / (n - 2)
            desvio = max(math.sqrt(max(var, 0.0)), _DESVIO_MINIMO_REL * media)
            if desvio <= 0:
                continue  # base toda em $0: sem escala para comparar
            threshold = media + 3 * desvio
            if custo > threshold:
                anomalies.append({
                    "ts": r["ts"],
                    "cost_usd": custo,
                    "model": r.get("model"),
                    "endpoint": r.get("endpoint"),
                    "task_id": r.get("task_id"),
                    "threshold_usd": round(threshold, 6),
                })

    return {
        "total_calls": len(in_window),
        "window_minutes": window_minutes,
        "cumulative_usd": cumulative,
        "per_request": per_request,
        "attribution": attribution,
        "anomalies": anomalies,
    }


def reset_for_tests() -> None:
    """Helper de teste — limpa estado in-memory entre testes."""
    with _lock:
        _calls.clear()
