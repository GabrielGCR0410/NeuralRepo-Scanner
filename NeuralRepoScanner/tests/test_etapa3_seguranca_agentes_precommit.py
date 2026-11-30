"""Etapa 3 — scripts de segurança do desenvolvedor (pre-commit e 2º modelo).

security#4 — `NeuralRepoScanner/.pre-commit-config.yaml` tem o hook local
`python scripts/check_critical_secrets.py`, relativo a NeuralRepoScanner/. Essa
config vale quando NeuralRepoScanner/ é a raiz do repositório Git; neste
repositório, a config ativa é a da raiz, e esta fica para os testes do hook.
A ativação (`pre-commit install`) grava em `.git/hooks` e fica a cargo do
desenvolvedor — nenhum teste instala hook nem toca o `.git` real: o ponta a
ponta usa um repositório Git TEMPORÁRIO.

Os segredos de teste são montados por CONCATENAÇÃO: este arquivo não pode conter
um padrão crítico literal (o próprio hook o bloquearia num commit).
"""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

V1 = Path(__file__).resolve().parent.parent
CONFIG_V1 = V1 / ".pre-commit-config.yaml"
SCRIPT = V1 / "scripts" / "check_critical_secrets.py"

# Chave AWS falsa (formato válido), montada por concatenação.
CHAVE_AWS_FALSA = "AKIA" + "Q4ZJ7NXKZ2B3MPLA"


def _hook_segredos(config: Path) -> dict:
    dados = yaml.safe_load(config.read_text(encoding="utf-8"))
    for repo in dados.get("repos", []):
        for hook in repo.get("hooks", []):
            if hook.get("id") == "critical-secret-patterns":
                return {**hook, "_repo": repo.get("repo")}
    raise AssertionError(f"hook critical-secret-patterns ausente em {config}")


# ---------------------------------------------------------------------------
# security#4 — config do pre-commit de NeuralRepoScanner/ (usada nos testes do hook)
# ---------------------------------------------------------------------------

def test_v1_tem_config_do_pre_commit_com_o_hook_de_segredos():
    assert CONFIG_V1.is_file(), (
        "sem .pre-commit-config.yaml em NeuralRepoScanner/, os testes do hook "
        "de segredos não têm a config que copiam para o repositório temporário"
    )
    hook = _hook_segredos(CONFIG_V1)
    assert hook["_repo"] == "local"
    assert hook.get("language") == "system"  # sem rede para instalar o hook
    assert hook.get("pass_filenames", True) is True


def test_entry_do_hook_resolve_relativo_a_raiz_do_repositorio():
    """O pre-commit executa o `entry` com cwd na raiz do repositório Git. Com
    NeuralRepoScanner/ como raiz (o caso destes testes), o script tem de existir
    nesse caminho relativo (antes: caminho dobrado)."""
    hook = _hook_segredos(CONFIG_V1)
    argv = shlex.split(hook["entry"])
    assert argv[0] == "python"
    assert (V1 / argv[1]).resolve() == SCRIPT.resolve()


def test_config_da_raiz_do_repositorio_aponta_para_o_script_de_segredos():
    """A config que roda no commit é a da raiz do repositório Git (a pasta-mãe
    de NeuralRepoScanner/): o entry dela precisa achar o mesmo script."""
    raiz = V1.parent
    config_raiz = raiz / ".pre-commit-config.yaml"
    if not config_raiz.is_file():
        pytest.skip("cópia de NeuralRepoScanner/ sem a pasta-mãe do repositório")
    hook = _hook_segredos(config_raiz)
    assert hook["_repo"] == "local"
    assert hook.get("language") == "system"
    argv = shlex.split(hook["entry"])
    assert argv[0] == "python"
    assert (raiz / argv[1]).resolve() == SCRIPT.resolve()


def test_entry_do_hook_bloqueia_segredo_executado_da_raiz_do_repositorio(tmp_path):
    hook = _hook_segredos(CONFIG_V1)
    argv = shlex.split(hook["entry"])
    vazado = tmp_path / "vazado.py"
    vazado.write_text(f'CHAVE = "{CHAVE_AWS_FALSA}"\n', encoding="utf-8")
    limpo = tmp_path / "limpo.py"
    limpo.write_text("x = 1\n", encoding="utf-8")

    # Decodificação explícita: o texto do hook não pode depender do codepage do
    # ambiente de teste (antes o teste só passava com PYTHONUTF8/PYTHONIOENCODING).
    r = subprocess.run([sys.executable, *argv[1:], str(vazado)], cwd=V1,
                       capture_output=True, encoding="utf-8", errors="replace", timeout=60)
    assert r.returncode == 1, r.stderr
    assert "BLOQUEADO" in r.stderr

    r = subprocess.run([sys.executable, *argv[1:], str(limpo)], cwd=V1,
                       capture_output=True, encoding="utf-8", errors="replace", timeout=60)
    assert r.returncode == 0, r.stderr


