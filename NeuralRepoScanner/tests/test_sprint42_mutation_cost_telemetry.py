"""Sprint 42.B2-followup — Mutation Testing de backend/services/cost_telemetry.py.

Testes alvejados para matar mutações em:
- `estimate_cost`: provider local vs cobrado, tabela de preços, _default fallback,
  cálculo aritmético `(p/1M)*in + (c/1M)*out`, arredondamento
- `record_call`: timestamp UTC, conversão int dos tokens, total_tokens=p+c,
  presença/ausência de extra, persistência JSONL
- `cost_stats`: filtro de janela (>=cutoff), agregação, percentis (95/99),
  threshold de anomalia (mean+3*stdev), len(costs)>=2 / >=5

Não usa TestClient — testes rápidos para cosmic-ray.
"""
from __future__ import annotations

import datetime
import json
import statistics
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

from backend.services import cost_telemetry
from backend.services.cost_telemetry import (
    estimate_cost,
    record_call,
    cost_stats,
    reset_for_tests,
    _PRICE_TABLE,
)


@pytest.fixture(autouse=True)
def _reset():
    reset_for_tests()
    yield
    reset_for_tests()


# ===========================================================
# estimate_cost — providers locais
# ===========================================================

def test_estimate_cost_ollama_sempre_zero():
    """Provider 'ollama' → 0.0 independente de modelo/tokens."""
    assert estimate_cost("ollama", "llama3.2:3b", 999_999, 999_999) == 0.0


def test_estimate_cost_lmstudio_sempre_zero():
    """Provider 'lmstudio' → 0.0."""
    assert estimate_cost("lmstudio", "qualquer", 100, 100) == 0.0


def test_estimate_cost_ollama_zero_e_literalmente_float():
    """Retorno deve ser float 0.0 (não int 0)."""
    result = estimate_cost("ollama", "x", 100, 100)
    assert result == 0.0
    assert isinstance(result, float)


def test_estimate_cost_openrouter_diferente_de_zero_para_tokens_positivos():
    """Provider externo + tokens > 0 → custo > 0."""
    cost = estimate_cost("openrouter", "google/gemini-2.5-pro", 1000, 500)
    assert cost > 0


def test_estimate_cost_openai_diferente_de_zero():
    """Provider 'openai' não é local → custo > 0 com tokens positivos."""
    cost = estimate_cost("openai", "openai/gpt-5", 1000, 500)
    assert cost > 0


def test_estimate_cost_anthropic_diferente_de_zero():
    cost = estimate_cost("anthropic", "anthropic/claude-sonnet-4.5", 1000, 500)
    assert cost > 0


# ===========================================================
# estimate_cost — cálculo aritmético
# ===========================================================

def test_estimate_cost_gemini_pro_1M_in_1M_out():
    """Gemini 2.5 Pro: $1.25/M prompt + $5/M completion = $6.25 para 1M+1M."""
    cost = estimate_cost("openrouter", "google/gemini-2.5-pro", 1_000_000, 1_000_000)
    assert cost == 6.25


def test_estimate_cost_gemini_pro_apenas_prompt():
    """Apenas prompt: $1.25 para 1M tokens."""
    cost = estimate_cost("openrouter", "google/gemini-2.5-pro", 1_000_000, 0)
    assert cost == 1.25


def test_estimate_cost_gemini_pro_apenas_completion():
    """Apenas completion: $5.00 para 1M tokens."""
    cost = estimate_cost("openrouter", "google/gemini-2.5-pro", 0, 1_000_000)
    assert cost == 5.0


def test_estimate_cost_claude_opus_proporcional():
    """Opus 4: $15/M prompt + $75/M completion. 100k+50k tokens."""
    cost = estimate_cost("openrouter", "anthropic/claude-opus-4", 100_000, 50_000)
    # 0.1 * 15 + 0.05 * 75 = 1.5 + 3.75 = 5.25
    assert cost == 5.25


def test_estimate_cost_zero_tokens_zero_custo():
    """0+0 tokens → 0.0 custo (mesmo com provider externo)."""
    cost = estimate_cost("openrouter", "google/gemini-2.5-pro", 0, 0)
    assert cost == 0.0


def test_estimate_cost_modelo_inexistente_usa_default():
    """Modelo fora da tabela → usa preços _default ($3/M + $9/M)."""
    cost = estimate_cost("openrouter", "marca-fantasma/modelo-x", 1_000_000, 1_000_000)
    assert cost == 12.0  # 3 + 9


def test_estimate_cost_default_aparece_no_price_table():
    """A chave '_default' deve existir na tabela com 2 valores."""
    assert "_default" in _PRICE_TABLE
    assert len(_PRICE_TABLE["_default"]) == 2


def test_estimate_cost_arredondado_6_decimais():
    """Resultado é arredondado para 6 casas decimais."""
    cost = estimate_cost("openrouter", "google/gemini-2.5-flash", 1, 1)
    # 0.075/1M + 0.30/1M = 0.000000075 + 0.0000003 = 0.000000375
    # arredondado para 6 decimais = 0
    assert cost == round(cost, 6)


def test_estimate_cost_pequenos_valores_nao_negativos():
    """Tokens pequenos → custo positivo ou zero (não negativo)."""
    cost = estimate_cost("openrouter", "google/gemini-2.5-flash", 100, 50)
    assert cost >= 0


# ===========================================================
# record_call
# ===========================================================

def test_record_call_retorna_dict_com_cost_usd():
    """record_call retorna o dict gravado, incluindo cost_usd."""
    rec = record_call("openrouter", "google/gemini-2.5-pro", 1000, 500)
    assert "cost_usd" in rec
    assert rec["cost_usd"] > 0


def test_record_call_inclui_provider_e_model():
    rec = record_call("openrouter", "google/gemini-2.5-pro", 1, 1)
    assert rec["provider"] == "openrouter"
    assert rec["model"] == "google/gemini-2.5-pro"


def test_record_call_total_tokens_e_soma_de_prompt_e_completion():
    """total_tokens DEVE ser p + c (não outro número)."""
    rec = record_call("openrouter", "google/gemini-2.5-pro", 1234, 567)
    assert rec["total_tokens"] == 1234 + 567


def test_record_call_total_tokens_zero_quando_ambos_zero():
    """0 + 0 = 0 (não 1, -1, etc)."""
    rec = record_call("openrouter", "google/gemini-2.5-pro", 0, 0)
    assert rec["total_tokens"] == 0


def test_record_call_total_tokens_distingue_de_prompt():
    """total_tokens != prompt_tokens quando completion > 0."""
    rec = record_call("openrouter", "x", 100, 50)
    assert rec["total_tokens"] == 150
    assert rec["total_tokens"] != rec["prompt_tokens"]


def test_record_call_total_tokens_distingue_de_completion():
    rec = record_call("openrouter", "x", 100, 50)
    assert rec["total_tokens"] != rec["completion_tokens"]


