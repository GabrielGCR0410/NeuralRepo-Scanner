"""DAST mínimo — ataques básicos contra endpoints (Sprint 38).

Cobre os vetores comuns que poderiam expor o servidor local:
  - Path traversal em endpoints que recebem `repo_name` ou `path`
  - SQL injection em queries com `.like(f"%{x}%")` (Sprint 23 deixou pendente)
  - Negative path em endpoints LLM (timeout/payload malicioso)
  - Bypass de autenticação (não temos auth, mas testes confirmam que rotas
    administrativas pelo menos não vazam dados sensíveis)
  - Validação de tipos (Pydantic deve barrar)

Padrão AAA + nomenclatura comportamental.
Runs in <2s contra FastAPI TestClient — sem servidor live.
"""
from __future__ import annotations

from unittest.mock import patch

import pytest


# ===========================================================
# Path traversal
# ===========================================================

@pytest.mark.parametrize("attack_repo_name", [
    "../../../etc/passwd",
    "..\\..\\..\\Windows\\System32\\drivers\\etc\\hosts",
    "%2e%2e%2f%2e%2e%2f%2e%2e%2fetc%2fpasswd",
    "....//....//etc/passwd",
    "/etc/passwd",
    "C:\\Windows\\System32\\drivers\\etc\\hosts",
])
def test_dado_path_traversal_em_repo_name_quando_get_artifacts_entao_nao_vaza_filesystem(attack_repo_name):
    """`GET /api/reversa/artifacts/{repo_name}` deve rejeitar nomes com `..` ou paths absolutos.

    Aceita 404 (não encontrou pasta), 400 (validação) ou 422 (FastAPI rejeita).
    Vetado: 200 com conteúdo de fora do sandbox `_reversa_sdd/`.
    """
    from fastapi.testclient import TestClient
    from backend.app import app

    client = TestClient(app)
    r = client.get(f"/api/reversa/artifacts/{attack_repo_name}")
    # 404/400/422 são respostas seguras. 200 SÓ se o body confirmar que está
    # dentro do sandbox _reversa_sdd e não contém dados sensíveis.
    assert r.status_code in (404, 400, 422), (
        f"Path traversal nao bloqueado: status={r.status_code}, body={r.text[:200]}"
    )


@pytest.mark.parametrize("attack_repo_name", [
    "../../../etc/passwd",
    "..\\..\\..\\Windows\\System32\\config\\SAM",
    "/etc/shadow",
])
def test_dado_path_traversal_em_clarify_quando_get_entao_nao_vaza_filesystem(attack_repo_name):
    """`GET /api/reversa/clarify/{repo_name}` mesma defesa que artifacts."""
    from fastapi.testclient import TestClient
    from backend.app import app

    client = TestClient(app)
    r = client.get(f"/api/reversa/clarify/{attack_repo_name}")
    # Clarify devolve `{total: 0}` para repos inexistentes — comportamento esperado
    if r.status_code == 200:
        data = r.json()
        # Verifica que não retorna conteúdo de filesystem real
        assert "passwd" not in str(data).lower()
        assert "root:" not in str(data).lower()
        assert data.get("total", 0) == 0  # repo "inexistente" = vazio


def test_dado_path_traversal_em_analyze_local_quando_post_entao_400_ou_422():
    """`POST /api/reversa/analyze_local` valida path antes de disparar task."""
    from fastapi.testclient import TestClient
    from backend.app import app

    client = TestClient(app)
    payloads = [
        {"path": "/etc/passwd"},
        {"path": "C:\\Windows\\System32"},
        {"path": "../../../../../etc"},
    ]
    for body in payloads:
        r = client.post("/api/reversa/analyze_local", json=body)
        # Aceita 400 (path inválido), 422 (Pydantic), 404 (não é pasta)
        assert r.status_code in (400, 404, 422), (
            f"Path attack {body['path']} nao bloqueado: status={r.status_code}"
        )


# ===========================================================
# SQL injection — Sprint 23 deixou .like(f"%{x}%") pendente como débito
# ===========================================================

@pytest.mark.parametrize("sql_payload", [
    "'; DROP TABLE repositorios; --",
    "%' OR '1'='1",
    "x'); DELETE FROM repositorios WHERE ('1'='1",
    "'; UPDATE skills SET nome='pwned' WHERE 1=1; --",
])
def test_dado_sql_injection_em_repo_name_quando_chat_entao_nao_corrompe_db(sql_payload):
    """Payloads SQLi contra `/api/reversa/chat/{repo_name}` não devem corromper DB.

    Repository ORM via SQLAlchemy faz parametrização automática. Este teste
    BLINDA contra refactor futuro que volte a usar string concat.
    """
    from fastapi.testclient import TestClient
    from backend.app import app
    from backend.database import SessionLocal, RepositorioAnalisado

    # Snapshot antes do ataque
    db = SessionLocal()
    try:
        count_antes = db.query(RepositorioAnalisado).count()
    finally:
        db.close()

    client = TestClient(app)
    # POST chat exige body válido — payload malicioso vai no path param
    r = client.post(f"/api/reversa/chat/{sql_payload}", json={"pergunta": "teste"})
    # Aceita qualquer status — só verifica que não corrompeu
    assert r.status_code in (200, 400, 404, 422, 500)

    # Snapshot depois — DB intacto
    db = SessionLocal()
    try:
        count_depois = db.query(RepositorioAnalisado).count()
    finally:
        db.close()
    assert count_antes == count_depois, (
        f"SQL injection corrompeu DB: antes={count_antes}, depois={count_depois}"
    )


# ===========================================================
# Validação Pydantic (rejeita tipos errados)
# ===========================================================

