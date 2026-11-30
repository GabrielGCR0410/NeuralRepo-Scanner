"""Etapa 3 (llm-analyzer#15, #3 e #16) — lock do Ollama, escalonamento e cancelamento.

#15: `_call_llm_with_fallback` segura o Semaphore(1) do Ollama durante TODO o plano
     de failover (host x modelo, cada tentativa até OLLAMA_GEN_DEADLINE_S). Um
     segundo chamador SAUDÁVEL esperava só LLM_LOCK_TIMEOUT e falhava com "lock
     timeout ... (outra task LLM provavelmente travada). Tente reiniciar o
     servidor" — sem nada travado. Agora quem espera o lock do Ollama só desiste
     quando a chamada em andamento fica LLM_LOCK_TIMEOUT sem PROGRESSO (tentativa
     do plano iniciada / chunk recebido), e a mensagem não manda reiniciar nada.
#3:  o erro 'lock timeout: ...' continha o sinal escalável 'timeout': cada
     candidato de MODELO_ANALISE esperava de novo o mesmo lock (3 x 600 s). E o
     `_call_ollama` retentava (3 s + 6 s de sleep) lock timeout, cancelamento e
     context_overflow — falhas que uma nova tentativa não resolve — e perdia as
     flags `cancelled`/`context_overflow`.
#16: o cancelamento do usuário não era checado DENTRO do plano do Ollama: depois
     do cancel o provider ainda disparava as tentativas restantes (GPU e lock
     presos) e devolvia falha genérica, sem `cancelled: True`.

Air-gapped: HTTP do Ollama dublado; tempos em escala (LLM_LOCK_TIMEOUT = 1 s).
"""
from __future__ import annotations

import json
import threading
import time

import pytest

from backend import llm_analyzer as A
from backend import llm_providers as P
from backend.state import active_tasks, current_task_id

VALIDO = {"repositorio": "demo", "seguro": "Sim", "nivel_risco": "Baixo"}


class _StreamLento:
    """Stream Ollama saudável porém LENTO: `n` chunks, `intervalo` s entre eles."""

    status_code = 200

    def __init__(self, texto: str, n: int, intervalo: float, antes_de_cada=None):
        self._texto, self._n, self._intervalo = texto, n, intervalo
        self._antes = antes_de_cada

    def iter_lines(self):
        for i in range(self._n):
            if self._antes:
                self._antes(i)
            time.sleep(self._intervalo)
            yield json.dumps({"response": self._texto if i == 0 else "", "done": False}).encode()
        yield json.dumps({"response": "", "done": True}).encode()

    def close(self):
        pass


@pytest.fixture
def escala(monkeypatch):
    """Tempos em escala: LLM_LOCK_TIMEOUT 1 s, fatia de espera 0.05 s."""
    monkeypatch.setattr(A, "LLM_LOCK_TIMEOUT", 1.0)
    monkeypatch.setattr(A, "_LOCK_FATIA_S", 0.05, raising=False)
    monkeypatch.setattr(A, "_resolve_provider_chain", lambda local_model_hint=False: ["ollama"])
    monkeypatch.setattr(A, "build_ollama_attempt_plan", lambda m: [("http://remoto", m or "m:8b")])
    monkeypatch.setattr(A, "warn_if_model_on_cpu", lambda *a, **k: [])


# ---------------------------------------------------------------------------
# #15 — espera do lock do Ollama x holder saudável
# ---------------------------------------------------------------------------

def test_holder_saudavel_e_lento_nao_derruba_quem_espera(monkeypatch, escala):
    """A gera por ~2.5 s (2.5x LLM_LOCK_TIMEOUT) emitindo chunks; B espera e é atendido."""
    def fake_post(url, json=None, **kw):
        if json["model"] == "a:8b":
            return _StreamLento('{"repositorio": "a", "seguro": "Sim"}', n=25, intervalo=0.1)
        return _StreamLento(json_dumps(VALIDO), n=1, intervalo=0.0)

    json_dumps = json.dumps
    monkeypatch.setattr(P.requests, "post", fake_post)

    res_a = {}
    t = threading.Thread(target=lambda: res_a.update(
        A._call_llm_with_fallback("prompt A", model="a:8b", mode="json")))
    t.start()
    time.sleep(0.15)  # A já está com o lock
    inicio = time.monotonic()
    res_b = A._call_llm_with_fallback("prompt B", model="b:8b", mode="json")
    esperou = time.monotonic() - inicio
    t.join(10)

    assert res_a.get("success") is True
    assert res_b.get("success") is True, res_b
    assert res_b["data"] == VALIDO
    assert esperou > 1.0  # esperou além do LLM_LOCK_TIMEOUT, sem falhar