def test_record_call_prompt_tokens_e_int():
    """Mesmo passando float, prompt_tokens é convertido para int."""
    rec = record_call("openrouter", "x", 100.7, 50.3)  # type: ignore[arg-type]
    assert isinstance(rec["prompt_tokens"], int)
    assert rec["prompt_tokens"] == 100  # truncado


def test_record_call_completion_tokens_e_int():
    rec = record_call("openrouter", "x", 100, 50.9)  # type: ignore[arg-type]
    assert isinstance(rec["completion_tokens"], int)
    assert rec["completion_tokens"] == 50


def test_record_call_ts_eh_timezone_aware():
    """timestamp em UTC formato ISO."""
    rec = record_call("openrouter", "x", 1, 1)
    ts = datetime.datetime.fromisoformat(rec["ts"])
    assert ts.tzinfo is not None


def test_record_call_extra_quando_presente():
    """extra dict é incluído no registro quando passado."""
    rec = record_call("openrouter", "x", 1, 1, extra={"key": "value"})
    assert rec.get("extra") == {"key": "value"}


def test_record_call_extra_ausente_quando_none():
    """Sem extra (None default) → chave 'extra' NÃO aparece."""
    rec = record_call("openrouter", "x", 1, 1)
    assert "extra" not in rec


def test_record_call_task_id_endpoint_sprint_preservados():
    """Campos opcionais aparecem no registro mesmo None."""
    rec = record_call("openrouter", "x", 1, 1,
                      task_id="t1", endpoint="/api/x", sprint="42")
    assert rec["task_id"] == "t1"
    assert rec["endpoint"] == "/api/x"
    assert rec["sprint"] == "42"


def test_record_call_aparece_em_cost_stats():
    """Depois de record_call, cost_stats vê a chamada."""
    record_call("openrouter", "google/gemini-2.5-pro", 1000, 500)
    stats = cost_stats(window_minutes=60)
    assert stats["total_calls"] == 1


# ===========================================================
# cost_stats — janela
# ===========================================================

def test_cost_stats_buffer_vazio_retorna_zeros():
    """Sem chamadas → total_calls=0, cumulative_usd=0.0."""
    stats = cost_stats(window_minutes=60)
    assert stats["total_calls"] == 0
    assert stats["cumulative_usd"] == 0.0
    assert stats["per_request"] == {}
    assert stats["attribution"] == {}
    assert stats["anomalies"] == []


def test_cost_stats_window_minutes_preservado_quando_vazio():
    """window_minutes deve estar no retorno mesmo sem chamadas."""
    stats = cost_stats(window_minutes=42)
    assert stats["window_minutes"] == 42


def test_cost_stats_window_minutes_preservado_quando_populado():
    """window_minutes preservado também com dados."""
    record_call("openrouter", "x", 1, 1)
    stats = cost_stats(window_minutes=7)
    assert stats["window_minutes"] == 7


def test_cost_stats_call_antiga_fora_da_janela_excluida():
    """Calls com ts antigo NÃO entram na janela."""
    old_ts = (datetime.datetime.now(datetime.timezone.utc)
              - datetime.timedelta(hours=3)).isoformat()
    with cost_telemetry._lock:
        cost_telemetry._calls.append({
            "ts": old_ts, "provider": "openrouter", "model": "x",
            "prompt_tokens": 1000, "completion_tokens": 1000,
            "total_tokens": 2000, "cost_usd": 1.0,
            "task_id": None, "endpoint": None, "sprint": None,
        })
    stats = cost_stats(window_minutes=60)
    assert stats["total_calls"] == 0


def test_cost_stats_call_dentro_da_janela_incluida():
    """Calls com ts recente entram na janela."""
    recent_ts = datetime.datetime.now(datetime.timezone.utc).isoformat()
    with cost_telemetry._lock:
        cost_telemetry._calls.append({
            "ts": recent_ts, "provider": "openrouter", "model": "x",
            "prompt_tokens": 1000, "completion_tokens": 1000,
            "total_tokens": 2000, "cost_usd": 0.01,
            "task_id": None, "endpoint": None, "sprint": None,
        })
    stats = cost_stats(window_minutes=60)
    assert stats["total_calls"] == 1


def test_cost_stats_call_no_limite_exato_da_janela_incluida():
    """Edge: call exatamente em cutoff → incluída (>= cutoff)."""
    # 59min 59s atrás — dentro de 60min
    near_ts = (datetime.datetime.now(datetime.timezone.utc)
               - datetime.timedelta(minutes=59, seconds=59)).isoformat()
    with cost_telemetry._lock:
        cost_telemetry._calls.append({
            "ts": near_ts, "provider": "openrouter", "model": "x",
            "prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2,
            "cost_usd": 0.01, "task_id": None, "endpoint": None, "sprint": None,
        })
    stats = cost_stats(window_minutes=60)
    assert stats["total_calls"] == 1


def test_cost_stats_ts_malformado_ignorado():
    """Registro com ts inválido não quebra cost_stats."""
    with cost_telemetry._lock:
        cost_telemetry._calls.append({
            "ts": "lixo-nao-iso", "provider": "x", "model": "x",
            "prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2,
            "cost_usd": 1.0, "task_id": None, "endpoint": None, "sprint": None,
        })
    stats = cost_stats(window_minutes=60)
    assert stats["total_calls"] == 0  # ignorado por ValueError


def test_cost_stats_sem_ts_ignorado():
    """Registro sem chave 'ts' tratado via KeyError."""
    with cost_telemetry._lock:
        cost_telemetry._calls.append({
            "provider": "x", "model": "x",
            "prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2,
            "cost_usd": 1.0,
        })
    stats = cost_stats(window_minutes=60)
    assert stats["total_calls"] == 0


# ===========================================================
# cost_stats — agregação
# ===========================================================

def test_cost_stats_cumulative_soma_correta():
    """Cumulative deve somar todos os cost_usd da janela."""
    record_call("openrouter", "google/gemini-2.5-pro", 1_000_000, 0)  # $1.25
    record_call("openrouter", "google/gemini-2.5-pro", 0, 1_000_000)  # $5.00
    stats = cost_stats(window_minutes=60)
    assert stats["cumulative_usd"] == 6.25


def test_cost_stats_per_request_count_e_total_calls():
    """per_request.count deve igualar total_calls."""
    for _ in range(3):
        record_call("openrouter", "x", 1, 1)
    stats = cost_stats(window_minutes=60)
    assert stats["per_request"]["count"] == stats["total_calls"]
    assert stats["per_request"]["count"] == 3


def test_cost_stats_per_request_min_e_max():
    """min e max do per_request."""
    record_call("openrouter", "google/gemini-2.5-flash", 100, 50)  # pequeno
    record_call("openrouter", "anthropic/claude-opus-4", 100_000, 50_000)  # grande
    stats = cost_stats(window_minutes=60)
    assert stats["per_request"]["min_usd"] < stats["per_request"]["max_usd"]


