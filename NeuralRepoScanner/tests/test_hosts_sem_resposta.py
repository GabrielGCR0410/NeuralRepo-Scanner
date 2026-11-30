"""Memória de 30 s dos hosts Ollama que não responderam (backend/hosts_sem_resposta.py).

Antes, com o host remoto fora do alcance, cada chamada ao modelo pagava o
timeout de conexão dele (cerca de 1 s) antes de cair para o host local. Os
testes de integração usam um host realmente mudo: um socket com a fila de
conexões cheia, que descarta o SYN e faz a conexão expirar, como a Tailscale
sem rede.
"""
from __future__ import annotations

import json
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import requests

from backend import hosts_sem_resposta as hsr


# ------------------------------------------------------------------ unidade

def test_host_novo_nao_esta_em_espera():
    assert not hsr.em_espera("http://10.0.0.1:11434")
    assert not hsr.em_espera("")
    assert not hsr.em_espera(None)


def test_timeout_marca_e_resposta_desmarca():
    host = "http://10.0.0.1:11434"
    assert hsr.registrar_falha(host, requests.exceptions.ConnectTimeout("x"), 1.0)
    assert hsr.em_espera(host)
    assert host in hsr.hosts_em_espera()
    hsr.registrar_resposta(host)
    assert not hsr.em_espera(host)


def test_recusa_imediata_nao_marca():
    """Conexão recusada na hora (Ollama fechado) não custa nada e pode mudar
    em segundos, quando o usuário abre o Ollama."""
    host = "http://10.0.0.3:11434"
    assert not hsr.registrar_falha(host, requests.exceptions.ConnectionError("recusada"), 0.01)
    assert not hsr.em_espera(host)


def test_erro_que_nao_e_de_rede_nao_marca():
    host = "http://10.0.0.1:11434"
    assert not hsr.registrar_falha(host, ValueError("HTTP 500"), 2.0)
    assert not hsr.registrar_falha(host, json.JSONDecodeError("x", "", 0), 2.0)
    assert not hsr.em_espera(host)


def test_timeout_de_leitura_lento_tambem_marca():
    host = "http://10.0.0.2:11434"
    assert hsr.registrar_falha(host, requests.exceptions.ReadTimeout("x"), 3.0)
    assert hsr.em_espera(host)


@pytest.mark.parametrize("local", ["http://127.0.0.1:11434", "http://host.docker.internal:11434",
                                   "http://192.168.0.20:11434"])
def test_host_local_configurado_nunca_entra_em_espera(monkeypatch, local):
    """No Windows, a recusa de uma porta fechada leva mais de 1 s e chega como
    ConnectTimeout: o Ollama local, aberto logo depois, seria pulado por 30 s.
    Vale pelo papel (é o OLLAMA_LOCAL_URL), qualquer que seja o endereço."""
    from backend import config

    monkeypatch.setattr(config, "OLLAMA_LOCAL_URL", local)
    assert not hsr.registrar_falha(local + "/", requests.exceptions.ConnectTimeout("x"), 2.0)
    assert not hsr.em_espera(local)


def test_host_remoto_em_loopback_e_marcado(monkeypatch):
    """Túnel SSH ou outra porta desta máquina fazendo papel de host remoto."""
    from backend import config

    monkeypatch.setattr(config, "OLLAMA_LOCAL_URL", "http://127.0.0.1:11434")
    tunel = "http://127.0.0.1:11500"
    assert hsr.registrar_falha(tunel, requests.exceptions.ReadTimeout("x"), 2.0)
    assert hsr.em_espera(tunel)


def test_endereco_malformado_nao_levanta(monkeypatch):
    """registrar_falha roda dentro de um except: não pode levantar outra exceção."""
    assert hsr.registrar_falha("http://[::1", requests.exceptions.ConnectTimeout("x"), 2.0) in (True, False)


