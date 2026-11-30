"""D-9 — Auditoria de acesso a diretórios externos via REVERSA_ALLOWED_ROOTS.

Quando um path é aceito por _validate_local_path SÓ porque está sob um root
externo autorizado em REVERSA_ALLOWED_ROOTS (fora de PROJECTS_PATH/_workspaces),
o sistema deve emitir um logger.warning de AUDITORIA para rastreabilidade.

Paths internos (sob PROJECTS_PATH) NÃO devem gerar esse aviso.

(Teste de regressão criado após o workflow de correção de débitos — o agente
D-9 aplicou o código mas foi interrompido antes de escrever este teste.)
"""
from __future__ import annotations

import logging

import pytest
from fastapi import HTTPException


def test_d9_path_externo_autorizado_emite_auditoria(tmp_path, monkeypatch, caplog):
    """Path sob root externo (REVERSA_ALLOWED_ROOTS) → warning de AUDITORIA."""
    import backend.config
    programa = tmp_path / "ProgramaInstalado"
    programa.mkdir()
    # Autoriza o tmp_path (externo a PROJECTS_PATH) como root permitido
    monkeypatch.setattr(backend.config, "REVERSA_ALLOWED_ROOTS", [str(tmp_path)])

    from backend.routers.reversa import _validate_local_path

    with caplog.at_level(logging.WARNING, logger="backend.routers.reversa"):
        resolved = _validate_local_path(str(programa))

    # O path é aceito (feature opt-in continua funcionando)
    assert resolved == programa.resolve()
    # E gerou um aviso de auditoria
    msgs = " ".join(r.getMessage() for r in caplog.records)
    assert "AUDITORIA" in msgs, f"Esperava warning de auditoria, logs: {msgs!r}"


def test_d9_subpasta_profunda_externa_tambem_audita(tmp_path, monkeypatch, caplog):
    """Subpasta profunda de um root externo também é auditada."""
    import backend.config
    deep = tmp_path / "App" / "bin" / "x"
    deep.mkdir(parents=True)
    monkeypatch.setattr(backend.config, "REVERSA_ALLOWED_ROOTS", [str(tmp_path)])

    from backend.routers.reversa import _validate_local_path

    with caplog.at_level(logging.WARNING, logger="backend.routers.reversa"):
        _validate_local_path(str(deep))

    msgs = " ".join(r.getMessage() for r in caplog.records)
    assert "AUDITORIA" in msgs


def test_d9_path_interno_NAO_audita(tmp_path, monkeypatch, caplog):
    """Path sob PROJECTS_PATH (interno) NÃO gera aviso de auditoria.

    Simulamos PROJECTS_PATH = tmp_path e analisamos uma subpasta dele;
    como é root interno, não deve haver warning de auditoria.
    """
    import backend.config
    import backend.routers.reversa as rev

    projetos = tmp_path / "Projetos"
    sub = projetos / "MeuRepo"
    sub.mkdir(parents=True)

    # PROJECTS_PATH é lido dentro de _validate_local_path via import local de
    # backend.config.PROJECTS_PATH — então fazemos monkeypatch no módulo config.
    monkeypatch.setattr(backend.config, "PROJECTS_PATH", str(projetos))
    monkeypatch.setattr(backend.config, "REVERSA_ALLOWED_ROOTS", [])

    with caplog.at_level(logging.WARNING, logger="backend.routers.reversa"):
        resolved = rev._validate_local_path(str(sub))

    assert resolved == sub.resolve()
    msgs = " ".join(r.getMessage() for r in caplog.records)
    assert "AUDITORIA" not in msgs, (
        f"Path interno não deveria gerar auditoria, logs: {msgs!r}"
    )


def test_d9_path_fora_de_tudo_continua_bloqueado(tmp_path, monkeypatch):
    """Sem root externo autorizado, path fora de PROJECTS_PATH → HTTP 400
    (comportamento do sandbox preservado; auditoria não enfraquece o bloqueio)."""
    import backend.config
    fora = tmp_path / "naoAutorizado"
    fora.mkdir()
    monkeypatch.setattr(backend.config, "REVERSA_ALLOWED_ROOTS", [])

    from backend.routers.reversa import _validate_local_path

    with pytest.raises(HTTPException) as exc:
        _validate_local_path(str(fora))
    assert exc.value.status_code == 400
