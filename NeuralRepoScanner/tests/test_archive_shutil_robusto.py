"""Regressao: prepare_upload_workspace imune a remocao do global `shutil`.

Contexto: relato de `NameError: name 'shutil' is not defined` em
`prepare_upload_workspace` (linha do `shutil.rmtree`) sob ordenacao aleatoria
de testes (`pytest-randomly`). A causa provavel e poluicao transitoria do
`__dict__` do modulo (algum teste que faz `delattr`/`monkeypatch` do nome
`shutil` em `backend.archive_handler` sem restaurar, ou janela de edicao).

Defesa-em-profundidade aplicada: `prepare_upload_workspace` faz um
`import shutil` LOCAL como primeira linha, rebindando o nome a partir de
`sys.modules['shutil']` (sempre integro) — imune a qualquer remocao do nome no
escopo do modulo.

Estes testes sao deterministas (sem dependencia de seed). O primeiro FALHA com
o codigo antigo (prova o modo de falha) e PASSA com o `import` local.
"""
from __future__ import annotations

from pathlib import Path

import backend.archive_handler as ah


def test_prepare_upload_workspace_imune_a_remocao_do_shutil(monkeypatch, tmp_path: Path):
    """Simula o vazamento cross-test: remove o atributo `shutil` do modulo e
    forca o ramo `target.exists()` (rmtree). Sem o import local, isso levanta
    `NameError`. Com o import local, a funcao reseta o workspace normalmente.

    monkeypatch.delattr restaura o atributo no teardown — sem poluir a suite.
    """
    # Remove o nome `shutil` do __dict__ do modulo (simula poluicao cross-test).
    monkeypatch.delattr(ah, "shutil", raising=False)

    base = tmp_path / "_workspaces"
    base.mkdir(parents=True, exist_ok=True)

    # Pre-cria o target upload_<safe> com um arquivo stale para FORCAR
    # target.exists()=True e, portanto, o caminho do rmtree.
    safe = ah._safe_archive_name("Repo.zip")
    target_pre = (base / f"upload_{safe}").resolve()
    target_pre.mkdir(parents=True, exist_ok=True)
    stale = target_pre / "stale.txt"
    stale.write_text("conteudo antigo", encoding="utf-8")
    assert stale.exists()

    # NAO deve levantar NameError mesmo sem o global `shutil`.
    result = ah.prepare_upload_workspace("Repo.zip", base)

    # Target existe (recriado) e o arquivo stale foi removido (reset efetivo).
    assert result.exists()
    assert result == target_pre
    assert not stale.exists()
    assert not any(result.iterdir())  # diretorio limpo apos o reset


def test_prepare_upload_workspace_sanidade_sem_target_preexistente(tmp_path: Path):
    """Sanidade: chamada normal (sem target pre-existente) cria a pasta isolada."""
    base = tmp_path / "_workspaces"
    base.mkdir(parents=True, exist_ok=True)

    result = ah.prepare_upload_workspace("OutroRepo.zip", base)

    assert result.exists()
    assert result.is_dir()
    safe = ah._safe_archive_name("OutroRepo.zip")
    assert result == (base / f"upload_{safe}").resolve()
