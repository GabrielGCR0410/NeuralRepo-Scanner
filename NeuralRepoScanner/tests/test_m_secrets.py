"""Testes de regressão — Grupo SECRETS (M-3, M-4).

M-3: GoogleAIStudioProvider vazava a chave da API na query string da URL
     (`...:generateContent?key=<api_key>`). URLs aparecem em `str(e)` de
     timeout/connection error e em logs. Fix: chave no header `x-goog-api-key`
     + sanitização da mensagem de erro.

M-4: MercurialProvider embutia user:pwd na URL sem URL-encode e levantava a
     Exception com o stderr cru do `hg`, que ecoa a URL com a credencial. Fix:
     URL-encode com `quote(..., safe='')` + redação da senha no stderr.

Air-gapped: TODA rede é mockada (monkeypatch sobre requests.post / run_cmd).
Nenhuma chamada real sai da máquina.
"""
from __future__ import annotations

import subprocess
from unittest.mock import MagicMock, patch

import pytest

import requests

from backend.vcs import MercurialProvider


# =====================================================================
# M-3 — Google AI Studio: chave no header, não na URL; erro sanitizado
# =====================================================================

_FAKE_KEY = "AIzaSyFAKE-SECRET-google-key-1234567890"


def _make_google_provider():
    """Instancia o provider com chave fake e quarentena liberada para 'google'."""
    from backend.llm_providers import GoogleAIStudioProvider
    return GoogleAIStudioProvider()


def test_m3_google_chave_vai_no_header_e_nao_na_url():
    """A chave deve viajar em `x-goog-api-key`; a URL NÃO pode conter `key=`."""
    captured: dict = {}

    def fake_post(url, **kwargs):
        captured["url"] = url
        captured["headers"] = kwargs.get("headers") or {}
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {
            "candidates": [{"content": {"parts": [{"text": "ola"}]}}]
        }
        return resp

    with patch("backend.llm_providers.GOOGLE_GENERATIVE_AI_API_KEY", _FAKE_KEY), \
         patch("backend.llm_providers.QUARANTINE_ALLOWED_PROVIDERS", {"google"}), \
         patch("backend.llm_providers.requests.post", side_effect=fake_post):
        prov = _make_google_provider()
        out = prov.call_text("prompt", num_predict=5)

    assert out["success"] is True
    # A chave NÃO pode estar na URL (nem como `key=`, nem o valor literal).
    assert "key=" not in captured["url"], f"URL ainda carrega query key=: {captured['url']}"
    assert _FAKE_KEY not in captured["url"]
    # A chave DEVE estar no header dedicado do Google.
    assert captured["headers"].get("x-goog-api-key") == _FAKE_KEY


def test_m3_excecao_mascara_a_chave():
    """Quando `requests.post` levanta com a chave embutida na msg, o erro
    retornado deve mascará-la (defesa em profundidade)."""
    # Simula uma exceção cuja string acidentalmente contém a chave (ex.: SDK que
    # ecoa a URL completa, redirecionamento, etc.).
    leaky = requests.exceptions.ConnectionError(
        f"Failed to establish connection to ...?key={_FAKE_KEY}"
    )

    with patch("backend.llm_providers.GOOGLE_GENERATIVE_AI_API_KEY", _FAKE_KEY), \
         patch("backend.llm_providers.QUARANTINE_ALLOWED_PROVIDERS", {"google"}), \
         patch("backend.llm_providers.requests.post", side_effect=leaky):
        prov = _make_google_provider()
        out = prov.call_text("prompt", num_predict=5)

    assert out["success"] is False
    err = out["error"]
    assert _FAKE_KEY not in err, f"Chave vazou na mensagem de erro: {err}"
    assert "key=***" in err or "***" in err


def test_m3_http_nao200_sanitiza_corpo():
    """Erro HTTP != 200 que ecoe a chave no corpo também deve ser mascarado."""
    def fake_post(url, **kwargs):
        resp = MagicMock()
        resp.status_code = 403
        # Corpo malicioso/legado contendo a chave literal.
        resp.text = f"Forbidden: invalid key {_FAKE_KEY} for project"
        return resp

    with patch("backend.llm_providers.GOOGLE_GENERATIVE_AI_API_KEY", _FAKE_KEY), \
         patch("backend.llm_providers.QUARANTINE_ALLOWED_PROVIDERS", {"google"}), \
         patch("backend.llm_providers.requests.post", side_effect=fake_post):
        prov = _make_google_provider()
        out = prov.call_text("prompt", num_predict=5)

    assert out["success"] is False
    assert _FAKE_KEY not in out["error"], f"Chave vazou no erro HTTP: {out['error']}"


