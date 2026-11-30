"""Testes TDD — Pendência 2: cancelamento responsivo + progresso vivo.

Duas metades, ativadas de forma INDEPENDENTE (gate por-teste, nao no modulo):

  A) Heartbeat de progresso — modulo novo `backend/progress_heartbeat.py`
     (gate: `pytest.importorskip` dentro de cada teste).
  B) Cancelamento cooperativo do pipeline — simbolos novos em
     `backend/reversa_orchestrator.py`: `PipelineCancelled`, `raise_if_cancelled`,
     `default_should_cancel` (gate: `hasattr` por-teste).

>>> ESTADO: implementacao NAO existe ainda. Os gates mantem a suite VERDE ate a
codificacao (autorizada explicitamente). Quando os simbolos nascerem, os testes
correspondentes ATIVAM sozinhos e guiam o dev (TDD).

Este item NAO toca `unpackers/` — nenhuma excecao de autorizacao necessaria.
Determinismo: clock/sleep curtos com margem ampla; sem LLM, sem rede. Estilo AAA.
"""
from __future__ import annotations

import threading
import time

import pytest


# =====================================================================
# A) Heartbeat de progresso — backend/progress_heartbeat.py
# =====================================================================

def _hb():
    """Importa o modulo do heartbeat ou SKIPA o teste se ainda nao existe."""
    return pytest.importorskip(
        "backend.progress_heartbeat",
        reason="Pendência 2 — progress_heartbeat ainda nao implementado (codificacao sob autorizacao)",
    )


def test_dado_target_rapido_quando_run_with_heartbeat_entao_devolve_resultado():
    hb = _hb()
    msgs = []

    resultado = hb.run_with_heartbeat(
        lambda: 7, on_progress=msgs.append, label="x", interval_s=10.0
    )

    assert resultado == 7  # alvo rapido: heartbeat pode nem disparar.


def test_dado_target_demorado_quando_run_with_heartbeat_entao_emite_progresso():
    hb = _hb()
    msgs = []

    def _lento():
        time.sleep(0.15)  # >> interval -> pelo menos 1 batida
        return "ok"

    resultado = hb.run_with_heartbeat(
        _lento, on_progress=msgs.append, label="processando", interval_s=0.02
    )

    assert resultado == "ok"
    assert len(msgs) >= 1, "esperava ao menos uma batida de progresso"
    assert any("processando" in m for m in msgs)


def test_dado_target_que_levanta_quando_run_with_heartbeat_entao_reraise_sem_thread_viva():
    hb = _hb()

    class Boom(RuntimeError):
        pass

    def _explode():
        raise Boom("falhou")

    with pytest.raises(Boom):
        hb.run_with_heartbeat(_explode, on_progress=lambda m: None, label="x", interval_s=0.02)

    # A thread-timer (nomeada "progress-heartbeat" pela impl) nao pode sobreviver.
    assert not any(
        t.name == "progress-heartbeat" and t.is_alive() for t in threading.enumerate()
    ), "thread-heartbeat vazou apos excecao do target"


def test_dado_on_progress_none_quando_run_with_heartbeat_entao_roda_target_sem_erro():
    hb = _hb()
    assert hb.run_with_heartbeat(lambda: 42, on_progress=None, label="x") == 42


def test_dado_retorno_quando_run_with_heartbeat_entao_nenhuma_thread_heartbeat_viva():
    hb = _hb()

    hb.run_with_heartbeat(lambda: time.sleep(0.05), on_progress=lambda m: None,
                          label="x", interval_s=0.01)

    assert not any(
        t.name == "progress-heartbeat" and t.is_alive() for t in threading.enumerate()
    ), "thread-heartbeat continua viva apos o retorno"


# =====================================================================
# B) Cancelamento cooperativo — backend/reversa_orchestrator.py
# =====================================================================

def _orch_sym(nome: str):
    """Devolve o atributo `nome` do orquestrador ou SKIPA se ainda nao existe."""
    import backend.reversa_orchestrator as orch_mod
    if not hasattr(orch_mod, nome):
        pytest.skip(f"Pendência 2 — {nome} ainda nao implementado (codificacao sob autorizacao)")
    return getattr(orch_mod, nome)


def test_dado_pipeline_cancelled_quando_definido_entao_e_excecao():
    PipelineCancelled = _orch_sym("PipelineCancelled")
    assert issubclass(PipelineCancelled, Exception)


def test_dado_should_cancel_true_quando_raise_if_cancelled_entao_levanta():
    raise_if_cancelled = _orch_sym("raise_if_cancelled")
    PipelineCancelled = _orch_sym("PipelineCancelled")

    with pytest.raises(PipelineCancelled):
        raise_if_cancelled(lambda: True, "scout")


def test_dado_should_cancel_false_ou_none_quando_raise_if_cancelled_entao_nao_levanta():
    raise_if_cancelled = _orch_sym("raise_if_cancelled")

    # Nenhuma das duas formas deve levantar (regressao zero quando nao ha cancel).
    raise_if_cancelled(lambda: False, "scout")
    raise_if_cancelled(None, "scout")


def test_dado_task_cancelada_no_contextvar_quando_default_should_cancel_entao_true(monkeypatch):
    default_should_cancel = _orch_sym("default_should_cancel")
    import backend.state as state

    monkeypatch.setattr(state, "is_cancelled", lambda t: True)
    token = state.current_task_id.set("t-cancel")
    try:
        assert default_should_cancel() is True
    finally:
        state.current_task_id.reset(token)


def test_dado_task_nao_cancelada_quando_default_should_cancel_entao_false(monkeypatch):
    default_should_cancel = _orch_sym("default_should_cancel")
    import backend.state as state

    monkeypatch.setattr(state, "is_cancelled", lambda t: False)
    token = state.current_task_id.set("t-ok")
    try:
        assert default_should_cancel() is False
    finally:
        state.current_task_id.reset(token)


# NOTA (golden de integracao real): durante a codificacao, adicionar um smoke
# test que roda `execute_full_pipeline` sobre uma pasta-fonte minuscula com os
# agentes mockados (sem LLM) e `should_cancel` que vira True apos a 1a fase,
# asseverando: (a) o pipeline para em <=1 fase com status "cancelled"; (b)
# `_write_artifacts` ainda grava os artefatos PARCIAIS ja produzidos. Mantido
# fora daqui porque exige stub do stack de agentes (nao e unidade pura).