def test_pre_commit_real_bloqueia_commit_com_segredo_num_repositorio_temporario(tmp_path):
    """Ponta a ponta com o pre-commit de verdade num repositório Git TEMPORÁRIO
    (mesmo layout da v1: config + scripts/ na raiz). Sem `pre-commit install`
    em repositório real, sem rede (hook local), cache do pre-commit em tmp."""
    pytest.importorskip("pre_commit")
    if not shutil.which("git"):
        pytest.skip("git indisponível")
    repo = tmp_path / "repo_v1"
    (repo / "scripts").mkdir(parents=True)
    shutil.copy(CONFIG_V1, repo / ".pre-commit-config.yaml")
    shutil.copy(SCRIPT, repo / "scripts" / "check_critical_secrets.py")
    (repo / "vazado.py").write_text(f'CHAVE = "{CHAVE_AWS_FALSA}"\n', encoding="utf-8")

    env = {
        **os.environ,
        "PRE_COMMIT_HOME": str(tmp_path / "pre_commit_home"),
        "GIT_CEILING_DIRECTORIES": str(tmp_path),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": str(tmp_path / "gitconfig_vazio"),
    }

    def git(*args):
        return subprocess.run(["git", *args], cwd=repo, env=env, capture_output=True,
                              encoding="utf-8", errors="replace", timeout=60, check=True)

    git("init", "-q")
    git("config", "user.email", "teste@local")
    git("config", "user.name", "teste")
    git("add", ".pre-commit-config.yaml", "scripts/check_critical_secrets.py", "vazado.py")

    r = subprocess.run([sys.executable, "-m", "pre_commit", "run", "--files", "vazado.py"],
                       cwd=repo, env=env, capture_output=True, encoding="utf-8", errors="replace",
                       timeout=300)
    saida = r.stdout + r.stderr
    assert r.returncode == 1, saida
    assert "BLOQUEADO" in saida


# ---------------------------------------------------------------------------
# security#3 — o hook não reconhecia as chaves atuais da OpenAI nem a da OpenRouter
# ---------------------------------------------------------------------------

