"""Testes TDD — Sprint 57: tier VERIFY (Verifier) separado de REVIEW.

O Verifier (checador adversarial claim×código) ganha tier próprio
`MODELO_REVERSA_VERIFY` p/ usar um modelo de FAMÍLIA DIFERENTE do gerador
(quebra o ponto cego — verificação independente). Sem o env → cai p/ REVIEW;
sem REVIEW → cai p/ MODELO_REVERSA (regressão zero).
"""
from __future__ import annotations

import backend.model_router as mr


def test_verifier_usa_verify_quando_setado(monkeypatch):
    monkeypatch.setattr(mr, "_base_reversa", lambda: "base")
    monkeypatch.setenv("MODELO_REVERSA_VERIFY", "deepseek-coder-v2:16b-lite")
    monkeypatch.setenv("MODELO_REVERSA_REVIEW", "qwen3-coder:30b")
    assert mr.modelo_para_agente("verifier") == "deepseek-coder-v2:16b-lite"
    # reviewer continua no REVIEW — não pega o VERIFY
    assert mr.modelo_para_agente("reviewer") == "qwen3-coder:30b"


def test_verifier_cai_para_review_sem_verify(monkeypatch):
    monkeypatch.setattr(mr, "_base_reversa", lambda: "base")
    monkeypatch.delenv("MODELO_REVERSA_VERIFY", raising=False)
    monkeypatch.setenv("MODELO_REVERSA_REVIEW", "rev-model")
    assert mr.modelo_para_agente("verifier") == "rev-model"


def test_verifier_cai_para_base_sem_verify_nem_review(monkeypatch):
    """Regressão zero: sem VERIFY nem REVIEW, o Verifier usa MODELO_REVERSA."""
    monkeypatch.setattr(mr, "_base_reversa", lambda: "base-model")
    monkeypatch.delenv("MODELO_REVERSA_VERIFY", raising=False)
    monkeypatch.delenv("MODELO_REVERSA_REVIEW", raising=False)
    assert mr.modelo_para_agente("verifier") == "base-model"


def test_verify_nao_vaza_para_reviewer_nem_outros(monkeypatch):
    monkeypatch.setattr(mr, "_base_reversa", lambda: "base")
    monkeypatch.setenv("MODELO_REVERSA_VERIFY", "verify-only")
    monkeypatch.delenv("MODELO_REVERSA_REVIEW", raising=False)
    assert mr.modelo_para_agente("reviewer") == "base"
    assert mr.modelo_para_agente("reconstructor") == "base"
    assert mr.modelo_para_agente("verifier") == "verify-only"
