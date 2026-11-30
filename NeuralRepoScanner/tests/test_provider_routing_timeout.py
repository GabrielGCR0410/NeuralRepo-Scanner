"""Regressão — roteamento de modelo por provider + timeout/CPU (Fix de produção).

Diagnóstico confirmado ao vivo:

FALHA 1 ("Todos os providers falharam"):
  `_call_ollama_with_escalation` itera nomes OLLAMA (ex.: 'llama3.1:8b') vindos
  de MODELO_ANALISE. A chain default é [openrouter, ollama]. O nome local era
  repassado AO OPENROUTER, que respondia HTTP 400 ("llama3.1:8b is not a valid
  model ID"); OpenRouter falhava, caía no Ollama (lento/CPU) e estourava timeout.

FALHA 2 (timeout/lentidão):
  Modelo carregado com size_vram=0 (CPU-only) torna a inferência lenta a ponto
  de estourar timeouts. O sistema deve SOBREVIVER: detectar/avisar e escalar
  para um modelo menor quando um candidato estoura timeout.

Cobertura (sem rede — tudo mockado):
  - modelo LOCAL não é enviado a provider remoto (chain restrita a locais);
  - provider remoto cai no default quando recebe nome local inválido (defesa
    em profundidade, evita o HTTP 400);
  - modelo escolhido pelo usuário (remoto) NÃO é restringido a locais;
  - timeout de um candidato ESCALA para o próximo (menor);
  - detecção CPU-only (size_vram=0) gera WARNING.
"""
from __future__ import annotations

import logging
from unittest.mock import MagicMock, patch

import pytest

from backend import llm_analyzer
from backend import llm_providers


# ===========================================================
# FALHA 1 — roteamento de modelo local não vai a provider remoto
# ===========================================================

def test_is_local_model_reconhece_nomes_ollama():
    """Nomes estilo Ollama (com ':tag' e sem '/') são locais."""
    assert llm_analyzer._is_local_model("llama3.1:8b") is True
    assert llm_analyzer._is_local_model("gemma4:latest") is True
    assert llm_analyzer._is_local_model("deepseek-r1:32b") is True


def test_is_local_model_ignora_ids_remotos():
    """IDs remotos ('vendor/modelo' ou nomes simples) NÃO são locais."""
    assert llm_analyzer._is_local_model("google/gemini-2.5-flash") is False
    assert llm_analyzer._is_local_model("meta/llama-3.1-405b-instruct") is False
    assert llm_analyzer._is_local_model("gpt-4.1") is False
    assert llm_analyzer._is_local_model(None) is False
    assert llm_analyzer._is_local_model("") is False


def _patch_providers(monkeypatch_targets: dict):
    """Helper: contexto que injeta um conjunto de providers fake na chain."""
    return monkeypatch_targets


def test_chain_restrita_a_locais_quando_modelo_e_local():
    """Com modelo local e chain [openrouter, ollama], a chain vira [ollama].

    Mata a regressão FALHA 1: o nome Ollama nunca chega ao OpenRouter.
    """
    fake_or = MagicMock(); fake_or.is_configured.return_value = True
    fake_ol = MagicMock(); fake_ol.is_configured.return_value = True
    providers = {"openrouter": fake_or, "ollama": fake_ol}

    def fake_get(n):
        return providers.get(n.strip().lower())

    with patch("backend.llm_providers.all_providers", return_value=providers), \
         patch("backend.llm_providers.get_provider", side_effect=fake_get), \
         patch.object(llm_analyzer, "LLM_PROVIDER_ORDER", "openrouter,ollama"), \
         patch.object(llm_analyzer, "LLM_PROVIDER_PIN", ""), \
         patch.object(llm_analyzer, "QUARANTINE_ALLOWED_PROVIDERS",
                      {"openrouter", "ollama"}):
        sem_hint = llm_analyzer._resolve_provider_chain()
        com_hint = llm_analyzer._resolve_provider_chain(local_model_hint=True)

    assert sem_hint == ["openrouter", "ollama"]   # comportamento pré-fix
    assert com_hint == ["ollama"]                 # fix: só local


