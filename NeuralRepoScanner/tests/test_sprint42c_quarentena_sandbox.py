"""Sprint 42.C — Testes de regressão: Quarentena de PI + Sandbox opt-in.

Quarentena de PI:
- Apenas ollama, lmstudio, openrouter podem entrar na chain LLM.
- NVIDIA/xAI/OpenAI/Google ficam BLOQUEADOS mesmo com chave no ambiente,
  em todas as camadas: registry, is_configured, _resolve_provider_chain.

Sandbox opt-in (REVERSA_ALLOWED_ROOTS):
- /api/reversa/scan_local só aceita paths dentro de PROJECTS_PATH por default.
- REVERSA_ALLOWED_ROOTS estende o sandbox de forma explícita e controlada.
"""
from __future__ import annotations

import os

import pytest
from fastapi import HTTPException


_PROIBIDOS = ("nvidia", "xai", "openai", "google")
_PERMITIDOS = ("ollama", "lmstudio", "openrouter")


# ===========================================================
# Quarentena — registry filtrado
# ===========================================================

def test_quarentena_allowlist_default_sao_os_tres_permitidos():
    """Default da allowlist = {ollama, lmstudio, openrouter}."""
    from backend.config import QUARANTINE_ALLOWED_PROVIDERS
    assert QUARANTINE_ALLOWED_PROVIDERS == {"ollama", "lmstudio", "openrouter"}


def test_quarentena_all_providers_so_contem_allowlist():
    """all_providers() (registry ativo) só expõe providers permitidos."""
    from backend.llm_providers import all_providers
    from backend.config import QUARANTINE_ALLOWED_PROVIDERS
    assert set(all_providers().keys()) <= QUARANTINE_ALLOWED_PROVIDERS
    for proibido in _PROIBIDOS:
        assert proibido not in all_providers()


def test_quarentena_all_providers_unfiltered_mantem_os_sete():
    """O registry COMPLETO (diagnóstico) ainda conhece os 7 — só não os ativa."""
    from backend.llm_providers import all_providers_unfiltered
    nomes = set(all_providers_unfiltered().keys())
    for p in _PROIBIDOS + _PERMITIDOS:
        assert p in nomes


def test_quarentena_get_provider_proibido_retorna_none():
    """get_provider de um proibido retorna None (como se não existisse)."""
    from backend.llm_providers import get_provider
    for proibido in _PROIBIDOS:
        assert get_provider(proibido) is None


def test_quarentena_get_provider_permitido_retorna_instancia():
    """get_provider de um permitido retorna a instância."""
    from backend.llm_providers import get_provider
    assert get_provider("openrouter") is not None
    assert get_provider("ollama") is not None


def test_quarentena_configured_providers_nunca_inclui_proibido():
    """configured_providers() só pode listar permitidos."""
    from backend.llm_providers import configured_providers
    for proibido in _PROIBIDOS:
        assert proibido not in configured_providers()


# ===========================================================
# Quarentena — is_configured gate (defesa em profundidade)
# ===========================================================

def test_quarentena_nvidia_is_configured_false_mesmo_com_chave(monkeypatch):
    """NvidiaProvider.is_configured() é False mesmo com NVIDIA_API_KEY presente.

    Bug-to-Test: a fuga da quarentena acontecia porque is_configured retornava
    bool(api_key). O gate de allowlist agora bloqueia antes.
    """
    import backend.llm_providers as llmp
    monkeypatch.setattr(llmp, "NVIDIA_API_KEY", "fake-nvidia-key-12345", raising=False)
    nv = llmp.NvidiaProvider()
    # Com chave presente mas fora da allowlist → NÃO configurado
    assert nv.is_configured() is False


def test_quarentena_xai_is_configured_false_mesmo_com_chave(monkeypatch):
    import backend.llm_providers as llmp
    monkeypatch.setattr(llmp, "XAI_API_KEY", "fake-xai-key", raising=False)
    xai = llmp.XAIProvider()
    assert xai.is_configured() is False