def _carregar_script(nome: str):
    import importlib.util
    spec = importlib.util.spec_from_file_location(f"_etapa3_{nome}", V1 / "scripts" / f"{nome}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ccs = _carregar_script("check_critical_secrets")

_ALFANUM = "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8S9t0"
_HEX64 = "0123456789abcdef" * 4
# Montadas por concatenação (este arquivo não pode conter o padrão literal).
CHAVES_NOVAS = {
    "openai_projeto": "sk-" + "proj-" + _ALFANUM + "_uV-wXyZ",
    "openai_conta_de_servico": "sk-" + "svcacct-" + _ALFANUM,
    "openai_admin": "sk-" + "admin-" + _ALFANUM,
    "openrouter": "sk-" + "or-v1-" + _HEX64,
}


@pytest.mark.parametrize("contexto", [
    'OPENROUTER_API_KEY={chave}\n',
    'api_key = "{chave}"\n',
    'headers = {{"Authorization": "Bearer {chave}"}}\n',
    "Use a chave {chave} no .env\n",
    "{chave}\n",
])
@pytest.mark.parametrize("tipo", sorted(CHAVES_NOVAS))
def test_hook_bloqueia_chaves_openai_atuais_e_openrouter(tmp_path, tipo, contexto):
    arquivo = tmp_path / "vazado.txt"
    arquivo.write_text(contexto.format(chave=CHAVES_NOVAS[tipo]), encoding="utf-8")
    achados = ccs._scan(arquivo)
    assert achados, f"{tipo} passou pelo hook de segredos críticos"
    assert all("***" in trecho and CHAVES_NOVAS[tipo] not in trecho for _, _, trecho in achados)
    assert ccs.main([str(arquivo)]) == 1


@pytest.mark.parametrize("chave", [
    "sk-" + _ALFANUM,                          # OpenAI legado (já funcionava)
    "sk-" + "ant-" + "api03-" + _ALFANUM,      # Anthropic (já funcionava)
])
def test_hook_continua_bloqueando_formatos_antigos(tmp_path, chave):
    arquivo = tmp_path / "vazado.py"
    arquivo.write_text(f'K = "{chave}"\n', encoding="utf-8")
    assert ccs.main([str(arquivo)]) == 1


@pytest.mark.parametrize("texto", [
    "classe CSS .sk-folding-cube e .sk-cube-grid-animation\n",   # SpinKit
    "OPENROUTER_API_KEY=\n",
    "prefixos aceitos: sk-proj-, sk-or-v1-\n",
    "task-runner-configuration-options-longas\n",
])
def test_hook_nao_bloqueia_texto_benigno_com_prefixo_sk(tmp_path, texto):
    arquivo = tmp_path / "ok.txt"
    arquivo.write_text(texto, encoding="utf-8")
    assert ccs.main([str(arquivo)]) == 0


# ---------------------------------------------------------------------------
# security#5 — `--git-diff` sempre revisava NADA e saía 0 (portão sempre verde)
# ---------------------------------------------------------------------------

smr = _carregar_script("second_model_review")


@pytest.fixture
def layout_git(tmp_path, monkeypatch):
    """Layout com a v1 como repositório Git (2 commits) dentro de uma pasta-mãe
    sem Git. O script roda o git na v1, o que funciona nesse layout e no atual,
    com o Git na pasta-mãe. As globais do script apontam para esse layout."""
    if not shutil.which("git"):
        pytest.skip("git indisponível")
    mae = tmp_path / "NeuralRepo Scanner"
    v1 = mae / "NeuralRepoScanner"
    (v1 / "backend").mkdir(parents=True)
    # Git não sobe além de tmp_path (a pasta-mãe tem de ser "não-repositório").
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig_vazio"))

    def git(*args):
        subprocess.run(["git", *args], cwd=v1, capture_output=True, text=True,
                       timeout=60, check=True)

    git("init", "-q")
    git("config", "user.email", "teste@local")
    git("config", "user.name", "teste")
    (v1 / "backend" / "foo.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "c1")
    (v1 / "backend" / "foo.py").write_text("def f():\n    return eval(input())\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "c2")

    monkeypatch.setattr(smr, "_PROJECT_ROOT", mae)
    monkeypatch.setattr(smr, "_V1_ROOT", v1)
    monkeypatch.setattr(smr, "_REVIEWS_DIR", tmp_path / "reviews")
    return v1


def test_git_diff_le_o_diff_do_repositorio_da_v1(layout_git):
    diff = smr._get_diff_via_git("HEAD~1")
    assert diff and "eval(input())" in diff


def test_cli_git_diff_com_mudanca_real_monta_a_revisao(layout_git, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["second_model_review.py", "--git-diff", "HEAD~1", "--dry-run"])
    assert smr._cli() == 0
    saida = capsys.readouterr().out
    assert "Diff vazio" not in saida
    assert "PROMPT QUE SERIA ENVIADO" in saida and "backend/foo.py" in saida


@pytest.mark.parametrize("rev", ["NAO_EXISTE_ESSA_REV", "HEAD~99"])
def test_cli_git_diff_com_falha_do_git_sai_1_em_vez_de_aprovar(layout_git, monkeypatch, capsys, rev):
    monkeypatch.setattr(sys, "argv", ["second_model_review.py", "--git-diff", rev])
    assert smr._cli() == 1
    cap = capsys.readouterr()
    assert "Diff vazio" not in cap.out
    assert "git diff" in cap.err


def test_git_diff_sem_repositorio_sinaliza_falha(tmp_path, monkeypatch):
    if not shutil.which("git"):
        pytest.skip("git indisponível")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    sem_git = tmp_path / "sem_git" / "v1"
    sem_git.mkdir(parents=True)
    monkeypatch.setattr(smr, "_PROJECT_ROOT", sem_git.parent)
    monkeypatch.setattr(smr, "_V1_ROOT", sem_git)
    assert smr._get_diff_via_git("HEAD~1") is None


# ---------------------------------------------------------------------------
# security#6 — severidade em outra caixa ('Critical', 'HIGH') aprovava o merge
# ---------------------------------------------------------------------------

_DIFF_FALSO = "--- a/backend/foo.py\n+++ b/backend/foo.py\n@@ -1 +1 @@\n-x = 1\n+x = eval(y)\n"


@pytest.mark.parametrize("severidade", [
    "critical", "high", "Critical", "HIGH", "High", " critical", "CRITICAL\n", "crítico", "Alto",
])
def test_severidade_grave_em_qualquer_caixa_bloqueia_o_merge(tmp_path, monkeypatch, severidade):
    monkeypatch.setattr(smr, "_REVIEWS_DIR", tmp_path / "reviews")
    monkeypatch.setattr(smr, "_call_reviewer_via_ollama", lambda *a, **k: {"findings": [
        {"severity": severidade, "category": "security", "file": "backend/foo.py",
         "line": 1, "issue": "rce", "suggestion": "remover eval"},
    ]})
    caminho, codigo = smr.run_review(_DIFF_FALSO)
    assert codigo == 2
    relatorio = caminho.read_text(encoding="utf-8")
    assert "BLOQUEAR" in relatorio and "ok para merge" not in relatorio
    assert "⚫" not in relatorio  # emoji de severidade desconhecida


@pytest.mark.parametrize("severidade", ["medium", "Low", "NIT", "baixo"])
def test_severidade_leve_em_qualquer_caixa_nao_bloqueia(tmp_path, monkeypatch, severidade):
    monkeypatch.setattr(smr, "_REVIEWS_DIR", tmp_path / "reviews")
    monkeypatch.setattr(smr, "_call_reviewer_via_ollama", lambda *a, **k: {"findings": [
        {"severity": severidade, "category": "style", "file": "x.py", "line": 1, "issue": "nome"},
    ]})
    caminho, codigo = smr.run_review(_DIFF_FALSO)
    assert codigo == 0
    assert "ok para merge" in caminho.read_text(encoding="utf-8")