def test_call_llm_com_modelo_local_so_chama_ollama():
    """Auto-detecção: passar 'llama3.1:8b' a _call_llm_with_fallback nunca
    deve invocar o provider OpenRouter (que daria HTTP 400)."""
    fake_or = MagicMock()
    fake_or.is_configured.return_value = True
    fake_ol = MagicMock()
    fake_ol.is_configured.return_value = True
    fake_ol.call_json.return_value = {
        "success": True, "provider": "ollama", "data": {"ok": 1}, "model": "llama3.1:8b"
    }
    providers = {"openrouter": fake_or, "ollama": fake_ol}

    def fake_get(n):
        return providers.get(n.strip().lower())

    with patch("backend.llm_providers.get_provider", side_effect=fake_get), \
         patch.object(llm_analyzer, "_resolve_provider_chain",
                      return_value=["ollama"]) as mock_chain:
        res = llm_analyzer._call_llm_with_fallback(
            "prompt", model="llama3.1:8b", mode="json"
        )

    # A chain foi resolvida com o hint local ligado (auto-detecção)
    assert mock_chain.call_args.kwargs.get("local_model_hint") is True
    fake_or.call_json.assert_not_called()      # OpenRouter NUNCA foi chamado
    fake_ol.call_json.assert_called_once()
    assert res["success"] is True


def test_openrouter_cai_no_default_quando_recebe_nome_local():
    """Defesa em profundidade (CORRECAO 1b): se um nome local escapar para o
    OpenRouter, o provider usa seu default_model em vez de mandar o nome
    inválido — evitando o HTTP 400."""
    captured = {}
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {
        "choices": [{"message": {"content": '{"ok": 1}'}}]
    }

    def fake_post(url, headers=None, json=None, **kwargs):
        captured["model"] = json["model"]
        return fake_resp

    prov = llm_providers.OpenRouterProvider()
    with patch("backend.llm_providers.requests.post", side_effect=fake_post), \
         patch.object(type(prov), "api_key", "fake-key"):
        ok, content, err = prov._post("prompt", model="llama3.1:8b",
                                      num_predict=10, json_mode=True)

    assert ok is True
    # NÃO mandou 'llama3.1:8b'; usou o default remoto (contém '/')
    assert captured["model"] != "llama3.1:8b"
    assert captured["model"] == prov.default_model


def test_openrouter_respeita_modelo_remoto_valido():
    """O fix NÃO deve mexer em IDs remotos legítimos (advisor top-5)."""
    captured = {}
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {"choices": [{"message": {"content": '{"ok": 1}'}}]}

    def fake_post(url, headers=None, json=None, **kwargs):
        captured["model"] = json["model"]
        return fake_resp

    prov = llm_providers.OpenRouterProvider()
    with patch("backend.llm_providers.requests.post", side_effect=fake_post), \
         patch.object(type(prov), "api_key", "fake-key"):
        prov._post("prompt", model="anthropic/claude-3.5-sonnet",
                   num_predict=10, json_mode=True)

    assert captured["model"] == "anthropic/claude-3.5-sonnet"


