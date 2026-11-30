"""Fallback exaustivo host×modelo do Ollama (Fix de produção).

Causa raiz confirmada AO VIVO:
  - O host remoto carregou o modelo com size_vram=0 (100% CPU) e TRAVOU: 30
    tokens não saíram em 150s. /api/tags e /api/ps respondem na hora
    (health-check passa), mas a GERAÇÃO trava.
  - `_resolve_model_and_host` escolhia o host remoto (ele TEM o modelo) e o
    provider fazia POST com read-timeout de 300s -> travava 300s -> falhava. O
    escalonamento tentava o próximo modelo do CSV TAMBÉM no host remoto (+300s)
    -> estourava os 600s do batch. O host local (que funciona) NUNCA era tentado.

Correção testada aqui (tudo mockado, sem rede):
  - build_ollama_attempt_plan(): plano ordenado (host, modelo) em AMBOS os hosts,
    com modelos em CPU (size_vram=0) REBAIXADOS ao fim e um fallback geral (menor
    modelo) por host garantindo conclusão.
  - OllamaProvider._generate_with_failover(): percorre o plano; um Timeout no
    1º host FAILOVER para o 2º; sucesso devolve modelo/host servidos.
"""
from __future__ import annotations

import json
from unittest.mock import patch

import requests as _rq

from backend import llm_analyzer
from backend import llm_providers


# ===========================================================
# Helper: resposta de stream estilo Ollama (1 chunk JSON)
# ===========================================================
class _FakeResp:
    """Mímica mínima da Response do requests (stream=True) do Ollama."""
    def __init__(self, text: str, status_code: int = 200):
        self._text = text
        self.status_code = status_code

    def iter_lines(self):
        # Ollama emite linhas JSON {"response": "...", "done": bool}
        yield json.dumps({"response": self._text, "done": True}).encode()


# ===========================================================
# build_ollama_attempt_plan
# ===========================================================

def test_build_plan_rebaixa_host_em_cpu_para_o_fim(monkeypatch):
    """Modelo carregado em CPU (size_vram=0) no host remoto deve ir para o FIM;
    o host responsivo (o local) vem antes."""
    monkeypatch.setattr(llm_analyzer, "OLLAMA_REMOTO_URL", "http://remoto")
    monkeypatch.setattr(llm_analyzer, "OLLAMA_LOCAL_URL", "http://local")

    tags = {
        "http://remoto": [{"name": "llama3.1:8b", "size": 6_700_000_000}],
        "http://local": [{"name": "llama3.2:latest", "size": 2_000_000_000}],
    }
    cpu = {
        "http://remoto": [{"name": "llama3.1:8b"}],   # host remoto em CPU (stall)
        "http://local": [],
    }
    monkeypatch.setattr(llm_analyzer, "_ollama_tags_detailed", lambda h: tags.get(h, []))
    monkeypatch.setattr(llm_analyzer, "_detect_cpu_models", lambda h: cpu.get(h, []))

    plan = llm_analyzer.build_ollama_attempt_plan("llama3.1:8b")

    assert plan, "plano não deve ser vazio"
    assert ("http://remoto", "llama3.1:8b") in plan
    # O 1º item NÃO pode ser o (remoto, llama3.1:8b) em CPU
    assert plan[0] != ("http://remoto", "llama3.1:8b")
    idx_local = next(i for i, (h, _m) in enumerate(plan) if h == "http://local")
    idx_remoto_cpu = plan.index(("http://remoto", "llama3.1:8b"))
    assert idx_local < idx_remoto_cpu  # local responsivo antes do remoto travado


def test_build_plan_inclui_match_por_familia_em_ambos_hosts(monkeypatch):
    """Sem match exato, o plano casa por família (base antes do ':') nos 2 hosts."""
    monkeypatch.setattr(llm_analyzer, "OLLAMA_REMOTO_URL", "http://remoto")
    monkeypatch.setattr(llm_analyzer, "OLLAMA_LOCAL_URL", "http://local")
    tags = {
        "http://remoto": [{"name": "llama3.1:70b-instruct-q6_K", "size": 5e10}],
        "http://local": [{"name": "llama3.2:latest", "size": 2e9}],
    }
    monkeypatch.setattr(llm_analyzer, "_ollama_tags_detailed", lambda h: tags.get(h, []))
    monkeypatch.setattr(llm_analyzer, "_detect_cpu_models", lambda h: [])

    # Pede 'llama3.1:8b' (família llama3.1). O remoto tem llama3.1:70b (mesma
    # família).
    plan = llm_analyzer.build_ollama_attempt_plan("llama3.1:8b")
    assert ("http://remoto", "llama3.1:70b-instruct-q6_K") in plan


