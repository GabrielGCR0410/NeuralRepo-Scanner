"""Regressao de seguranca: os walkers dos AGENTES devem ter a mesma poda de
junction/symlink por realpath que `code_graph` e `local_surveyor` ganharam na
Sprint 1b.

A feature Electron aponta `_coletar_arquivos` (usado por Archaeologist/Detective
e o mesmo `prune_walk_dirs`/`path_within_root` compartilhado por
detective/data_master/design_system/visor) para a arvore extraida — conteudo
nao confiavel. Antes deste retrofit, esse walker so podava `dirs[:]` por NOME e
o `os.walk` DESCIA numa junction NTFS apontando para fora da raiz (vazamento
verificado ao vivo: `collected=['real.py','secret.py']`).

Comportamento desta maquina (Win11/Py3.12): `mklink /J` cria junction SEM admin;
`os.path.islink(junction) == False`; `os.walk` desce nela. Logo a defesa correta
poda por `os.path.realpath` durante o walk — nao confia em `islink`.

Estilo: AAA, nomes comportamentais em PT-BR.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from backend.agents._helpers import _coletar_arquivos


def _criar_junction(link: Path, target: Path) -> bool:
    """Cria junction de diretorio `link` -> `target`. os.symlink primeiro (exige
    privilegio no Windows); fallback `mklink /J` (junction, sem admin)."""
    try:
        os.symlink(target, link, target_is_directory=True)
        return link.exists()
    except (OSError, NotImplementedError, AttributeError):
        pass
    if os.name == "nt":
        rc = os.system(f'mklink /J "{link}" "{target}" >nul 2>&1')
        return rc == 0 and link.exists()
    return False


def test_dado_dir_com_junction_externa_quando_coletar_arquivos_entao_nao_desce_nem_coleta(tmp_path: Path):
    # Arrange — pasta externa com um .py sensivel; junction DENTRO do repo
    # apontando para ela. O walker dos agentes nao pode descer na junction.
    fora = tmp_path / "externo"
    fora.mkdir()
    (fora / "secreto.py").write_text("SENHA = 'top secret'\n", encoding="utf-8")

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "main.py").write_text("def main():\n    return 1\n", encoding="utf-8")
    junction = repo / "atalho"
    if not _criar_junction(junction, fora):
        pytest.skip("junction de diretorio indisponivel (privilegio)")

    # Act
    coletados = {p.name for p in _coletar_arquivos(repo)}

    # Assert — main.py entra; secreto.py (alcancavel SO via junction) NAO.
    assert "main.py" in coletados
    assert "secreto.py" not in coletados, (
        "o walker dos agentes desceu na junction e vazou arquivo de fora da raiz"
    )


def test_dado_arvore_so_interna_quando_coletar_arquivos_entao_coleta_todos(tmp_path: Path):
    # Arrange — arvore normal com subpasta; nada aponta para fora (regressao zero).
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "pkg" / "b.py").write_text("y = 2\n", encoding="utf-8")

    # Act
    coletados = {p.name for p in _coletar_arquivos(repo)}

    # Assert — ambos os arquivos internos sao coletados.
    assert {"a.py", "b.py"} <= coletados
