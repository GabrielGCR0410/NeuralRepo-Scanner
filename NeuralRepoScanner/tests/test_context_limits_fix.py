"""Regressão — limites de contexto reais + num_ctx ao Ollama.

Contexto: o batch de 63 repos pulava repos analisáveis porque
`_MODEL_CONTEXT_LIMITS["deepseek-r1:32b"]` estava em 8000 (falso — o modelo
suporta 128K). AppFlowy a ~8088 tokens caía no guard R1 ("excede o contexto")
e era pulado. Além disso, o Ollama trunca em 2048/4096 por default se num_ctx
não for passado, então mesmo com o limite correto o prompt grande perderia o
final silenciosamente.

Estes testes garantem que:
- os limites refletem as janelas reais dos modelos do parque do usuário;
- AppFlowy (~8K tokens) cabe e NÃO é mais bloqueado;
- num_ctx é efetivamente enviado ao Ollama em call_json e call_text.
"""
from __future__ import annotations

from unittest.mock import patch, MagicMock

import pytest


# ===========================================================
# Limites de contexto reais
# ===========================================================

def test_deepseek_r1_32b_tem_contexto_128k():
    """deepseek-r1:32b deve reportar 128K, não os 8000 falsos de antes."""
    from backend.llm_analyzer import _resolve_context_limit
    assert _resolve_context_limit("deepseek-r1:32b") == 128000


def test_deepseek_r1_match_por_prefixo():
    """Qualquer tag deepseek-r1:* resolve para 128K via match de prefixo."""
    from backend.llm_analyzer import _resolve_context_limit
    assert _resolve_context_limit("deepseek-r1:14b") == 128000


def test_qwen_coder_e_llama_tem_janela_ampla():
    from backend.llm_analyzer import _resolve_context_limit
    assert _resolve_context_limit("qwen2.5-coder:32b") == 128000
    assert _resolve_context_limit("llama3.2:3b") == 128000


def test_default_ctx_subiu_de_8k_para_32k():
    """Modelo desconhecido cai num fallback razoável (32K), não 8K."""
    from backend.llm_analyzer import _resolve_context_limit, _DEFAULT_CTX
    assert _DEFAULT_CTX == 32000
    assert _resolve_context_limit("modelo-desconhecido-xyz:1b") == 32000


# ===========================================================
# AppFlowy (o repo que era pulado) agora cabe
# ===========================================================

def test_appflowy_cabe_no_contexto_e_nao_e_bloqueado():
    """Prompt de ~8088 tokens (caso AppFlowy real) deve passar no guard.

    Antes: limit=8000 → total ~9624 > 8000 → context_overflow → repo pulado.
    Agora: limit=128000 → cabe folgado → ok=True.
    """
    from backend.llm_analyzer import check_context_size
    # ~8088 tokens de entrada ≈ 32352 chars (4 chars/token)
    prompt = "x" * 32352
    chk = check_context_size(prompt, model="deepseek-r1:32b", num_predict=1536)
    assert chk["ok"] is True
    assert chk["limit"] == 128000


def test_call_llm_nao_bloqueia_prompt_de_8k_em_deepseek():
    """O guard R1 (bloqueio por overflow) NÃO deve disparar para 8K tokens
    num modelo de 128K. Mata a regressão do limite falso."""
    from backend import llm_analyzer

    fake_provider = MagicMock()
    fake_provider.is_configured.return_value = True
    fake_provider.call_json.return_value = {"success": True, "provider": "ollama",
                                            "data": {"ok": 1}, "model": "deepseek-r1:32b"}
    with patch.object(llm_analyzer, "_resolve_provider_chain", return_value=["ollama"]), \
         patch("backend.llm_providers.get_provider", return_value=fake_provider):
        result = llm_analyzer._call_llm_with_fallback(
            "x" * 32352, model="deepseek-r1:32b", mode="json"
        )
    assert result["success"] is True
    assert "context_overflow" not in result


def test_prompt_realmente_gigante_ainda_e_bloqueado():
    """O guard R1 continua protegendo: prompt > 128K AINDA é bloqueado.
    A correção não removeu a trava, só ajustou o valor."""
    from backend import llm_analyzer
    # ~200K tokens ≈ 800K chars — excede 128K mesmo com a janela real
    huge = "x" * 800_000
    with patch("backend.llm_providers.get_provider") as mock_get:
        result = llm_analyzer._call_llm_with_fallback(
            huge, model="deepseek-r1:32b", mode="json"
        )
    assert result["success"] is False
    assert result.get("context_overflow") is True
    mock_get.assert_not_called()


# ===========================================================
# num_ctx é enviado ao Ollama
# ===========================================================

def test_call_json_envia_num_ctx_ao_ollama():
    """call_json deve incluir options.num_ctx = OLLAMA_NUM_CTX no payload.

    Sem isso, o Ollama usa 2048/4096 default e trunca o prompt grande.
    """
    from backend.llm_providers import OllamaProvider
    from backend.config import OLLAMA_NUM_CTX

    captured = {}
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.iter_lines.return_value = [b'{"response": "{\\"x\\": 1}"}']

    def fake_post(url, json=None, **kwargs):
        captured["payload"] = json
        return fake_resp

    with patch("backend.llm_providers.requests.post", side_effect=fake_post), \
         patch.object(OllamaProvider, "_resolve", return_value=("deepseek-r1:32b", "http://h")):
        OllamaProvider().call_json("prompt", model="deepseek-r1:32b")

    assert captured["payload"]["options"]["num_ctx"] == OLLAMA_NUM_CTX
    assert OLLAMA_NUM_CTX >= 8192  # janela útil mínima


def test_call_text_envia_num_ctx_ao_ollama():
    """call_text também deve enviar num_ctx."""
    from backend.llm_providers import OllamaProvider
    from backend.config import OLLAMA_NUM_CTX

    captured = {}
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.iter_lines.return_value = [b'{"response": "texto"}']

    def fake_post(url, json=None, **kwargs):
        captured["payload"] = json
        return fake_resp

    with patch("backend.llm_providers.requests.post", side_effect=fake_post), \
         patch.object(OllamaProvider, "_resolve", return_value=("llama3.2:latest", "http://h")):
        OllamaProvider().call_text("prompt", model="llama3.2:latest")

    assert captured["payload"]["options"]["num_ctx"] == OLLAMA_NUM_CTX
