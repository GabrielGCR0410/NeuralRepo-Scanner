"""TDD (RED) — Endpoint admin de autorização de pasta para Reversa Local.

Feature "Reversa Local UI": permitir informar QUALQUER caminho do computador na
tela e, se estiver fora do sandbox, autorizá-lo (admin/loopback) e analisar.
Plano: reversa-local-ui.md.

Estes testes definem o CONTRATO do novo endpoint `POST /api/reversa/authorize_path`
ANTES da implementação (Test-Driven Development). Enquanto o endpoint não existe,
TODOS falham e são marcados `xfail(strict=True)` — a suíte segue VERDE. Ao
implementar, eles passam (XPASS) e o `strict` OBRIGA remover este marcador: é a
catraca do TDD que impede esquecer de "fechar" o ciclo RED→GREEN.

Air-gapped: sem rede; usa `tmp_path` (fora de D:\\Projetos) e monkeypatch.
Imports dos símbolos NOVOS ficam DENTRO dos testes para não quebrar a coleta
antes da implementação.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client():
    from backend.app import app
    return TestClient(app)


@pytest.fixture(autouse=True)
def _isola_estado_global():
    """Snapshot/restore do estado mutável de módulo para não vazar entre testes.

    O projeto roda pytest-randomly; isolamento é obrigatório. Os símbolos podem
    ainda não existir (pré-implementação) — por isso os getattr/hasattr guardam.
    """
    from backend.routers import reversa as r
    roots_antes = set(getattr(r, "_RUNTIME_ALLOWED_ROOTS", set()))
    deny_antes = list(getattr(r, "_AUTHORIZE_DENYLIST", []))
    container_antes = list(getattr(r, "_AUTHORIZE_CONTAINER_ROOTS", []))
    yield
    if hasattr(r, "_RUNTIME_ALLOWED_ROOTS"):
        r._RUNTIME_ALLOWED_ROOTS.clear()
        r._RUNTIME_ALLOWED_ROOTS.update(roots_antes)
    if hasattr(r, "_AUTHORIZE_DENYLIST"):
        r._AUTHORIZE_DENYLIST[:] = deny_antes
    if hasattr(r, "_AUTHORIZE_CONTAINER_ROOTS"):
        r._AUTHORIZE_CONTAINER_ROOTS[:] = container_antes


def test_authorize_path_rota_registrada():
    # Deve existir uma rota POST registrada nesse path. RED: ainda não existe
    # (um POST cru hoje devolve 405, pois o segmento casa com um padrão GET).
    from backend.app import app
    rotas_post = {
        getattr(r, "path", None)
        for r in app.routes
        if "POST" in getattr(r, "methods", set())
    }
    assert "/api/reversa/authorize_path" in rotas_post


def test_authorize_libera_pasta_fora_do_sandbox(client, tmp_path):
    """Antes da autorização, _validate_local_path recusa um path fora do sandbox;
    depois do POST /authorize_path, o mesmo path passa a ser aceito."""
    from fastapi import HTTPException
    from backend.routers.reversa import _validate_local_path

    alvo = tmp_path / "MeuApp"
    alvo.mkdir()

    # Arrange/Assert (pré-condição): fora do sandbox → recusado.
    with pytest.raises(HTTPException):
        _validate_local_path(str(alvo))

    # Act: autoriza pela API (admin via TestClient loopback).
    resp = client.post("/api/reversa/authorize_path", json={"path": str(alvo)})
    assert resp.status_code == 200
    data = resp.json()
    assert data.get("authorized") is True

    # Assert: agora o sandbox aceita o mesmo path.
    validado = _validate_local_path(str(alvo))
    assert str(validado).lower() == str(alvo.resolve()).lower()


def test_authorize_rejeita_path_inexistente(client, tmp_path):
    inexistente = tmp_path / "nao_existe_123"
    resp = client.post("/api/reversa/authorize_path", json={"path": str(inexistente)})
    assert resp.status_code == 400


def test_authorize_rejeita_denylist_os(client, tmp_path, monkeypatch):
    """Path sob a denylist de pastas críticas do SO → 403.

    A denylist é injetada via monkeypatch para ser determinística e
    multiplataforma (não depende de C:\\Windows existir no ambiente de teste).
    """
    from backend.routers import reversa as r

    proibida = tmp_path / "sistema_critico"
    proibida.mkdir()
    monkeypatch.setattr(
        r, "_AUTHORIZE_DENYLIST", [str(proibida.resolve()).lower()], raising=True
    )

    resp = client.post("/api/reversa/authorize_path", json={"path": str(proibida)})
    assert resp.status_code == 403


def test_authorize_libera_subpasta_de_container_root(client, tmp_path, monkeypatch):
    """Raiz-CONTÊINER (ex.: WindowsApps): a RAIZ é negada, mas a subpasta de um
    app específico é autorizável.

    Bug do seletor de programas instalados: os apps da Microsoft Store vivem sob
    `C:\\Program Files\\WindowsApps`, que era negado como subárvore inteira — então
    NENHUM app da Store podia ser revertido pelo botão da UI. A correção trata
    WindowsApps como raiz-contêiner (raiz negada, subpasta liberada).
    """
    from backend.routers import reversa as r

    container = tmp_path / "WindowsApps"
    container.mkdir()
    app_dir = container / "Claude_1.0_x64__abc"
    app_dir.mkdir()
    monkeypatch.setattr(
        r, "_AUTHORIZE_CONTAINER_ROOTS", [str(container.resolve()).lower()], raising=True
    )
    # A denylist dura não deve interferir (o container não está nela).
    monkeypatch.setattr(r, "_AUTHORIZE_DENYLIST", [], raising=True)

    resp = client.post("/api/reversa/authorize_path", json={"path": str(app_dir)})
    assert resp.status_code == 200
    assert resp.json().get("authorized") is True


def test_authorize_nega_raiz_container_inteira(client, tmp_path, monkeypatch):
    """A RAIZ-contêiner inteira (ex.: o próprio WindowsApps) continua proibida —
    só subpastas de apps específicos são liberadas, nunca a árvore toda."""
    from backend.routers import reversa as r

    container = tmp_path / "WindowsApps"
    container.mkdir()
    monkeypatch.setattr(
        r, "_AUTHORIZE_CONTAINER_ROOTS", [str(container.resolve()).lower()], raising=True
    )
    monkeypatch.setattr(r, "_AUTHORIZE_DENYLIST", [], raising=True)

    resp = client.post("/api/reversa/authorize_path", json={"path": str(container)})
    assert resp.status_code == 403


def test_authorize_requer_admin_token(client, tmp_path, monkeypatch):
    """Com ADMIN_TOKEN setado e SEM o header X-Admin-Token → 401.

    Prova que o endpoint está protegido por Depends(require_admin) (camada 2).
    require_admin lê ADMIN_TOKEN de backend.config em tempo de chamada.
    """
    import backend.config as cfg

    alvo = tmp_path / "app2"
    alvo.mkdir()
    monkeypatch.setattr(cfg, "ADMIN_TOKEN", "segredo-admin", raising=False)

    resp = client.post("/api/reversa/authorize_path", json={"path": str(alvo)})
    assert resp.status_code == 401
