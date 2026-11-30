"""Bug-to-Test do NVIDIA HTTP 404 (Sprint 36).

Histórico:
  - Sprint 36 configurou `NVIDIA_MODEL=meta/llama-3.1-405b-instruct` como
    default. Esse modelo NÃO existe na maioria das contas tier free do NVIDIA
    NIM, e a chamada `POST /v1/chat/completions` retorna `404 page not found`
    em vez de erro estruturado JSON.

  - Validamos ao vivo (20/05/2026) que `meta/llama-3.3-70b-instruct` está
    disponível para o tier free, responde em ~0.8s, e é mais leve que o 405B.

  - Bug-to-Test: bug não pode ser corrigido direto.
    Primeiro o teste que reproduz a falha; só depois o fix.

Padrão AAA + nomenclatura comportamental (5a.1, 5a.2):
  - Arrange: cliente HTTP mockado simulando o 404 ou modelo válido
  - Act: chama `NvidiaProvider.call_text(...)`
  - Assert: comportamento esperado dado o modelo configurado
"""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest


# ---------------------------------------------------------------------
# Red: reproduz o bug — modelo descontinuado retorna 404, provider falha
# ---------------------------------------------------------------------

def test_dado_modelo_inexistente_quando_call_text_entao_provider_falha_com_404():
    """Reproduz exatamente o bug observado em prod (20/05/2026):

    O default `meta/llama-3.1-405b-instruct` não existe na conta tier free.
    A API NIM responde 404 e o provider deve devolver `success=False` com
    mensagem que cita o status, não crashar nem ser silencioso.
    """
    import backend.llm_providers as llmp
    from backend.llm_providers import NvidiaProvider

    # Arrange
    fake_404 = MagicMock()
    fake_404.status_code = 404
    fake_404.text = "404 page not found"

    # Act + Assert
    # Sprint 42.A: Quarentena de PI — nvidia saiu da allowlist default, então
    # is_configured() bloquearia o _post antes do HTTP. Para exercitar o
    # COMPORTAMENTO INTERNO da classe (tratamento do 404), liberamos nvidia na
    # allowlist via patch; a classe NvidiaProvider continua existindo.
    with patch.object(llmp, "QUARANTINE_ALLOWED_PROVIDERS", {"nvidia"}), \
         patch.object(llmp, "NVIDIA_API_KEY", "nvapi-fake-key"), \
         patch.object(llmp, "NVIDIA_MODEL", "meta/llama-3.1-405b-instruct"), \
         patch("backend.llm_providers.requests.post", return_value=fake_404):
        resp = NvidiaProvider().call_text("ping", num_predict=5)

    assert resp["success"] is False
    assert "404" in resp["error"]
    assert resp["provider"] == "nvidia"


def test_dado_default_model_405b_quando_resolvido_entao_eh_modelo_descontinuado():
    """O default ORIGINAL (causa do bug) era `meta/llama-3.1-405b-instruct`.

    Este teste fixa em pedra a constatação: aquela string específica é a
    fonte do 404. Se algum dia esse string voltar como default, o teste
    vermelhinho lembra do incidente.
    """
    # Arrange + Act + Assert (Antipadrão a ser evitado)
    MODELO_DESCONTINUADO = "meta/llama-3.1-405b-instruct"

    from backend import config
    assert config.NVIDIA_MODEL != MODELO_DESCONTINUADO, (
        f"Regressão: voltou ao modelo descontinuado {MODELO_DESCONTINUADO}. "
        f"Use meta/llama-3.3-70b-instruct ou outro disponível na conta."
    )


# ---------------------------------------------------------------------
# Green: fix esperado — default novo + 404 tratado como circuit-fatal opcional
# ---------------------------------------------------------------------

