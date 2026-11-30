"""Sprint 58 — Fundação agnóstica das capacidades portadas (repo-validator,
skill-ab-benchmark).

As duas capacidades NÃO podem fixar um modelo de nuvem: usam a cadeia de modelos do
sistema (Ollama + fallback), resolvida por env com fallback regressão-zero — mesmo
padrão dos tiers do `model_router`. Resolvido em tempo de CHAMADA (lazy) para o
monkeypatch dos testes pegar.
"""
from __future__ import annotations

import backend.config as config


def test_modelo_validator_usa_env_quando_setado(monkeypatch):
    monkeypatch.setenv("MODELO_VALIDATOR", "meu-modelo:7b,fallback:3b")
    assert config.modelo_validator() == "meu-modelo:7b,fallback:3b"


def test_modelo_validator_cai_para_analise_sem_env(monkeypatch):
    monkeypatch.delenv("MODELO_VALIDATOR", raising=False)
    assert config.modelo_validator() == config.MODELO_ANALISE


def test_modelo_validator_env_vazio_cai_para_fallback(monkeypatch):
    monkeypatch.setenv("MODELO_VALIDATOR", "   ")  # só espaços = não setado
    assert config.modelo_validator() == config.MODELO_ANALISE


def test_modelo_benchmark_usa_env_quando_setado(monkeypatch):
    monkeypatch.setenv("MODELO_BENCHMARK", "qwen3-coder:30b")
    assert config.modelo_benchmark() == "qwen3-coder:30b"


def test_modelo_benchmark_cai_para_reversa_sem_env(monkeypatch):
    monkeypatch.delenv("MODELO_BENCHMARK", raising=False)
    assert config.modelo_benchmark() == config.MODELO_REVERSA