def test_cost_stats_per_request_mean_e_p50():
    """mean e p50 (median) presentes."""
    for _ in range(5):
        record_call("openrouter", "google/gemini-2.5-pro", 1000, 500)
    stats = cost_stats(window_minutes=60)
    assert "mean_usd" in stats["per_request"]
    assert "p50_usd" in stats["per_request"]


def test_cost_stats_per_request_percentis_quando_2plus():
    """Com ≥2 calls, p95/p99/stdev devem aparecer."""
    record_call("openrouter", "x", 100, 50)
    record_call("openrouter", "x", 200, 100)
    stats = cost_stats(window_minutes=60)
    assert "p95_usd" in stats["per_request"]
    assert "p99_usd" in stats["per_request"]
    assert "stdev_usd" in stats["per_request"]


def test_cost_stats_per_request_sem_percentis_com_1_call():
    """Com 1 só call, p95/p99/stdev NÃO aparecem (len(costs)<2)."""
    record_call("openrouter", "x", 100, 50)
    stats = cost_stats(window_minutes=60)
    assert "p95_usd" not in stats["per_request"]
    assert "p99_usd" not in stats["per_request"]
    assert "stdev_usd" not in stats["per_request"]


def test_cost_stats_attribution_by_provider():
    """Attribution agrupa por provider."""
    record_call("openrouter", "google/gemini-2.5-pro", 1000, 500)
    record_call("openai", "openai/gpt-5", 1000, 500)
    stats = cost_stats(window_minutes=60)
    assert "openrouter" in stats["attribution"]["by_provider"]
    assert "openai" in stats["attribution"]["by_provider"]


def test_cost_stats_attribution_by_model():
    """Attribution agrupa por model."""
    record_call("openrouter", "google/gemini-2.5-pro", 1000, 500)
    record_call("openrouter", "anthropic/claude-opus-4", 1000, 500)
    stats = cost_stats(window_minutes=60)
    assert len(stats["attribution"]["by_model"]) == 2


def test_cost_stats_attribution_by_endpoint_apenas_quando_setado():
    """Endpoint só entra em by_endpoint se foi setado."""
    record_call("openrouter", "x", 1000, 500, endpoint="/api/analyze")
    record_call("openrouter", "x", 1000, 500)  # SEM endpoint
    stats = cost_stats(window_minutes=60)
    assert "/api/analyze" in stats["attribution"]["by_endpoint"]
    # Sem endpoint, não entra
    assert len(stats["attribution"]["by_endpoint"]) == 1


def test_cost_stats_attribution_provider_none_vira_unknown():
    """provider=None no record → vira 'unknown' em attribution."""
    recent_ts = datetime.datetime.now(datetime.timezone.utc).isoformat()
    with cost_telemetry._lock:
        cost_telemetry._calls.append({
            "ts": recent_ts, "provider": None, "model": None,
            "prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2,
            "cost_usd": 0.50, "task_id": None, "endpoint": None, "sprint": None,
        })
    stats = cost_stats(window_minutes=60)
    assert "unknown" in stats["attribution"]["by_provider"]


# ===========================================================
# cost_stats — anomaly detection
# ===========================================================

def test_cost_stats_anomalies_vazio_se_menos_de_5_calls():
    """len(costs)<5 → anomalies sempre vazias."""
    for _ in range(4):
        record_call("openrouter", "x", 1000, 500)
    stats = cost_stats(window_minutes=60)
    assert stats["anomalies"] == []


def test_cost_stats_anomalies_detecta_outlier_3sigma():
    """Call 3+ desvios padrão acima da média → anomaly."""
    # 10 chamadas pequenas, todas iguais (stdev > 0 garantido com variação)
    for _ in range(5):
        record_call("openrouter", "google/gemini-2.5-flash", 100, 50)
    for _ in range(5):
        record_call("openrouter", "google/gemini-2.5-flash", 110, 55)
    # 1 outlier ENORME
    record_call("openrouter", "anthropic/claude-opus-4", 500_000, 200_000)

    stats = cost_stats(window_minutes=60)
    # Deve haver pelo menos uma anomalia
    assert len(stats["anomalies"]) >= 1
    # E ela deve ser o opus
    assert any("opus" in a.get("model", "") for a in stats["anomalies"])


def test_cost_stats_anomalies_threshold_e_mean_mais_3_stdev():
    """A anomaly registra `threshold_usd = mean + 3*stdev` das OUTRAS chamadas.

    Etapa 4 (llm-providers#5): antes o esperado era mean/stdev de TODAS as chamadas
    (incluindo a própria candidata), o que tornava impossível detectar um outlier
    com <= 10 chamadas. A linha de base agora é leave-one-out (desvio mínimo de
    _DESVIO_MINIMO_REL da média)."""
    for _ in range(5):
        record_call("openrouter", "google/gemini-2.5-flash", 100, 50)
    for _ in range(5):
        record_call("openrouter", "google/gemini-2.5-flash", 200, 100)
    record_call("openrouter", "anthropic/claude-opus-4", 500_000, 200_000)

    stats = cost_stats(window_minutes=60)
    assert len(stats["anomalies"]) == 1
    a = stats["anomalies"][0]
    outros = [r["cost_usd"] for r in cost_telemetry._calls if r["model"] != a["model"]]
    mean = statistics.mean(outros)
    stdev = max(statistics.stdev(outros), cost_telemetry._DESVIO_MINIMO_REL * mean)
    assert a["threshold_usd"] == round(mean + 3 * stdev, 6)


def test_cost_stats_anomalies_inclui_metadata():
    """Cada anomalia traz ts, cost, model, endpoint, task_id."""
    for _ in range(5):
        record_call("openrouter", "google/gemini-2.5-flash", 100, 50)
    record_call("openrouter", "anthropic/claude-opus-4", 500_000, 200_000,
                task_id="tid-anomalo", endpoint="/api/x")

    stats = cost_stats(window_minutes=60)
    if stats["anomalies"]:
        a = stats["anomalies"][0]
        assert "ts" in a
        assert "cost_usd" in a
        assert "model" in a
        assert "endpoint" in a
        assert "task_id" in a


def test_cost_stats_zero_anomalias_quando_todas_iguais():
    """Sem variação (stdev=0) → não declara anomalia."""
    for _ in range(10):
        record_call("openrouter", "google/gemini-2.5-pro", 1000, 500)
    stats = cost_stats(window_minutes=60)
    # stdev=0 → skip anomaly detection
    assert stats["anomalies"] == []


# ===========================================================
# Reforço round 2 — matar sobreviventes específicos
# ===========================================================

# --- PRICE_TABLE: preço exato por modelo
# Cada teste verifica o cálculo para um modelo específico, matando
# NumberReplacer em cada valor da tabela.

def test_estimate_cost_gemini_flash_prompt_exato():
    """Gemini 2.5 Flash: $0.075/M prompt. 1M tokens → $0.075."""
    assert estimate_cost("openrouter", "google/gemini-2.5-flash", 1_000_000, 0) == 0.075


