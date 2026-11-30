"""Bug-to-test (Regra 5a.7) — geração Ollama lenta-mas-constante prendia horas.

BUG (parte do travamento da reversa em 60% por 3h): `_ollama_generate_once` usa
`timeout=(10, OLLAMA_READ_TIMEOUT_S)` com stream=True; o read-timeout é só STALL
entre chunks. Um 32B em CPU gera devagar mas CONSTANTE (token a cada poucos
segundos), então o read-timeout NUNCA dispara e uma única chamada pode levar
horas, sem nenhum teto de tempo TOTAL.

FIX esperado: deadline wall-clock (OLLAMA_GEN_DEADLINE_S) dentro do loop de
chunks que aborta a geração e devolve kind='timeout' (escalável -> failover).

Determinístico: `requests.post` mockado (gerador que pinga chunks
indefinidamente, gap zero) + `time.monotonic` mockado para avançar além do
deadline sem sleep real. Sem rede, sem Ollama.
"""
from __future__ import annotations

import os
import sys

import pytest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from backend import llm_providers


class _FakePost:
    """Resposta streaming que emite chunks SEMPRE (gap zero) — simula geração
    lenta-mas-constante: o read-timeout por-chunk nunca dispararia."""

    status_code = 200

    def __init__(self, max_lines: int = 5000):
        self._max = max_lines
        self.closed = False

    def iter_lines(self):
        # Bounded (anti-hang do próprio teste): se o deadline NÃO abortar, a
        # geração termina sozinha e devolve ok=True -> o assert kind=='timeout'
        # falha de forma limpa (RED), sem travar a suíte.
        for _ in range(self._max):
            yield b'{"response":"x"}'

    def close(self):
        self.closed = True


def test_dado_geracao_lenta_mas_constante_quando_deadline_estoura_entao_aborta_timeout(monkeypatch):
    # Arrange — post devolve stream infinito-ish; relógio salta além do deadline.
    monkeypatch.setattr(llm_providers.requests, "post", lambda *a, **k: _FakePost())

    chamadas = {"n": 0}

    def _fake_monotonic():
        chamadas["n"] += 1
        # 1ª chamada = _start (t=0); a partir daí, muito além do deadline default.
        return 0.0 if chamadas["n"] == 1 else 10_000.0

    monkeypatch.setattr(llm_providers.time, "monotonic", _fake_monotonic)

    prov = llm_providers.OllamaProvider()

    # Act
    ok, payload, kind = prov._ollama_generate_once(
        "http://host:11434", "deepseek-r1:32b", "prompt qualquer", 1536, json_mode=False
    )

    # Assert — abortou por deadline total, sinal escalável 'timeout'.
    assert ok is False
    assert kind == "timeout"
    assert "Deadline" in payload or "deadline" in payload.lower()


def test_dado_geracao_saudavel_rapida_quando_dentro_do_deadline_entao_ok(monkeypatch):
    # Regressão: geração que termina ANTES do deadline não é abortada.
    class _FakeFast(_FakePost):
        def iter_lines(self):
            yield b'{"response":"resultado "}'
            yield b'{"response":"completo"}'
            # Etapa 3 (llm-analyzer#14): toda geração completa do Ollama termina com
            # `done: true`; um stream sem ele é tratado como geração interrompida.
            yield b'{"response":"","done":true}'

    monkeypatch.setattr(llm_providers.requests, "post", lambda *a, **k: _FakeFast())
    # Relógio sempre 0 -> nunca estoura o deadline.
    monkeypatch.setattr(llm_providers.time, "monotonic", lambda: 0.0)

    prov = llm_providers.OllamaProvider()
    ok, payload, kind = prov._ollama_generate_once(
        "http://host:11434", "modelo", "prompt", 1536, json_mode=False
    )

    assert ok is True
    assert kind == "ok"
    assert "resultado" in payload.get("text", "")
