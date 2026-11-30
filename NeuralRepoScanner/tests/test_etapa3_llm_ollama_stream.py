"""Etapa 3 (llm-analyzer#14) — linha {"error": ...} no meio do stream NDJSON do Ollama.

ACHADO: depois que o Ollama começa a responder (headers 200 já enviados), uma falha
de runtime (runner caiu, CUDA OOM com o KV cache crescendo, "an error was
encountered while running the model", contexto cancelado) chega como uma ÚLTIMA
linha `{"error": "..."}`. `_ollama_generate_once` só fazia
`raw += chunk.get("response", "")`: nunca olhava `error` nem exigia o chunk final
`done: true`. Em modo texto, a saída parcial voltava como SUCESSO — o plano não
tentava o próximo (host, modelo), o escalonamento não rodava e os agentes da
Reversa gravavam Blueprint/SDD truncado como se estivesse completo.

CORREÇÃO: linha com `error` (ou stream que termina sem `done: true`) é tentativa
FALHA; o plano segue para o próximo (host, modelo) e o motivo chega ao chamador.

Air-gapped: `requests.post` do provider é dublado.
"""
from __future__ import annotations

import json

from backend import llm_analyzer as A
from backend import llm_providers as P

OOM = "llama runner process has terminated: CUDA error: out of memory"
BLUEPRINT_OK = "# Blueprint\n\n## Modulos\n- modulo_a: faz X\n- modulo_b: faz Y\n"


class _Stream:
    status_code = 200

    def __init__(self, linhas: list[dict]):
        self._linhas = linhas
        self.closed = False

    def iter_lines(self):
        for obj in self._linhas:
            yield json.dumps(obj).encode()

    def close(self):
        self.closed = True


def _morre_no_meio(texto: str) -> list[dict]:
    pedacos = [texto[i:i + 8] for i in range(0, 40, 8)]
    return [{"response": p, "done": False} for p in pedacos] + [{"error": OOM}]


def _saudavel(texto: str) -> list[dict]:
    return [{"response": texto, "done": False}, {"response": "", "done": True, "done_reason": "stop"}]


def _plano(monkeypatch, streams: dict):
    pedidos = []
    criados = {}

    def fake_post(url, json=None, **kw):
        pedidos.append(json["model"])
        criados[json["model"]] = _Stream(streams[json["model"]])
        return criados[json["model"]]

    monkeypatch.setattr(P.requests, "post", fake_post)
    monkeypatch.setattr(A, "build_ollama_attempt_plan",
                        lambda m: [(h, mod) for h, mod in (("http://remoto", "big:32b"),
                                                           ("http://local", "small:3b"))
                                   if mod in streams])
    return pedidos, criados


def test_texto_com_linha_de_erro_faz_failover(monkeypatch):
    pedidos, criados = _plano(monkeypatch, {"big:32b": _morre_no_meio(BLUEPRINT_OK),
                                            "small:3b": _saudavel(BLUEPRINT_OK)})
    res = P.OllamaProvider().call_text("prompt", model="big:32b")
    assert pedidos == ["big:32b", "small:3b"]
    assert res["success"] is True
    assert res["model"] == "small:3b"
    assert res["text"] == BLUEPRINT_OK.strip()
    assert criados["big:32b"].closed is True  # conexão do stream que falhou é fechada


def test_json_com_linha_de_erro_faz_failover(monkeypatch):
    valido = json.dumps({"inventory_md": "x", "tech_stack": ["py"]})
    linhas = [{"response": valido, "done": False}, {"error": OOM}]
    pedidos, _ = _plano(monkeypatch, {"big:32b": linhas, "small:3b": _saudavel(valido)})
    res = P.OllamaProvider().call_json("prompt", model="big:32b")
    assert pedidos == ["big:32b", "small:3b"]
    assert res["success"] is True and res["model"] == "small:3b"


def test_stream_que_termina_sem_done_e_tentativa_falha(monkeypatch):
    cortado = [{"response": "# Blueprint\n\n## Modu", "done": False}]  # conexão caiu
    pedidos, _ = _plano(monkeypatch, {"big:32b": cortado, "small:3b": _saudavel(BLUEPRINT_OK)})
    res = P.OllamaProvider().call_text("prompt", model="big:32b")
    assert pedidos == ["big:32b", "small:3b"]
    assert res["success"] is True and res["model"] == "small:3b"


def test_unica_tentativa_com_erro_devolve_falha_com_o_motivo(monkeypatch):
    _plano(monkeypatch, {"big:32b": _morre_no_meio(BLUEPRINT_OK)})
    res = P.OllamaProvider().call_text("prompt", model="big:32b")
    assert res["success"] is False
    # O motivo real chega ao chamador — e contém o sinal escalável ('out of memory').
    assert "out of memory" in res["error"]


def test_call_ollama_text_nao_entrega_blueprint_truncado(monkeypatch):
    _plano(monkeypatch, {"big:32b": _morre_no_meio(BLUEPRINT_OK)})
    monkeypatch.setattr(A, "_resolve_provider_chain", lambda local_model_hint=False: ["ollama"])
    assert A._call_ollama_text("prompt", model="big:32b") == ""


def test_stream_saudavel_continua_ok(monkeypatch):
    _plano(monkeypatch, {"big:32b": _saudavel(BLUEPRINT_OK)})
    res = P.OllamaProvider().call_text("prompt", model="big:32b")
    assert res["success"] is True and res["text"] == BLUEPRINT_OK.strip()
