"""Testes TDD para Sprint 17 — Suporte Multi-VCS (Git, Mercurial, SVN, Bazaar).

Mockamos `subprocess.run` em todos os testes que poderiam acessar binários
reais — assim a suite roda em qualquer máquina (CI sem hg/svn/bzr instalados).
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from backend.vcs import (
    BazaarProvider,
    GitProvider,
    MercurialProvider,
    SubversionProvider,
    all_providers,
    detect_from_path,
    detect_from_url,
    get_provider,
    installed_status,
)


# ---------------------------------------------------------------------
# Detecção por URL
# ---------------------------------------------------------------------

@pytest.mark.parametrize("url,expected", [
    ("https://github.com/owner/repo", "git"),
    ("https://gitlab.com/owner/repo.git", "git"),
    ("git@github.com:owner/repo.git", "git"),
    ("git://example.com/foo.git", "git"),
    ("https://hg.mozilla.org/mozilla-central", "hg"),
    ("hg://example.com/repo", "hg"),
    ("svn://svn.apache.org/repos/asf/incubator", "svn"),
    ("svn+ssh://user@host/repo", "svn"),
    ("https://svn.example.com/myproj/trunk", "svn"),
    ("https://example.com/myproj/branches/release-1", "svn"),
    ("lp:my-bzr-project", "bzr"),
    ("https://launchpad.net/myproject", "bzr"),
    ("bzr://example.com/repo", "bzr"),
])
def test_detect_from_url(url, expected):
    assert detect_from_url(url) == expected, f"URL '{url}' deveria virar '{expected}'"


def test_detect_from_url_vazia_volta_git():
    """URL vazia faz fallback para git (caso mais comum)."""
    assert detect_from_url("") == "git"


# ---------------------------------------------------------------------
# Detecção por path
# ---------------------------------------------------------------------

def test_detect_from_path_git(tmp_path: Path):
    (tmp_path / ".git").mkdir()
    assert detect_from_path(tmp_path) == "git"


def test_detect_from_path_hg(tmp_path: Path):
    (tmp_path / ".hg").mkdir()
    assert detect_from_path(tmp_path) == "hg"


def test_detect_from_path_svn(tmp_path: Path):
    (tmp_path / ".svn").mkdir()
    assert detect_from_path(tmp_path) == "svn"


def test_detect_from_path_bzr(tmp_path: Path):
    (tmp_path / ".bzr").mkdir()
    assert detect_from_path(tmp_path) == "bzr"


def test_detect_from_path_none_quando_sem_marker(tmp_path: Path):
    """Diretório sem nenhum marcador VCS deve retornar None."""
    assert detect_from_path(tmp_path) is None


# ---------------------------------------------------------------------
# Providers — matches_url
# ---------------------------------------------------------------------

def test_git_matches_github_e_gitlab():
    g = GitProvider()
    assert g.matches_url("https://github.com/x/y")
    assert g.matches_url("git@gitlab.com:x/y.git")
    # Garante que NÃO casa com URLs claramente hg/svn
    assert not g.matches_url("svn://example.com/repo")


def test_hg_matches_hg_dominio_e_scheme():
    h = MercurialProvider()
    assert h.matches_url("https://hg.example.com/repo")
    assert h.matches_url("hg://example.com/repo")
    assert not h.matches_url("https://github.com/x/y")


def test_svn_matches_trunk_branches_e_svn_scheme():
    s = SubversionProvider()
    assert s.matches_url("svn://example.com/repo")
    assert s.matches_url("https://example.com/myproj/trunk")
    assert s.matches_url("https://svn.example.com/r")


def test_bzr_matches_launchpad_e_lp_shortcut():
    b = BazaarProvider()
    assert b.matches_url("lp:myproj")
    assert b.matches_url("https://launchpad.net/foo")
    assert not b.matches_url("https://github.com/x/y")


# ---------------------------------------------------------------------
# is_installed / version (mockados)
# ---------------------------------------------------------------------

def _fake_subprocess(returncode: int, stdout: str = "", stderr: str = ""):
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


@patch("backend.vcs.base.subprocess.run")
def test_is_installed_true_quando_version_retorna_0(mock_run):
    mock_run.return_value = _fake_subprocess(0, stdout="git version 2.40.0\n")
    assert GitProvider().is_installed() is True


@patch("backend.vcs.base.subprocess.run")
def test_is_installed_false_quando_binario_ausente(mock_run):
    mock_run.return_value = _fake_subprocess(127, stderr="not found")
    assert MercurialProvider().is_installed() is False


@patch("backend.vcs.base.subprocess.run")
def test_version_extrai_primeira_linha(mock_run):
    mock_run.return_value = _fake_subprocess(0, stdout="git version 2.40.0\nstuff\n")
    assert GitProvider().version() == "git version 2.40.0"


def test_installed_status_estrutura():
    """installed_status() deve retornar dict com 4 VCSs e estrutura coerente."""
    st = installed_status()
    assert set(st.keys()) == {"git", "hg", "svn", "bzr"}
    for name, info in st.items():
        assert "installed" in info
        assert "binary" in info


# ---------------------------------------------------------------------
# clone (mockado) — cada provider faz a chamada CLI correta
# ---------------------------------------------------------------------

@patch("backend.vcs.git.run_cmd")
def test_git_clone_chama_git_clone(mock_run, tmp_path: Path):
    mock_run.return_value = _fake_subprocess(0)
    target = tmp_path / "repo"
    result = GitProvider().clone("https://github.com/x/y", target, depth=50)
    assert mock_run.called
    cmd = mock_run.call_args[0][0]
    assert cmd[0] == "git" and cmd[1] == "clone"
    assert "--depth" in cmd and "50" in cmd
    assert result == str(target)


@patch("backend.vcs.hg.run_cmd")
def test_hg_clone_chama_hg_clone(mock_run, tmp_path: Path):
    mock_run.return_value = _fake_subprocess(0)
    target = tmp_path / "repo"
    MercurialProvider().clone("https://hg.example.com/r", target)
    cmd = mock_run.call_args[0][0]
    assert cmd[0] == "hg" and cmd[1] == "clone"


@patch("backend.vcs.svn.run_cmd")
def test_svn_clone_chama_svn_checkout_com_credentials(mock_run, tmp_path: Path):
    mock_run.return_value = _fake_subprocess(0)
    target = tmp_path / "repo"
    SubversionProvider().clone(
        "svn://example.com/repo",
        target,
        credentials={"username": "alice", "password": "s3cret"},
    )
    cmd = mock_run.call_args[0][0]
    assert cmd[0] == "svn" and cmd[1] == "checkout"
    assert "--username" in cmd and "alice" in cmd
    assert "--password" in cmd and "s3cret" in cmd
    assert "--non-interactive" in cmd


@patch("backend.vcs.bzr.run_cmd")
def test_bzr_clone_chama_bzr_branch(mock_run, tmp_path: Path):
    # _resolve_binary chama run_cmd 1-2 vezes antes do branch
    mock_run.return_value = _fake_subprocess(0)
    target = tmp_path / "repo"
    BazaarProvider().clone("lp:myproj", target)
    # Última chamada deve ser o `branch`
    last_cmd = mock_run.call_args[0][0]
    assert last_cmd[1] == "branch"


@patch("backend.vcs.git.run_cmd")
def test_git_clone_falha_levanta_excecao(mock_run, tmp_path: Path):
    mock_run.return_value = _fake_subprocess(128, stderr="fatal: repo not found")
    with pytest.raises(Exception, match="git clone falhou"):
        GitProvider().clone("https://github.com/x/y", tmp_path / "repo")


# ---------------------------------------------------------------------
# log (mockado)
# ---------------------------------------------------------------------

@patch("backend.vcs.git.run_cmd")
def test_git_log_parseia_oneline(mock_run):
    mock_run.return_value = _fake_subprocess(0, stdout="abc1234 mensagem 1\ndef5678 mensagem 2\n")
    entries = GitProvider().log("/fake/path", max_entries=10)
    assert len(entries) == 2
    assert "mensagem 1" in entries[0]


@patch("backend.vcs.svn.run_cmd")
def test_svn_log_parseia_blocos(mock_run):
    svn_output = """------------------------------------------------------------------------