def test_modelo_remoto_escolhido_pelo_usuario_nao_e_restrito_a_locais():
    """force_model/force_provider remoto: mesmo com candidato base local, a
    chain NÃO é restrita a locais (o usuário escolheu OpenRouter no advisor)."""
    fake_or = MagicMock(); fake_or.is_configured.return_value = True
    fake_ol = MagicMock(); fake_ol.is_configured.return_value = True
    fake_or.call_json.return_value = {
        "success": True, "provider": "openrouter",
        "data": {"ok": 1}, "model": "anthropic/claude-3.5-sonnet"
    }
    providers = {"openrouter": fake_or, "ollama": fake_ol}

    def fake_get(n):
        return providers.get(n.strip().lower())

    from backend.state import current_task_id, active_tasks
    tid = "task-remote-override"
    active_tasks[tid] = {
        "force_model": "anthropic/claude-3.5-sonnet",
        "force_provider": "openrouter",
    }
    token = current_task_id.set(tid)
    try:
        with patch("backend.llm_providers.get_provider", side_effect=fake_get), \
             patch.object(llm_analyzer, "_resolve_provider_chain",
                          return_value=["openrouter", "ollama"]) as mock_chain:
            res = llm_analyzer._call_llm_with_fallback(
                "prompt", model="llama3.1:8b", mode="json"
            )
    finally:
        current_task_id.reset(token)
        active_tasks.pop(tid, None)

    # hint NÃO foi ligado (override remoto presente) — chain remota preservada
    assert mock_chain.call_args.kwargs.get("local_model_hint") is False
    fake_or.call_json.assert_called_once()
    # E o modelo remoto escolhido foi de fato usado
    assert fake_or.call_json.call_args.kwargs.get("model") == "anthropic/claude-3.5-sonnet"
    assert res["success"] is True


# ===========================================================
# FALHA 2 — timeout escala para o próximo modelo (menor)
# ===========================================================

def test_timeout_escala_para_proximo_modelo():
    """Timeout no candidato primário deve escalar para o próximo (menor)."""
    chamados = []

    def fake_chain(prompt, mode="json", model=None, num_predict=1536,
                   progress_callback=None):
        chamados.append(model)
        if model == "deepseek-r1:32b":
            # erro de timeout — sinal de escalonamento
            return {"success": False, "error": "Timeout após 300s"}
        return {"success": True, "data": {"ok": 2}, "provider": "ollama"}

    with patch.object(llm_analyzer, "_call_llm_with_fallback", side_effect=fake_chain), \
         patch.object(llm_analyzer, "check_context_size",
                      return_value={"limit": 128000, "estimated_input_tokens": 100,
                                    "reserved_output_tokens": 1536}):
        res = llm_analyzer._call_ollama_with_escalation(
            "prompt", models_csv="deepseek-r1:32b,llama3.2:3b")

    assert chamados == ["deepseek-r1:32b", "llama3.2:3b"]
    assert res["data"] == {"ok": 2}
    assert res["_model_used"] == "llama3.2:3b"
    assert res["_escalated"] is True


def test_ollama_call_text_timeout_retorna_erro_escalavel():
    """O OllamaProvider.call_text deve traduzir requests.Timeout num erro
    que contém 'timeout' (escalável), não numa exceção abortiva."""
    import requests as _rq

    def fake_post(*a, **k):
        raise _rq.exceptions.ReadTimeout("Read timed out.")

    prov = llm_providers.OllamaProvider()
    with patch("backend.llm_providers.requests.post", side_effect=fake_post), \
         patch("backend.llm_analyzer.build_ollama_attempt_plan",
               return_value=[("http://h", "llama3.1:8b")]):
        res = prov.call_text("prompt")

    assert res["success"] is False
    assert "timeout" in res["error"].lower()


def test_ollama_call_json_timeout_retorna_erro_escalavel():
    """call_json também deve produzir erro com 'timeout' (já existia; trava
    a regressão)."""
    import requests as _rq

    def fake_post(*a, **k):
        raise _rq.exceptions.ReadTimeout("Read timed out.")

    prov = llm_providers.OllamaProvider()
    with patch("backend.llm_providers.requests.post", side_effect=fake_post), \
         patch("backend.llm_analyzer.build_ollama_attempt_plan",
               return_value=[("http://h", "llama3.1:8b")]):
        res = prov.call_json("prompt")

    assert res["success"] is False
    assert "timeout" in res["error"].lower()


