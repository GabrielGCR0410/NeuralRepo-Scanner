"""Etapa 4 (runners) — leitura tolerante das variáveis de ambiente em `backend/config.py`.

Achados:
- data-routers#7: número vazio ou mal formatado no .env ('OLLAMA_GEN_DEADLINE_S=',
  'COTACAO_USD_BRL=5,40', '240.5', '32k', '25MB') derrubava o import de backend.app
  com um ValueError sem o nome da variável — o servidor nem subia.
- data-routers#20: AUTO_REVERSA, USE_GITHUB, STARTUP_SCAN_ENABLED e
  LLM_WARMUP_ON_STARTUP só aceitavam o texto exato 'true' ('1', 'yes', 'on' viravam
  False em silêncio — USE_GITHUB=1 DESLIGAVA a busca no GitHub), enquanto
  ADMIN_ALLOW_REMOTE aceitava 1/true/yes/on.

Os valores de módulo são lidos num subprocesso (import limpo, NEURALREPO_SKIP_DOTENV
herdado do ambiente hermético da suíte), para não recarregar o config da sessão.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

V1 = Path(__file__).resolve().parent.parent

_NUMERICAS = ("OLLAMA_NUM_CTX", "OLLAMA_READ_TIMEOUT_S", "OLLAMA_GEN_DEADLINE_S",
              "REPO_ANALYSIS_TIMEOUT_S", "REVERSA_PIPELINE_TIMEOUT_S", "MAX_UPLOAD_BYTES",
              "COTACAO_USD_BRL")
_FLAGS = ("AUTO_REVERSA", "USE_GITHUB", "STARTUP_SCAN_ENABLED", "LLM_WARMUP_ON_STARTUP",
          "ADMIN_ALLOW_REMOTE")


def _ler_no_subprocesso(env_extra: dict, codigo: str) -> dict:
    env = dict(os.environ)
    env["NEURALREPO_SKIP_DOTENV"] = "1"
    for chave in _NUMERICAS + _FLAGS + ("MAX_ANALYZE_FILE_BYTES",):
        env.pop(chave, None)
    env.update(env_extra)
    r = subprocess.run([sys.executable, "-c", codigo], cwd=str(V1), env=env,
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    assert r.returncode == 0, f"import falhou com {env_extra}:\n{r.stderr[-2000:]}"
    return json.loads(r.stdout.strip().splitlines()[-1])


_LER_CONFIG = (
    "import json, backend.config as c; "
    "print(json.dumps({k: getattr(c, k) for k in " + repr(_NUMERICAS + _FLAGS) + "}))"
)


# ---------------------------------------------------------------------------
# data-routers#7 — números malformados caem no padrão (com aviso)
# ---------------------------------------------------------------------------

_PADROES = {
    "OLLAMA_NUM_CTX": 32768, "OLLAMA_READ_TIMEOUT_S": 240, "OLLAMA_GEN_DEADLINE_S": 600,
    "REPO_ANALYSIS_TIMEOUT_S": 600, "REVERSA_PIPELINE_TIMEOUT_S": 3600,
    "MAX_UPLOAD_BYTES": 600 * 1024 * 1024, "COTACAO_USD_BRL": 5.40,
}


@pytest.mark.parametrize("valor", ["", "32k", "240.5", "25MB", "abc"])
def test_numero_malformado_no_env_cai_no_padrao(valor):
    lidos = _ler_no_subprocesso({k: valor for k in _NUMERICAS}, _LER_CONFIG)
    for chave, padrao in _PADROES.items():
        if chave == "COTACAO_USD_BRL" and valor == "240.5":
            continue  # decimal válido para a cotação (float)
        assert lidos[chave] == padrao, (chave, valor, lidos[chave])


def test_numeros_validos_continuam_valendo():
    lidos = _ler_no_subprocesso({
        "OLLAMA_NUM_CTX": "16384", "OLLAMA_READ_TIMEOUT_S": " 90 ", "OLLAMA_GEN_DEADLINE_S": "1200",
        "REPO_ANALYSIS_TIMEOUT_S": "300", "REVERSA_PIPELINE_TIMEOUT_S": "7200",
        "MAX_UPLOAD_BYTES": "1048576", "COTACAO_USD_BRL": "5.12",
    }, _LER_CONFIG)
    assert (lidos["OLLAMA_NUM_CTX"], lidos["OLLAMA_READ_TIMEOUT_S"], lidos["OLLAMA_GEN_DEADLINE_S"]) == (16384, 90, 1200)
    assert (lidos["REPO_ANALYSIS_TIMEOUT_S"], lidos["REVERSA_PIPELINE_TIMEOUT_S"]) == (300, 7200)
    assert lidos["MAX_UPLOAD_BYTES"] == 1048576
    assert lidos["COTACAO_USD_BRL"] == pytest.approx(5.12)


def test_cotacao_com_virgula_decimal_pt_br():
    lidos = _ler_no_subprocesso({"COTACAO_USD_BRL": "5,40"}, _LER_CONFIG)
    assert lidos["COTACAO_USD_BRL"] == pytest.approx(5.40)


@pytest.mark.parametrize("valor", ["", "25MB", "1.5"])
def test_max_analyze_file_bytes_malformado_nao_derruba_o_router(valor):
    lido = _ler_no_subprocesso(
        {"MAX_ANALYZE_FILE_BYTES": valor},
        "import json, backend.routers.analyze as a; print(json.dumps(a._MAX_ANALYZE_FILE_BYTES))")
    assert lido == 25 * 1024 * 1024


def test_float_env_avisa_com_o_nome_da_variavel(monkeypatch, caplog):
    import backend.config as cfg
    monkeypatch.setenv("COTACAO_TESTE_ETAPA4", "cinco")
    with caplog.at_level("WARNING", logger="backend.config"):
        assert cfg._float_env("COTACAO_TESTE_ETAPA4", 5.4) == 5.4
    assert "COTACAO_TESTE_ETAPA4" in caplog.text


# ---------------------------------------------------------------------------
# data-routers#20 — flags booleanas com a mesma leitura
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("valor", ["true", " TRUE ", "1", "yes", "on", "Sim"])
def test_flags_aceitam_as_formas_verdadeiras(valor):
    # ADMIN_ALLOW_REMOTE ligado exige um ADMIN_TOKEN forte, ou o import levanta
    # ConfiguracaoInsegura (coberto em test_auditoria_correcoes.py). O token aqui
    # só deixa o import seguir para conferirmos a leitura das flags.
    env = {k: valor for k in _FLAGS}
    env["ADMIN_TOKEN"] = "token-forte-de-teste-etapa4-0123456789"
    lidos = _ler_no_subprocesso(env, _LER_CONFIG)
    assert {k: lidos[k] for k in _FLAGS} == {k: True for k in _FLAGS}


@pytest.mark.parametrize("valor", ["false", "0", "no", "off", "Não"])
def test_flags_aceitam_as_formas_falsas(valor):
    lidos = _ler_no_subprocesso({k: valor for k in _FLAGS}, _LER_CONFIG)
    assert {k: lidos[k] for k in _FLAGS} == {k: False for k in _FLAGS}


def test_flags_padrao_e_valor_irreconhecivel_mantem_o_padrao():
    padroes = {"AUTO_REVERSA": False, "USE_GITHUB": True, "STARTUP_SCAN_ENABLED": False,
               "LLM_WARMUP_ON_STARTUP": True, "ADMIN_ALLOW_REMOTE": False}
    assert {k: v for k, v in _ler_no_subprocesso({}, _LER_CONFIG).items() if k in _FLAGS} == padroes
    lidos = _ler_no_subprocesso({k: "talvez" for k in _FLAGS}, _LER_CONFIG)
    assert {k: lidos[k] for k in _FLAGS} == padroes


def test_bool_env_avisa_valor_irreconhecivel(monkeypatch, caplog):
    import backend.config as cfg
    monkeypatch.setenv("FLAG_TESTE_ETAPA4", "talvez")
    with caplog.at_level("WARNING", logger="backend.config"):
        assert cfg._bool_env("FLAG_TESTE_ETAPA4", True) is True
    assert "FLAG_TESTE_ETAPA4" in caplog.text
