"""Etapa 4 — textos REAIS de falha do OllamaProvider x _ESCALATION_SIGNALS.

llm-analyzer#18: o escalonamento de modelo (_call_ollama_with_escalation) procura
sinais por substring, mas o provider emitia textos que não casavam nenhum:
  - deadline wall-clock: "Deadline total de Ns estourado ..." (sem 'timeout',
    embora o código diga que 'sinaliza timeout (escalável)');
  - 404: "modelo 'x' nao encontrado" (sem acento; a lista só tinha 'não encontrado');
  - HTTP 500 do Ollama sem OOM visível (corpo descartado);
  - stall DEPOIS dos headers: o requests o entrega como ConnectionError
    (ReadTimeoutError) -> "conexao recusada".
Com todas as tentativas do plano falhando assim, o laço parava em vez de tentar o
próximo candidato — o mesmo host que escalava ao travar calado não escalava ao
ficar lento-mas-constante.

llm-providers#12: o corpo do HTTP != 200 do Ollama ({"error": "model requires more
system memory ..."}) era descartado: 'memory'/'cuda'/'vram' nunca casavam e o
usuário só via 'HTTP 500'.

Air-gapped: requests.post do provider dublado; hosts fictícios. Streams terminam
com {"done": true} (regra da etapa 3).
"""
from __future__ import annotations

import json
import time
import types

import pytest
import requests
from urllib3.exceptions import ReadTimeoutError

from backend import llm_analyzer as A
from backend import llm_providers as P

REMOTO, LOCAL = "http://remoto:11434", "http://local:11434"
OOM = "model requires more system memory (21.5 GiB) than is available (15.2 GiB)"
RESPOSTA_OK = json.dumps({"descricao_simplificada": "ok", "seguro": "Sim"})

# plano de big:32b = [big no remoto, fallback geral tiny:1b no local]; mid:8b funciona.
PLANOS = {"big:32b": [(REMOTO, "big:32b"), (LOCAL, "tiny:1b")], "mid:8b": [(LOCAL, "mid:8b")]}


class _Resp:
    def __init__(self, status=200, linhas=(), corpo=None, antes_de_cada=None, explode_em=None):
        self.status_code = status
        self._linhas = list(linhas)
        self._corpo = corpo
        self._antes = antes_de_cada
        self._explode_em = explode_em
        self.text = json.dumps(corpo) if corpo is not None else ""

    def json(self):
        if self._corpo is None:
            raise ValueError("sem corpo")
        return self._corpo

    def iter_lines(self):
        for i, obj in enumerate(self._linhas):
            if self._explode_em is not None and i == self._explode_em:
                raise requests.exceptions.ConnectionError(
                    ReadTimeoutError(None, None, "Read timed out."))
            if self._antes:
                self._antes()
            yield json.dumps(obj).encode()

    def close(self):
        pass


def _ok():
    return _Resp(linhas=[{"response": RESPOSTA_OK, "done": False},
                         {"response": "", "done": True}])


def _cenario(monkeypatch, falha_de):
    """big:32b e tiny:1b falham com `falha_de()`; mid:8b responde."""
    chamados = []

    def fake_post(url, json=None, **kw):
        chamados.append(json["model"])
        return _ok() if json["model"] == "mid:8b" else falha_de()

    monkeypatch.setattr(P.requests, "post", fake_post)
    monkeypatch.setattr(A, "build_ollama_attempt_plan", lambda m: PLANOS[m])
    monkeypatch.setattr(A, "_resolve_provider_chain", lambda local_model_hint=False: ["ollama"])
    monkeypatch.setattr(A, "warn_if_model_on_cpu", lambda *a, **k: [])
    return chamados


def _escala(monkeypatch, falha_de):
    chamados = _cenario(monkeypatch, falha_de)
    res = A._call_ollama_with_escalation("prompt", models_csv="big:32b,mid:8b")
    return res, chamados


# Relógio falso SÓ do llm_providers (determinístico sob carga): o stream lento
# avança 1 s por chunk; o saudável não avança. Deadline de 2.5 s -> o lento estoura
# no 3º chunk e o saudável nunca.
_RELOGIO = [0.0]


@pytest.fixture(autouse=True)
def _relogio_do_provider(monkeypatch):
    _RELOGIO[0] = 0.0
    falso = types.SimpleNamespace(**{n: getattr(time, n) for n in dir(time) if not n.startswith("_")})
    falso.monotonic = lambda: _RELOGIO[0]
    monkeypatch.setattr(P, "time", falso)
    monkeypatch.setattr(P, "OLLAMA_GEN_DEADLINE_S", 2.5)


