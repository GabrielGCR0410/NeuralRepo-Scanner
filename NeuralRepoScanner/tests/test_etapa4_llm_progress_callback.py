"""Etapa 4 (llm-analyzer#7 / xcut-contracts#12) — progress_callback nunca era chamado.

ACHADO: app.py passa lambdas '(N tokens gerados)' para analyze_repository,
analyze_hf_resource e analyze_skill. O parâmetro atravessava
_call_ollama_with_escalation até _call_llm_with_fallback, que o ignorava;
_call_ollama nem o repassava; e o OllamaProvider não aceitava callback — o loop de
streaming só acumulava o texto. Os docstrings diziam que ele "continua sendo
respeitado" no Ollama.

CORREÇÃO: o callback vai até o loop de streaming do OllamaProvider, que o chama com
a contagem de tokens (chunks com texto) no 1º token, no máximo a cada
_PROGRESSO_CALLBACK_S e ao concluir. Providers remotos (e dublês de teste com a
assinatura antiga) não recebem o kwarg. Falha no callback nunca derruba a geração.

Air-gapped: requests.post do provider dublado; o stream termina com {"done": true}.
"""
from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from backend import llm_analyzer as A
from backend import llm_providers as P

LOCAL = "http://local:11434"

RESPOSTA = json.dumps({
    "repositorio": "demo", "descricao_simplificada": "faz x", "seguro": "Sim",
    "nivel_risco": "Baixo", "observacoes_seguranca": "ok", "aplicabilidade": "a",
    "cuidados_implementacao": "c", "skill": "s", "projeto_origem": "p",
    "recurso": "r", "tipo": "MODEL", "analise_tecnica": "t",
    "licenca_comercial": "Sim", "vram_estimada": "4",
})


class _Stream:
    status_code = 200

    def __init__(self, linhas):
        self._linhas = linhas

    def iter_lines(self):
        for obj in self._linhas:
            yield json.dumps(obj).encode()

    def close(self):
        pass


def _stream_em_pedacos(texto: str, tamanho: int = 7) -> list[dict]:
    linhas = [{"response": texto[i:i + tamanho], "done": False}
              for i in range(0, len(texto), tamanho)]
    return linhas + [{"response": "", "done": True, "done_reason": "stop"}]


@pytest.fixture
def ollama_falso(monkeypatch):
    posts = []

    def fake_post(url, json=None, **kw):
        posts.append(url)
        return _Stream(_stream_em_pedacos(RESPOSTA))

    monkeypatch.setattr(P.requests, "post", fake_post)
    monkeypatch.setattr(A, "build_ollama_attempt_plan", lambda m: [(LOCAL, "llama3.2:latest")])
    monkeypatch.setattr(A, "_resolve_provider_chain", lambda local_model_hint=False: ["ollama"])
    monkeypatch.setattr(A, "MODELO_ANALISE", "llama3.2:latest")
    monkeypatch.setattr(A, "warn_if_model_on_cpu", lambda *a, **k: [])
    return posts


def _n_chunks() -> int:
    return len(_stream_em_pedacos(RESPOSTA)) - 1


def _confere(chamadas: list):
    assert chamadas, "progress_callback nunca foi chamado"
    assert all(isinstance(t, int) and t > 0 for t in chamadas), chamadas
    assert chamadas == sorted(chamadas)
    assert chamadas[-1] == _n_chunks()  # a última chamada traz o total gerado


def test_analyze_repository_chama_o_callback(ollama_falso):
    chamadas = []
    res = A.analyze_repository({"name": "demo", "readme": "texto", "file_tree": ["a.py"]},
                               "ctx", progress_callback=chamadas.append)
    assert "error" not in res, res
    _confere(chamadas)


def test_analyze_hf_resource_chama_o_callback(ollama_falso):
    chamadas = []
    res = A.analyze_hf_resource({"id": "org/modelo", "type": "model", "tags": ["safetensors"]},
                                "ctx", progress_callback=chamadas.append)
    assert "error" not in res, res
    _confere(chamadas)


def test_analyze_skill_chama_o_callback(ollama_falso):
    """analyze_skill passa por _call_ollama, que não repassava o callback."""
    chamadas = []
    res = A.analyze_skill({"nome": "s", "arquivo": "SKILL.md", "projeto": "p", "conteudo": "x"},
                          "ctx", progress_callback=chamadas.append)
    assert "error" not in res, res
    _confere(chamadas)


def test_callback_e_limitado_no_tempo(monkeypatch, ollama_falso):
    """Stream instantâneo de muitos chunks: 1º token + conclusão, não um por chunk
    (os lambdas do app.py gravam a task, espelhada no SQLite). Relógio do provider
    congelado: o resultado não depende da carga da máquina."""
    import time
    import types
    congelado = types.SimpleNamespace(**{n: getattr(time, n) for n in dir(time)
                                         if not n.startswith("_")})
    congelado.monotonic = lambda: 1000.0
    monkeypatch.setattr(P, "time", congelado)
    chamadas = []
    res = P.OllamaProvider().call_json("prompt", model="llama3.2:latest",
                                       progress_callback=chamadas.append)
    assert res["success"] is True
    assert _n_chunks() > 20
    assert chamadas == [1, _n_chunks()]


def test_callback_que_falha_nao_derruba_a_geracao(ollama_falso):
    def explode(_t):
        raise RuntimeError("UI caiu")

    res = P.OllamaProvider().call_text("prompt", model="llama3.2:latest",
                                       progress_callback=explode)
    assert res["success"] is True and res["text"]


def test_provider_sem_suporte_nao_recebe_o_kwarg(monkeypatch):
    """Dublês/providers com a assinatura antiga (sem progress_callback) continuam
    funcionando quando o chamador passa um callback."""
    fake = MagicMock()
    fake.is_configured.return_value = True

    def _call_json(prompt, model=None, num_predict=1536):
        return {"success": True, "data": {"ok": 1}, "provider": "openrouter", "model": "x/y"}

    fake.call_json.side_effect = _call_json
    monkeypatch.setattr(A, "_resolve_provider_chain", lambda local_model_hint=False: ["openrouter"])
    monkeypatch.setattr(P, "get_provider", lambda n: fake)
    res = A._call_llm_with_fallback("p", model="x/y", progress_callback=lambda t: None,
                                   local_model_hint=False)
    assert res["success"] is True
