"""Etapa 4 (validator_sistema, lote testes_infra) — regressão do cenário BDD
`features/analise_repositorio.feature` › "URL inválida é rejeitada".

- tests-infra#10: o passo final "não dispara task em background" era VÁCUO
  (`assert isinstance(body, dict) or status == 422` — sempre verdadeiro para um JSON 200):
  o cenário passaria mesmo se a URL inválida virasse uma análise concluída. (A outra metade
  do achado — o behave gravando a task no repos.db de produção — foi resolvida na etapa 1
  pelo `hermetic_test_env` no `features/environment.py`; conferida aqui também.)

O cenário é executado pelos PRÓPRIOS passos do behave (casados pelo registro do behave a
partir do texto do .feature), contra o app real e contra um app "quebrado" — um cenário
que não reprova o sistema quebrado não testa nada.
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

_V1 = Path(__file__).resolve().parents[1]
_FEATURE = _V1 / "features" / "analise_repositorio.feature"
_STEPS = _V1 / "features" / "steps" / "analise_steps.py"
_TITULO = "URL inválida é rejeitada"


def _registro_de_passos():
    """Registro global do behave com os passos de analise_steps.py (carregados 1x)."""
    from behave.step_registry import registry
    nome = "_etapa4_bdd_analise_steps"
    if nome not in sys.modules:
        spec = importlib.util.spec_from_file_location(nome, _STEPS)
        modulo = importlib.util.module_from_spec(spec)
        sys.modules[nome] = modulo
        spec.loader.exec_module(modulo)
    return registry


def _rodar_cenario(client) -> None:
    """Executa Contexto + cenário, passo a passo, como o behave faria."""
    from behave.parser import parse_file
    registro = _registro_de_passos()
    feature = parse_file(str(_FEATURE))
    cenario = next(s for s in feature.scenarios if s.name == _TITULO)
    contexto = SimpleNamespace(client=client)
    for passo in list(feature.background.steps) + list(cenario.steps):
        casado = registro.find_match(passo)
        assert casado is not None, f"passo sem implementação: {passo.keyword} {passo.name}"
        args = [a.value for a in casado.arguments if a.name is None]
        kwargs = {a.name: a.value for a in casado.arguments if a.name is not None}
        casado.func(contexto, *args, **kwargs)


@pytest.fixture
def client():
    from backend.app import app
    return TestClient(app)


def test_cenario_passa_contra_o_sistema_real(client):
    """Hoje a URL inválida é recusada pelo runner (task em 'error', nada gravado)."""
    _rodar_cenario(client)


def test_cenario_reprova_se_a_url_invalida_virar_analise(monkeypatch, client):
    """Gatilho do achado: com um runner que ACEITA e conclui a análise da URL inválida,
    o cenário tem de falhar. Antes passava (checagem vácua)."""
    import backend.app as app_mod
    from backend.state import active_tasks

    def _runner_quebrado(task_id, url, with_reversa=False):
        active_tasks[task_id] = {**active_tasks.get(task_id, {}), "status": "completed",
                                 "progress": 100, "message": "Análise concluída",
                                 "result": {"url": url}, "error": None}
    monkeypatch.setattr(app_mod, "analyze_task_runner", _runner_quebrado)

    with pytest.raises(AssertionError):
        _rodar_cenario(client)


def test_nenhum_passo_do_cenario_e_vacuo():
    """O texto do passo final não pode prometer algo que ele não confere: o antigo
    "não dispara task em background" passava com a task disparada."""
    texto = _FEATURE.read_text(encoding="utf-8")
    assert "não dispara task em background" not in texto
    fonte = _STEPS.read_text(encoding="utf-8")
    assert "assert isinstance(body, dict) or" not in fonte


def test_behave_nao_usa_o_banco_de_producao(tmp_path):
    """Metade do achado resolvida na etapa 1: o environment.py do behave ativa o ambiente
    hermético ANTES de importar o backend — o engine aponta para um banco temporário,
    nunca para <v1>/repos.db. Roda num processo limpo (sem o hermético do pytest)."""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("NEURALREPO_") and k not in ("REVERSA_SDD_BASE",
                                                            "REVERSA_WORKSPACE_BASE",
                                                            "PROJECTS_PATH",
                                                            "LLM_CALLS_LOG_PATH")}
    codigo = ("import runpy, sys; sys.path.insert(0, '.'); "
              "runpy.run_path('features/environment.py'); "
              "import backend.database as d; print('DB=' + str(d.DB_PATH))")
    r = subprocess.run([sys.executable, "-c", codigo], cwd=str(_V1), env=env,
                       capture_output=True, text=True, timeout=120)

    linha = next((ln for ln in r.stdout.splitlines() if ln.startswith("DB=")), "")
    assert linha, (r.returncode, r.stdout[-400:], r.stderr[-800:])
    caminho = Path(linha[3:]).resolve()
    assert caminho != (_V1 / "repos.db").resolve()
    assert "neuralrepo_testes_" in str(caminho)
