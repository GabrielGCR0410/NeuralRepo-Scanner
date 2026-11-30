"""Testes de regressão — redação de credencial no SubversionProvider (espelha M-4).

PROBLEMA: `SubversionProvider.clone` levantava `Exception` ecoando o stderr/stdout
cru do `svn`. Se o `svn` falha com a senha na saída (ex.:
"svn: E170001: Authentication failed; password=<pwd>"), a senha vazava na
Exception/log/traceback/status.

FIX: redigir a senha (forma literal E url-encoded) antes de levantar, sem incluir
a URL com credencial na mensagem — exatamente como o M-4 do `hg.py`.

Air-gapped: TODA chamada de subprocesso é mockada (monkeypatch sobre
`backend.vcs.svn.run_cmd`). Nenhum binário externo é invocado, nenhuma rede sai.
"""
from __future__ import annotations

import subprocess
from unittest.mock import patch
from urllib.parse import quote

import pytest

from backend.vcs import SubversionProvider


def _fake_cp(returncode: int, stdout: str = "", stderr: str = ""):
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def test_svn_stderr_redige_a_senha(tmp_path):
    """Falha de checkout cujo stderr ecoa a senha crua → exceção sem a senha."""
    pwd = "Sup3rS3cret!"
    # stderr típico do svn quando a auth falha ecoando a senha na saída.
    leaky_stderr = f"svn: E170001: Authentication failed; password={pwd}"

    def fake_run_cmd(cmd, **kwargs):
        return _fake_cp(1, stderr=leaky_stderr)

    with patch("backend.vcs.svn.run_cmd", side_effect=fake_run_cmd):
        with pytest.raises(Exception) as exc_info:
            SubversionProvider().clone(
                "https://svn.example.com/repo/trunk",
                tmp_path / "repo",
                credentials={"username": "alice", "password": pwd},
            )

    msg = str(exc_info.value)
    assert pwd not in msg, f"Senha vazou na exceção: {msg}"
    assert "***" in msg


def test_svn_stderr_redige_senha_url_encoded(tmp_path):
    """Se o svn ecoar a senha já url-encoded, a forma encoded também é redigida."""
    pwd = "p@ss/word"
    enc = quote(pwd, safe="")
    leaky_stderr = f"svn: E170001: Authentication failed for https://alice:{enc}@svn.example.com/r"

    def fake_run_cmd(cmd, **kwargs):
        return _fake_cp(1, stderr=leaky_stderr)

    with patch("backend.vcs.svn.run_cmd", side_effect=fake_run_cmd):
        with pytest.raises(Exception) as exc_info:
            SubversionProvider().clone(
                "https://svn.example.com/r/trunk",
                tmp_path / "repo",
                credentials={"username": "alice", "password": pwd},
            )

    msg = str(exc_info.value)
    assert pwd not in msg, f"Senha crua vazou: {msg}"
    assert enc not in msg, f"Senha url-encoded vazou: {msg}"
    assert "***" in msg


def test_svn_stderr_no_stdout_tambem_redige(tmp_path):
    """Quando o svn joga a senha no stdout (stderr vazio), também é redigida."""
    pwd = "P@ss:w/rd-123"
    leaky_stdout = f"svn: E170001: Authentication failed; password={pwd}"

    def fake_run_cmd(cmd, **kwargs):
        return _fake_cp(1, stdout=leaky_stdout, stderr="")

    with patch("backend.vcs.svn.run_cmd", side_effect=fake_run_cmd):
        with pytest.raises(Exception) as exc_info:
            SubversionProvider().clone(
                "https://svn.example.com/repo/trunk",
                tmp_path / "repo",
                credentials={"username": "alice", "password": pwd},
            )

    msg = str(exc_info.value)
    assert pwd not in msg, f"Senha vazou no stdout: {msg}"
    assert "***" in msg


def test_svn_clone_sucesso_segue_funcionando(tmp_path):
    """Regressão (sanidade): checkout bem-sucedido (returncode 0) continua intacto."""
    captured: dict = {}

    def fake_run_cmd(cmd, **kwargs):
        captured["cmd"] = cmd
        return _fake_cp(0)

    target = tmp_path / "repo"
    with patch("backend.vcs.svn.run_cmd", side_effect=fake_run_cmd):
        result = SubversionProvider().clone(
            "https://svn.example.com/repo/trunk",
            target,
            credentials={"username": "alice", "password": "Sup3rS3cret!"},
        )

    assert result == str(target)
    assert captured["cmd"][0] == "svn" and captured["cmd"][1] == "checkout"
    # A URL e o target chegam após o separador '--'.
    assert captured["cmd"][-2] == "https://svn.example.com/repo/trunk"
    assert captured["cmd"][-1] == str(target)


def test_svn_falha_sem_credencial_nao_quebra(tmp_path):
    """Falha de checkout sem credenciais (caminho legítimo) ainda levanta com a saída."""
    def fake_run_cmd(cmd, **kwargs):
        return _fake_cp(1, stderr="svn: E170013: Unable to connect to a repository at URL")

    with patch("backend.vcs.svn.run_cmd", side_effect=fake_run_cmd):
        with pytest.raises(Exception) as exc_info:
            SubversionProvider().clone(
                "https://svn.example.com/repo/trunk",
                tmp_path / "repo",
            )

    msg = str(exc_info.value)
    assert "svn checkout falhou" in msg
    assert "Unable to connect" in msg
