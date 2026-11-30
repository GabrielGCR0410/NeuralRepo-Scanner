"""Sprint 59 — teto wall-clock POR FASE do pipeline Reversa.

Uma fase travada (ex.: Archaeologist no ghidra, chamada Ollama pendurada) ficava presa
até o teto GLOBAL de 1h. `_run_com_timeout` aborta a fase isolada, preservando o contexto
(override de modelo, Sprint 48) e sem deixar o worker zumbi corromper a fase seguinte.
"""
from __future__ import annotations

import contextvars
import time

import pytest

import backend.reversa_orchestrator as orch


def test_run_com_timeout_retorna_resultado():
    assert orch._run_com_timeout(lambda: 42, 5, label="x") == 42


def test_run_com_timeout_desabilitado_roda_direto():
    # timeout <= 0 → sem worker (regressão zero)
    assert orch._run_com_timeout(lambda: 7, 0, label="x") == 7


def test_run_com_timeout_levanta_em_fase_travada():
    with pytest.raises(TimeoutError):
        orch._run_com_timeout(lambda: time.sleep(3), 0.2, label="travada")


def test_run_com_timeout_relevanta_excecao_do_fn():
    def _boom():
        raise ValueError("falha na fase")
    with pytest.raises(ValueError, match="falha na fase"):
        orch._run_com_timeout(_boom, 5, label="x")


def test_run_com_timeout_preserva_contexto_do_modelo():
    """Crucial: o worker roda em outra thread, mas copy_context preserva o override
    de modelo da fase (contextvar) — senão o roteamento por agente (Sprint 48) quebraria."""
    cv = contextvars.ContextVar("modelo_fase_teste", default="default")
    tok = cv.set("qwen3-coder:30b")
    try:
        visto = orch._run_com_timeout(lambda: cv.get(), 5, label="x")
        assert visto == "qwen3-coder:30b"
    finally:
        cv.reset(tok)


def test_phase_timeout_s_env(monkeypatch):
    monkeypatch.setenv("REVERSA_PHASE_TIMEOUT_S", "300")
    assert orch._phase_timeout_s() == 300
    monkeypatch.delenv("REVERSA_PHASE_TIMEOUT_S", raising=False)
    assert orch._phase_timeout_s() == 1800           # default sem env (não exige editar .env)
    monkeypatch.setenv("REVERSA_PHASE_TIMEOUT_S", "0")
    assert orch._phase_timeout_s() == 0              # 0 desabilita
