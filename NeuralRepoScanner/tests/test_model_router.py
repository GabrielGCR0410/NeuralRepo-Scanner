"""TDD — Roteamento de modelo por agente (Sprint 48).

Define o CONTRATO de `backend.model_router` ANTES da implementação. Enquanto o
módulo não existe, os imports DENTRO dos testes falham e a coleta não quebra.

Regra de ouro testada: sem env de tier setado, TODO agente resolve para
`MODELO_REVERSA` (regressão zero — comportamento idêntico ao pré-Sprint 48).

Air-gapped: sem rede; só monkeypatch de env e de `backend.config.MODELO_REVERSA`.
"""
from __future__ import annotations

import importlib

import pytest


@pytest.fixture
def router(monkeypatch):
    """Importa o model_router fresco e neutraliza os tiers por env.

    Limpa as 3 vars de tier para que o default (= MODELO_REVERSA) valha, a menos
    que um teste as sete explicitamente. Fixa MODELO_REVERSA num valor conhecido.
    """
    import backend.config as cfg
    monkeypatch.setattr(cfg, "MODELO_REVERSA", "base-reversa:32b", raising=False)
    for var in ("MODELO_REVERSA_FAST", "MODELO_REVERSA_REVIEW", "MODELO_REVERSA_VISION"):
        monkeypatch.delenv(var, raising=False)
    import backend.model_router as mr
    importlib.reload(mr)
    return mr


# Agentes por tier esperado (nomes = os que o orquestrador passa em _executar_fase).
_FAST = ("scout", "explorer", "tracer", "chronicler", "design_system", "clarify")
_SYNTHESIS = ("archaeologist", "detective", "extract_soul", "architect",
              "writer", "privacy_audit", "data_master")
_REVIEW = ("reviewer", "reconstructor", "security_audit")
_VISION = ("visor",)


def test_sem_env_tudo_cai_em_reversa(router):
    """Regressão zero: sem tiers setados, todo agente == MODELO_REVERSA."""
    todos = _FAST + _SYNTHESIS + _REVIEW + _VISION
    for nome in todos:
        assert router.modelo_para_agente(nome) == "base-reversa:32b", nome


def test_fast_tier_roteia_mecanicos(router, monkeypatch):
    monkeypatch.setenv("MODELO_REVERSA_FAST", "rapido:8b")
    for nome in _FAST:
        assert router.modelo_para_agente(nome) == "rapido:8b", nome
    # síntese e revisão NÃO são afetadas pelo FAST
    for nome in _SYNTHESIS + _REVIEW:
        assert router.modelo_para_agente(nome) == "base-reversa:32b", nome


def test_review_tier_roteia_revisores(router, monkeypatch):
    monkeypatch.setenv("MODELO_REVERSA_REVIEW", "raciocinio:32b")
    for nome in _REVIEW:
        assert router.modelo_para_agente(nome) == "raciocinio:32b", nome
    # síntese intacta
    assert router.modelo_para_agente("writer") == "base-reversa:32b"


def test_vision_tier_roteia_visor(router, monkeypatch):
    monkeypatch.setenv("MODELO_REVERSA_VISION", "visao-vl:30b")
    assert router.modelo_para_agente("visor") == "visao-vl:30b"
    # outros não viram visão
    assert router.modelo_para_agente("scout") == "base-reversa:32b"


def test_agente_desconhecido_cai_em_synthesis(router, monkeypatch):
    """Fase não mapeada → SYNTHESIS (conservador, nunca o tier rápido)."""
    monkeypatch.setenv("MODELO_REVERSA_FAST", "rapido:8b")
    assert router.modelo_para_agente("fase_nova_inexistente") == "base-reversa:32b"


def test_synthesis_acompanha_reversa_em_runtime(router, monkeypatch):
    """O tier SYNTHESIS lê config.MODELO_REVERSA em tempo de chamada (lazy),
    então mudar MODELO_REVERSA reflete sem reimportar."""
    import backend.config as cfg
    monkeypatch.setattr(cfg, "MODELO_REVERSA", "outro-coder:30b", raising=False)
    assert router.modelo_para_agente("writer") == "outro-coder:30b"


def test_shim_aplica_override_quando_contextvar_setada(router, monkeypatch):
    """Com `_modelo_fase_atual` setada, o shim _helpers._call_ollama_text força o
    `model=` para o override, vencendo o que o agente passou."""
    import backend.reversa_agents as ra
    capturado = {}

    def _fake_call(*args, **kwargs):
        capturado["model"] = kwargs.get("model")
        return "ok"

    monkeypatch.setattr(ra, "_call_ollama_text", _fake_call, raising=False)
    monkeypatch.setattr(ra, "_call_ollama", _fake_call, raising=False)

    from backend.agents import _helpers
    token = router._modelo_fase_atual.set("override:99b")
    try:
        _helpers._call_ollama_text("prompt", model="modelo-do-agente", num_predict=10)
        assert capturado["model"] == "override:99b"
        _helpers._call_ollama("prompt", model="modelo-do-agente", num_predict=10)
        assert capturado["model"] == "override:99b"
    finally:
        router._modelo_fase_atual.reset(token)


def test_shim_preserva_model_sem_override(router, monkeypatch):
    """Sem contextvar (None), o shim repassa o `model=` do agente intacto."""
    import backend.reversa_agents as ra
    capturado = {}

    def _fake_call(*args, **kwargs):
        capturado["model"] = kwargs.get("model")
        return "ok"

    monkeypatch.setattr(ra, "_call_ollama_text", _fake_call, raising=False)
    from backend.agents import _helpers
    # garante que não há override ativo
    assert router._modelo_fase_atual.get() is None
    _helpers._call_ollama_text("prompt", model="modelo-do-agente", num_predict=10)
    assert capturado["model"] == "modelo-do-agente"


def test_integracao_fase_review_chega_no_shim(router, monkeypatch):
    """Caminho completo: simula o que `_executar_fase_core` faz para a fase
    'reviewer' (set(modelo_para_agente('reviewer'))) e prova que a chamada LLM do
    agente sai com o modelo do tier REVIEW — sem rodar o pipeline inteiro."""
    monkeypatch.setenv("MODELO_REVERSA_REVIEW", "r1-raciocinio:32b")
    import backend.reversa_agents as ra
    capturado = {}

    def _fake_call(*args, **kwargs):
        capturado["model"] = kwargs.get("model")
        return "ok"

    monkeypatch.setattr(ra, "_call_ollama_text", _fake_call, raising=False)

    from backend.agents import _helpers
    token = router._modelo_fase_atual.set(router.modelo_para_agente("reviewer"))
    try:
        # o agente passa o seu default; o override da fase deve vencer
        _helpers._call_ollama_text("prompt", model="default-do-agente", num_predict=5)
    finally:
        router._modelo_fase_atual.reset(token)
    assert capturado["model"] == "r1-raciocinio:32b"
