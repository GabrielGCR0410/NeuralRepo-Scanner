"""Regressão — escalonamento de modelo por repositório.

Pedido do usuário: ao analisar cada repo, tentar o modelo primário (32B no
host remoto); se ESSE repo estourar contexto/RAM/timeout, escalar para o
próximo modelo (menor) e RECOMEÇAR a análise do repo, em vez de pulá-lo.
A escolha é por repositório.
"""
from __future__ import annotations

from unittest.mock import patch

import pytest

from backend import llm_analyzer


def test_escalation_usa_primario_quando_cabe():
    """Se o modelo primário funciona, não escala (_escalated=False)."""
    def fake_chain(prompt, mode="json", model=None, num_predict=1536, progress_callback=None):
        return {"success": True, "data": {"ok": 1}, "provider": "ollama"}

    with patch.object(llm_analyzer, "_call_llm_with_fallback", side_effect=fake_chain), \
         patch.object(llm_analyzer, "check_context_size",
                      return_value={"limit": 128000, "estimated_input_tokens": 100,
                                    "reserved_output_tokens": 1536}):
        res = llm_analyzer._call_ollama_with_escalation(
            "prompt", models_csv="deepseek-r1:32b,llama3.2:latest")

    assert res["data"] == {"ok": 1}
    assert res["_model_used"] == "deepseek-r1:32b"
    assert res["_escalated"] is False


def test_escalation_pre_check_pula_modelo_que_nao_comporta():
    """Se o pré-cheque indica overflow no primário, escala SEM nem chamá-lo."""
    chamados = []

    def fake_chain(prompt, mode="json", model=None, num_predict=1536, progress_callback=None):
        chamados.append(model)
        return {"success": True, "data": {"ok": model}, "provider": "ollama"}

    def fake_ctx(prompt, model=None, num_predict=1536):
        # primário não cabe (limit pequeno), secundário cabe (limit grande)
        if model == "modelo-pequeno:1b":
            return {"limit": 4000, "estimated_input_tokens": 50000, "reserved_output_tokens": 1536}
        return {"limit": 128000, "estimated_input_tokens": 50000, "reserved_output_tokens": 1536}

    with patch.object(llm_analyzer, "_call_llm_with_fallback", side_effect=fake_chain), \
         patch.object(llm_analyzer, "check_context_size", side_effect=fake_ctx):
        res = llm_analyzer._call_ollama_with_escalation(
            "prompt", models_csv="modelo-pequeno:1b,deepseek-r1:32b")

    # O primário (pequeno) nunca foi chamado; só o segundo (que comporta)
    assert chamados == ["deepseek-r1:32b"]
    assert res["_model_used"] == "deepseek-r1:32b"
    assert res["_escalated"] is True


def test_escalation_recomeca_no_proximo_apos_erro_de_capacidade():
    """Erro de overflow/memória/timeout no primário → recomeça no próximo modelo."""
    def fake_chain(prompt, mode="json", model=None, num_predict=1536, progress_callback=None):
        if model == "deepseek-r1:32b":
            return {"success": False, "error": "out of memory", "context_overflow": False}
        return {"success": True, "data": {"ok": 2}, "provider": "ollama"}

    with patch.object(llm_analyzer, "_call_llm_with_fallback", side_effect=fake_chain), \
         patch.object(llm_analyzer, "check_context_size",
                      return_value={"limit": 128000, "estimated_input_tokens": 100,
                                    "reserved_output_tokens": 1536}):
        res = llm_analyzer._call_ollama_with_escalation(
            "prompt", models_csv="deepseek-r1:32b,llama3.2:latest")

    assert res["data"] == {"ok": 2}
    assert res["_model_used"] == "llama3.2:latest"
    assert res["_escalated"] is True