r123 | alice | 2026-01-01 | 1 line

Fix login bug
------------------------------------------------------------------------
r122 | bob | 2025-12-30 | 2 lines

Add feature X
"""
    mock_run.return_value = _fake_subprocess(0, stdout=svn_output)
    entries = SubversionProvider().log("/fake", max_entries=10)
    assert any("Fix login bug" in e for e in entries)
    assert any("Add feature X" in e for e in entries)
    assert any("r123" in e for e in entries)


@patch("backend.vcs.hg.run_cmd")
def test_hg_log_retorna_vazio_se_returncode_nonzero(mock_run):
    mock_run.return_value = _fake_subprocess(255, stderr="fail")
    assert MercurialProvider().log("/fake") == []


# ---------------------------------------------------------------------
# Integração com orchestrator (mockado)
# ---------------------------------------------------------------------

def test_clone_target_repository_usa_provider_correto(tmp_path: Path):
    """clone_target_repository com `vcs='auto'` deve detectar e delegar."""
    from backend.reversa_orchestrator import ReversaOrchestrator

    orch = ReversaOrchestrator(workspace_dir=tmp_path / "ws")

    with patch("backend.vcs.git.run_cmd") as mock_run:
        mock_run.return_value = _fake_subprocess(0)
        # GitProvider.is_installed também chama run_cmd internamente —
        # patcheamos no nível base para ambos
        with patch("backend.vcs.base.run_cmd") as mock_base:
            mock_base.return_value = _fake_subprocess(0, stdout="git version 2.40.0")
            path = orch.clone_target_repository("https://github.com/x/y", depth=10)
            assert mock_run.called
            cmd = mock_run.call_args[0][0]
            assert cmd[0] == "git"


def test_clone_target_repository_falha_se_vcs_nao_instalado(tmp_path: Path, monkeypatch):
    """Quando o binário não está instalado, clone_target_repository levanta com mensagem clara.

    Ajuste justificado (H-1, não regressão): este teste valida o caminho de
    VCS-não-instalado, NÃO a guarda anti-SSRF. Após o fix H-1, a guarda passou a
    ser fail-closed para nomes fora da allowlist com DNS off, então
    `svn://example.com/x` seria barrado ANTES de chegar a `is_installed`. Para
    manter o foco do teste, desligamos a allowlist com REVERSA_CLONE_ALLOWED_HOSTS="*"
    de modo que a URL passe o guard e alcance a checagem de binário.
    """
    from backend.reversa_orchestrator import ReversaOrchestrator

    monkeypatch.setenv("REVERSA_CLONE_ALLOWED_HOSTS", "*")
    orch = ReversaOrchestrator(workspace_dir=tmp_path / "ws")

    with patch("backend.vcs.base.run_cmd") as mock_run:
        # is_installed() retorna False (returncode != 0)
        mock_run.return_value = _fake_subprocess(127)
        with pytest.raises(Exception, match="não está instalado"):
            orch.clone_target_repository("svn://example.com/x", vcs="svn")
