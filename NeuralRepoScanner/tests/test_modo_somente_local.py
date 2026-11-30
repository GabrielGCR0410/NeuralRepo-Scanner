"""Modo somente local (LLM_LOCAL_ONLY), exigência da proposta Edge AI.

Com o modo ligado, que é o padrão, nenhum provedor de nuvem entra na cadeia,
mesmo com chave preenchida, nome na allowlist, PIN ou force_provider. A suíte
roda com o modo desligado (hermetic_test_env), então os testes de padrão sobem
um processo Python novo, sem a variável, para ler o config como o usuário lê.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

RAIZ_APP = Path(__file__).resolve().parents[1]


def _rodar_com_env(extra: dict, remover=("LLM_LOCAL_ONLY",)) -> dict:
    """Importa o backend num processo novo e devolve o estado da cadeia."""
    env = os.environ.copy()  # mantém banco, artefatos e hosts do ambiente hermético
    for chave in remover:
        env.pop(chave, None)
    env.update(extra)
    codigo = (
        "import json\n"
        "from backend import config\n"
        "from backend.llm_providers import all_providers, get_provider\n"
        "from backend.llm_analyzer import _resolve_provider_chain\n"
        "op = get_provider('openrouter')\n"
        "print(json.dumps({\n"
        "  'local_only': config.LLM_LOCAL_ONLY,\n"
        "  'permitidos': sorted(config.QUARANTINE_ALLOWED_PROVIDERS),\n"
        "  'registro': sorted(all_providers()),\n"
        "  'cadeia': _resolve_provider_chain(),\n"
        "  'openrouter_configurado': bool(op and op.is_configured()),\n"
        "}))\n"
    )
    proc = subprocess.run([sys.executable, "-c", codigo], cwd=RAIZ_APP, env=env,
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr[-2000:]
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_allowlist_efetiva():
    from backend.config import LOCAL_PROVIDERS, provedores_permitidos

    declarados = {"ollama", "lmstudio", "openrouter", "nvidia"}
    assert provedores_permitidos(declarados, True) == {"ollama", "lmstudio"}
    assert provedores_permitidos(declarados, False) == declarados
    assert provedores_permitidos({"openrouter"}, True) == set()
    assert LOCAL_PROVIDERS == {"ollama", "lmstudio"}


def test_padrao_e_somente_local_mesmo_com_chave_de_nuvem():
    estado = _rodar_com_env({
        "OPENROUTER_API_KEY": "sk-or-chave-de-teste",  # pragma: allowlist secret
        "LLM_ALLOWED_PROVIDERS": "ollama,lmstudio,openrouter",
        "LLM_PROVIDER_ORDER": "openrouter,ollama,lmstudio",
    })
    assert estado["local_only"] is True
    assert estado["permitidos"] == ["lmstudio", "ollama"]
    assert "openrouter" not in estado["registro"]
    assert "openrouter" not in estado["cadeia"] and "ollama" in estado["cadeia"]
    assert estado["openrouter_configurado"] is False


def test_pin_em_provedor_de_nuvem_e_ignorado_no_modo_local():
    estado = _rodar_com_env({
        "OPENROUTER_API_KEY": "sk-or-chave-de-teste",  # pragma: allowlist secret
        "LLM_PROVIDER_PIN": "openrouter",
    })
    assert "openrouter" not in estado["cadeia"] and "ollama" in estado["cadeia"]


def test_nuvem_so_entra_com_opt_in_explicito():
    estado = _rodar_com_env({
        "LLM_LOCAL_ONLY": "false",
        "OPENROUTER_API_KEY": "sk-or-chave-de-teste",  # pragma: allowlist secret
        "LLM_ALLOWED_PROVIDERS": "ollama,lmstudio,openrouter",
        "LLM_PROVIDER_ORDER": "openrouter,ollama,lmstudio",
    }, remover=())
    assert estado["local_only"] is False
    assert estado["cadeia"][0] == "openrouter"


def test_advisor_nao_recomenda_nuvem_nem_usa_rede_no_modo_local(monkeypatch):
    from backend import config, openrouter_catalog, size_advisor

    def _proibido(*a, **k):
        raise AssertionError("consultou o catálogo on-line no modo somente local")

    monkeypatch.setattr(config, "LLM_LOCAL_ONLY", True)
    monkeypatch.setattr(openrouter_catalog, "rank_models_for_task", _proibido)
    grande = size_advisor.AdvisorMetrics(total_files=5000, total_size_mb=500.0,
                                         languages=["Python"], max_depth=12, avg_depth=9.0)
    res = size_advisor._decide(grande)
    assert res.recommend_cloud is False
    assert res.suggested_models == []
    assert any("LLM_LOCAL_ONLY" in r for r in res.reasons)
    assert len(res.reasons) > 1  # os motivos de tamanho continuam visíveis


def test_advisor_fora_do_modo_local_continua_recomendando_nuvem(monkeypatch):
    from backend import config, openrouter_catalog, size_advisor

    monkeypatch.setattr(config, "LLM_LOCAL_ONLY", False)
    monkeypatch.setattr(openrouter_catalog, "rank_models_for_task",
                        lambda *a, **k: {"models": [], "usd_brl": 5.0, "fx_source": "teste"})
    grande = size_advisor.AdvisorMetrics(total_files=5000, total_size_mb=500.0)
    assert size_advisor._decide(grande).recommend_cloud is True


def test_diagnostico_informa_o_modo(monkeypatch):
    from fastapi.testclient import TestClient

    from backend import llm_providers
    from backend.app import app

    monkeypatch.setattr(llm_providers, "all_providers", lambda: {})
    corpo = TestClient(app).get("/api/llm/providers").json()
    assert "local_only" in corpo and "allowed_providers" in corpo