def test_escalation_escala_em_json_invalido():
    """JSON inválido AGORA escala (b-coldboot): um modelo 'coder' devolve JSON
    pobre; o próximo candidato (instruct generalista) recupera a análise.

    Ajuste justificado de comportamento (NÃO regressão): antes este teste
    (test_escalation_nao_escala_em_erro_nao_relacionado) afirmava que 'JSON
    inválido NÃO escala'. A correção do cold-boot adiciona os sinais específicos
    de JSON inválido aos gatilhos de escalonamento, justamente para sair do coder
    ruim e chegar ao instruct bom (llama3.2:latest no caso medido).
    """
    chamados = []

    def fake_chain(prompt, mode="json", model=None, num_predict=1536, progress_callback=None):
        chamados.append(model)
        if model == "deepseek-r1:32b":
            return {"success": False, "error": "Ollama não retornou JSON válido"}
        return {"success": True, "data": {"ok": 9}, "provider": "ollama"}

    with patch.object(llm_analyzer, "_call_llm_with_fallback", side_effect=fake_chain), \
         patch.object(llm_analyzer, "check_context_size",
                      return_value={"limit": 128000, "estimated_input_tokens": 100,
                                    "reserved_output_tokens": 1536}):
        res = llm_analyzer._call_ollama_with_escalation(
            "prompt", models_csv="deepseek-r1:32b,llama3.2:latest")

    # JSON inválido no 1º escala para o 2º, que recupera a análise.
    assert chamados == ["deepseek-r1:32b", "llama3.2:latest"]
    assert res["data"] == {"ok": 9}
    assert res["_model_used"] == "llama3.2:latest"
    assert res["_escalated"] is True


def test_escalation_nao_escala_em_erro_realmente_nao_recuperavel():
    """Erro SEM nenhum _ESCALATION_SIGNAL (ex.: cancelamento) para no 1º.

    Garante que a escalada continua condicional: nem toda falha escala. Um erro
    de validação/cancelamento puro, que não casa nenhum sinal, não desperdiça
    chamadas no próximo modelo.
    """
    chamados = []

    def fake_chain(prompt, mode="json", model=None, num_predict=1536, progress_callback=None):
        chamados.append(model)
        return {"success": False, "error": "task cancelada pelo usuario"}

    with patch.object(llm_analyzer, "_call_llm_with_fallback", side_effect=fake_chain), \
         patch.object(llm_analyzer, "check_context_size",
                      return_value={"limit": 128000, "estimated_input_tokens": 100,
                                    "reserved_output_tokens": 1536}):
        res = llm_analyzer._call_ollama_with_escalation(
            "prompt", models_csv="deepseek-r1:32b,llama3.2:latest")

    # Só o primário foi tentado (cancelamento não é sinal escalável)
    assert chamados == ["deepseek-r1:32b"]
    assert "error" in res


def test_escalation_esgota_todos_os_modelos_retorna_erro():
    """Se TODOS os modelos falham por capacidade, retorna erro com _models_tried."""
    def fake_chain(prompt, mode="json", model=None, num_predict=1536, progress_callback=None):
        return {"success": False, "error": "timeout", "context_overflow": False}

    with patch.object(llm_analyzer, "_call_llm_with_fallback", side_effect=fake_chain), \
         patch.object(llm_analyzer, "check_context_size",
                      return_value={"limit": 128000, "estimated_input_tokens": 100,
                                    "reserved_output_tokens": 1536}):
        res = llm_analyzer._call_ollama_with_escalation(
            "prompt", models_csv="deepseek-r1:32b,llama3.2:latest")

    assert "error" in res
    assert res["_models_tried"] == ["deepseek-r1:32b", "llama3.2:latest"]


def test_analyze_repository_usa_escalonamento():
    """analyze_repository deve rotear por _call_ollama_with_escalation."""
    with patch.object(llm_analyzer, "_call_ollama_with_escalation",
                      return_value={"data": {"repositorio": "x"}, "_model_used": "m"}) as mock_esc:
        out = llm_analyzer.analyze_repository(
            {"name": "x", "stars": 1, "description": "d", "file_tree": [], "readme": ""},
            local_context="ctx")
    mock_esc.assert_called_once()
    assert out["data"]["repositorio"] == "x"
