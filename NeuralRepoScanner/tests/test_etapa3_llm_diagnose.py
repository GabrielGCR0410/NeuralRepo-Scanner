"""Etapa 3 (llm-providers#4) — /api/reversa/diagnose dizia 'Ollama ok' com o Ollama fora.

ACHADO: o 'ollama_quick_test' chamava `_call_ollama_text('Diga apenas PONG.')` sem
modelo: `_is_local_model(None)` é False, então a chain inteira era usada e, com a
ordem padrão (openrouter primeiro) e chave configurada, quem respondia o "teste do
Ollama" era o OpenRouter (pago). E o check 'ollama' nunca registrava erro, porque
`_resolve_model_and_host` sempre devolve algo (fallback). Resultado: status 'ok'
com os dois hosts Ollama inacessíveis — escondendo uma Reversa quebrada.

CORREÇÃO: o teste rápido fala SÓ com o provider Ollama (sem chain, sem remoto) e o
check 'ollama' falha quando nenhum host responde ao /api/tags. Se outra chamada
LLM está com o lock do Ollama, o teste é marcado 'ocupado' (não é falha) em vez
de prender o endpoint.

Air-gapped: HTTP dublado por URL; hosts de teste são portas mortas de loopback.
"""
from __future__ import annotations

import json
import time

import pytest
from fastapi.testclient import TestClient

from backend import llm_analyzer as A
from backend import llm_providers as P
from backend.routers import diagnose as D

REMOTO, LOCAL = A.OLLAMA_REMOTO_URL, A.OLLAMA_LOCAL_URL


class _Resp:
    def __init__(self, status=200, body=None, linhas=None):
        self.status_code = status
        self._body = body or {}
        self._linhas = linhas or []
        self.text = json.dumps(self._body)

    def json(self):
        return self._body

    def iter_lines(self):
        for obj in self._linhas:
            yield json.dumps(obj).encode()

    def close(self):
        pass


def _rede(monkeypatch, *, ollama_vivo: bool):
    posts = []

    def fake_get(url, **kw):
        if ollama_vivo and url.startswith(LOCAL):
            if url.endswith("/api/tags"):
                return _Resp(body={"models": [{"name": "llama3.2:latest", "size": 2}]})
            return _Resp(body={"models": []})  # /api/ps
        raise ConnectionError(f"host fora: {url}")

    def fake_post(url, json=None, **kw):
        posts.append(url)
        if "openrouter.ai" in url:
            return _Resp(body={"choices": [{"message": {"content": "PONG"}}]})
        if ollama_vivo and url.startswith(LOCAL):
            return _Resp(linhas=[{"response": "PONG", "done": False}, {"response": "", "done": True}])
        raise ConnectionError(f"host fora: {url}")

    monkeypatch.setattr(P.requests, "get", fake_get)
    monkeypatch.setattr(P.requests, "post", fake_post)
    monkeypatch.setattr(type(P.get_provider("openrouter")), "api_key", "sk-or-falsa")
    monkeypatch.setattr(A, "LLM_PROVIDER_ORDER", "openrouter,ollama,lmstudio")
    monkeypatch.setattr(A, "_models_cache", {})
    monkeypatch.setattr(A, "build_ollama_attempt_plan",
                        lambda m: [(LOCAL, "llama3.2:latest")] if ollama_vivo
                        else [(REMOTO, "x:1b"), (LOCAL, "x:1b")])
    return posts


def _diagnose():
    from backend.app import app
    r = TestClient(app).get("/api/reversa/diagnose")
    assert r.status_code == 200, r.text
    return r.json()


def test_ollama_fora_com_openrouter_configurado_reporta_degradado(monkeypatch):
    posts = _rede(monkeypatch, ollama_vivo=False)
    diag = _diagnose()
    quick = diag["checks"]["ollama_quick_test"]
    assert quick["ok"] is False
    assert "ollama_quick_test" in diag["falhas"]
    assert "ollama" in diag["falhas"]              # nenhum host respondeu /api/tags
    assert diag["status"] == "degraded"
    assert not [u for u in posts if "openrouter.ai" in u], posts  # nada pago/remoto


def test_ollama_vivo_passa_no_teste_rapido(monkeypatch):
    posts = _rede(monkeypatch, ollama_vivo=True)
    diag = _diagnose()
    quick = diag["checks"]["ollama_quick_test"]
    assert quick["ok"] is True
    assert "PONG" in quick["resposta"]
    assert "ollama_quick_test" not in diag["falhas"]
    assert "ollama" not in diag["falhas"]
    assert diag["checks"]["ollama"]["hosts_online"]["local"] is True
    assert not [u for u in posts if "openrouter.ai" in u], posts


def test_ollama_ocupado_nao_prende_o_endpoint_nem_vira_falha(monkeypatch):
    _rede(monkeypatch, ollama_vivo=True)
    monkeypatch.setattr(D, "_DIAG_ESPERA_LOCK_S", 0.2)
    lock = A._provider_locks["ollama"]
    assert lock.acquire(timeout=1)
    try:
        inicio = time.monotonic()
        diag = _diagnose()
        duracao = time.monotonic() - inicio
    finally:
        lock.release()
    quick = diag["checks"]["ollama_quick_test"]
    assert quick.get("ocupado") is True and quick["ok"] is None
    assert "ollama_quick_test" not in diag["falhas"]
    assert duracao < 5
