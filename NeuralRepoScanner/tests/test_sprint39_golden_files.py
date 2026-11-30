"""Golden Files — Sprint 39.4.

Captura estrutura (chaves + tipos) de respostas JSON dos endpoints chave.
Detecta regressão de forma sem precisar conhecer a lógica: se alguma chave
desaparecer, mudar tipo, ou tipo de elemento mudar, o teste falha com diff
visível.

Não usa biblioteca externa (sem dep nova de syrupy). Padrão caseiro:
- Helper `_shape(data)` extrai forma estrutural recursivamente
- Salva em `tests/snapshots/<nome>.json` na primeira execução
- Compara nas próximas execuções
- `UPDATE_SNAPSHOTS=1 pytest ...` regrava (intencional ao mudar API)

Ignora deliberadamente valores efêmeros (timestamps, latência, contadores)
para focar em forma. Lista de chaves a normalizar abaixo.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest


_SNAPSHOT_DIR = Path(__file__).parent / "snapshots"
_SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)

# Chaves cujo valor é efêmero ou variável — só comparamos o TIPO, não o conteúdo.
# Aceita match parcial (substring).
_VOLATILE_KEYS = (
    "timestamp", "last_at", "latency_ms", "elapsed_ms", "updated_at",
    "calls", "success", "failed", "fallback_triggered", "last_model",
    "consecutive_fatal", "is_open", "cooldown_remaining_s", "last_reason",
)


def _shape(value: Any, key: str = "") -> Any:
    """Reduz `value` à sua forma estrutural (tipos + chaves), sem valores."""
    if any(volatile in key.lower() for volatile in _VOLATILE_KEYS):
        return f"<{type(value).__name__}>"
    if isinstance(value, dict):
        return {k: _shape(v, k) for k, v in sorted(value.items())}
    if isinstance(value, list):
        if not value:
            return []
        # Lista homogênea: pega shape do primeiro elemento (assume uniformidade)
        return [_shape(value[0], key + "[]")]
    if isinstance(value, bool):
        return "<bool>"
    if isinstance(value, int):
        return "<int>"
    if isinstance(value, float):
        return "<float>"
    if isinstance(value, str):
        return "<str>"
    if value is None:
        return "<null>"
    return f"<{type(value).__name__}>"


def _match_snapshot(name: str, data: Any) -> None:
    """Compara shape de `data` com `tests/snapshots/{name}.json`.

    Quando arquivo não existe, salva e passa (primeira execução).
    `UPDATE_SNAPSHOTS=1` força reescrita.
    """
    snapshot_path = _SNAPSHOT_DIR / f"{name}.json"
    shape = _shape(data)
    formatted = json.dumps(shape, indent=2, ensure_ascii=False, sort_keys=True)

    if os.getenv("UPDATE_SNAPSHOTS") or not snapshot_path.exists():
        snapshot_path.write_text(formatted, encoding="utf-8")
        print(f"\n[snapshot] {name} gravado em {snapshot_path}")
        return

    expected = snapshot_path.read_text(encoding="utf-8").strip()
    actual = formatted.strip()
    if expected != actual:
        import difflib
        diff = "\n".join(difflib.unified_diff(
            expected.splitlines(), actual.splitlines(),
            fromfile=f"{name}.json (esperado)", tofile=f"{name}.json (atual)",
            lineterm="",
        ))
        raise AssertionError(
            f"Snapshot '{name}' divergiu. Para aceitar a mudança intencionalmente, "
            f"rode: UPDATE_SNAPSHOTS=1 pytest tests/test_sprint39_golden_files.py\n\nDIFF:\n{diff}"
        )


# ===========================================================
# Endpoints com forma estável
# ===========================================================

@pytest.fixture(scope="module")
def client():
    from fastapi.testclient import TestClient
    from backend.app import app
    return TestClient(app)


def test_snapshot_health_llm(client):
    """Forma do `/api/health/llm` — estrutura `hosts` ou `active_host` + `timestamp`."""
    r = client.get("/api/health/llm")
    assert r.status_code == 200
    payload = r.json()
    # `cpu_models` (detecção CPU-only via /api/ps) é volátil por AMBIENTE: vem
    # `[{...}]` quando há um modelo carregado em CPU no Ollama e `[]` quando não
    # há — duas FORMAS diferentes para o _shape, o que tornaria o snapshot flaky
    # conforme o estado do host. Removido do snapshot pelo mesmo motivo que
    # `models_validation` em test_snapshot_llm_providers. A presença/forma de
    # cpu_models é coberta por tests/test_provider_routing_timeout.py.
    payload.pop("cpu_models", None)
    _match_snapshot("health_llm", payload)


def test_snapshot_llm_providers(client):
    """Forma do `/api/llm/providers` — 7 providers + cadeia ativa + usage/circuit por provider.

    Sprint 39.4: para garantir ordem-independente, zeramos
    `llm_usage_stats` antes da captura — assim `last_at` é sempre `None` e
    contadores sempre 0, independente do que rodou antes nessa sessão pytest.
    """
    from backend.state import llm_usage_stats
    # Reset de telemetria para shape determinístico
    llm_usage_stats.clear()
    r = client.get("/api/llm/providers")
    assert r.status_code == 200
    payload = r.json()
    # `models_validation` é preenchido por uma thread de startup e seu SHAPE
    # varia conforme a validação já rodou (ex.: partial_fallback vazio vs
    # populado, hosts_alive com/sem itens). Isso tornava o snapshot flaky por
    # ORDEM de execução (passava isolado, falhava na suíte). Removemos do shape
    # comparado — a forma estável dos providers/chain é o que este golden cobre.
    payload.pop("models_validation", None)
    _match_snapshot("llm_providers", payload)


def test_snapshot_reversa_agents_help(client):
    """Forma do `/api/reversa/agents_help` — catálogo dos 15 agentes + doc_levels."""
    r = client.get("/api/reversa/agents_help")
    assert r.status_code == 200
    _match_snapshot("reversa_agents_help", r.json())


def test_snapshot_history_stats(client):
    """Forma do `/api/history/stats` — totais + breakdown por fonte."""
    r = client.get("/api/history/stats")
    assert r.status_code == 200
    _match_snapshot("history_stats", r.json())


def test_snapshot_search_index_stats(client, tmp_path, monkeypatch):
    """Forma do `/api/search/index_stats` — métricas do trigram index (Sprint 16).

    Constrói um índice próprio num tmp: antes o teste só passava lendo o índice
    de PRODUÇÃO (com um índice vazio, `last_rebuild_iso` é null e a forma muda).
    """
    import backend.trigram_index as ti

    sdd, idx = tmp_path / "sdd", tmp_path / "idx"
    (sdd / "repo_snapshot").mkdir(parents=True)
    (sdd / "repo_snapshot" / "Blueprint_Reversa_repo_snapshot.md").write_text(
        "# Blueprint\n\nAutenticação JWT com FastAPI.\n", encoding="utf-8")
    ti.build_trigram_index(sdd_base=sdd, index_dir=idx)
    monkeypatch.setattr(ti, "_DEFAULT_INDEX_DIR", idx)
    monkeypatch.setattr(ti, "_DEFAULT_SDD_BASE", sdd)

    r = client.get("/api/search/index_stats")
    assert r.status_code == 200
    _match_snapshot("search_index_stats", r.json())


def test_snapshot_clarify_repo_inexistente(client):
    """Forma do `/api/reversa/clarify/<inexistente>` — estrutura vazia para repo sem clarif."""
    r = client.get("/api/reversa/clarify/_snapshot_repo_inexistente_xyz")
    assert r.status_code == 200
    _match_snapshot("clarify_inexistente", r.json())