def test_dado_default_llama_33_70b_quando_call_text_entao_retorna_sucesso():
    """O novo default `meta/llama-3.3-70b-instruct` deve responder 200.

    Validado ao vivo em 20/05/2026: 0.8s, devolve choices[0].message.content.
    """
    import backend.llm_providers as llmp
    from backend.llm_providers import NvidiaProvider

    # Arrange — resposta 200 OpenAI-compatible
    fake_200 = MagicMock()
    fake_200.status_code = 200
    fake_200.json.return_value = {
        "choices": [{"message": {"content": "42"}}],
    }

    captured: dict = {}

    def fake_post(url, headers=None, json=None, **_):
        captured["url"] = url
        captured["model"] = json["model"]
        return fake_200

    # Act
    # Sprint 42.A: Quarentena de PI — libera nvidia na allowlist para exercitar
    # o caminho de sucesso 200 da classe (fora da allowlist o _post abortaria
    # em is_configured() antes do HTTP).
    with patch.object(llmp, "QUARANTINE_ALLOWED_PROVIDERS", {"nvidia"}), \
         patch.object(llmp, "NVIDIA_API_KEY", "nvapi-fake-key"), \
         patch.object(llmp, "NVIDIA_MODEL", "meta/llama-3.3-70b-instruct"), \
         patch("backend.llm_providers.requests.post", side_effect=fake_post):
        resp = NvidiaProvider().call_text("Responda 42.", num_predict=5)

    # Assert
    assert resp["success"] is True
    assert resp["text"] == "42"
    assert captured["model"] == "meta/llama-3.3-70b-instruct"
    assert "integrate.api.nvidia.com" in captured["url"]


def test_dado_404_seguidos_quando_threshold_atingido_entao_circuit_abre():
    """404 do NVIDIA também é fatal pro circuit-breaker (Sprint 31).

    Diferente de 401/402/403/429, 404 indica modelo descontinuado/inexistente.
    Pelo gemini 9d (Disjuntor Cognitivo: 2 falhas no mesmo teste = pare),
    abrimos o circuito em 2 ocorrências e pulamos próximas chamadas sem
    HTTP request — evita gastar latência repetida em modelo errado.
    """
    import backend.llm_providers as llmp
    from backend.llm_providers import NvidiaProvider

    # Arrange
    fake_404 = MagicMock()
    fake_404.status_code = 404
    fake_404.text = "404 page not found"

    # Act
    # Sprint 42.A: Quarentena de PI — libera nvidia na allowlist para que o
    # _post efetivamente bata no HTTP 404 e o circuit-breaker (comportamento
    # interno da classe) registre as falhas. Sem isso, is_configured() abortaria
    # antes e o breaker nunca contaria.
    with patch.object(llmp, "QUARANTINE_ALLOWED_PROVIDERS", {"nvidia"}), \
         patch.object(llmp, "NVIDIA_API_KEY", "nvapi-fake-key"), \
         patch("backend.llm_providers.requests.post", return_value=fake_404):
        prov = NvidiaProvider()
        prov.call_text("a", num_predict=5)
        assert prov.circuit_state()["is_open"] is False  # 1 falha
        prov.call_text("a", num_predict=5)               # 2ª falha
        # Assert
        assert prov.circuit_state()["is_open"] is True


def test_dado_envio_payload_nvidia_quando_chamada_entao_sem_param_keep_alive():
    """`keep_alive` é parâmetro do Ollama, não da API OpenAI-compatible.

    Bug paralelo descoberto na investigação: o `OllamaProvider` adiciona
    `keep_alive` ao payload (Sprint 28); se essa flag escapasse para o
    NvidiaProvider, o NVIDIA NIM poderia rejeitar como bad request.
    Confirmamos que NvidiaProvider herda `_OpenAICompatibleProvider._post`
    que NÃO injeta keep_alive — este teste blinda contra regressão.
    """
    import backend.llm_providers as llmp
    from backend.llm_providers import NvidiaProvider

    captured: dict = {}

    def fake_post(url, headers=None, json=None, **_):
        captured["payload"] = json
        m = MagicMock()
        m.status_code = 200
        m.json.return_value = {"choices": [{"message": {"content": "ok"}}]}
        return m

    # Sprint 42.A: Quarentena de PI — libera nvidia na allowlist para que o
    # _post monte e envie o payload (comportamento interno herdado de
    # _OpenAICompatibleProvider); fora da allowlist nem haveria chamada.
    with patch.object(llmp, "QUARANTINE_ALLOWED_PROVIDERS", {"nvidia"}), \
         patch.object(llmp, "NVIDIA_API_KEY", "nvapi-fake-key"), \
         patch("backend.llm_providers.requests.post", side_effect=fake_post):
        NvidiaProvider().call_text("hi", num_predict=5)

    assert "keep_alive" not in captured["payload"], (
        "Regressão: keep_alive vazou para o payload NVIDIA. "
        "keep_alive é exclusivo do Ollama."
    )