def _avanca_1s():
    _RELOGIO[0] += 1.0


def _lento_mas_constante():
    return _Resp(linhas=[{"response": "{", "done": False}] * 5 + [{"response": "", "done": True}],
                 antes_de_cada=_avanca_1s)


def test_deadline_lento_mas_constante_escala_para_o_proximo_modelo(monkeypatch):
    res, chamados = _escala(monkeypatch, _lento_mas_constante)
    assert chamados == ["big:32b", "tiny:1b", "mid:8b"]
    assert res.get("success") is True and res["_model_used"] == "mid:8b" and res["_escalated"]


def test_mensagem_do_deadline_carrega_o_sinal_timeout(monkeypatch):
    monkeypatch.setattr(P.requests, "post", lambda *a, **k: _lento_mas_constante())
    ok, msg, kind = P.OllamaProvider()._ollama_generate_once(REMOTO, "big:32b", "p", 10, False)
    assert (ok, kind) == (False, "timeout")
    assert "timeout" in msg.lower() and "deadline" in msg.lower()


def test_404_de_todo_o_plano_escala(monkeypatch):
    res, chamados = _escala(monkeypatch, lambda: _Resp(status=404, corpo={"error": "model not found"}))
    assert chamados == ["big:32b", "tiny:1b", "mid:8b"]
    assert res.get("success") is True and res["_model_used"] == "mid:8b"


def test_http_500_oom_mostra_o_motivo_e_escala(monkeypatch):
    res, chamados = _escala(monkeypatch, lambda: _Resp(status=500, corpo={"error": OOM}))
    assert chamados == ["big:32b", "tiny:1b", "mid:8b"]
    assert res.get("success") is True and res["_model_used"] == "mid:8b"


def test_http_500_mantem_o_corpo_do_ollama_na_falha(monkeypatch):
    """llm-providers#12: antes a falha era só 'HTTP 500'."""
    monkeypatch.setattr(P.requests, "post", lambda *a, **k: _Resp(status=500, corpo={"error": OOM}))
    monkeypatch.setattr(A, "build_ollama_attempt_plan", lambda m: [(REMOTO, "big:32b")])
    res = P.OllamaProvider().call_json("p", model="big:32b")
    assert res["success"] is False
    assert "HTTP 500" in res["error"] and OOM in res["error"]


def test_http_erro_com_corpo_nao_json_usa_o_texto(monkeypatch):
    resp = _Resp(status=503)
    resp.text = "  upstream indisponível  "
    monkeypatch.setattr(P.requests, "post", lambda *a, **k: resp)
    ok, msg, kind = P.OllamaProvider()._ollama_generate_once(REMOTO, "m:1b", "p", 10, True)
    assert (ok, kind) == (False, "http")
    assert msg == "HTTP 503: upstream indisponível"


def test_stall_no_meio_do_stream_e_timeout_e_escala(monkeypatch):
    """Read-timeout DEPOIS dos headers chega como ConnectionError(ReadTimeoutError)."""
    def travando():
        return _Resp(linhas=[{"response": "{", "done": False}] * 3, explode_em=1)

    monkeypatch.setattr(P.requests, "post", lambda *a, **k: travando())
    ok, msg, kind = P.OllamaProvider()._ollama_generate_once(REMOTO, "big:32b", "p", 10, True)
    assert (ok, kind) == (False, "timeout")
    assert "timeout" in msg.lower() and "recusada" not in msg

    res, chamados = _escala(monkeypatch, travando)
    assert chamados == ["big:32b", "tiny:1b", "mid:8b"]
    assert res.get("success") is True and res["_model_used"] == "mid:8b"


def test_conexao_recusada_continua_nao_escalavel(monkeypatch):
    """Host fora do ar não é problema do MODELO: não escala (comportamento mantido)."""
    def recusa():
        raise requests.exceptions.ConnectionError("Connection refused")

    chamados = _cenario(monkeypatch, _ok)
    monkeypatch.setattr(P.requests, "post",
                        lambda url, json=None, **kw: chamados.append(json["model"]) or recusa())
    res = A._call_ollama_with_escalation("prompt", models_csv="big:32b,mid:8b")
    assert chamados == ["big:32b", "tiny:1b"]
    assert "error" in res