def test_holder_sem_progresso_estoura_o_lock_sem_mandar_reiniciar(monkeypatch, escala):
    """Controle: holder que NÃO progride (travado) -> quem espera desiste com lock_timeout."""
    lock = A._provider_locks["ollama"]
    assert lock.acquire(timeout=1)
    liberar = threading.Timer(3.0, lock.release)
    liberar.start()
    try:
        inicio = time.monotonic()
        res = A._call_llm_with_fallback("prompt", model="b:8b", mode="json")
        esperou = time.monotonic() - inicio
    finally:
        liberar.join(5)

    assert res["success"] is False
    assert esperou < 2.5  # desistiu antes do holder travado soltar o lock
    assert res.get("lock_timeout") is True
    tentativa = res["providers_tried"][0]
    assert tentativa.get("lock_timeout") is True
    assert "reiniciar" not in tentativa["error"].lower()


def test_espera_do_lock_desiste_quando_a_task_e_cancelada(monkeypatch, escala):
    """Quem está na FILA do lock e é cancelado sai da fila (não espera o holder)."""
    tid = "t-etapa3-llm-cancel-fila"
    active_tasks[tid] = {"status": "running", "cancelled": False}
    lock = A._provider_locks["ollama"]
    assert lock.acquire(timeout=1)
    threading.Timer(0.2, lambda: active_tasks[tid].update({"cancelled": True})).start()
    liberar = threading.Timer(3.0, lock.release)
    liberar.start()
    token = current_task_id.set(tid)
    try:
        inicio = time.monotonic()
        res = A._call_llm_with_fallback("prompt", model="b:8b", mode="json")
        esperou = time.monotonic() - inicio
    finally:
        current_task_id.reset(token)
        active_tasks.pop(tid, None)
        liberar.cancel()
        try:
            lock.release()
        except ValueError:
            pass

    assert res.get("cancelled") is True
    assert esperou < 0.9  # sem a checagem, só sairia no LLM_LOCK_TIMEOUT (1 s)


# ---------------------------------------------------------------------------
# #3 — lock timeout não escala; _call_ollama não retenta falhas definitivas
# ---------------------------------------------------------------------------

def _relogio_sem_sono(monkeypatch, sonos: list):
    """Troca o `time` do llm_analyzer por um que só REGISTRA os sleeps (sem mexer
    no time.sleep global, usado por outras threads)."""
    import types
    monkeypatch.setattr(A, "time", types.SimpleNamespace(
        sleep=lambda s: sonos.append(s), time=time.time, monotonic=time.monotonic))


def _falha_lock():
    return {"success": False, "error": "Todos os 1 providers falharam.", "lock_timeout": True,
            "providers_tried": [{"provider": "ollama", "lock_timeout": True,
                                 "error": "lock timeout: Lock do provider 'ollama' indisponivel"}]}


def test_lock_timeout_nao_escala_para_o_proximo_modelo(monkeypatch):
    chamados = []

    def fake_chain(prompt, mode="json", model=None, num_predict=1536, progress_callback=None):
        chamados.append(model)
        return _falha_lock()

    monkeypatch.setattr(A, "_call_llm_with_fallback", fake_chain)
    monkeypatch.setattr(A, "check_context_size", lambda *a, **k: {
        "limit": 128000, "estimated_input_tokens": 10, "reserved_output_tokens": 10})
    res = A._call_ollama_with_escalation("p", models_csv="m1:8b,m2:3b,m3:1b")
    assert chamados == ["m1:8b"]
    assert res.get("lock_timeout") is True
    assert "error" in res


def test_lock_timeout_de_verdade_nao_escala(monkeypatch, escala):
    """Ponta a ponta com o lock realmente ocupado: 1 espera, não 3."""
    lock = A._provider_locks["ollama"]
    assert lock.acquire(timeout=1)
    esperas = []
    original = A._acquire_llm_lock_or_fail

    def espiao(nome="ollama"):
        esperas.append(nome)
        return original(nome)

    monkeypatch.setattr(A, "_acquire_llm_lock_or_fail", espiao)
    monkeypatch.setattr(A, "check_context_size", lambda *a, **k: {
        "limit": 128000, "estimated_input_tokens": 10, "reserved_output_tokens": 10})
    try:
        res = A._call_ollama_with_escalation("p", models_csv="m1:8b,m2:3b,m3:1b")
    finally:
        lock.release()
    assert esperas == ["ollama"]
    assert res.get("lock_timeout") is True


