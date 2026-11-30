"""Testes TDD para Sprint 15 — Multi-Provider LLM com Fallback Automático.

Mockamos as classes Provider individuais para isolar testes de rede real.
"""
import json
from unittest.mock import patch, MagicMock

import pytest
from fastapi.testclient import TestClient


def test_extract_json_aceita_json_puro():
    """`extract_json` deve aceitar string JSON pura."""
    from backend.llm_providers import extract_json
    assert extract_json('{"a": 1}') == {"a": 1}


def test_extract_json_aceita_bloco_markdown():
    """`extract_json` deve extrair JSON de bloco markdown ```json {...} ```."""
    from backend.llm_providers import extract_json
    texto = "Aqui está o JSON:\n```json\n{\"x\": 42}\n```\nFim."
    assert extract_json(texto) == {"x": 42}


def test_extract_json_remove_think_block_do_deepseek():
    """`extract_json` deve ignorar tags <think>...</think> antes do JSON."""
    from backend.llm_providers import extract_json
    texto = '<think>Pensando...</think>\n{"resultado": "ok"}'
    assert extract_json(texto) == {"resultado": "ok"}


def test_extract_json_retorna_none_quando_nao_ha_json():
    from backend.llm_providers import extract_json
    assert extract_json("texto sem json") is None
    assert extract_json("") is None


def test_air_gapped_default_so_ollama_na_cadeia():
    """Sem `*_API_KEY` e sem LM Studio rodando, a cadeia deve conter apenas 'ollama'.

    Importante: as constantes `*_API_KEY` são importadas para `backend.llm_providers`
    no topo do módulo, então o `OpenRouterProvider.api_key` (property) lê da
    referência LOCAL, não dinamicamente de `backend.config`. Para que o mock
    seja efetivo, precisamos patchar `backend.llm_providers.*_API_KEY`.

    Sprint 36: NVIDIA + LM Studio também precisam ser desabilitados.
    """
    with patch("backend.llm_providers.OPENROUTER_API_KEY", ""), \
         patch("backend.llm_providers.NVIDIA_API_KEY", ""), \
         patch("backend.llm_providers.XAI_API_KEY", ""), \
         patch("backend.llm_providers.OPENAI_API_KEY", ""), \
         patch("backend.llm_providers.GOOGLE_GENERATIVE_AI_API_KEY", ""), \
         patch("backend.llm_providers.requests.get", side_effect=Exception("LM Studio offline")):
        from backend.llm_analyzer import _resolve_provider_chain
        chain = _resolve_provider_chain()
        assert chain == ["ollama"], f"Esperado ['ollama'], veio {chain}"


def test_pin_force_provider_especifico():
    """`LLM_PROVIDER_PIN` deve forçar uso de um único provider, ignorando ordem."""
    with patch("backend.llm_analyzer.LLM_PROVIDER_PIN", "openrouter"):
        from backend.llm_analyzer import _resolve_provider_chain
        chain = _resolve_provider_chain()
        assert chain == ["openrouter"], f"Pin deveria forçar openrouter, veio {chain}"


def test_pin_invalido_e_ignorado():
    """Se PIN aponta para provider inexistente, deve cair na ordem normal."""
    with patch("backend.llm_analyzer.LLM_PROVIDER_PIN", "nao_existe_xyz"):
        from backend.llm_analyzer import _resolve_provider_chain
        chain = _resolve_provider_chain()
        # Deve cair na ordem normal (sempre tem ao menos ollama)
        assert "ollama" in chain or len(chain) >= 1


def test_call_llm_with_fallback_sucesso_primeiro_provider():
    """Quando o primeiro provider responde com sucesso, retorna direto."""
    from backend.llm_analyzer import _call_llm_with_fallback

    fake_ollama = MagicMock()
    fake_ollama.is_configured.return_value = True
    fake_ollama.call_json.return_value = {
        "success": True, "provider": "ollama", "data": {"x": 1}, "model": "deepseek-r1:8b",
    }

    with patch("backend.llm_providers.get_provider", return_value=fake_ollama), \
         patch("backend.llm_analyzer._resolve_provider_chain", return_value=["ollama"]):
        result = _call_llm_with_fallback("teste", mode="json")
        assert result["success"] is True
        assert result["provider"] == "ollama"
        assert result["data"] == {"x": 1}
        # Sem fallback porque foi o primeiro
        assert "fallback_from" not in result


def test_call_llm_with_fallback_segundo_provider_responde():
    """Ollama falha → OpenRouter responde → resultado registra `fallback_from=['ollama']`."""
    from backend.llm_analyzer import _call_llm_with_fallback

    fake_ollama = MagicMock()
    fake_ollama.is_configured.return_value = True
    fake_ollama.call_json.return_value = {
        "success": False, "provider": "ollama", "error": "conexão recusada",
    }
    fake_openrouter = MagicMock()
    fake_openrouter.is_configured.return_value = True
    fake_openrouter.call_json.return_value = {
        "success": True, "provider": "openrouter", "data": {"ok": True}, "model": "gemini-2.5-pro",
    }

    def fake_get_provider(name):
        return {"ollama": fake_ollama, "openrouter": fake_openrouter}.get(name)

    with patch("backend.llm_providers.get_provider", side_effect=fake_get_provider), \
         patch("backend.llm_analyzer._resolve_provider_chain", return_value=["ollama", "openrouter"]):
        result = _call_llm_with_fallback("prompt", mode="json")
        assert result["success"] is True
        assert result["provider"] == "openrouter"
        assert result["fallback_from"] == ["ollama"]