# =====================================================================
# M-4 — Mercurial: credencial url-encoded; stderr redigido (sem senha)
# =====================================================================

def _fake_cp(returncode: int, stdout: str = "", stderr: str = ""):
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def test_m4_hg_credencial_url_encoded(tmp_path):
    """user/pwd com caracteres reservados devem ser percent-encoded na URL do clone."""
    captured: dict = {}

    def fake_run_cmd(cmd, **kwargs):
        captured["cmd"] = cmd
        return _fake_cp(0)

    user = "alice@corp"
    pwd = "p@ss:w/rd"  # contém '@', ':' e '/' — todos reservados na URL

    with patch("backend.vcs.hg.run_cmd", side_effect=fake_run_cmd):
        MercurialProvider().clone(
            "https://hg.example.com/repo",
            tmp_path / "repo",
            credentials={"username": user, "password": pwd},
        )

    # A URL efetiva é o penúltimo argumento (antes do target_path) após o '--'.
    effective_url = captured["cmd"][-2]
    # A senha crua NÃO pode aparecer literalmente na URL.
    assert pwd not in effective_url, f"Senha crua na URL: {effective_url}"
    assert "p%40ss%3Aw%2Frd" in effective_url, f"Senha não foi url-encoded: {effective_url}"
    assert "alice%40corp" in effective_url, f"User não foi url-encoded: {effective_url}"


def test_m4_hg_stderr_redige_a_senha(tmp_path):
    """Falha de clone cujo stderr ecoa a URL com credencial → exceção sem a senha."""
    pwd = "Sup3rS3cret!"
    # stderr típico do hg quando a auth falha: ecoa a URL inteira com user:pwd@host.
    leaky_stderr = (
        f"abort: error: authorization failed for "
        f"https://alice:{pwd}@hg.example.com/repo"
    )

    def fake_run_cmd(cmd, **kwargs):
        return _fake_cp(255, stderr=leaky_stderr)

    with patch("backend.vcs.hg.run_cmd", side_effect=fake_run_cmd):
        with pytest.raises(Exception) as exc_info:
            MercurialProvider().clone(
                "https://hg.example.com/repo",
                tmp_path / "repo",
                credentials={"username": "alice", "password": pwd},
            )

    msg = str(exc_info.value)
    assert pwd not in msg, f"Senha vazou na exceção: {msg}"
    assert "***" in msg


def test_m4_hg_stderr_redige_senha_url_encoded(tmp_path):
    """Se o hg ecoar a senha já url-encoded, a forma encoded também é redigida."""
    from urllib.parse import quote

    pwd = "p@ss/word"
    enc = quote(pwd, safe="")
    leaky_stderr = f"abort: authorization failed for https://alice:{enc}@hg.example.com/r"

    def fake_run_cmd(cmd, **kwargs):
        return _fake_cp(255, stderr=leaky_stderr)

    with patch("backend.vcs.hg.run_cmd", side_effect=fake_run_cmd):
        with pytest.raises(Exception) as exc_info:
            MercurialProvider().clone(
                "https://hg.example.com/r",
                tmp_path / "repo",
                credentials={"username": "alice", "password": pwd},
            )

    msg = str(exc_info.value)
    assert pwd not in msg, f"Senha crua vazou: {msg}"
    assert enc not in msg, f"Senha url-encoded vazou: {msg}"
    assert "***" in msg


def test_m4_hg_sem_credencial_segue_funcionando(tmp_path):
    """Regressão: clone sem credenciais (caminho legítimo) continua intacto."""
    captured: dict = {}

    def fake_run_cmd(cmd, **kwargs):
        captured["cmd"] = cmd
        return _fake_cp(0)

    with patch("backend.vcs.hg.run_cmd", side_effect=fake_run_cmd):
        result = MercurialProvider().clone("https://hg.example.com/repo", tmp_path / "repo")

    assert result == str(tmp_path / "repo")
    assert captured["cmd"][0] == "hg" and captured["cmd"][1] == "clone"
    # URL preservada sem '@' de credencial.
    assert captured["cmd"][-2] == "https://hg.example.com/repo"