def test_cancelamento_interrompe_o_escalonamento(monkeypatch):
    chamados = []

    def fake_chain(prompt, mode="json", model=None, num_predict=1536, progress_callback=None):
        chamados.append(model)
        return {"success": False, "error": "Task cancelada pelo usuário", "cancelled": True,
                "providers_tried": []}

    monkeypatch.setattr(A, "_call_llm_with_fallback", fake_chain)
    monkeypatch.setattr(A, "check_context_size", lambda *a, **k: {
        "limit": 128000, "estimated_input_tokens": 10, "reserved_output_tokens": 10})
    res = A._call_ollama_with_escalation("p", models_csv="m1:8b,m2:3b")
    assert chamados == ["m1:8b"]
    assert res.get("cancelled") is True


@pytest.mark.parametrize("flag", ["cancelled", "context_overflow", "lock_timeout"])
def test_call_ollama_nao_retenta_falha_definitiva_e_repassa_a_flag(monkeypatch, flag):
    chamadas, sonos = [], []

    def fake_chain(prompt, model=None, num_predict=1536, mode="json"):
        chamadas.append(1)
        return {"success": False, "error": f"falhou ({flag})", flag: True, "providers_tried": []}

    monkeypatch.setattr(A, "_call_llm_with_fallback", fake_chain)
    _relogio_sem_sono(monkeypatch, sonos)
    res = A._call_ollama("prompt", model="m:8b")
    assert chamadas == [1]
    assert sonos == []
    assert res.get(flag) is True
    assert "error" in res and "success" not in res  # contrato de falha preservado


def test_call_ollama_continua_retentando_falha_transitoria(monkeypatch):
    chamadas, sonos = [], []

    def fake_chain(prompt, model=None, num_predict=1536, mode="json"):
        chamadas.append(1)
        return {"success": False, "error": "JSON invalido", "providers_tried": []}

    monkeypatch.setattr(A, "_call_llm_with_fallback", fake_chain)
    _relogio_sem_sono(monkeypatch, sonos)
    res = A._call_ollama("prompt", model="m:8b")
    assert len(chamadas) == 3 and sonos == [3, 6]
    assert res["error"].startswith("Erro ao processar com o LLM após 3 tentativas")


# ---------------------------------------------------------------------------
# #16 — cancelamento dentro do plano de failover do Ollama
# ---------------------------------------------------------------------------

def test_cancel_no_meio_da_tentativa_nao_dispara_as_restantes(monkeypatch):
    tid = "t-etapa3-llm-cancel-plano"
    active_tasks[tid] = {"status": "running", "cancelled": False}
    pedidos = []

    def cancelar_e_cair(i):
        if i == 1:
            active_tasks[tid]["cancelled"] = True  # usuário clicou Cancelar

    def fake_post(url, json=None, **kw):
        pedidos.append(json["model"])
        if json["model"] == "big:32b":
            # gera 2 chunks e o runner morre (tentativa falha) — depois do cancel
            s = _StreamLento("parcial", n=2, intervalo=0.0, antes_de_cada=cancelar_e_cair)
            orig = s.iter_lines

            def linhas():
                for n, linha in enumerate(orig()):
                    if n == 2:
                        yield json_mod.dumps({"error": "runner terminated"}).encode()
                        return
                    yield linha
            s.iter_lines = linhas
            return s
        return _StreamLento("ok", n=1, intervalo=0.0)

    json_mod = json
    monkeypatch.setattr(P.requests, "post", fake_post)
    monkeypatch.setattr(A, "build_ollama_attempt_plan", lambda m: [
        ("http://remoto", "big:32b"), ("http://local", "big:32b"), ("http://remoto", "small:3b")])
    monkeypatch.setattr(A, "_resolve_provider_chain", lambda local_model_hint=False: ["ollama"])
    token = current_task_id.set(tid)
    try:
        res_prov = P.OllamaProvider().call_text("prompt", model="big:32b")
        active_tasks[tid]["cancelled"] = False
        pedidos.clear()
        res = A._call_llm_with_fallback("prompt", model="big:32b", mode="text")
    finally:
        current_task_id.reset(token)
        active_tasks.pop(tid, None)

    assert res_prov["success"] is False and res_prov.get("cancelled") is True
    assert pedidos == ["big:32b"]  # nenhuma tentativa nova depois do cancel
    assert res["success"] is False
    assert res.get("cancelled") is True  # mesmo sendo o último provider da chain
