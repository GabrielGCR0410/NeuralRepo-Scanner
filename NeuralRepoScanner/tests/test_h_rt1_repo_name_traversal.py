"""H-RT-1 — Path traversal nos path-params `repo_name` dos endpoints /api/reversa/*.

Origem: auditoria de segurança. O helper `_validate_repo_name_safe` já existia em
`backend/routers/reversa.py` (regex `[A-Za-z0-9._-]{1,200}` + bloqueio de `..`),
mas era chamado APENAS em `reversa_artifacts`. Os outros 9 handlers passavam o
`repo_name` CRU adiante, permitindo que um atacante enviasse `..`/`..%5cx` e fizesse
o orchestrator montar `sdd_base / repo_name` apontando para FORA do sandbox Reversa
(enumeração de diretórios / information disclosure via 404/200).

Correção em duas camadas:
  1. Router (primária): cada handler com `{repo_name}` no path agora chama
     `repo_name = _validate_repo_name_safe(repo_name)` como primeira instrução.
  2. Orchestrator (defesa-em-profundidade): guards `_guard_sdd`/`_guard_state`
     rejeitam, por CONTENÇÃO via realpath (`is_within_root`), qualquer token que
     escape de `sdd_base`/`state_base` — mesmo que um caller futuro esqueça a
     validação do router. NÃO usam regex de charset (não rebaixam nomes legítimos
     já em disco como `meu-repo.v1` ou `repo__cli_src`).

Estes testes são 100% determinísticos: o orchestrator é instanciado com bases
dentro de `tmp_path` (sem rede, sem Ollama, sem DB).

Estilo: AAA, nomes comportamentais em PT-BR.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException

from backend.reversa_orchestrator import ReversaOrchestrator
from backend.routers.reversa import _validate_repo_name_safe


# Tokens de traversal que devem ser SEMPRE recusados (variações de `..`).
# `..\x` só é traversal no Windows: no Linux/macOS a barra invertida é um caractere
# comum, e o token vira um arquivo chamado `..\x` DENTRO da base (o guard por
# realpath aceita, corretamente). O router recusa `..\x` em qualquer plataforma
# pela regex de charset (test_helper_levanta_400_para_token_perigoso).
_TOKENS_MALICIOSOS = [
    "..",
    pytest.param("..\\x", marks=pytest.mark.skipif(
        sys.platform != "win32", reason="barra invertida só separa caminho no Windows")),
    "../x",
    "../../etc",
    "a/../../b",
]

# Nomes legítimos que DEVEM continuar passando (resolvem dentro do sandbox).
_TOKENS_LEGITIMOS = ["meu-repo.v1", "repo__cli_src", "owner_repo", "abc.def-123"]


def _orch(tmp_path: Path) -> ReversaOrchestrator:
    """Instancia o orquestrador com TODAS as bases dentro de tmp_path."""
    return ReversaOrchestrator(
        workspace_dir=str(tmp_path / "ws"),
        sdd_base=str(tmp_path / "sdd"),
        state_base=str(tmp_path / "state"),
    )


# ===========================================================================
# Orchestrator — guards de contenção (defesa-em-profundidade)
# ===========================================================================
@pytest.mark.parametrize("token", _TOKENS_MALICIOSOS)
def test_get_status_recusa_token_de_traversal(tmp_path: Path, token: str):
    # Arrange
    orch = _orch(tmp_path)
    # Act + Assert — antes do fix, get_status('..') enumerava sdd_base.parent.
    with pytest.raises(ValueError):
        orch.get_status(token)


@pytest.mark.parametrize("token", _TOKENS_MALICIOSOS)
def test_reset_state_recusa_token_de_traversal(tmp_path: Path, token: str):
    orch = _orch(tmp_path)
    with pytest.raises(ValueError):
        orch.reset_state(token)


@pytest.mark.parametrize("token", _TOKENS_MALICIOSOS)
def test_get_clarifications_recusa_token_de_traversal(tmp_path: Path, token: str):
    orch = _orch(tmp_path)
    with pytest.raises(ValueError):
        orch.get_clarifications(token)


@pytest.mark.parametrize("token", _TOKENS_MALICIOSOS)
def test_apply_clarifications_recusa_token_de_traversal(tmp_path: Path, token: str):
    orch = _orch(tmp_path)
    with pytest.raises(ValueError):
        orch.apply_clarifications(token, {"q1": "resposta"})


@pytest.mark.parametrize("token", _TOKENS_MALICIOSOS)
def test_uninstall_recusa_token_de_traversal(tmp_path: Path, token: str):
    orch = _orch(tmp_path)
    with pytest.raises(ValueError):
        orch.uninstall(token)


@pytest.mark.parametrize("token", _TOKENS_MALICIOSOS)
def test_export_diagrams_recusa_token_de_traversal(tmp_path: Path, token: str):
    orch = _orch(tmp_path)
    with pytest.raises(ValueError):
        orch.export_diagrams(token)


def test_guard_recusa_token_vazio(tmp_path: Path):
    # Arrange — token vazio também não pode montar path.
    orch = _orch(tmp_path)
    # Act + Assert
    with pytest.raises(ValueError):
        orch.get_status("")
    with pytest.raises(ValueError):
        orch.reset_state("   ")


@pytest.mark.parametrize("token", _TOKENS_LEGITIMOS)
def test_nomes_legitimos_continuam_passando_no_orchestrator(tmp_path: Path, token: str):
    """Regressão: nomes válidos resolvem DENTRO do sandbox e NÃO são recusados.

    `get_status` de um repo inexistente (mas com nome legítimo) deve retornar o
    envelope de status normalmente — sem ValueError — provando que a contenção
    por realpath aceita qualquer token que fique sob a base.
    """
    orch = _orch(tmp_path)
    status = orch.get_status(token)
    assert status["repo_name"] == token
    # Pasta não existe ainda → lista de artefatos vazia, mas sem exceção.
    assert status["artifact_files"] == []


def test_state_file_e_clarifications_file_contidos_para_token_malicioso(tmp_path: Path):
    """Os path-builders de baixo nível também recusam tokens de traversal."""
    orch = _orch(tmp_path)
    with pytest.raises(ValueError):
        orch._state_file("..")
    with pytest.raises(ValueError):
        # Separador da plataforma: `..\x` no Windows, `../x` no Linux/macOS.
        orch._clarifications_file(".." + os.sep + "x")


# ===========================================================================
# Router — helper de validação `_validate_repo_name_safe`
# ===========================================================================
@pytest.mark.parametrize("token", ["..", "../x", "..\\x", "a/b", "a\\b", "../../etc"])
def test_helper_levanta_400_para_token_perigoso(token: str):
    with pytest.raises(HTTPException) as ei:
        _validate_repo_name_safe(token)
    assert ei.value.status_code == 400


def test_helper_levanta_400_para_vazio():
    with pytest.raises(HTTPException) as ei:
        _validate_repo_name_safe("")
    assert ei.value.status_code == 400


@pytest.mark.parametrize("token", _TOKENS_LEGITIMOS)
def test_helper_aceita_nome_legitimo(token: str):
    assert _validate_repo_name_safe(token) == token


# ===========================================================================
# Integração via TestClient — GET /api/reversa/status/{repo_name}
# ===========================================================================
@pytest.fixture
def client():
    from fastapi.testclient import TestClient
    from backend.app import app
    return TestClient(app)


@pytest.mark.parametrize(
    "url",
    [
        "/api/reversa/status/..",
        "/api/reversa/status/..%2e",          # `...` codificado parcialmente
        "/api/reversa/status/%2e%2e",         # `..` URL-encoded
        "/api/reversa/status/..%5cx",         # `..\x` URL-encoded
    ],
)
def test_endpoint_status_nao_retorna_200_com_enumeracao(client, url: str):
    """O endpoint NÃO deve responder 200 enumerando algo fora do sandbox.

    Aceitamos 400 (validação) ou 404 (rota não casa / não encontrado) — o que
    importa é NÃO devolver 200 com listagem de diretório externo.
    """
    r = client.get(url)
    assert r.status_code != 200, f"{url} retornou 200 (enumeração indevida): {r.text[:200]}"
    assert r.status_code in (400, 404), f"{url} retornou status inesperado {r.status_code}"


def test_endpoint_status_com_nome_legitimo_responde_200(client):
    """Regressão: um nome legítimo (mesmo sem artefatos) responde 200 com envelope."""
    r = client.get("/api/reversa/status/repo-inexistente.v1")
    assert r.status_code == 200
    body = r.json()
    assert body["repo_name"] == "repo-inexistente.v1"


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