def test_build_plan_host_degradado_rebaixa_modelo_nao_carregado(monkeypatch):
    """Host com QUALQUER modelo em CPU (GPU degradada) tem TODOS os seus modelos
    rebaixados abaixo do host saudável — mesmo os ainda não carregados."""
    monkeypatch.setattr(llm_analyzer, "OLLAMA_REMOTO_URL", "http://remoto")
    monkeypatch.setattr(llm_analyzer, "OLLAMA_LOCAL_URL", "http://local")
    tags = {
        "http://remoto": [{"name": "gemma4:latest", "size": 9_000_000_000},
                          {"name": "llama3.1:8b", "size": 6_000_000_000}],
        "http://local": [{"name": "llama3.2:latest", "size": 2_000_000_000}],
    }
    # remoto degradado
    cpu = {"http://remoto": [{"name": "llama3.1:8b"}], "http://local": []}
    monkeypatch.setattr(llm_analyzer, "_ollama_tags_detailed", lambda h: tags.get(h, []))
    monkeypatch.setattr(llm_analyzer, "_detect_cpu_models", lambda h: cpu.get(h, []))

    plan = llm_analyzer.build_ollama_attempt_plan("gemma4:latest")
    # gemma4 NÃO está em CPU, mas o host remoto está degradado -> o local vem
    # antes.
    idx_local = next(i for i, (h, _m) in enumerate(plan) if h == "http://local")
    idx_gemma = plan.index(("http://remoto", "gemma4:latest"))
    assert idx_local < idx_gemma
    # E o llama3.1:8b (em CPU) fica por último (tier 2 > tier 1 do gemma)
    assert plan.index(("http://remoto", "llama3.1:8b")) > idx_gemma


def test_build_plan_fallback_geral_prefere_instruct_a_coder(monkeypatch):
    """Modelo pedido inexistente -> fallback geral prefere INSTRUCT a CODER.

    Ajuste justificado (b-coldboot, NÃO regressão): antes este teste codificava
    'o menor modelo sempre vence' e esperava ("http://local", "qwen2.5-coder:3b")
    (1.9GB < 2.0GB). O fallback geral agora penaliza 'coder' (gera JSON pobre na
    análise textual do card), então o instruct generalista llama3.2:latest vence,
    mesmo sendo um pouco maior. O coder ainda é escolhido quando é o único
    não-embed (ver test_pick_general_fallback_coder_vence_embed).
    """
    monkeypatch.setattr(llm_analyzer, "OLLAMA_REMOTO_URL", "http://remoto")
    monkeypatch.setattr(llm_analyzer, "OLLAMA_LOCAL_URL", "http://local")
    tags = {
        "http://remoto": [],
        "http://local": [{"name": "llama3.2:latest", "size": 2_000_000_000},
                         {"name": "qwen2.5-coder:3b", "size": 1_900_000_000}],
    }
    monkeypatch.setattr(llm_analyzer, "_ollama_tags_detailed", lambda h: tags.get(h, []))
    monkeypatch.setattr(llm_analyzer, "_detect_cpu_models", lambda h: [])

    plan = llm_analyzer.build_ollama_attempt_plan("modelo-inexistente:99b")
    # Só o local tem modelos; o instruct (não-coder) é o fallback, apesar de maior.
    assert plan == [("http://local", "llama3.2:latest")]


def test_build_plan_vazio_sem_hosts(monkeypatch):
    """Sem hosts definidos, o plano é vazio (provider cai no _resolve legado)."""
    monkeypatch.setattr(llm_analyzer, "OLLAMA_REMOTO_URL", "")
    monkeypatch.setattr(llm_analyzer, "OLLAMA_LOCAL_URL", "")
    assert llm_analyzer.build_ollama_attempt_plan("x:8b") == []


def test_pick_general_fallback_penaliza_embed():
    """Modelo de embedding é penalizado mesmo sendo o menor."""
    models = [
        {"name": "nomic-embed-text:latest", "size": 100},   # menor, mas embed
        {"name": "llama3.2:latest", "size": 2_000_000_000},
    ]
    assert llm_analyzer._pick_general_fallback(models) == "llama3.2:latest"


def test_pick_general_fallback_vazio_retorna_none():
    assert llm_analyzer._pick_general_fallback([]) is None


# ===========================================================
# OllamaProvider._generate_with_failover
# ===========================================================