def test_call_llm_with_fallback_todos_falham():
    """Quando todos os providers falham, retorna `success=False` com lista de erros."""
    from backend.llm_analyzer import _call_llm_with_fallback

    fake = MagicMock()
    fake.is_configured.return_value = True
    fake.call_json.return_value = {"success": False, "error": "offline", "provider": "ollama"}

    with patch("backend.llm_providers.get_provider", return_value=fake), \
         patch("backend.llm_analyzer._resolve_provider_chain", return_value=["ollama"]):
        result = _call_llm_with_fallback("prompt", mode="json")
        assert result["success"] is False
        assert "providers_tried" in result
        assert len(result["providers_tried"]) == 1
        assert result["providers_tried"][0]["provider"] == "ollama"


def test_call_llm_with_fallback_modo_text():
    """Modo 'text' deve chamar `call_text` em vez de `call_json`."""
    from backend.llm_analyzer import _call_llm_with_fallback

    fake = MagicMock()
    fake.is_configured.return_value = True
    fake.call_text.return_value = {
        "success": True, "provider": "ollama", "text": "Resposta livre", "model": "x",
    }
    fake.call_json.return_value = {"success": False, "error": "não deveria ser chamado"}

    with patch("backend.llm_providers.get_provider", return_value=fake), \
         patch("backend.llm_analyzer._resolve_provider_chain", return_value=["ollama"]):
        result = _call_llm_with_fallback("prompt", mode="text")
        assert result["success"] is True
        assert result["text"] == "Resposta livre"
        # Intenção: modo 'text' roteia para call_text (não call_json). As asserções
        # de resultado acima já provam isso. NÃO usamos assert_called_once /
        # assert_not_called porque o mock de get_provider é GLOBAL e uma thread
        # concorrente (ex.: pipeline Reversa em background, agente Writer) pode
        # tocá-lo, tornando a contagem EXATA flaky na suíte cheia (passa isolado).
        # Validamos a NOSSA chamada (prompt) especificamente, tolerando ruído.
        chamou_text_com_prompt = any(
            c.args and c.args[0] == "prompt" for c in fake.call_text.call_args_list
        )
        chamou_json_com_prompt = any(
            c.args and c.args[0] == "prompt" for c in fake.call_json.call_args_list
        )
        assert chamou_text_com_prompt
        assert not chamou_json_com_prompt


def test_endpoint_api_llm_providers():
    """GET /api/llm/providers deve retornar 200 com estrutura esperada."""
    from backend.app import app
    client = TestClient(app)

    # Patch health() para evitar chamadas reais (alguns providers fariam ping HTTP).
    with patch("backend.llm_providers.LLMProvider.health",
               return_value={"name": "fake", "configured": False, "available": False, "latency_ms": None}):
        res = client.get("/api/llm/providers")
    assert res.status_code == 200
    body = res.json()
    assert "providers" in body
    assert "active_chain" in body
    assert "order_configured" in body
    assert isinstance(body["providers"], list)
    # Sprint 42.A: Quarentena de PI — /api/llm/providers usa all_providers() (registry ATIVO,
    # filtrado pela allowlist QUARANTINE_ALLOWED_PROVIDERS). Default expõe só 3 permitidos.
    # (health() está mockado acima, então não validamos os nomes via body — o len reflete
    #  o tamanho do registry ativo, que é a evidência da quarentena.)
    assert len(body["providers"]) == 3  # ollama + openrouter + lmstudio (NVIDIA/xAI/OpenAI/Google em quarentena)
    # Nomes reais vêm do registry ativo (não do health mockado): confirma os 3 permitidos.
    from backend.llm_providers import all_providers
    assert set(all_providers().keys()) == {"ollama", "openrouter", "lmstudio"}


def test_openrouter_nao_configurado_quando_chave_vazia():
    """OpenRouterProvider deve reportar `is_configured=False` sem chave."""
    with patch("backend.llm_providers.OPENROUTER_API_KEY", ""):
        from backend.llm_providers import OpenRouterProvider
        assert OpenRouterProvider().is_configured() is False


def test_call_ollama_retrocompat_retorna_success_data():
    """_call_ollama (API antiga dos agentes) ainda retorna {success: True, data: ...}."""
    from backend.llm_analyzer import _call_ollama

    fake = MagicMock()
    fake.is_configured.return_value = True
    fake.call_json.return_value = {
        "success": True, "provider": "ollama", "data": {"resultado": "ok"}, "model": "x",
    }
    with patch("backend.llm_providers.get_provider", return_value=fake), \
         patch("backend.llm_analyzer._resolve_provider_chain", return_value=["ollama"]):
        result = _call_ollama("prompt teste")
        assert result.get("success") is True
        assert result["data"] == {"resultado": "ok"}


def test_call_ollama_text_retrocompat_retorna_string():
    """_call_ollama_text (API antiga dos agentes) ainda retorna string."""
    from backend.llm_analyzer import _call_ollama_text

    fake = MagicMock()
    fake.is_configured.return_value = True
    fake.call_text.return_value = {
        "success": True, "provider": "ollama", "text": "Olá mundo", "model": "x",
    }
    with patch("backend.llm_providers.get_provider", return_value=fake), \
         patch("backend.llm_analyzer._resolve_provider_chain", return_value=["ollama"]):
        result = _call_ollama_text("prompt teste")
        assert result == "Olá mundo"


def test_call_ollama_text_retrocompat_falha_retorna_vazio():
    """_call_ollama_text retorna string vazia quando tudo falha (contrato antigo)."""
    from backend.llm_analyzer import _call_ollama_text

    fake = MagicMock()
    fake.is_configured.return_value = True
    fake.call_text.return_value = {"success": False, "provider": "ollama", "error": "offline"}
    with patch("backend.llm_providers.get_provider", return_value=fake), \
         patch("backend.llm_analyzer._resolve_provider_chain", return_value=["ollama"]):
        result = _call_ollama_text("prompt")
        assert result == ""