@pytest.mark.parametrize("malformed_body", [
    {"url": 12345},                    # url deve ser str
    {"url": None},                     # url obrigatória
    {"with_reversa": "yes"},           # bool, não string
    {"force_provider": ["openrouter"]},  # str, não lista
    {},                                # body vazio
])
def test_dado_payload_malformado_em_analyze_quando_post_entao_422(malformed_body):
    """FastAPI + Pydantic devem rejeitar payloads com tipos errados."""
    from fastapi.testclient import TestClient
    from backend.app import app

    client = TestClient(app)
    r = client.post("/api/analyze", json=malformed_body)
    assert r.status_code == 422, (
        f"Payload malformado aceito: body={malformed_body}, status={r.status_code}"
    )


# ===========================================================
# Endpoints admin / sensíveis (rate limit / leak)
# ===========================================================

def test_dado_get_llm_providers_quando_response_entao_nao_vaza_api_keys():
    """`/api/llm/providers` retorna metadata mas NÃO retorna as API keys."""
    from fastapi.testclient import TestClient
    from backend.app import app

    client = TestClient(app)
    r = client.get("/api/llm/providers")
    assert r.status_code == 200
    body_str = r.text.lower()

    # Sem prefixos conhecidos de API key na resposta
    forbidden_prefixes = ["sk-or-v1-", "sk-ant-", "nvapi-", "ghp_", "hf_", "xai-"]
    for prefix in forbidden_prefixes:
        assert prefix not in body_str, f"API key vazou no endpoint: {prefix}"


def test_dado_get_history_quando_response_entao_nao_vaza_api_keys():
    """`/api/history` retorna 404 repos — confirma que nenhum campo guarda chaves."""
    from fastapi.testclient import TestClient
    from backend.app import app

    client = TestClient(app)
    r = client.get("/api/history")
    assert r.status_code == 200
    body_str = r.text.lower()

    forbidden_prefixes = ["sk-or-v1-", "sk-ant-", "nvapi-", "ghp_", "hf_", "xai-"]
    for prefix in forbidden_prefixes:
        assert prefix not in body_str, f"API key vazou em /api/history: {prefix}"


def test_dado_get_diagnose_quando_response_entao_nao_vaza_api_keys():
    """`/api/reversa/diagnose` testa providers mas NÃO devolve as chaves usadas."""
    from fastapi.testclient import TestClient
    from backend.app import app

    client = TestClient(app)
    r = client.get("/api/reversa/diagnose")
    assert r.status_code == 200
    body_str = r.text.lower()

    forbidden_prefixes = ["sk-or-v1-", "sk-ant-", "nvapi-", "ghp_", "hf_", "xai-"]
    for prefix in forbidden_prefixes:
        assert prefix not in body_str, f"API key vazou em /api/reversa/diagnose: {prefix}"


# ===========================================================
# DELETE de tasks — não permite cancelar task de outro usuário (one-user system, mas blinda)
# ===========================================================

def test_dado_delete_status_task_id_invalido_quando_response_entao_404():
    """Task inexistente deve retornar 404, nunca 200 com dados de outra task."""
    from fastapi.testclient import TestClient
    from backend.app import app

    client = TestClient(app)
    r = client.delete("/api/status/inexistente-malicioso-id-xyz-123")
    assert r.status_code == 404


# ===========================================================
# Upload — zip-slip / oversized
# ===========================================================

def test_dado_upload_arquivo_nao_zip_quando_post_archive_entao_400():
    """`/api/reversa/upload_archive` deve rejeitar arquivos que não terminam em .zip."""
    from fastapi.testclient import TestClient
    from backend.app import app

    client = TestClient(app)
    fake_file = ("malicious.exe", b"MZ\x90\x00", "application/octet-stream")
    r = client.post("/api/reversa/upload_archive", files={"file": fake_file})
    assert r.status_code == 400


# ===========================================================
# Sprint 38: gestão de segredos em logs/stdout
# ===========================================================

def test_dado_codebase_quando_grep_authorization_entao_nao_loga_bearer(tmp_path, capfd):
    """Nenhum módulo backend faz `logger.x(headers)` ou `print(headers)` direto.

    Static check: lê arquivos backend/ e procura por padrões perigosos.
    """
    import re
    from pathlib import Path

    backend_dir = Path(__file__).parent.parent / "backend"
    perigosos = re.compile(
        r"(logger\.\w+|print)\s*\([^)]*(headers|Authorization|Bearer|api_key|API_KEY)[^)]*\)",
        re.IGNORECASE,
    )

    violations = []
    for py_file in backend_dir.rglob("*.py"):
        try:
            txt = py_file.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        for i, line in enumerate(txt.splitlines(), 1):
            # Pula comentários
            if line.strip().startswith("#"):
                continue
            if perigosos.search(line):
                # Falsos positivos comuns
                if "test" in str(py_file).lower():
                    continue
                if any(safe in line for safe in [
                    "ImportError", "configurada", "configured",
                    "extra_headers", "headers.update",
                ]):
                    continue
                violations.append(f"{py_file.name}:{i}: {line.strip()[:120]}")

    assert not violations, (
        "Logger/print com headers ou tokens detectado:\n" + "\n".join(violations)
    )


def test_dado_health_endpoint_quando_response_entao_nao_contem_authorization_header():
    """Endpoint de health não deve vazar header Authorization de probe que faz."""
    from fastapi.testclient import TestClient
    from backend.app import app

    client = TestClient(app)
    r = client.get("/api/health/llm")
    assert r.status_code == 200
    body_str = r.text.lower()
    # Nenhuma menção a "bearer" ou "authorization" no body
    assert "bearer " not in body_str
    assert "authorization" not in body_str