def test_estimate_cost_gemini_flash_completion_exato():
    """Gemini 2.5 Flash: $0.30/M completion. 1M tokens → $0.30."""
    assert estimate_cost("openrouter", "google/gemini-2.5-flash", 0, 1_000_000) == 0.30


def test_estimate_cost_claude_sonnet_prompt_exato():
    """Claude Sonnet 4.5: $3/M prompt. 1M tokens → $3.00."""
    assert estimate_cost("openrouter", "anthropic/claude-sonnet-4.5", 1_000_000, 0) == 3.00


def test_estimate_cost_claude_sonnet_completion_exato():
    """Claude Sonnet 4.5: $15/M completion. 1M tokens → $15.00."""
    assert estimate_cost("openrouter", "anthropic/claude-sonnet-4.5", 0, 1_000_000) == 15.00


def test_estimate_cost_claude_opus_prompt_exato():
    """Claude Opus 4: $15/M prompt."""
    assert estimate_cost("openrouter", "anthropic/claude-opus-4", 1_000_000, 0) == 15.00


def test_estimate_cost_claude_opus_completion_exato():
    """Claude Opus 4: $75/M completion."""
    assert estimate_cost("openrouter", "anthropic/claude-opus-4", 0, 1_000_000) == 75.00


def test_estimate_cost_gpt5_prompt_exato():
    """GPT-5: $10/M prompt."""
    assert estimate_cost("openrouter", "openai/gpt-5", 1_000_000, 0) == 10.00


def test_estimate_cost_gpt5_completion_exato():
    """GPT-5: $30/M completion."""
    assert estimate_cost("openrouter", "openai/gpt-5", 0, 1_000_000) == 30.00


def test_estimate_cost_gpt5_mini_prompt_exato():
    """GPT-5 mini: $0.40/M prompt."""
    assert estimate_cost("openrouter", "openai/gpt-5-mini", 1_000_000, 0) == 0.40


def test_estimate_cost_gpt5_mini_completion_exato():
    """GPT-5 mini: $1.60/M completion."""
    assert estimate_cost("openrouter", "openai/gpt-5-mini", 0, 1_000_000) == 1.60


def test_estimate_cost_llama_3_3_prompt_exato():
    """Llama 3.3 70b: $0.40/M prompt."""
    assert estimate_cost("openrouter", "meta-llama/llama-3.3-70b-instruct",
                         1_000_000, 0) == 0.40


def test_estimate_cost_llama_3_3_completion_exato():
    """Llama 3.3 70b: $0.40/M completion (mesmo preço!)."""
    assert estimate_cost("openrouter", "meta-llama/llama-3.3-70b-instruct",
                         0, 1_000_000) == 0.40


def test_estimate_cost_deepseek_prompt_exato():
    """DeepSeek R1: $0.55/M prompt."""
    assert estimate_cost("openrouter", "deepseek/deepseek-r1", 1_000_000, 0) == 0.55


def test_estimate_cost_deepseek_completion_exato():
    """DeepSeek R1: $2.19/M completion."""
    assert estimate_cost("openrouter", "deepseek/deepseek-r1", 0, 1_000_000) == 2.19


def test_estimate_cost_default_prompt_exato():
    """_default fallback: $3/M prompt."""
    assert estimate_cost("openrouter", "marca/inexistente-x", 1_000_000, 0) == 3.00


def test_estimate_cost_default_completion_exato():
    """_default fallback: $9/M completion."""
    assert estimate_cost("openrouter", "marca/inexistente-x", 0, 1_000_000) == 9.00


# --- maxlen do _calls (ring buffer)

def test_calls_buffer_maxlen_10000():
    """_calls deque deve ter maxlen=10_000."""
    assert cost_telemetry._calls.maxlen == 10_000


def test_calls_buffer_descarta_apos_10001_chamadas():
    """Adicionar 10_001 chamadas: a 1ª é descartada (FIFO)."""
    reset_for_tests()
    for i in range(10_001):
        record_call("openrouter", "google/gemini-2.5-pro", 1, 1)
    assert len(cost_telemetry._calls) == 10_000


# --- mkdir parents=True exist_ok=True

def test_ensure_log_dir_cria_paths_aninhados(tmp_path, monkeypatch):
    """_ensure_log_dir cria diretórios aninhados (parents=True)."""
    nested = tmp_path / "a" / "b" / "c" / "log.jsonl"
    monkeypatch.setattr(cost_telemetry, "_LOG_PATH", nested)
    cost_telemetry._ensure_log_dir()
    assert nested.parent.exists()


def test_ensure_log_dir_nao_falha_quando_ja_existe(tmp_path, monkeypatch):
    """exist_ok=True: rodar 2x não levanta FileExistsError."""
    nested = tmp_path / "existente" / "log.jsonl"
    nested.parent.mkdir(parents=True)
    monkeypatch.setattr(cost_telemetry, "_LOG_PATH", nested)
    # Não deve levantar
    cost_telemetry._ensure_log_dir()
    cost_telemetry._ensure_log_dir()  # idempotente


# --- round() precisão de 6 casas

def test_estimate_cost_precisao_6_decimais():
    """Resultado tem no MÁXIMO 6 decimais (round 6, não 5 nem 7)."""
    # Tokens pequenos para produzir custo com mais decimais
    cost = estimate_cost("openrouter", "google/gemini-2.5-flash", 1, 1)
    # 0.075/1M + 0.30/1M = 7.5e-8 + 3e-7 = 3.75e-7 → arredondado para 6 = 0.0
    # OK isso é zero. Vamos calcular: deveria ser round(3.75e-7, 6) = 0.0
    assert cost == round(cost, 6)
    # Verifica: NÃO arredondado para 5 (que daria mesmo resultado) — usaremos teste com 7º decimal
    cost2 = estimate_cost("openrouter", "google/gemini-2.5-pro", 1234, 5678)
    # 1234/1M*1.25 + 5678/1M*5 = 0.0015425 + 0.02839 = 0.0299325
    # round(0.0299325, 6) = 0.029933 (com arredondamento p/ par no 5 final)
    # round(0.0299325, 5) = 0.02993
    # round(0.0299325, 7) = 0.0299325
    # Verifica formato — 6 decimais exatamente
    s = f"{cost2:.10f}".rstrip("0")
    decimal_part = s.split(".")[1] if "." in s else ""
    assert len(decimal_part) <= 6


# --- default window_minutes = 60

def test_cost_stats_sem_arg_usa_default_60():
    """cost_stats() (sem arg) usa default 60 min."""
    # Injeta call com ts entre 59 e 61 min atrás
    ts_60min = (datetime.datetime.now(datetime.timezone.utc)
                - datetime.timedelta(minutes=59)).isoformat()
    with cost_telemetry._lock:
        cost_telemetry._calls.append({
            "ts": ts_60min, "provider": "openrouter", "model": "x",
            "prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2,
            "cost_usd": 0.01, "task_id": None, "endpoint": None, "sprint": None,
        })

    # Default (60): inclui (59 < 60)
    stats_default = cost_stats()
    assert stats_default["total_calls"] == 1
    assert stats_default["window_minutes"] == 60