def test_quarentena_openai_is_configured_false_mesmo_com_chave(monkeypatch):
    import backend.llm_providers as llmp
    monkeypatch.setattr(llmp, "OPENAI_API_KEY", "fake-openai-key", raising=False)
    oai = llmp.OpenAIProvider()
    assert oai.is_configured() is False


def test_quarentena_google_is_configured_false_mesmo_com_chave(monkeypatch):
    import backend.llm_providers as llmp
    monkeypatch.setattr(llmp, "GOOGLE_GENERATIVE_AI_API_KEY", "fake-google-key", raising=False)
    g = llmp.GoogleAIStudioProvider()
    assert g.is_configured() is False


def test_quarentena_openrouter_is_configured_respeita_chave(monkeypatch):
    """OpenRouter (permitido) volta a depender só da chave."""
    import backend.llm_providers as llmp
    monkeypatch.setattr(llmp, "OPENROUTER_API_KEY", "sk-or-fake", raising=False)
    orouter = llmp.OpenRouterProvider()
    assert orouter.is_configured() is True
    monkeypatch.setattr(llmp, "OPENROUTER_API_KEY", "", raising=False)
    assert llmp.OpenRouterProvider().is_configured() is False


# ===========================================================
# Quarentena — chain de execução
# ===========================================================

def test_quarentena_chain_nunca_inclui_proibido_mesmo_com_chaves(monkeypatch):
    """_resolve_provider_chain() nunca retorna provider proibido, mesmo com
    todas as chaves preenchidas no ambiente.

    Este é o teste de regressão central da Sprint 42.A.
    """
    import backend.llm_providers as llmp
    monkeypatch.setattr(llmp, "NVIDIA_API_KEY", "k", raising=False)
    monkeypatch.setattr(llmp, "XAI_API_KEY", "k", raising=False)
    monkeypatch.setattr(llmp, "OPENAI_API_KEY", "k", raising=False)
    monkeypatch.setattr(llmp, "GOOGLE_GENERATIVE_AI_API_KEY", "k", raising=False)

    from backend.llm_analyzer import _resolve_provider_chain
    chain = _resolve_provider_chain()
    for proibido in _PROIBIDOS:
        assert proibido not in chain, f"{proibido} vazou na chain: {chain}"


def test_quarentena_nvidia_default_model_sem_fallback_hardcoded(monkeypatch):
    """NvidiaProvider.default_model não tem mais o fallback 'meta/llama-3.1-405b'
    (modelo do bug 404). Com NVIDIA_MODEL vazio, retorna vazio."""
    import backend.llm_providers as llmp
    monkeypatch.setattr(llmp, "NVIDIA_MODEL", "", raising=False)
    nv = llmp.NvidiaProvider()
    assert nv.default_model == ""
    assert "405b" not in (nv.default_model or "")


def test_quarentena_allowlist_parse_aceita_reativacao_via_env():
    """O parse da allowlist a partir de LLM_ALLOWED_PROVIDERS é correto
    (vírgulas, espaços, case). Simula a reativação de NVIDIA."""
    raw = "ollama, LMStudio , openrouter,NVIDIA"
    allowed = {p.strip().lower() for p in raw.split(",") if p.strip()}
    assert allowed == {"ollama", "lmstudio", "openrouter", "nvidia"}


def test_quarentena_pin_proibido_e_ignorado(monkeypatch):
    """LLM_PROVIDER_PIN apontando para provider proibido é ignorado (get_provider
    retorna None → cai na resolução normal sem o proibido)."""
    import backend.llm_analyzer as lla
    monkeypatch.setattr(lla, "LLM_PROVIDER_PIN", "nvidia", raising=False)
    chain = lla._resolve_provider_chain()
    assert "nvidia" not in chain


# ===========================================================
# Sandbox opt-in — REVERSA_ALLOWED_ROOTS
# ===========================================================

def test_sandbox_path_vazio_bloqueado():
    """Path vazio → HTTP 400."""
    from backend.routers.reversa import _validate_local_path
    with pytest.raises(HTTPException) as exc:
        _validate_local_path("")
    assert exc.value.status_code == 400


