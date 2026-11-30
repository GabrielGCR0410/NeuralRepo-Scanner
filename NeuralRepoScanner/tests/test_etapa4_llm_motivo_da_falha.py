"""Etapa 4 (llm-analyzer#6) — o motivo real de uma falha total do LLM se perdia.

ACHADO: _call_llm_with_fallback devolve o erro genérico "Todos os N providers
falharam." e guarda os motivos só em providers_tried, sem logá-los;
_call_ollama_with_escalation lia providers_tried só para decidir o escalonamento e
devolvia o erro genérico. Na UI (erro da task) e no log só aparecia "Todos os 1
providers falharam." — JSON inválido (com a saída bruta), conexão recusada etc.
sumiam; conexão recusada nem gerava linha de log.

CORREÇÃO: falha total loga WARNING com os motivos por provider, e o erro devolvido
por _call_ollama_with_escalation / _call_ollama traz um resumo curto deles.

Air-gapped: requests.post do provider dublado; stream termina com {"done": true}.
"""
from __future__ import annotations

import json
import logging

import pytest
import requests

from backend import llm_analyzer as A
from backend import llm_providers as P

LOCAL = "http://local:11434"
PROSA = "Desculpe, nao consigo responder em JSON agora."


class _Stream:
    status_code = 200

    def __init__(self, texto):
        self._linhas = [{"response": texto, "done": False}, {"response": "", "done": True}]

    def iter_lines(self):
        for obj in self._linhas:
            yield json.dumps(obj).encode()

    def close(self):
        pass


@pytest.fixture
def ollama(monkeypatch):
    def configura(fake_post):
        monkeypatch.setattr(P.requests, "post", fake_post)
        monkeypatch.setattr(A, "build_ollama_attempt_plan", lambda m: [(LOCAL, "llama3.2:latest")])
        monkeypatch.setattr(A, "_resolve_provider_chain",
                            lambda local_model_hint=False: ["ollama"])
        monkeypatch.setattr(A, "MODELO_ANALISE", "llama3.2:latest")
    return configura


def _textos_de_log(caplog):
    return " | ".join(r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING)


def test_modelo_responde_em_prosa_motivo_chega_ao_erro_e_ao_log(ollama, caplog):
    ollama(lambda url, json=None, **kw: _Stream(PROSA))
    caplog.set_level(logging.WARNING)
    res = A.analyze_repository({"name": "demo", "readme": "x", "file_tree": []}, "ctx")
    assert "JSON invalido" in res["error"] and "Desculpe" in res["error"], res
    assert res["error"].startswith("Todos os 1 providers falharam.")  # topo preservado
    log = _textos_de_log(caplog)
    assert "JSON invalido" in log and "Desculpe" in log


def test_conexao_recusada_aparece_no_erro_e_gera_log(ollama, caplog):
    def recusa(url, json=None, **kw):
        raise requests.exceptions.ConnectionError("Connection refused")

    ollama(recusa)
    caplog.set_level(logging.WARNING)
    res = A.analyze_repository({"name": "demo", "readme": "x", "file_tree": []}, "ctx")
    assert "conexao recusada" in res["error"], res
    assert "conexao recusada" in _textos_de_log(caplog)


def test_call_ollama_tambem_traz_o_motivo(ollama):
    ollama(lambda url, json=None, **kw: _Stream(PROSA))
    res = A._call_ollama("prompt", model="llama3.2:latest", max_retries=0)
    assert "JSON invalido" in res["error"] and "Desculpe" in res["error"], res


def test_motivo_e_resumido(ollama):
    """Saída bruta enorme não vira um erro de vários KB na task."""
    ollama(lambda url, json=None, **kw: _Stream("x" * 20_000))
    res = A._call_ollama_with_escalation("prompt", models_csv="llama3.2:latest")
    assert "JSON invalido" in res["error"]
    assert len(res["error"]) < 1_000