def test_recusa_lenta_nao_marca():
    """Recusa que demorou (Windows) continua sendo recusa: a cadeia de exceções
    de uma conexão recusada de verdade traz o ConnectionRefusedError."""
    try:
        requests.get("http://127.0.0.1:9/api/tags", timeout=(1, 1))
        pytest.skip("a porta 9 respondeu")
    except requests.exceptions.ConnectionError as e:
        recusa = e
    if not hsr._foi_recusada(recusa):
        pytest.skip("este sistema não devolve a recusa na cadeia de exceções")
    host = "http://10.0.0.5:11434"
    assert not hsr.registrar_falha(host, recusa, 2.0)
    assert not hsr.em_espera(host)


def test_falha_de_tentativa_antiga_nao_marca_host_que_respondeu_depois(monkeypatch):
    agora = [1000.0]
    monkeypatch.setattr(hsr.time, "monotonic", lambda: agora[0])
    host = "http://10.0.0.6:11434"
    hsr.registrar_resposta(host)          # o host respondeu em t=1000
    agora[0] = 1001.0
    # a sonda começou em t=999 (antes da resposta) e só expirou agora
    assert not hsr.registrar_falha(host, requests.exceptions.ConnectTimeout("x"), 2.0)
    assert not hsr.em_espera(host)
    # uma tentativa que começou depois da resposta conta normalmente
    assert hsr.registrar_falha(host, requests.exceptions.ConnectTimeout("x"), 0.6)
    assert hsr.em_espera(host)


def test_espera_expira(monkeypatch):
    agora = [1000.0]
    monkeypatch.setattr(hsr.time, "monotonic", lambda: agora[0])
    host = "http://10.0.0.1:11434"
    hsr.registrar_falha(host, requests.exceptions.ConnectTimeout("x"), 1.0)
    agora[0] += hsr.ESPERA_S - 1
    assert hsr.em_espera(host)
    agora[0] += 2
    assert not hsr.em_espera(host)
    assert host not in hsr.hosts_em_espera()


# ------------------------------------------------------- hosts de verdade

