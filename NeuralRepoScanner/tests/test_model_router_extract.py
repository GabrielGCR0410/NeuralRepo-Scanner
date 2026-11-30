"""Testes TDD — Sprint 56: tier EXTRACT do model_router (Archaeologist).

O Archaeologist (maior prompt da reversa) ganha um tier próprio `MODELO_REVERSA_EXTRACT`
p/ ser roteado a um modelo rápido em hosts lentos, sem rebaixar os demais agentes.
Sem o env setado → cai para MODELO_REVERSA (regressão zero).
"""
from __future__ import annotations

import backend.model_router as mr


def test_archaeologist_usa_extract_quando_env_setado(monkeypatch):
    monkeypatch.setattr(mr, "_base_reversa", lambda: "qwen2.5-coder:32b")
    monkeypatch.setenv("MODELO_REVERSA_EXTRACT", "qwen2.5-coder:7b")
    assert mr.modelo_para_agente("archaeologist") == "qwen2.5-coder:7b"
    # Os demais agentes de síntese seguem no MODELO_REVERSA (qualidade).
    assert mr.modelo_para_agente("architect") == "qwen2.5-coder:32b"
    assert mr.modelo_para_agente("writer") == "qwen2.5-coder:32b"


def test_archaeologist_cai_para_base_sem_env(monkeypatch):
    """Regressão zero: sem MODELO_REVERSA_EXTRACT, o Archaeologist usa MODELO_REVERSA."""
    monkeypatch.setattr(mr, "_base_reversa", lambda: "deepseek-r1:32b")
    monkeypatch.delenv("MODELO_REVERSA_EXTRACT", raising=False)
    assert mr.modelo_para_agente("archaeologist") == "deepseek-r1:32b"


def test_extract_nao_afeta_outros_tiers(monkeypatch):
    monkeypatch.setattr(mr, "_base_reversa", lambda: "base-model")
    monkeypatch.setenv("MODELO_REVERSA_EXTRACT", "fast-extract")
    monkeypatch.delenv("MODELO_REVERSA_FAST", raising=False)
    monkeypatch.delenv("MODELO_REVERSA_REVIEW", raising=False)
    # FAST e REVIEW não setados → base; EXTRACT não vaza para eles.
    assert mr.modelo_para_agente("scout") == "base-model"
    assert mr.modelo_para_agente("reviewer") == "base-model"
    assert mr.modelo_para_agente("archaeologist") == "fast-extract"