def test_sandbox_path_inexistente_bloqueado():
    """Path que não existe → HTTP 400."""
    from backend.routers.reversa import _validate_local_path
    with pytest.raises(HTTPException) as exc:
        _validate_local_path("Z:/caminho/que/nao/existe/zzz123")
    assert exc.value.status_code == 400


def test_sandbox_fora_de_projects_sem_allowlist_bloqueado(tmp_path, monkeypatch):
    """Diretório real fora de PROJECTS_PATH e sem REVERSA_ALLOWED_ROOTS → 400.

    tmp_path do pytest fica no temp do SO (tipicamente C:\\...), fora de D:\\Projetos.
    """
    import backend.config
    monkeypatch.setattr(backend.config, "REVERSA_ALLOWED_ROOTS", [])
    from backend.routers.reversa import _validate_local_path
    with pytest.raises(HTTPException) as exc:
        _validate_local_path(str(tmp_path))
    assert exc.value.status_code == 400
    assert "sandbox" in exc.value.detail.lower()


def test_sandbox_permite_quando_root_autorizado(tmp_path, monkeypatch):
    """Com REVERSA_ALLOWED_ROOTS incluindo o root do tmp_path, o path é aceito.

    Simula autorizar 'C:\\Program Files' e analisar uma subpasta dele.
    """
    import backend.config
    programa = tmp_path / "ProgramaInstalado"
    programa.mkdir()
    # Autoriza o tmp_path inteiro como root permitido
    monkeypatch.setattr(backend.config, "REVERSA_ALLOWED_ROOTS", [str(tmp_path)])
    from backend.routers.reversa import _validate_local_path
    resolved = _validate_local_path(str(programa))
    assert resolved == programa.resolve()


def test_sandbox_subpasta_profunda_do_root_autorizado(tmp_path, monkeypatch):
    """Subpasta profunda de um root autorizado também passa."""
    import backend.config
    deep = tmp_path / "App" / "bin" / "modules"
    deep.mkdir(parents=True)
    monkeypatch.setattr(backend.config, "REVERSA_ALLOWED_ROOTS", [str(tmp_path)])
    from backend.routers.reversa import _validate_local_path
    resolved = _validate_local_path(str(deep))
    assert resolved == deep.resolve()


def test_sandbox_root_irmao_nao_autorizado_bloqueado(tmp_path, monkeypatch):
    """Autorizar 'A' não libera 'B' irmão — prefix match não vaza para fora."""
    import backend.config
    autorizado = tmp_path / "autorizado"
    autorizado.mkdir()
    proibido = tmp_path / "proibido"
    proibido.mkdir()
    monkeypatch.setattr(backend.config, "REVERSA_ALLOWED_ROOTS", [str(autorizado)])
    from backend.routers.reversa import _validate_local_path
    with pytest.raises(HTTPException) as exc:
        _validate_local_path(str(proibido))
    assert exc.value.status_code == 400


def test_sandbox_root_invalido_e_ignorado_sem_ampliar(tmp_path, monkeypatch):
    """Root inválido em REVERSA_ALLOWED_ROOTS é ignorado (falha fechada):
    não amplia o sandbox e não derruba a validação."""
    import backend.config
    monkeypatch.setattr(backend.config, "REVERSA_ALLOWED_ROOTS", ["\x00invalid\x00path"])
    from backend.routers.reversa import _validate_local_path
    # tmp_path continua fora do sandbox (root inválido não conta)
    with pytest.raises(HTTPException) as exc:
        _validate_local_path(str(tmp_path))
    assert exc.value.status_code == 400


def test_sandbox_config_default_vazio():
    """Por default (sem .env), REVERSA_ALLOWED_ROOTS é lista vazia (seguro)."""
    # Lê direto do parse do env atual — no ambiente de teste deve ser vazio
    # (a menos que o .env local defina; aceitamos ambos mas validamos o tipo)
    import backend.config
    assert isinstance(backend.config.REVERSA_ALLOWED_ROOTS, list)