def test_failover_pula_host_travado_e_usa_segundo(monkeypatch):
    """1º host (remoto) dá Timeout; o provider faz failover para o 2º (local) e
    tem sucesso."""
    prov = llm_providers.OllamaProvider()
    monkeypatch.setattr(
        "backend.llm_analyzer.build_ollama_attempt_plan",
        lambda model: [("http://remoto", "deepseek-r1:32b"),
                       ("http://local", "llama3.2:latest")],
    )

    calls = []

    def fake_post(url, json=None, **kwargs):
        calls.append((url, json["model"]))
        if "remoto" in url:
            raise _rq.exceptions.ReadTimeout("stall")
        return _FakeResp('{"seguro": "Sim"}')

    with patch("backend.llm_providers.requests.post", side_effect=fake_post):
        res = prov.call_json("prompt")

    assert res["success"] is True
    assert res["host"] == "http://local"
    assert res["model"] == "llama3.2:latest"
    assert res["data"] == {"seguro": "Sim"}
    # remoto primeiro, depois local
    assert calls[0][0].startswith("http://remoto")
    assert calls[1][0].startswith("http://local")


def test_failover_primeiro_sucesso_nao_tenta_segundo(monkeypatch):
    prov = llm_providers.OllamaProvider()
    monkeypatch.setattr(
        "backend.llm_analyzer.build_ollama_attempt_plan",
        lambda model: [("http://remoto", "x:8b"), ("http://local", "y:3b")],
    )
    calls = []

    def fake_post(url, json=None, **kwargs):
        calls.append(url)
        return _FakeResp('{"ok": 1}')

    with patch("backend.llm_providers.requests.post", side_effect=fake_post):
        res = prov.call_json("p")

    assert res["success"] is True
    assert len(calls) == 1            # parou no primeiro sucesso
    assert res["model"] == "x:8b"


def test_failover_todos_falham_erro_agregado_escalavel(monkeypatch):
    """Todos os hosts travam -> erro agregado contém 'timeout' (escalável)."""
    prov = llm_providers.OllamaProvider()
    monkeypatch.setattr(
        "backend.llm_analyzer.build_ollama_attempt_plan",
        lambda model: [("http://remoto", "a:32b"), ("http://local", "b:3b")],
    )

    def fake_post(url, json=None, **kwargs):
        raise _rq.exceptions.ReadTimeout("stall")

    with patch("backend.llm_providers.requests.post", side_effect=fake_post):
        res = prov.call_json("p")

    assert res["success"] is False
    assert "timeout" in res["error"].lower()
    assert "a:32b" in res["error"] and "b:3b" in res["error"]


def test_failover_call_text_remove_think(monkeypatch):
    prov = llm_providers.OllamaProvider()
    monkeypatch.setattr(
        "backend.llm_analyzer.build_ollama_attempt_plan",
        lambda model: [("http://local", "y:3b")],
    )

    def fake_post(url, json=None, **kwargs):
        return _FakeResp("<think>raciocinio interno</think>Resposta final")

    with patch("backend.llm_providers.requests.post", side_effect=fake_post):
        res = prov.call_text("p")

    assert res["success"] is True
    assert res["text"] == "Resposta final"


def test_failover_plano_vazio_cai_no_resolve(monkeypatch):
    """Plano vazio (rede toda fora) -> usa _resolve legado (1 tentativa)."""
    prov = llm_providers.OllamaProvider()
    monkeypatch.setattr("backend.llm_analyzer.build_ollama_attempt_plan", lambda model: [])

    def fake_post(url, json=None, **kwargs):
        return _FakeResp('{"ok": 2}')

    with patch.object(prov, "_resolve", return_value=("z:8b", "http://only")), \
         patch("backend.llm_providers.requests.post", side_effect=fake_post):
        res = prov.call_json("p")

    assert res["success"] is True
    assert res["model"] == "z:8b"
    assert res["host"] == "http://only"


def test_failover_404_tenta_proximo(monkeypatch):
    """HTTP 404 (modelo ausente) num host faz failover para o próximo."""
    prov = llm_providers.OllamaProvider()
    monkeypatch.setattr(
        "backend.llm_analyzer.build_ollama_attempt_plan",
        lambda model: [("http://remoto", "ausente:32b"), ("http://local", "ok:3b")],
    )

    def fake_post(url, json=None, **kwargs):
        if "remoto" in url:
            return _FakeResp("", status_code=404)
        return _FakeResp('{"ok": 3}')

    with patch("backend.llm_providers.requests.post", side_effect=fake_post):
        res = prov.call_json("p")

    assert res["success"] is True
    assert res["host"] == "http://local"