# ===========================================================
# FALHA 2 — detecção CPU-only (size_vram=0) gera WARNING
# ===========================================================

@pytest.fixture(autouse=True)
def _reset_ps_cache():
    """Zera o cache de /api/ps para isolar cada teste de detecção CPU."""
    llm_analyzer._ps_cache["by_host"] = {}
    llm_analyzer._ps_cache["warned"] = set()
    llm_analyzer._ps_cache["at"] = 0.0
    yield
    llm_analyzer._ps_cache["by_host"] = {}
    llm_analyzer._ps_cache["warned"] = set()
    llm_analyzer._ps_cache["at"] = 0.0


def test_detect_cpu_models_identifica_size_vram_zero():
    """size_vram=0 com size>0 = modelo em CPU."""
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {
        "models": [
            {"name": "llama3.1:8b", "size": 5_000_000_000, "size_vram": 0},
            {"name": "qwen2.5-coder:32b", "size": 20_000_000_000, "size_vram": 20_000_000_000},
        ]
    }
    with patch("backend.llm_analyzer.requests.get", return_value=fake_resp):
        cpu = llm_analyzer._detect_cpu_models("http://h")

    nomes = [c["name"] for c in cpu]
    assert nomes == ["llama3.1:8b"]   # só o CPU-only entra


def test_warn_if_model_on_cpu_loga_warning(caplog):
    """warn_if_model_on_cpu deve emitir um WARNING claro para o modelo em CPU."""
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {
        "models": [{"name": "llama3.1:8b", "size": 5_000_000_000, "size_vram": 0}]
    }
    with patch("backend.llm_analyzer.requests.get", return_value=fake_resp), \
         caplog.at_level(logging.WARNING, logger="backend.llm_analyzer"):
        detectados = llm_analyzer.warn_if_model_on_cpu("http://host-x")

    assert any(c["name"] == "llama3.1:8b" for c in detectados)
    msgs = " ".join(r.getMessage() for r in caplog.records)
    assert "CPU" in msgs
    assert "llama3.1:8b" in msgs


def test_warn_if_model_on_cpu_nao_repete_warning_dentro_do_ttl(caplog):
    """O mesmo (host, modelo) não deve logar duas vezes dentro do TTL."""
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {
        "models": [{"name": "llama3.1:8b", "size": 5_000_000_000, "size_vram": 0}]
    }
    with patch("backend.llm_analyzer.requests.get", return_value=fake_resp), \
         caplog.at_level(logging.WARNING, logger="backend.llm_analyzer"):
        llm_analyzer.warn_if_model_on_cpu("http://host-x")
        llm_analyzer.warn_if_model_on_cpu("http://host-x")  # cacheado

    warnings_cpu = [r for r in caplog.records if "CPU" in r.getMessage()]
    assert len(warnings_cpu) == 1


def test_warn_if_model_on_cpu_silencioso_quando_tudo_na_gpu(caplog):
    """Sem modelos em CPU, nenhum WARNING e retorno vazio."""
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {
        "models": [{"name": "qwen2.5-coder:32b", "size": 2e10, "size_vram": 2e10}]
    }
    with patch("backend.llm_analyzer.requests.get", return_value=fake_resp), \
         caplog.at_level(logging.WARNING, logger="backend.llm_analyzer"):
        detectados = llm_analyzer.warn_if_model_on_cpu("http://host-x")

    assert detectados == []
    assert not [r for r in caplog.records if "CPU" in r.getMessage()]


def test_warn_if_model_on_cpu_resiliente_a_host_offline():
    """/api/ps inacessível não deve levantar exceção — retorna lista vazia."""
    import requests as _rq

    def boom(*a, **k):
        raise _rq.exceptions.ConnectionError("offline")

    with patch("backend.llm_analyzer.requests.get", side_effect=boom):
        assert llm_analyzer.warn_if_model_on_cpu("http://dead-host") == []
