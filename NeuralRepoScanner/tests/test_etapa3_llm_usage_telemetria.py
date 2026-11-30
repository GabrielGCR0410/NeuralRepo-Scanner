"""Etapa 3 (llm-providers#3) — a telemetria de custo ignorava o `usage` real do OpenRouter.

ACHADO: `_OpenAICompatibleProvider._post` devolvia só o texto e descartava
`body['usage']`; nenhum provider preenchia `resp['usage']`. O código de
telemetria em `_call_llm_with_fallback` (`usage = resp.get('usage') or {}`, cujo
comentário diz "OpenRouter retorna usage real") sempre caía na estimativa
len(prompt)//4 e num_predict//2: toda chamada paga era registrada com 768
tokens de saída (1500 em modo texto), distorcendo /api/llm/cost_stats.

CORREÇÃO: o provider OpenAI-compatível propaga `usage` (prompt_tokens /
completion_tokens) no resultado de call_json/call_text; o Google normaliza o
`usageMetadata` para o mesmo formato. Sem `usage` na resposta, a estimativa segue.

Air-gapped: requests.post dublado.
"""
from __future__ import annotations

import pytest

from backend import llm_analyzer as A
from backend import llm_providers as P
from backend.services import cost_telemetry as T


@pytest.fixture(autouse=True)
def _buffer_limpo():
    T.reset_for_tests()
    yield
    T.reset_for_tests()


class _Resp:
    status_code = 200

    def __init__(self, body):
        self._body = body

    def json(self):
        return self._body


def _openrouter(monkeypatch, body):
    monkeypatch.setattr(P.requests, "post", lambda *a, **k: _Resp(body))
    prov = P.get_provider("openrouter")
    monkeypatch.setattr(type(prov), "api_key", "sk-or-falsa")
    return prov


USO = {"prompt_tokens": 11, "completion_tokens": 3, "total_tokens": 14}


def test_openrouter_call_text_e_call_json_propagam_usage(monkeypatch):
    prov = _openrouter(monkeypatch, {"choices": [{"message": {"content": '{"ok": 1}'}}],
                                     "usage": dict(USO)})
    r_txt = prov.call_text("prompt", model="google/gemini-2.5-flash")
    r_json = prov.call_json("prompt", model="google/gemini-2.5-flash")
    for r in (r_txt, r_json):
        assert r["success"] is True
        assert r["usage"]["prompt_tokens"] == 11
        assert r["usage"]["completion_tokens"] == 3


def test_post_continua_devolvendo_tripla(monkeypatch):
    """Contrato interno usado por outros testes/código: (ok, conteudo, erro)."""
    prov = _openrouter(monkeypatch, {"choices": [{"message": {"content": "oi"}}],
                                     "usage": dict(USO)})
    assert prov._post("p", model="x/y", num_predict=10, json_mode=False) == (True, "oi", "")


def test_telemetria_registra_os_tokens_reais(monkeypatch):
    _openrouter(monkeypatch, {"choices": [{"message": {"content": "resposta curta"}}],
                              "usage": dict(USO)})
    monkeypatch.setattr(A, "_resolve_provider_chain", lambda local_model_hint=False: ["openrouter"])
    res = A._call_llm_with_fallback("x" * 400, model="google/gemini-2.5-flash", mode="text",
                                    num_predict=3000)
    assert res["success"] is True
    registros = [r for r in T._calls if r["provider"] == "openrouter"]
    assert len(registros) == 1
    assert (registros[0]["prompt_tokens"], registros[0]["completion_tokens"]) == (11, 3)
    assert registros[0]["cost_usd"] == T.estimate_cost("openrouter", "google/gemini-2.5-flash", 11, 3)


def test_sem_usage_na_resposta_mantem_a_estimativa(monkeypatch):
    _openrouter(monkeypatch, {"choices": [{"message": {"content": "resposta"}}]})
    monkeypatch.setattr(A, "_resolve_provider_chain", lambda local_model_hint=False: ["openrouter"])
    A._call_llm_with_fallback("x" * 400, model="google/gemini-2.5-flash", mode="text",
                              num_predict=3000)
    (reg,) = [r for r in T._calls if r["provider"] == "openrouter"]
    assert (reg["prompt_tokens"], reg["completion_tokens"]) == (100, 1500)


def test_google_normaliza_usage_metadata(monkeypatch):
    body = {"candidates": [{"content": {"parts": [{"text": '{"a": 1}'}]}}],
            "usageMetadata": {"promptTokenCount": 21, "candidatesTokenCount": 5,
                              "totalTokenCount": 26}}
    monkeypatch.setattr(P.requests, "post", lambda *a, **k: _Resp(body))
    prov = P.GoogleAIStudioProvider()
    monkeypatch.setattr(type(prov), "api_key", "chave-falsa")
    monkeypatch.setattr(P, "QUARANTINE_ALLOWED_PROVIDERS", {"google"})
    res = prov.call_json("prompt")
    assert res["success"] is True
    assert (res["usage"]["prompt_tokens"], res["usage"]["completion_tokens"]) == (21, 5)
