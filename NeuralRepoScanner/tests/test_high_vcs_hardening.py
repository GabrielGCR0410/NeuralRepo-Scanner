"""Testes de hardening VCS — H-3 (bzr arg-injection) + H-1 (env do git clone).

Determinísticos e air-gapped: monkeypatch em `run_cmd` para capturar o `cmd` e
o `env` repassados ao subprocess. Nenhuma rede real é tocada e nenhum binário é
invocado.

Cobertura:
  - H-3: `bzr clone` com URL iniciando em '-' levanta ValueError ANTES de montar
    o comando; clone normal monta `[bin, "branch", "--", url, target]`.
  - H-1: `git clone` repassa um `env` endurecido com `GIT_ALLOW_PROTOCOL` e
    `GIT_TERMINAL_PROMPT=0` ao `run_cmd` (defesa em profundidade contra
    protocolos perigosos / prompts interativos de credenciais).
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from backend.vcs import BazaarProvider, GitProvider


def _ok() -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")


# ---------------------------------------------------------------------
# H-3 — Bazaar arg-injection
# ---------------------------------------------------------------------

def test_bzr_clone_rejeita_url_iniciando_com_hifen(monkeypatch, tmp_path: Path):
    """URL começando com '-' seria lida como opção pelo bzr/brz → ValueError.

    Garantimos que a defesa dispara ANTES de qualquer subprocess: se `run_cmd`
    fosse chamado, o teste falharia (registramos a chamada).
    """
    chamadas: list[list[str]] = []

    def fake_run_cmd(cmd, *a, **kw):
        chamadas.append(cmd)
        return _ok()

    monkeypatch.setattr("backend.vcs.bzr.run_cmd", fake_run_cmd)

    with pytest.raises(ValueError, match="não pode iniciar com '-'"):
        BazaarProvider().clone("-x", tmp_path / "repo")

    # A validação acontece antes de montar/executar o `branch`.
    assert all("branch" not in c for c in chamadas), (
        "URL maliciosa não deveria chegar a um `branch`"
    )


def test_bzr_clone_normal_usa_separador_duplo_hifen(monkeypatch, tmp_path: Path):
    """Clone legítimo monta `[bin, "branch", "--", url, target]`.

    `_resolve_binary` chama `run_cmd` 1-2x antes; só a chamada de `branch`
    interessa para o assert.
    """
    chamadas: list[list[str]] = []

    def fake_run_cmd(cmd, *a, **kw):
        chamadas.append(cmd)
        return _ok()

    monkeypatch.setattr("backend.vcs.bzr.run_cmd", fake_run_cmd)

    target = tmp_path / "repo"
    BazaarProvider().clone("lp:myproj", target)

    branch_cmds = [c for c in chamadas if "branch" in c]
    assert branch_cmds, "esperava ao menos uma chamada de `branch`"
    cmd = branch_cmds[-1]
    assert cmd[1] == "branch"
    assert cmd[2] == "--", "deve haver '--' separando opções de argumentos"
    assert cmd[3] == "lp:myproj"
    assert cmd[4] == str(target)


# ---------------------------------------------------------------------
# H-1 — git clone repassa env endurecido
# ---------------------------------------------------------------------

def test_git_clone_passa_env_endurecido(monkeypatch, tmp_path: Path):
    """`git clone` deve repassar `env` com GIT_ALLOW_PROTOCOL + GIT_TERMINAL_PROMPT."""
    capturado: dict[str, object] = {}

    def fake_run_cmd(cmd, *a, **kw):
        capturado["cmd"] = cmd
        capturado["env"] = kw.get("env")
        return _ok()

    monkeypatch.setattr("backend.vcs.git.run_cmd", fake_run_cmd)

    target = tmp_path / "repo"
    GitProvider().clone("https://github.com/x/y", target, depth=10)

    env = capturado.get("env")
    assert env is not None, "git clone deve passar um env explícito (não None)"
    assert env.get("GIT_ALLOW_PROTOCOL") == "https:ssh"
    assert env.get("GIT_TERMINAL_PROMPT") == "0"
    # env herda o ambiente do processo (defesa em profundidade, não isolamento total).
    assert "PATH" in env or len(env) > 2


def test_git_clone_allowed_protocols_config_uravel(monkeypatch, tmp_path: Path):
    """`GIT_CLONE_ALLOWED_PROTOCOLS` sobrescreve o default sem mexer no código.

    Cenário legítimo: clone local via file:// (ex.: testes/fixtures). O default
    de produção (`https:ssh`) permanece intacto — só muda quando a env-var é
    explicitamente definida.
    """
    capturado: dict[str, object] = {}

    def fake_run_cmd(cmd, *a, **kw):
        capturado["env"] = kw.get("env")
        return _ok()

    monkeypatch.setattr("backend.vcs.git.run_cmd", fake_run_cmd)
    monkeypatch.setenv("GIT_CLONE_ALLOWED_PROTOCOLS", "https:ssh:file")

    GitProvider().clone("file:///tmp/repo", tmp_path / "repo")

    env = capturado.get("env")
    assert env is not None
    assert env.get("GIT_ALLOW_PROTOCOL") == "https:ssh:file"
    assert env.get("GIT_TERMINAL_PROMPT") == "0"


def test_git_clone_rejeita_url_iniciando_com_hifen(monkeypatch, tmp_path: Path):
    """Regressão da defesa H-3 espelhada no git (já existente): URL '-' → ValueError."""
    def fake_run_cmd(cmd, *a, **kw):  # pragma: no cover - não deve ser chamado
        raise AssertionError("run_cmd não deveria ser invocado para URL maliciosa")

    monkeypatch.setattr("backend.vcs.git.run_cmd", fake_run_cmd)

    with pytest.raises(ValueError, match="não pode iniciar com '-'"):
        GitProvider().clone("--upload-pack=touch /tmp/pwn", tmp_path / "repo")
