"""Pedidos cruzados da etapa 4 resolvidos na integração (cada teste falha sem a mudança).

- vcs-sources#15: a branch padrão real chega à análise gravada e ao TracerAgent;
- agents-a#1: o size_advisor não reentra numa junction que aponta para a raiz;
- brokers#24: o relatório de inicialização mostra o erro dos brokers.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

_V1 = Path(__file__).resolve().parent.parent


# ── vcs-sources#15 ──────────────────────────────────────────────────────────

def test_coletor_leva_default_branch_para_a_analise():
    from backend import app as app_mod

    data: dict = {}
    app_mod._copiar_campos_do_coletor(data, {"default_branch": "develop"})
    assert data.get("default_branch") == "develop"


@pytest.mark.skipif(shutil.which("git") is None, reason="git ausente")
def test_branch_do_clone_devolve_a_branch_real(tmp_path):
    import backend.reversa_orchestrator as orq

    repo = tmp_path / "repo"
    repo.mkdir()
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t",
           "-c", "commit.gpgsign=false"]
    subprocess.run(git + ["init", "-q", "-b", "develop"], check=True)
    subprocess.run(git + ["commit", "-q", "--allow-empty", "--no-verify", "-m", "x"], check=True)
    assert orq._branch_do_clone(repo) == "develop"


def test_branch_do_clone_sem_git_cai_no_padrao(tmp_path):
    import backend.reversa_orchestrator as orq

    assert orq._branch_do_clone(tmp_path / "nao_existe") == "main"


def test_tracer_recebe_a_branch_do_clone_e_nao_main_fixo():
    import backend.reversa_orchestrator as orq

    src = Path(orq.__file__).read_text(encoding="utf-8")
    assert 'default_branch="main"' not in src
    assert "default_branch=_branch_do_clone(repo_dir)" in src


# ── agents-a#1 ──────────────────────────────────────────────────────────────

@pytest.mark.skipif(os.name != "nt", reason="junction é recurso do Windows")
def test_size_advisor_nao_reentra_em_junction_para_a_raiz(tmp_path):
    import _winapi

    from backend import size_advisor

    raiz = tmp_path / "repo"
    raiz.mkdir()
    (raiz / "a.py").write_text("print(1)\n", encoding="utf-8")
    _winapi.CreateJunction(str(raiz), str(raiz / "laco"))
    r = size_advisor.evaluate_local_path(raiz)
    assert r.metrics.total_files == 1


# ── brokers#24 ──────────────────────────────────────────────────────────────

def test_relatorio_de_startup_mostra_erro_dos_brokers():
    js = (_V1 / "frontend" / "script_v4.js").read_text(encoding="utf-8")
    ini = js.index("async function _showStartupReport")
    corpo = js[ini:js.index("\n    }\n", ini)]
    # o erro de roadmaps (rm), radares (rd) e atualizações (up) entra nas linhas do alerta
    assert "['ROADMAPS', rm]" in corpo and "['RADAR', rd]" in corpo
    assert "parte.error" in corpo
    assert corpo.index("parte.error") < corpo.index("alert(linhas.join")