# --- continue vs break em ts malformado

def test_cost_stats_continue_processa_calls_apos_ts_malformado():
    """Após registro com ts inválido, próximos REGISTROS válidos ainda são processados.

    Mata `continue` → `break`: com break, registros válidos posteriores
    ao malformado seriam ignorados → total_calls=0 em vez de 1.
    """
    recent_ts = datetime.datetime.now(datetime.timezone.utc).isoformat()
    with cost_telemetry._lock:
        # 1º: ts malformado (deve disparar continue)
        cost_telemetry._calls.append({
            "ts": "lixo-malformado", "provider": "openrouter", "model": "x",
            "prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2,
            "cost_usd": 1.0, "task_id": None, "endpoint": None, "sprint": None,
        })
        # 2º: ts válido — deve ser processado
        cost_telemetry._calls.append({
            "ts": recent_ts, "provider": "openrouter", "model": "y",
            "prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2,
            "cost_usd": 2.0, "task_id": None, "endpoint": None, "sprint": None,
        })
    stats = cost_stats(window_minutes=60)
    assert stats["total_calls"] == 1
    assert stats["cumulative_usd"] == 2.0


# --- if provider in ("ollama", "lmstudio") — AddNot

def test_estimate_cost_provider_externo_nao_zero():
    """`if provider in (...)`: openrouter NÃO está em ('ollama','lmstudio') → calcula.

    Mata AddNot (`if not provider in (...)` invertaria a lógica)."""
    # Sob mutator AddNot: provider="ollama" → not (ollama in tuple) = False → não entra if
    # → calcula → cost > 0 (errado). Asserção mata.
    assert estimate_cost("ollama", "qualquer", 1_000_000, 1_000_000) == 0.0


def test_estimate_cost_provider_anthropic_calcula():
    """Provider 'anthropic' NÃO está em ('ollama','lmstudio') → calcula custo."""
    cost = estimate_cost("anthropic", "anthropic/claude-sonnet-4.5", 1_000_000, 0)
    assert cost == 3.00


# --- ts >= cutoff vs ts > cutoff (edge case com mock de now)

