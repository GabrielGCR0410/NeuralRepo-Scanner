"""Etapa 4 (llm-providers#11) — merge ao vivo do Arena (opt-in, ARENA_RANKING_URL).

ACHADO: cada slug ao vivo virava um regex SEM âncora (busca por substring) posto
ANTES do snapshot: o 'gpt-5' ao vivo capturava openai/gpt-5-mini e gpt-5-nano, e o
'claude-opus-4' capturava opus 4.5 e 4.7 — anulando as regras cuidadosas do
snapshot. E, depois de uma falha de rede, o snapshot de fallback ficava cacheado
pelas 6 h inteiras de _ARENA_TTL, apesar do comentário 'cacheado curto p/ retry'.

Air-gapped: requests.get do catálogo dublado.
"""
from __future__ import annotations

import pytest

from backend import openrouter_catalog as C

LIVE = [
    {"model": "gpt-5", "score": 1450},
    {"model": "gpt-5-mini", "score": 1380},
    {"model": "claude-opus-4", "score": 1420},
    {"model": "claude-opus-4-7", "score": 1500},
]


@pytest.fixture(autouse=True)
def _cache_limpo():
    C.reset_cache_for_tests()
    yield
    C.reset_cache_for_tests()


def _notas(ids):
    return {i: C.quality_score(i) for i in ids}


def test_slug_ao_vivo_nao_captura_variantes():
    variantes = ["openai/gpt-5-nano", "anthropic/claude-opus-4.5", "google/gemini-2.5-flash-lite"]
    so_snapshot = _notas(variantes)
    C.reset_cache_for_tests()
    C.fetch_arena_scores(scores=LIVE + [{"model": "gemini-2.5-flash", "score": 1449}])
    assert _notas(variantes) == so_snapshot


def test_slug_ao_vivo_casa_o_proprio_modelo():
    C.fetch_arena_scores(scores=LIVE)
    assert C.quality_score("openai/gpt-5") == round(1450 / 1500 * 100, 1)
    assert C.quality_score("openai/gpt-5-mini") == round(1380 / 1500 * 100, 1)
    assert C.quality_score("anthropic/claude-opus-4") == round(1420 / 1500 * 100, 1)
    assert C.quality_score("anthropic/claude-opus-4.7") == 100.0     # '4-7' casa '4.7'
    assert C.quality_score("openai/gpt-5:free") == round(1450 / 1500 * 100, 1)


class _Resp:
    status_code = 200

    def __init__(self, corpo):
        self._corpo = corpo

    def json(self):
        return self._corpo


def test_falha_de_rede_e_cacheada_curto(monkeypatch):
    chamadas = []
    agora = [1_000_000.0]
    monkeypatch.setattr(C.time, "time", lambda: agora[0])

    def fora(url, **kw):
        chamadas.append(url)
        raise ConnectionError("espelho fora")

    monkeypatch.setattr(C.requests, "get", fora)
    C.fetch_arena_scores(url="http://espelho.test/arena")
    assert C._arena_cache["source"] == "snapshot(fallback)"

    monkeypatch.setattr(C.requests, "get",
                        lambda url, **kw: chamadas.append(url) or _Resp({"models": LIVE}))
    agora[0] += 60                                   # dentro da janela curta: cache
    C.fetch_arena_scores(url="http://espelho.test/arena")
    assert len(chamadas) == 1
    agora[0] += C._ARENA_RETRY_S                     # passou a janela curta: tenta de novo
    C.fetch_arena_scores(url="http://espelho.test/arena")
    assert len(chamadas) == 2
    assert C._arena_cache["source"] == "live+snapshot"
    assert C._ARENA_RETRY_S < C._ARENA_TTL


def test_sucesso_continua_cacheado_pelo_ttl_longo(monkeypatch):
    chamadas = []
    agora = [1_000_000.0]
    monkeypatch.setattr(C.time, "time", lambda: agora[0])
    monkeypatch.setattr(C.requests, "get",
                        lambda url, **kw: chamadas.append(url) or _Resp({"models": LIVE}))
    C.fetch_arena_scores(url="http://espelho.test/arena")
    agora[0] += C._ARENA_RETRY_S + 1
    C.fetch_arena_scores(url="http://espelho.test/arena")
    assert len(chamadas) == 1
