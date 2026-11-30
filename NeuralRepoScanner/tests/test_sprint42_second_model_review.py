"""Sprint 42.B3 — Revisão por 2º Modelo.

Testa o script `scripts/second_model_review.py`:
- Parsing de diff e extração de arquivos
- Sumarização de testes
- Renderização do relatório com prefixo `[2º-Modelo]`
- Exit code 2 quando há achados críticos
- Exit code 0 quando reviewer não encontrou nada
- Dry-run não chama LLM
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest


# Adiciona scripts/ ao path
_SCRIPTS_DIR = Path(__file__).parent.parent / "scripts"
sys.path.insert(0, str(_SCRIPTS_DIR))

import second_model_review as smr  # noqa: E402


_FAKE_DIFF = """diff --git a/backend/foo.py b/backend/foo.py
index abc..def 100644
--- a/backend/foo.py
+++ b/backend/foo.py
@@ -1,3 +1,5 @@
 def foo():
+    password = "hardcoded_secret_123"  # bug obvio  # pragma: allowlist secret
+    return password
"""


# ===========================================================
# Parsing
# ===========================================================

def test_dado_diff_quando_list_changed_files_entao_extrai_paths():
    """Extrai paths dos cabeçalhos `+++ b/...`."""
    files = smr._list_changed_files(_FAKE_DIFF)
    assert "backend/foo.py" in files


def test_dado_diff_sem_alteracao_quando_list_changed_files_entao_lista_vazia():
    """Diff vazio retorna []."""
    assert smr._list_changed_files("") == []


def test_dado_diff_com_dev_null_quando_list_changed_files_entao_ignora():
    """Linhas `/dev/null` (arquivo deletado) não viram path."""
    diff = "--- a/x.py\n+++ /dev/null\n"
    assert "/dev/null" not in smr._list_changed_files(diff)


# ===========================================================
# Sumarização de testes
# ===========================================================

def test_dado_arquivo_com_test_existente_quando_summarize_entao_lista_test_files():
    """Para `backend/url_patterns.py`, deve mencionar test_*url_patterns*.py se houver."""
    summary = smr._summarize_tests_for(["backend/url_patterns.py"])
    assert "url_patterns" in summary
    # Pode ou não ter teste — só validamos que tentou


def test_dado_arquivo_sem_teste_quando_summarize_entao_marca_sem_teste():
    """Arquivo inexistente / sem teste casa com 'SEM TESTE DEDICADO'."""
    summary = smr._summarize_tests_for(["backend/inexistente_xyz_999.py"])
    assert "SEM TESTE DEDICADO" in summary


# ===========================================================
# Renderização do relatório
# ===========================================================

def test_dado_findings_vazios_quando_render_entao_diz_nenhum_achado():
    """Sem findings, relatório mostra 'Nenhum achado'."""
    md = smr._render_report([], _FAKE_DIFF, ["backend/foo.py"])
    assert "Nenhum achado" in md


def test_dado_finding_critical_quando_render_entao_bloquear_merge():
    """Achado crítico → recomendação 'BLOQUEAR'."""
    findings = [{
        "severity": "critical", "category": "security",
        "file": "backend/foo.py", "line": 2,
        "issue": "senha hardcoded", "suggestion": "use env var",
    }]
    md = smr._render_report(findings, _FAKE_DIFF, ["backend/foo.py"])
    assert "BLOQUEAR" in md
    assert "[2º-Modelo]" in md
    assert "senha hardcoded" in md
    assert "critical" in md


def test_dado_finding_low_quando_render_entao_ok_para_merge():
    """Achados só 'low'/'nit' → recomendação 'ok para merge'."""
    findings = [{
        "severity": "nit", "category": "style",
        "file": "backend/foo.py", "line": 5,
        "issue": "indent inconsistente", "suggestion": "ajustar",
    }]
    md = smr._render_report(findings, _FAKE_DIFF, ["backend/foo.py"])
    assert "ok para merge" in md
    assert "🔴 BLOQUEAR" not in md


def test_dado_finding_quando_render_entao_tem_prefixo_2_modelo():
    """Cada achado deve ter prefixo `[2º-Modelo]` no título."""
    findings = [{
        "severity": "high", "category": "bug",
        "file": "x.py", "line": 1, "issue": "x", "suggestion": "y",
    }]
    md = smr._render_report(findings, _FAKE_DIFF, ["x.py"])
    assert md.count("[2º-Modelo]") >= 2  # cabeçalho + achado


# ===========================================================
# run_review — orquestração
# ===========================================================

def test_dado_diff_vazio_quando_run_review_entao_exit_zero():
    """Diff vazio: retorna 0 sem chamar LLM."""
    path, code = smr.run_review("")
    assert path is None
    assert code == 0


def test_dado_dry_run_quando_run_review_entao_nao_chama_llm(capsys):
    """`dry_run=True` apenas imprime o prompt, não bate em Ollama."""
    with patch("second_model_review._call_reviewer_via_ollama") as mock_llm:
        path, code = smr.run_review(_FAKE_DIFF, dry_run=True)
        mock_llm.assert_not_called()
    assert code == 0


def test_dado_findings_criticos_quando_run_review_entao_exit_2(tmp_path, monkeypatch):
    """Achado critical/high → exit code 2 (bloquear merge)."""
    monkeypatch.setattr(smr, "_REVIEWS_DIR", tmp_path / "reviews")
    with patch("second_model_review._call_reviewer_via_ollama") as mock_llm:
        mock_llm.return_value = {
            "findings": [{
                "severity": "high", "category": "security",
                "file": "x.py", "line": 1,
                "issue": "SQL injection", "suggestion": "use parameterized",
            }]
        }
        path, code = smr.run_review(_FAKE_DIFF)
    assert code == 2
    assert path is not None
    assert path.exists()


def test_dado_findings_apenas_low_quando_run_review_entao_exit_0(tmp_path, monkeypatch):
    """Sem critical/high → exit 0."""
    monkeypatch.setattr(smr, "_REVIEWS_DIR", tmp_path / "reviews")
    with patch("second_model_review._call_reviewer_via_ollama") as mock_llm:
        mock_llm.return_value = {"findings": [{
            "severity": "low", "category": "style",
            "file": "x.py", "line": 1, "issue": "nit", "suggestion": "tweak",
        }]}
        _, code = smr.run_review(_FAKE_DIFF)
    assert code == 0


def test_dado_llm_offline_quando_run_review_entao_exit_1(tmp_path, monkeypatch):
    """Ollama indisponível → exit 1, relatório NÃO criado."""
    monkeypatch.setattr(smr, "_REVIEWS_DIR", tmp_path / "reviews")
    with patch("second_model_review._call_reviewer_via_ollama") as mock_llm:
        mock_llm.return_value = {"error": "Conexão recusada"}
        path, code = smr.run_review(_FAKE_DIFF)
    assert code == 1
    assert path is None


def test_dado_nenhum_finding_quando_run_review_entao_exit_0(tmp_path, monkeypatch):
    """Reviewer não encontrou nada → exit 0."""
    monkeypatch.setattr(smr, "_REVIEWS_DIR", tmp_path / "reviews")
    with patch("second_model_review._call_reviewer_via_ollama") as mock_llm:
        mock_llm.return_value = {"findings": []}
        path, code = smr.run_review(_FAKE_DIFF)
    assert code == 0
    assert path is not None  # relatório criado, só sem findings


# ===========================================================
# _call_reviewer_via_ollama — chama HTTP real (mockado)
# ===========================================================

def test_dado_ollama_responde_quando_call_reviewer_entao_parse_json():
    """Quando Ollama responde com JSON válido, parse retorna o dict."""
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {"response": '{"findings": [{"severity": "low"}]}'}
    with patch("second_model_review.requests.post", return_value=fake_resp):
        result = smr._call_reviewer_via_ollama("prompt", model="llama3.2", host="http://x")
    assert "findings" in result
    assert result["findings"][0]["severity"] == "low"


def test_dado_ollama_responde_500_quando_call_reviewer_entao_erro():
    """HTTP 500 → retorna dict com chave 'error'."""
    fake_resp = MagicMock()
    fake_resp.status_code = 500
    fake_resp.text = "internal server error"
    with patch("second_model_review.requests.post", return_value=fake_resp):
        result = smr._call_reviewer_via_ollama("prompt")
    assert "error" in result
    assert "500" in result["error"]


def test_dado_ollama_retorna_lixo_quando_call_reviewer_entao_erro_json():
    """Resposta sem JSON válido → retorna error + raw_response."""
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {"response": "isso não é JSON {{"}
    with patch("second_model_review.requests.post", return_value=fake_resp):
        result = smr._call_reviewer_via_ollama("prompt")
    assert "error" in result
    assert "raw_response" in result