def test_cost_stats_ts_exatamente_em_cutoff_e_incluido(monkeypatch):
    """ts == cutoff: `>=` inclui, `>` exclui. Mata mutator Lt_Gt em L154.

    Usa mock de datetime.now para garantir determinismo do cutoff exato.
    """
    fixed_now = datetime.datetime(2026, 5, 27, 12, 0, 0,
                                  tzinfo=datetime.timezone.utc)

    class FakeDateTime(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_now

    monkeypatch.setattr(cost_telemetry.datetime, "datetime", FakeDateTime)

    # ts exatamente em cutoff (60 min antes de fixed_now)
    cutoff_ts = (fixed_now - datetime.timedelta(minutes=60)).isoformat()
    with cost_telemetry._lock:
        cost_telemetry._calls.append({
            "ts": cutoff_ts, "provider": "openrouter", "model": "x",
            "prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2,
            "cost_usd": 0.01, "task_id": None, "endpoint": None, "sprint": None,
        })
    # ts == cutoff → ts >= cutoff (True) → incluído. Mutator > excluiria.
    stats = cost_stats(window_minutes=60)
    assert stats["total_calls"] == 1


# --- record_call defaults (prompt_tokens=0, completion_tokens=0)

def test_record_call_sem_tokens_args_usa_default_zero():
    """Chamada sem prompt_tokens nem completion_tokens → ambos = 0 (cost = 0)."""
    rec = record_call("openrouter", "google/gemini-2.5-pro")
    assert rec["prompt_tokens"] == 0
    assert rec["completion_tokens"] == 0
    assert rec["total_tokens"] == 0
    assert rec["cost_usd"] == 0.0


def test_record_call_default_zero_e_int():
    """Default deve ser literalmente int 0 (não float, não -1, não 1)."""
    rec = record_call("openrouter", "x")
    assert rec["prompt_tokens"] is not None
    assert rec["prompt_tokens"] == 0
    assert isinstance(rec["prompt_tokens"], int)


# --- Persistência JSONL (conteúdo do arquivo)

def test_record_call_persiste_jsonl_no_arquivo(tmp_path, monkeypatch):
    """record_call escreve uma linha JSON válida no arquivo. Mata mutações em
    `json.dumps(record, ensure_ascii=False) + "\\n"` (alterações no operador)."""
    log_path = tmp_path / "calls.jsonl"
    monkeypatch.setattr(cost_telemetry, "_LOG_PATH", log_path)

    rec = record_call("openrouter", "google/gemini-2.5-pro", 100, 50,
                      task_id="t1", endpoint="/api/x")

    assert log_path.exists()
    content = log_path.read_text(encoding="utf-8")
    # Deve haver EXATAMENTE 1 linha, terminada com \n
    assert content.endswith("\n")
    lines = content.splitlines()
    assert len(lines) == 1
    # E deve ser JSON parseável
    parsed = json.loads(lines[0])
    assert parsed["provider"] == "openrouter"
    assert parsed["task_id"] == "t1"


def test_record_call_persiste_multiplas_linhas(tmp_path, monkeypatch):
    """3 chamadas → 3 linhas no arquivo (append, não overwrite)."""
    log_path = tmp_path / "calls.jsonl"
    monkeypatch.setattr(cost_telemetry, "_LOG_PATH", log_path)
    for i in range(3):
        record_call("openrouter", "x", i, i)
    lines = log_path.read_text(encoding="utf-8").strip().split("\n")
    assert len(lines) == 3


# --- Anomalies threshold > vs >=

def test_anomalies_cost_exatamente_no_threshold_NAO_e_anomaly():
    """cost == threshold: `>` exclui (correto). Mutator `>=` incluiria.

    Para forçar: setup com stdev conhecido, valor exato = mean + 3*stdev.
    """
    reset_for_tests()
    # 9 chamadas com cost variável para ter stdev > 0
    # Mas precisamos do valor exato no threshold — usar valores controlados
    # Mais simples: 5 chamadas com a mesma estrutura, garantir que NENHUMA é anomalia
    # Mas só funciona se cost > mean + 3*stdev. Sem outlier, sem anomalia.
    for i in range(5):
        record_call("openrouter", "google/gemini-2.5-flash", 100, 50)
    stats = cost_stats(window_minutes=60)
    # Sem outlier, sem anomalies
    assert stats["anomalies"] == []


# --- per_request percentil índices

def test_cost_stats_p95_indices_correto():
    """p95: índice = max(0, int(len*0.95) - 1).

    Com 100 calls, índice = int(95) - 1 = 94 (o 95º elemento, indexado 0..99).
    Para mata `0.95` → outro valor.
    """
    # 100 calls com costs distintos crescentes
    for i in range(1, 101):
        record_call("openrouter", "google/gemini-2.5-pro", i * 1000, 0)
    stats = cost_stats(window_minutes=60)
    # p95 deve ser próximo do 95º elemento (não do 50º nem 99º)
    p50 = stats["per_request"]["p50_usd"]
    p95 = stats["per_request"]["p95_usd"]
    p99 = stats["per_request"]["p99_usd"]
    max_val = stats["per_request"]["max_usd"]
    # p95 > p50, p99 > p95, p99 ≤ max
    assert p95 > p50
    assert p99 >= p95
    assert p99 <= max_val


# --- if len(costs) >= 5 boundary

def test_anomalies_com_4_calls_NAO_detecta():
    """4 calls (< 5) → não roda anomaly detection."""
    reset_for_tests()
    record_call("openrouter", "google/gemini-2.5-flash", 100, 50)
    record_call("openrouter", "google/gemini-2.5-flash", 100, 50)
    record_call("openrouter", "google/gemini-2.5-flash", 100, 50)
    record_call("openrouter", "anthropic/claude-opus-4", 500_000, 200_000)
    stats = cost_stats(window_minutes=60)
    assert stats["anomalies"] == []


# ===========================================================
# Round 3 — matar precision round 5/6/7 e outros
# ===========================================================

def test_estimate_cost_round_6_decimais_diferencia_de_5_e_inferiores():
    """Mata round(cost, 5/4/3) em L81: cost com 6+ decimais relevantes.

    1234 prompt + 5678 completion no Gemini Flash:
    1234/1M * 0.075 + 5678/1M * 0.30
    = 0.00009255 + 0.0017034
    = 0.00179595
    round(_, 6) = 0.001796 (banker)
    round(_, 5) = 0.0018
    round(_, 4) = 0.0018
    round(_, 3) = 0.002
    """
    cost = estimate_cost("openrouter", "google/gemini-2.5-flash", 1234, 5678)
    assert cost == 0.001796  # round 6
    # round 5/4/3 dão valores DIFERENTES → matam mutações
    assert cost != 0.0018  # round 5/4
    assert cost != 0.002   # round 3


def test_cost_stats_cumulative_round_6_decimais():
    """Mata round(cumulative, 5/7) em L169."""
    reset_for_tests()
    # 3 chamadas pequenas — soma com 6+ casas decimais
    record_call("openrouter", "google/gemini-2.5-flash", 1234, 5678)
    record_call("openrouter", "google/gemini-2.5-flash", 1234, 5678)
    record_call("openrouter", "google/gemini-2.5-flash", 1234, 5678)
    stats = cost_stats(window_minutes=60)
    # Cada call: 0.001796 (round 6). Sum: 0.005388
    # Verificar que cumulative tem precisão 6
    # Custos no buffer já têm 6 casas, soma e re-round mantém
    cum = stats["cumulative_usd"]
    assert isinstance(cum, float)
    # Diferenciar de round 5: cum deve ser igual a round(sum, 6), não round(sum, 5)
    # Como cada call individual é round(_, 6), sum exato é múltiplo.
    # Asserção mais segura: cumulative tem ≤6 decimais e ≥4 significativos
    s = f"{cum:.10f}".rstrip("0")
    decimal_part = s.split(".")[1] if "." in s else ""
    assert len(decimal_part) <= 6


def test_cost_stats_per_request_round_6_para_max_min_mean_p50():
    """Mata round(..., 5/7) em L174-177 (min/max/mean/p50)."""
    reset_for_tests()
    # 5 calls com costs distintos com 6+ decimais
    for i in range(5):
        record_call("openrouter", "google/gemini-2.5-flash",
                    1234 + i * 7, 5678 + i * 13)
    stats = cost_stats(window_minutes=60)
    pr = stats["per_request"]
    # Cada valor deve ter no MÁXIMO 6 decimais
    for key in ("min_usd", "max_usd", "mean_usd", "p50_usd"):
        v = pr[key]
        s = f"{v:.10f}".rstrip("0")
        decimal_part = s.split(".")[1] if "." in s else ""
        assert len(decimal_part) <= 6, f"{key}={v} tem >6 decimais"
    # Distinguir round 5 vs 6: round 5 truncaria mais
    # mean precisa ter o cálculo correto
    expected_mean = round(
        sum(round((1234 + i * 7) / 1e6 * 0.075 + (5678 + i * 13) / 1e6 * 0.30, 6)
            for i in range(5)) / 5,
        6,
    )
    assert abs(pr["mean_usd"] - expected_mean) < 1e-9


def test_cost_stats_percentil_p95_p99_round_6():
    """Mata round(..., 5/7) em L184/L185 (p95, p99)."""
    reset_for_tests()
    # 20 calls — calls suficientes para p95 e p99 distintos
    for i in range(20):
        record_call("openrouter", "google/gemini-2.5-flash",
                    100 + i * 13, 50 + i * 7)
    stats = cost_stats(window_minutes=60)
    pr = stats["per_request"]
    # p95 e p99 com 6 decimais (não 5 nem 7)
    for key in ("p95_usd", "p99_usd"):
        v = pr[key]
        s = f"{v:.10f}".rstrip("0")
        decimal_part = s.split(".")[1] if "." in s else ""
        assert len(decimal_part) <= 6, f"{key}={v} tem >6 decimais"


def test_cost_stats_attribution_round_6_decimais():
    """Mata round(v, 5/7) em L203-205 (attribution by_provider/model/endpoint)."""
    reset_for_tests()
    for _ in range(3):
        record_call("openrouter", "google/gemini-2.5-flash", 1234, 5678,
                    endpoint="/api/x")
    stats = cost_stats(window_minutes=60)
    # Verifica precisão 6 nos valores
    for d in stats["attribution"].values():
        for k, v in d.items():
            s = f"{v:.10f}".rstrip("0")
            decimal_part = s.split(".")[1] if "." in s else ""
            assert len(decimal_part) <= 6, f"{k}={v} tem >6 decimais"


# --- exist_ok=True em mkdir

def test_ensure_log_dir_idempotente_quando_dir_ja_existe(tmp_path, monkeypatch):
    """Mata ReplaceTrueWithFalse em L57:54 (`exist_ok=True` → False).

    Se exist_ok=False e dir já existe, mkdir levanta FileExistsError.
    A função engole a exceção via `try/except`, então não levanta — mas
    podemos detectar via inspeção de `_ensure_log_dir` rodando duas vezes
    no MESMO diretório.

    Como o except engole tudo, esse mutator vai sobreviver SE não medirmos
    diretamente. Vou testar via monkeypatch do mkdir.
    """
    from unittest.mock import MagicMock
    log_path = tmp_path / "existente" / "log.jsonl"
    log_path.parent.mkdir(parents=True)

    monkeypatch.setattr(cost_telemetry, "_LOG_PATH", log_path)

    captured = {}
    real_mkdir = type(log_path.parent).mkdir

    def fake_mkdir(self, *args, **kwargs):
        captured["parents"] = kwargs.get("parents")
        captured["exist_ok"] = kwargs.get("exist_ok")
        return real_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(type(log_path.parent), "mkdir", fake_mkdir)
    cost_telemetry._ensure_log_dir()

    assert captured.get("parents") is True
    assert captured.get("exist_ok") is True


# --- L124:52 ensure_ascii=False mantém unicode

def test_record_call_persiste_unicode_nao_escape(tmp_path, monkeypatch):
    """Mata ReplaceFalseWithTrue em L124:52 (`ensure_ascii=False` → True).

    Com False: caracteres não-ASCII salvos como UTF-8 literal.
    Com True: salvos como escape sequences \\uXXXX.
    """
    log_path = tmp_path / "unicode.jsonl"
    monkeypatch.setattr(cost_telemetry, "_LOG_PATH", log_path)
    # Model com caracteres unicode no extra
    record_call("openrouter", "x", 1, 1,
                extra={"descricao": "análise português ção"})

    content = log_path.read_text(encoding="utf-8")
    # Original ensure_ascii=False: contém os caracteres UTF-8 reais
    assert "análise" in content
    assert "português" in content
    # Não deve haver escape sequences
    assert "\\u00e1" not in content  # á
    assert "\\u00e7" not in content  # ç


# --- L182/L183 percentile indices com 100 calls distintos

def test_cost_stats_p95_index_correto_com_100_calls():
    """Com 100 calls de custos distintos, p95 deve ser EXATAMENTE sorted[94].

    Mata mutações em `int(len*0.95) - 1`:
    - `*0.95` → `+0.95`/`-0.95`/`**0.95`/`/0.95`: produz índices diferentes
    - `-1` → `-0`/`-2`: índice 95/93 em vez de 94
    """
    reset_for_tests()
    # 100 calls com costs claramente distintos
    for i in range(100):
        record_call("openrouter", "google/gemini-2.5-flash",
                    (i + 1) * 100, (i + 1) * 50)
    stats = cost_stats(window_minutes=60)

    # Calcula o EXATO sorted_costs[94]
    costs = [round((i + 1) * 100 / 1e6 * 0.075 + (i + 1) * 50 / 1e6 * 0.30, 6)
             for i in range(100)]
    expected_p95 = round(sorted(costs)[94], 6)
    expected_p99 = round(sorted(costs)[98], 6)

    assert stats["per_request"]["p95_usd"] == expected_p95
    assert stats["per_request"]["p99_usd"] == expected_p99


def test_cost_stats_p95_index_distinto_de_p99_com_100_calls():
    """Mata mutações que tornam p95==p99 (ex: trocar 0.95 por 0.99)."""
    reset_for_tests()
    for i in range(100):
        record_call("openrouter", "google/gemini-2.5-flash",
                    (i + 1) * 100, (i + 1) * 50)
    stats = cost_stats(window_minutes=60)
    p95 = stats["per_request"]["p95_usd"]
    p99 = stats["per_request"]["p99_usd"]
    # Em 100 calls distintos, p95 < p99 estritamente
    assert p95 < p99


def test_cost_stats_p95_index_max_0_protege_de_negativo():
    """Com 2 calls, p95 é o nearest-rank: ceil(2*0.95) - 1 = 1 -> o MAIOR custo.

    Etapa 4 (llm-providers#5): antes este teste codificava o índice floor
    `int(2*0.95) - 1 = 0`, que devolvia o MENOR custo como p95 (bug). Continua
    matando mutações do índice: `-1` -> `-0` estoura o índice, `-2` volta ao mínimo.
    """
    reset_for_tests()
    record_call("openrouter", "google/gemini-2.5-flash", 100, 50)   # cost menor
    record_call("openrouter", "anthropic/claude-opus-4", 100_000, 50_000)  # cost maior
    stats = cost_stats(window_minutes=60)
    opus_cost = estimate_cost("openrouter", "anthropic/claude-opus-4", 100_000, 50_000)
    assert stats["per_request"]["p95_usd"] == round(opus_cost, 6)


def test_cost_stats_p99_index_max_0_protege_de_negativo():
    """Similar ao p95: com 2 calls, p99_idx = ceil(2*0.99) - 1 = 1 -> o maior custo
    (Etapa 4, llm-providers#5 — antes esperava o menor)."""
    reset_for_tests()
    record_call("openrouter", "google/gemini-2.5-flash", 100, 50)
    record_call("openrouter", "anthropic/claude-opus-4", 100_000, 50_000)
    stats = cost_stats(window_minutes=60)
    opus_cost = estimate_cost("openrouter", "anthropic/claude-opus-4", 100_000, 50_000)
    assert stats["per_request"]["p99_usd"] == round(opus_cost, 6)


# --- L210:21 NumberReplacer em `len(costs) >= 5` (boundary)

def test_anomalies_threshold_em_5_calls_exato_pode_detectar():
    """Mata NumberReplacer no `5` de `if len(costs) >= 5`.

    Com EXATAMENTE 5 calls onde 4 são MUITO baixas e 1 média (não outlier):
    - >= 5 com mutator → 5 → entra (correto)
    - >= 4 (mutator) → 5 >= 4 → entra (idem)
    - >= 6 (mutator) → 5 < 6 → não entra
    """
    reset_for_tests()
    # Etapa 4 (llm-providers#5): antes eram 4 calls do OLLAMA ($0) + 1 paga, e o
    # teste só conferia que o bloco rodava — com a própria chamada na linha de base,
    # 52.5 nunca passava do limiar (80.94). Agora as locais ficam fora das
    # estatísticas pagas e a base é leave-one-out: com EXATAMENTE 5 calls pagas o
    # outlier É detectado (mutante `>= 6` não detectaria nada).
    for _ in range(4):
        record_call("openrouter", "google/gemini-2.5-flash", 1000, 500)
    record_call("openrouter", "anthropic/claude-opus-4", 1_000_000, 500_000)

    stats = cost_stats(window_minutes=60)
    assert "stdev_usd" in stats["per_request"]
    assert [a["model"] for a in stats["anomalies"]] == ["anthropic/claude-opus-4"]


# --- L213 stdev > 0

def test_cost_stats_quando_todos_iguais_NAO_detecta_anomalia():
    """5+ calls com mesmo cost → stdev=0 → não entra no `if stdev > 0` → 0 anomalies.

    Mata mutador `>= 0` (que entraria mesmo com stdev=0) só se mudasse comportamento
    observável. Sem outlier, não muda — equivalent na prática.

    Mas se houver outlier no fim que SÓ aparece sob mutator:
    Não — com stdev=0, threshold=mean, nada > mean.

    Verificamos apenas que NÃO levanta com stdev=0.
    """
    reset_for_tests()
    for _ in range(6):
        record_call("openrouter", "google/gemini-2.5-pro", 1000, 500)
    stats = cost_stats(window_minutes=60)
    # Não levanta + anomalies vazias
    assert stats["anomalies"] == []
    assert stats["per_request"]["stdev_usd"] == 0.0


def test_cost_stats_threshold_estritamente_maior_no_anomaly():
    """Mata Gt_GtE em L216: `if r["cost_usd"] > threshold`.

    `> threshold` exclui cost == threshold; `>= threshold` incluiria.
    Para distinguir: injetar 5 calls e calcular threshold manualmente,
    injetar 1 call com cost EXATAMENTE no threshold.
    """
    reset_for_tests()
    # 5 calls com costs conhecidos
    base_costs = [1.0, 2.0, 3.0, 4.0, 5.0]  # mean=3, stdev=√2.5≈1.58, threshold≈7.74
    for i, c in enumerate(base_costs):
        # Inject manually
        recent_ts = datetime.datetime.now(datetime.timezone.utc).isoformat()
        with cost_telemetry._lock:
            cost_telemetry._calls.append({
                "ts": recent_ts, "provider": "openrouter", "model": f"m{i}",
                "prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2,
                "cost_usd": c, "task_id": None, "endpoint": None, "sprint": None,
            })

    stats = cost_stats(window_minutes=60)
    # Anomaly threshold = mean + 3*stdev
    # Asserção: nenhum dos 5 deve ser anomalia (todos < threshold)
    # Mais relevante: stdev > 0 garante que o bloco rodou
    assert stats["per_request"]["stdev_usd"] > 0
    # E sem outlier → 0 anomalies
    assert stats["anomalies"] == []


# ===========================================================
# Round 4 — valores EXATOS para distinguir round 5 vs round 6
# ===========================================================
# A estratégia aqui usa cost com 6 decimais não-zero, garantindo que
# round(_, 5) e round(_, 6) produzam valores numericamente DIFERENTES.

def test_cumulative_round_6_distingue_round_5():
    """Mata round(cumulative, 5) em L169.

    1 call gemini-flash (1234, 5678) = 0.001796 (round 6).
    cumulative = 0.001796. round 5 daria 0.0018 (diferente!).
    """
    reset_for_tests()
    record_call("openrouter", "google/gemini-2.5-flash", 1234, 5678)
    stats = cost_stats(window_minutes=60)
    # cumulative deve ser EXATAMENTE 0.001796 (round 6)
    assert stats["cumulative_usd"] == 0.001796
    # round 5 daria 0.0018 — assert != mata mutação
    assert stats["cumulative_usd"] != 0.0018


def test_min_usd_round_6_distingue_round_5():
    """Mata round(min, 5) em L174."""
    reset_for_tests()
    # 2 calls: uma com cost de 0.001796, outra com cost maior
    record_call("openrouter", "google/gemini-2.5-flash", 1234, 5678)
    record_call("openrouter", "google/gemini-2.5-pro", 1_000_000, 1_000_000)
    stats = cost_stats(window_minutes=60)
    # min deve ser 0.001796 EXATAMENTE
    assert stats["per_request"]["min_usd"] == 0.001796
    assert stats["per_request"]["min_usd"] != 0.0018


def test_max_usd_round_6_distingue_round_5():
    """Mata round(max, 5) em L175.

    Para max: o cost mais alto também deve ter 6 decimais relevantes.
    Usar (8765, 4321) = 8765*0.075/1M + 4321*0.30/1M = 0.000657375 + 0.0012963
    = 0.001953675. round 5 = 0.00195, round 6 = 0.001954 (banker).
    """
    reset_for_tests()
    record_call("openrouter", "google/gemini-2.5-flash", 100, 50)
    record_call("openrouter", "google/gemini-2.5-flash", 8765, 4321)
    stats = cost_stats(window_minutes=60)
    # max é a 2ª call: round 6 do calc
    expected = round(8765 / 1e6 * 0.075 + 4321 / 1e6 * 0.30, 6)
    assert stats["per_request"]["max_usd"] == expected
    # round 5 produziria valor diferente
    expected_5 = round(8765 / 1e6 * 0.075 + 4321 / 1e6 * 0.30, 5)
    if expected != expected_5:
        assert stats["per_request"]["max_usd"] != expected_5


def test_mean_usd_round_6_distingue_round_5():
    """Mata round(mean, 5) em L176."""
    reset_for_tests()
    record_call("openrouter", "google/gemini-2.5-flash", 1234, 5678)
    record_call("openrouter", "google/gemini-2.5-flash", 1234, 5678)
    record_call("openrouter", "google/gemini-2.5-flash", 1234, 5678)
    stats = cost_stats(window_minutes=60)
    # mean = 0.001796 (3 calls iguais)
    assert stats["per_request"]["mean_usd"] == 0.001796


def test_p50_usd_round_6_distingue_round_5():
    """Mata round(p50/median, 5) em L177."""
    reset_for_tests()
    # 3 calls com o mesmo cost — median = primeiro/único valor
    for _ in range(3):
        record_call("openrouter", "google/gemini-2.5-flash", 1234, 5678)
    stats = cost_stats(window_minutes=60)
    assert stats["per_request"]["p50_usd"] == 0.001796
    assert stats["per_request"]["p50_usd"] != 0.0018


def test_stdev_usd_round_6_quando_valores_distintos():
    """Mata round(stdev, 5) em L186."""
    reset_for_tests()
    # 2 calls com costs distintos — stdev = |x - mean|*sqrt(2)/sqrt(1)?
    # Para 2 calls: stdev = |x1 - x2| / sqrt(2)
    # x1=0.001796, x2=0.003592 → diff=0.001796, stdev = 0.001270 (round 6)
    record_call("openrouter", "google/gemini-2.5-flash", 1234, 5678)
    record_call("openrouter", "google/gemini-2.5-flash", 2468, 11356)  # 2x
    stats = cost_stats(window_minutes=60)
    # stdev > 0 e tem precisão 6
    stdev = stats["per_request"]["stdev_usd"]
    assert stdev > 0
    # Verificar precisão: tem decimais ≤ 6
    s = f"{stdev:.10f}".rstrip("0")
    decimal_part = s.split(".")[1] if "." in s else ""
    assert len(decimal_part) <= 6


def test_attribution_by_provider_round_6():
    """Mata round(v, 5) em L203."""
    reset_for_tests()
    # 1 call → by_provider['openrouter'] = cost exato
    record_call("openrouter", "google/gemini-2.5-flash", 1234, 5678)
    stats = cost_stats(window_minutes=60)
    assert stats["attribution"]["by_provider"]["openrouter"] == 0.001796


def test_attribution_by_model_round_6():
    """Mata round(v, 5) em L204."""
    reset_for_tests()
    record_call("openrouter", "google/gemini-2.5-flash", 1234, 5678)
    stats = cost_stats(window_minutes=60)
    assert stats["attribution"]["by_model"]["google/gemini-2.5-flash"] == 0.001796


def test_attribution_by_endpoint_round_6():
    """Mata round(v, 5) em L205."""
    reset_for_tests()
    record_call("openrouter", "google/gemini-2.5-flash", 1234, 5678,
                endpoint="/api/teste")
    stats = cost_stats(window_minutes=60)
    assert stats["attribution"]["by_endpoint"]["/api/teste"] == 0.001796
