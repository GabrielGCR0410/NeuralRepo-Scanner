"""Testes TDD para `backend/unpackers/safe_extract.py` (Sprint 1).

Contencao de path compartilhada entre os unpackers. Espelha o padrao de
sandbox de `_validate_local_path` (comparacao case-insensitive no Windows)
e o `skipped` de `archive_handler.py` (o caller decide pular).

Estilo: AAA (Arrange-Act-Assert), nomes comportamentais em PT-BR.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from backend.unpackers.safe_extract import (
    PathEscapeError,
    is_within_root,
    safe_join,
)


def test_dado_filho_dentro_da_raiz_quando_verifica_entao_retorna_true(tmp_path: Path):
    # Arrange
    root = tmp_path / "root"
    child = root / "sub" / "file.txt"
    child.parent.mkdir(parents=True)
    child.write_text("x")

    # Act / Assert
    assert is_within_root(str(child), str(root)) is True


def test_dado_a_propria_raiz_quando_verifica_entao_retorna_true(tmp_path: Path):
    # Arrange
    root = tmp_path / "root"
    root.mkdir()

    # Act / Assert — conter inclui ser igual a raiz
    assert is_within_root(str(root), str(root)) is True


def test_dado_filho_fora_da_raiz_quando_verifica_entao_retorna_false(tmp_path: Path):
    # Arrange
    root = tmp_path / "root"
    root.mkdir()
    fora = tmp_path / "outro" / "file.txt"
    fora.parent.mkdir(parents=True)
    fora.write_text("x")

    # Act / Assert
    assert is_within_root(str(fora), str(root)) is False


def test_dado_prefixo_parecido_quando_verifica_entao_retorna_false(tmp_path: Path):
    """`root_evil` NAO esta sob `root` apesar do prefixo textual identico."""
    # Arrange
    root = tmp_path / "root"
    root.mkdir()
    sibling = tmp_path / "root_evil"
    sibling.mkdir()

    # Act / Assert — comparacao por componente (root + os.sep), nao startswith puro
    assert is_within_root(str(sibling), str(root)) is False


def test_dado_membro_simples_quando_safe_join_entao_resolve_sob_a_raiz(tmp_path: Path):
    # Arrange
    root = tmp_path / "dest"
    root.mkdir()

    # Act
    resultado = safe_join(str(root), "a/b/c.txt")

    # Assert
    assert is_within_root(str(resultado), str(root))
    assert resultado == (root.resolve() / "a" / "b" / "c.txt")


def test_dado_membro_com_dotdot_quando_safe_join_entao_levanta_path_escape(tmp_path: Path):
    # Arrange
    root = tmp_path / "dest"
    root.mkdir()

    # Act / Assert
    with pytest.raises(PathEscapeError):
        safe_join(str(root), "../escape.txt")


def test_dado_membro_absoluto_quando_safe_join_entao_levanta_path_escape(tmp_path: Path):
    # Arrange
    root = tmp_path / "dest"
    root.mkdir()
    absoluto = os.path.join(str(tmp_path), "fora.txt")

    # Act / Assert — caminho absoluto ignora a raiz e escapa
    with pytest.raises(PathEscapeError):
        safe_join(str(root), absoluto)