@pytest.fixture
def host_mudo():
    """Endereço em loopback cuja conexão expira em vez de ser recusada."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(0)
    porta = srv.getsockname()[1]
    enchimento = []
    for _ in range(4):
        s = socket.socket()
        s.setblocking(False)
        try:
            s.connect(("127.0.0.1", porta))
        except BlockingIOError:
            pass
        enchimento.append(s)
    time.sleep(0.1)
    url = f"http://127.0.0.1:{porta}"
    inicio = time.monotonic()
    try:
        requests.get(url + "/api/tags", timeout=(0.5, 0.5))
        expirou = False
    except requests.exceptions.ConnectTimeout:
        expirou = True
    except requests.exceptions.RequestException:
        expirou = False
    if not expirou or time.monotonic() - inicio < 0.4:
        pytest.skip("este sistema recusa a conexão em vez de deixá-la expirar")
    yield url
    for s in enchimento:
        s.close()
    srv.close()


class _OllamaLocal(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj):
        corpo = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(corpo)))
        self.end_headers()
        self.wfile.write(corpo)

    def do_GET(self):
        if self.path == "/api/tags":
            return self._json({"models": [{"name": "local:8b", "size": 5 * 1024 ** 3}]})
        if self.path == "/api/ps":
            return self._json({"models": []})
        self._json({})

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        resposta = json.dumps({"seguro": "Sim", "nivel_risco": "Baixo"})
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()
        self.wfile.write((json.dumps({"response": resposta, "done": False}) + "\n").encode())
        self.wfile.write((json.dumps({"response": "", "done": True, "eval_count": 5,
                                      "eval_duration": 10 ** 8}) + "\n").encode())


@pytest.fixture
def host_local():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _OllamaLocal)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


@pytest.fixture
def hosts(monkeypatch, host_mudo, host_local):
    from backend import llm_analyzer as la

    monkeypatch.setattr(la, "OLLAMA_REMOTO_URL", host_mudo)
    monkeypatch.setattr(la, "OLLAMA_LOCAL_URL", host_local)
    # O host mudo é simulado em loopback, que em produção nunca é marcado; aqui
    # só o host local fica isento, como numa rede de verdade.
    monkeypatch.setattr(hsr, "_nunca_marcar", lambda h: h == host_local)
    la._tags_detail_cache.update({"by_host": {}, "at": 0.0})
    la._models_cache.clear()
    return host_mudo, host_local


def _cronometrar(f):
    inicio = time.monotonic()
    r = f()
    return r, time.monotonic() - inicio


def test_plano_paga_o_timeout_uma_vez_e_depois_pula_o_host_mudo(hosts):
    from backend import llm_analyzer as la

    mudo, local = hosts
    plano1, t1 = _cronometrar(lambda: la.build_ollama_attempt_plan("local:8b"))
    plano2, t2 = _cronometrar(lambda: la.build_ollama_attempt_plan("local:8b"))
    plano3, t3 = _cronometrar(lambda: la.build_ollama_attempt_plan("local:8b"))
    assert plano1 == plano2 == plano3 == [(local, "local:8b")]
    assert t1 >= 0.9, "a 1ª consulta ao host mudo espera o timeout de conexão (1 s)"
    assert t2 < 0.5 and t3 < 0.5, (t2, t3)
    assert hsr.em_espera(mudo) and not hsr.em_espera(local)


def test_host_mudo_volta_a_ser_testado_depois_da_espera(hosts, monkeypatch):
    from backend import llm_analyzer as la

    mudo, _ = hosts
    monkeypatch.setattr(hsr, "ESPERA_S", 0.3)
    la.build_ollama_attempt_plan("local:8b")
    assert hsr.em_espera(mudo)
    time.sleep(0.4)
    _, t = _cronometrar(lambda: la.build_ollama_attempt_plan("local:8b"))
    assert t >= 0.9, "depois da espera o host mudo é consultado de novo"


def test_geracao_completa_cai_no_local_sem_repetir_o_timeout(hosts):
    from backend.llm_providers import get_provider

    _, local = hosts
    ollama = get_provider("ollama")
    r1, t1 = _cronometrar(lambda: ollama.call_json("prompt", model="local:8b"))
    r2, t2 = _cronometrar(lambda: ollama.call_json("prompt", model="local:8b"))
    assert r1["success"] and r2["success"]
    assert r1["host"] == r2["host"] == local
    assert t1 >= 0.9 and t2 < 0.5, (t1, t2)


def test_saude_dos_hosts_nao_repete_o_timeout(hosts):
    from backend import llm_analyzer as la

    s1, t1 = _cronometrar(la.get_llm_health)
    la._health_cache.update({"value": None, "at": 0.0})  # força nova consulta
    s2, t2 = _cronometrar(la.get_llm_health)
    assert s1["hosts"] == s2["hosts"] == {"remoto": False, "local": True}
    assert t2 < 0.5, t2


@pytest.mark.skipif(sys.platform == "win32",
                    reason="no Windows a recusa do loopback leva cerca de 2 s e chega como "
                           "timeout de conexão (ver o topo de hosts_sem_resposta.py)")
def test_recusa_imediata_nao_entra_em_espera(monkeypatch, host_local):
    """Host local com o Ollama fechado: recusa na hora, sem espera de 30 s."""
    from backend import llm_analyzer as la

    fechado = "http://127.0.0.1:9"
    monkeypatch.setattr(la, "OLLAMA_REMOTO_URL", fechado)
    monkeypatch.setattr(la, "OLLAMA_LOCAL_URL", host_local)
    la._tags_detail_cache.update({"by_host": {}, "at": 0.0})
    la.build_ollama_attempt_plan("local:8b")
    assert not hsr.em_espera(fechado)


def test_painel_de_custo_nao_consulta_host_em_espera(monkeypatch):
    from backend.services import device_telemetry as dt

    host = "http://10.9.9.9:11434"
    hsr.registrar_falha(host, requests.exceptions.ConnectTimeout("x"), 1.0)

    def _proibido(*a, **k):
        raise AssertionError("consultou um host em espera")

    monkeypatch.setattr(dt.requests, "get", _proibido)
    dt._ps_cache.pop(host, None)
    estado = dt._ps_do_host(host)
    assert estado["online"] is False and estado["modelos"] == []


def test_host_em_espera_sai_do_plano_mesmo_com_os_modelos_em_cache(monkeypatch):
    """Os modelos do host remoto foram listados há pouco e ele caiu depois: o
    plano não pode continuar mandando a geração para ele (10 s de connect)."""
    from backend import llm_analyzer as la

    remoto, local = "http://10.8.8.8:11434", "http://10.8.8.9:11434"
    monkeypatch.setattr(la, "OLLAMA_REMOTO_URL", remoto)
    monkeypatch.setattr(la, "OLLAMA_LOCAL_URL", local)
    la._tags_detail_cache.update({
        "by_host": {remoto: [{"name": "m:8b", "size": 1}], local: [{"name": "m:8b", "size": 1}]},
        "at": time.time()})
    la._models_cache.clear()
    la._models_cache.update({remoto: {"m:8b"}, local: {"m:8b"}})
    monkeypatch.setattr(la, "_detect_cpu_models", lambda host: [])
    assert la.build_ollama_attempt_plan("m:8b")[0][0] == remoto

    hsr.registrar_falha(remoto, requests.exceptions.ConnectTimeout("x"), 1.0)
    plano = la.build_ollama_attempt_plan("m:8b")
    assert plano and all(h == local for h, _ in plano), plano


def test_geracao_que_nao_conecta_marca_o_host(monkeypatch):
    from backend import llm_providers as lp
    from backend.services import device_telemetry

    host = "http://10.8.8.10:11434"

    def _post(*a, **k):
        time.sleep(0.6)
        raise requests.exceptions.ConnectTimeout("sem conexão")

    monkeypatch.setattr(lp.requests, "post", _post)
    ollama = lp._ALL_PROVIDERS["ollama"]
    medicao = device_telemetry.Medicao(0, "ollama", "m:8b", host)
    ok, _, sinal = ollama._gerar_uma_vez(host, "m:8b", "p", 10, False, medicao)
    assert not ok and sinal == "conn"
    assert hsr.em_espera(host)


def test_plano_pula_as_entradas_restantes_do_host_que_acabou_de_ser_marcado(monkeypatch):
    """Duas entradas no host remoto: a 1ª não conecta e o marca; a 2ª não paga
    mais 10 s de connect, e a geração vai para o host local."""
    from backend import llm_analyzer as la
    from backend import llm_providers as lp

    remoto, local = "http://10.8.8.20:11434", "http://10.8.8.21:11434"
    monkeypatch.setattr(la, "build_ollama_attempt_plan",
                        lambda model: [(remoto, "a:8b"), (remoto, "b:3b"), (local, "a:8b")])
    chamadas = []

    def _uma_vez(host, model, *a, **k):
        chamadas.append((host, model))
        if host == remoto:
            hsr.registrar_falha(host, requests.exceptions.ConnectTimeout("x"), 10.0)
            return False, f"conexao recusada em {host}", "conn"
        return True, {"text": "ok"}, "ok"

    ollama = lp._ALL_PROVIDERS["ollama"]
    monkeypatch.setattr(ollama, "_ollama_generate_once", _uma_vez)
    r = ollama.call_text("p", model="a:8b")
    assert r["success"] and r["host"] == local
    assert chamadas == [(remoto, "a:8b"), (local, "a:8b")]


def test_embedding_nao_usa_host_guardado_que_entrou_em_espera(monkeypatch):
    from backend import embed_index as ei

    remoto, local = "http://10.8.8.30:11434", "http://10.8.8.31:11434"
    monkeypatch.setattr(ei, "OLLAMA_REMOTO_URL", remoto)
    monkeypatch.setattr(ei, "OLLAMA_LOCAL_URL", local)
    monkeypatch.setattr(ei, "_host_cache", {"nomic-embed-text": (remoto, time.time())})

    class _Tags:
        status_code = 200

        def json(self):
            return {"models": [{"name": "nomic-embed-text:latest"}]}

    pedidos = []
    monkeypatch.setattr(ei.requests, "get", lambda url, timeout: pedidos.append(url) or _Tags())
    assert ei.host_com_modelo("nomic-embed-text") == remoto  # guardado e vivo
    hsr.registrar_falha(remoto, requests.exceptions.ConnectTimeout("x"), 1.0)
    assert ei.host_com_modelo("nomic-embed-text") == local
    assert pedidos == [f"{local}/api/tags"]
