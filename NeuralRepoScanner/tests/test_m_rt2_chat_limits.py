"""M-RT-2 — DoS via /api/reversa/chat (max_tokens / pergunta sem limite).

Origem: auditoria de segurança. O endpoint `POST /api/reversa/chat/{repo}` NÃO
exige auth e dispara inferência no Ollama com `num_predict=request.max_tokens`.
A classe `ReversaChatRequest` tinha `pergunta: str` e `max_tokens: int = 800`
SEM limites — um atacante podia enviar uma pergunta gigantesca e `max_tokens`
enorme para esgotar GPU/CPU/contexto do modelo.

Correção: campos com Pydantic `Field`:
  - `pergunta: str = Field(..., min_length=1, max_length=4000)`
  - `max_tokens: int = Field(800, ge=1, le=2048)`

A validação acontece no parse do modelo, ANTES de qualquer chamada LLM — então
o teto é garantido sem tocar a lógica de `_call_ollama_text`.

Estes testes validam o MODELO diretamente (sem TestClient, sem Ollama, sem rede).

Estilo: AAA, nomes comportamentais em PT-BR.
"""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from backend.routers.reversa import ReversaChatRequest


# ===========================================================================
# max_tokens — fora dos limites é rejeitado
# ===========================================================================
def test_max_tokens_absurdamente_alto_e_rejeitado():
    # Arrange + Act + Assert — 100 milhões estoura o teto le=2048.
    with pytest.raises(ValidationError):
        ReversaChatRequest(pergunta="oi", max_tokens=100_000_000)


def test_max_tokens_negativo_e_rejeitado():
    with pytest.raises(ValidationError):
        ReversaChatRequest(pergunta="oi", max_tokens=-1)


def test_max_tokens_zero_e_rejeitado():
    # ge=1 → zero é inválido.
    with pytest.raises(ValidationError):
        ReversaChatRequest(pergunta="oi", max_tokens=0)


def test_max_tokens_no_teto_e_aceito():
    # Limite superior exato (le=2048) deve passar.
    req = ReversaChatRequest(pergunta="oi", max_tokens=2048)
    assert req.max_tokens == 2048


# ===========================================================================
# pergunta — comprimento fora dos limites é rejeitado
# ===========================================================================
def test_pergunta_vazia_e_rejeitada():
    with pytest.raises(ValidationError):
        ReversaChatRequest(pergunta="", max_tokens=800)


def test_pergunta_acima_do_teto_e_rejeitada():
    # 5000 chars > max_length=4000.
    with pytest.raises(ValidationError):
        ReversaChatRequest(pergunta="a" * 5000, max_tokens=800)


def test_pergunta_no_teto_e_aceita():
    # Exatamente 4000 chars (max_length) deve passar.
    req = ReversaChatRequest(pergunta="a" * 4000, max_tokens=800)
    assert len(req.pergunta) == 4000


# ===========================================================================
# Caso feliz e default
# ===========================================================================
def test_payload_valido_e_aceito():
    req = ReversaChatRequest(pergunta="oi", max_tokens=800)
    assert req.pergunta == "oi"
    assert req.max_tokens == 800


def test_max_tokens_default_e_800():
    # Omitir max_tokens usa o default 800 (dentro dos limites).
    req = ReversaChatRequest(pergunta="qual o proposito do projeto?")
    assert req.max_tokens == 800


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
