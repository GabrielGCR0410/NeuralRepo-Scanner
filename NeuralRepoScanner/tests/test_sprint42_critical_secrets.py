"""Sprint 42.A — A3: Pre-commit hook de segredos críticos.

Testa o scanner que bloqueia padrões SEMPRE críticos, independente do
detect-secrets. Cada teste cria um arquivo temp com um padrão e verifica
que `check_critical_secrets.main([file])` retorna 1 (block).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

# Adiciona scripts/ ao path para importar o módulo
_SCRIPTS_DIR = Path(__file__).parent.parent / "scripts"
sys.path.insert(0, str(_SCRIPTS_DIR))

import check_critical_secrets as ccs  # noqa: E402


def _write_and_scan(tmp_path: Path, content: str, filename: str = "fake.py") -> int:
    f = tmp_path / filename
    f.write_text(content, encoding="utf-8")
    return ccs.main([str(f)])


# ===========================================================
# Cada padrão crítico bloqueia
# ===========================================================

def test_dado_aws_access_key_quando_scan_entao_bloqueia(tmp_path):
    """AKIA* dispara halt."""
    code = 'AWS_KEY = "AKIAIOSFODNN7EXAMPLE"\n'
    assert _write_and_scan(tmp_path, code) == 1


def test_dado_aws_temporary_key_quando_scan_entao_bloqueia(tmp_path):
    """ASIA* (sessões temporárias) dispara halt."""
    code = 'token = "ASIAY34FZKBOKMUTVV7A"\n'
    assert _write_and_scan(tmp_path, code) == 1


def test_dado_github_token_ghp_quando_scan_entao_bloqueia(tmp_path):
    """ghp_* (personal access token) dispara halt."""
    code = 'GH = "ghp_AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"\n'
    assert _write_and_scan(tmp_path, code) == 1


def test_dado_slack_bot_token_quando_scan_entao_bloqueia(tmp_path):
    """xoxb-* (Slack bot) dispara halt."""
    code = 'SLACK = "xoxb-1234567890-1234567890123-aAaAaAaAaAaAaAa"\n'
    assert _write_and_scan(tmp_path, code) == 1


def test_dado_stripe_live_secret_quando_scan_entao_bloqueia(tmp_path):
    """sk_live_* (Stripe produção) dispara halt."""
    code = 'STRIPE = "sk_live_51HXxXxXxXxXxXxXxXxXxXxXxXxXxXxXx"\n'
    assert _write_and_scan(tmp_path, code) == 1


def test_dado_pem_private_key_quando_scan_entao_bloqueia(tmp_path):
    """-----BEGIN PRIVATE KEY----- dispara halt."""
    code = """-----BEGIN RSA PRIVATE KEY-----
MIIEpAIBAAKCAQEA...fake_content...
-----END RSA PRIVATE KEY-----
"""
    assert _write_and_scan(tmp_path, code, filename="key.pem") == 1


def test_dado_db_connection_com_senha_quando_scan_entao_bloqueia(tmp_path):
    """`postgres://user:senha@host` dispara halt."""
    code = 'DB_URL = "postgres://admin:supersecret123@db.prod.com:5432/main"\n'
    assert _write_and_scan(tmp_path, code) == 1


def test_dado_google_service_account_json_quando_scan_entao_bloqueia(tmp_path):
    """JSON com `"type": "service_account"` dispara halt."""
    content = '{"type": "service_account", "private_key": "..."}\n'
    assert _write_and_scan(tmp_path, content, filename="svc.json") == 1


# ===========================================================
# Falsos positivos NÃO bloqueiam
# ===========================================================

def test_dado_placeholder_em_env_example_quando_scan_entao_nao_bloqueia(tmp_path):
    """Comentário com 'example' não bloqueia."""
    # Arquivo `.env.example` é excluído por nome, mas o teste cria outro nome.
    # Validamos o critério de comentário "example/placeholder/fake".
    code = "# Example: AKIAEXAMPLE123EXAMPLE12 (NOT a real key)\n"
    assert _write_and_scan(tmp_path, code) == 0


def test_dado_arquivo_excluido_quando_scan_entao_pula(tmp_path):
    """Arquivos em tests/snapshots/ são pulados."""
    sub = tmp_path / "tests" / "snapshots"
    sub.mkdir(parents=True)
    f = sub / "fake.json"
    f.write_text('{"key": "AKIAIOSFODNN7EXAMPLE"}\n', encoding="utf-8")
    # Path passado contém "tests/snapshots/" → deve ser pulado
    assert ccs.main([str(f)]) == 0


def test_dado_arquivo_inexistente_quando_scan_entao_nao_quebra(tmp_path):
    """Path que não existe não levanta exceção."""
    fake_path = str(tmp_path / "nao_existe.py")
    assert ccs.main([fake_path]) == 0


def test_dado_lista_vazia_de_files_quando_scan_entao_retorna_zero():
    """Sem arquivos, retorna 0 sem erro."""
    assert ccs.main([]) == 0


# ===========================================================
# Mascaramento — segredo não aparece inteiro no output
# ===========================================================

def test_dado_segredo_detectado_quando_imprime_entao_mascara(tmp_path, capsys):
    """Output mostra trecho mascarado (não o segredo inteiro)."""
    code = 'GH = "ghp_AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"\n'
    _write_and_scan(tmp_path, code)
    err = capsys.readouterr().err
    # Mostrou início + ***
    assert "ghp_AAAA" in err
    assert "***" in err
    # NÃO mostra o segredo completo
    assert "ghp_AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" not in err
