"""Testes TDD — Grupo CONTAIN, achado M-11 (junction/symlink em local_context).

Antes do fix, `read_local_context`/`_scan_project` recursavam por `os.listdir`
+ `os.path.isdir` sem resolver symlinks. No Windows uma junction (`mklink /J`)
NÃO acusa `os.path.islink`, então a varredura DESCIA numa junction apontando
para fora de `PROJECTS_PATH` e injetava o conteúdo de arquivos de FORA da raiz
no contexto enviado ao LLM (vazamento de dados externos).

O fix calcula `root_real = os.path.realpath(base_path)` no topo de
`read_local_context` e valida cada dir/arquivo com
`safe_extract.path_within_root` antes de recursar/abrir. Diretório/arquivo
cujo realpath escape da raiz não é lido nem injetado. O cache TTL é mantido.

Comportamento nesta máquina (Win11/Py3.12): `mklink /J` cria junction SEM
admin; `os.path.islink(junction) == False`; a varredura recursiva desceria
nela. Logo a defesa correta é por realpath, não por `islink`.

Estilo: AAA (Arrange-Act-Assert), nomes comportamentais em PT-BR.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from backend.local_context import read_local_context


# ---------------------------------------------------------------------
# Helpers (espelham test_sprint_hardening_sinks.py)
# ---------------------------------------------------------------------

def _criar_junction(link: Path, target: Path) -> bool:
    """Cria junction de diretório `link` -> `target`. Tenta `os.symlink`
    (exige privilégio no Windows); fallback `mklink /J` (junction, sem admin).
    Retorna True se algum método funcionou."""
    try:
        os.symlink(target, link, target_is_directory=True)
        return link.exists()
    except (OSError, NotImplementedError, AttributeError):
        pass
    if os.name == "nt":
        rc = os.system(f'mklink /J "{link}" "{target}" >nul 2>&1')
        return rc == 0 and link.exists()
    return False


def _criar_symlink_arquivo(link: Path, target: Path) -> bool:
    """Cria symlink de arquivo `link` -> `target`. Retorna sucesso."""
    try:
        os.symlink(target, link)
        return link.exists() or os.path.islink(link)
    except (OSError, NotImplementedError, AttributeError):
        return False


# Marcador único, improvável de aparecer por acaso no contexto.
_SEGREDO = "SEGREDO_FORA_DA_RAIZ_M11_NAO_PODE_VAZAR"


# ---------------------------------------------------------------------
# M-11 — diretório externo via junction NÃO é lido nem injetado
# ---------------------------------------------------------------------

def test_dado_junction_de_diretorio_para_fora_quando_read_local_context_entao_nao_le_conteudo(tmp_path: Path):
    # Arrange — pasta externa com um .md sensível; raiz de projetos com 1
    # projeto que contém uma junction apontando para a pasta externa.
    fora = tmp_path / "externo"
    fora.mkdir()
    (fora / "vazado.md").write_text(_SEGREDO + "\n", encoding="utf-8")

    base = tmp_path / "Projetos"
    projeto = base / "MeuProjeto"
    projeto.mkdir(parents=True)
    (projeto / "README.md").write_text("conteudo interno legitimo\n", encoding="utf-8")

    junction = projeto / "atalho_externo"
    if not _criar_junction(junction, fora):
        pytest.skip("junction/symlink de diretório indisponível (privilégio)")

    # Act
    contexto = read_local_context(str(base), max_chars=100000)

    # Assert — o segredo de FORA da raiz nunca aparece; o interno aparece.
    assert _SEGREDO not in contexto, (
        "a varredura desceu na junction e vazou conteúdo de fora da raiz"
    )
    assert "MeuProjeto" in contexto


# ---------------------------------------------------------------------
# M-11 — projeto inteiro como junction externa na raiz NÃO é varrido
# ---------------------------------------------------------------------

def test_dado_projeto_que_e_junction_para_fora_quando_read_local_context_entao_nao_le(tmp_path: Path):
    # Arrange — pasta externa fingindo ser um "projeto"; na raiz, uma junction
    # de nível-1 (entrada de projeto) que aponta pra ela.
    fora = tmp_path / "repo_externo"
    fora.mkdir()
    (fora / "Blueprint_segredo.md").write_text(_SEGREDO + "\n", encoding="utf-8")

    base = tmp_path / "Projetos"
    base.mkdir()
    # Um projeto legítimo interno, para garantir regressão zero.
    legit = base / "ProjetoLegit"
    legit.mkdir()
    (legit / "README.md").write_text("ok interno\n", encoding="utf-8")

    junction = base / "ProjetoFalso"
    if not _criar_junction(junction, fora):
        pytest.skip("junction/symlink de diretório indisponível (privilégio)")

    # Act
    contexto = read_local_context(str(base), max_chars=100000)

    # Assert — Blueprint de fora da raiz não é lido; projeto legítimo aparece.
    assert _SEGREDO not in contexto, (
        "projeto-junction apontando pra fora teve seu conteúdo injetado"
    )
    assert "ProjetoLegit" in contexto


# ---------------------------------------------------------------------
# M-11 — arquivo externo via symlink de arquivo NÃO é lido
# ---------------------------------------------------------------------

def test_dado_symlink_de_arquivo_para_fora_quando_read_local_context_entao_nao_le(tmp_path: Path):
    # Arrange — .md externo; dentro do projeto, um symlink de arquivo .md
    # apontando pra ele (caso o ambiente permita criar symlink de arquivo).
    fora = tmp_path / "externo_arq"
    fora.mkdir()
    alvo = fora / "alvo.md"
    alvo.write_text(_SEGREDO + "\n", encoding="utf-8")

    base = tmp_path / "Projetos"
    projeto = base / "Proj"
    projeto.mkdir(parents=True)
    (projeto / "README.md").write_text("interno ok\n", encoding="utf-8")

    link = projeto / "vinculado.md"
    if not _criar_symlink_arquivo(link, alvo):
        pytest.skip("symlink de arquivo indisponível (privilégio)")

    # Act
    contexto = read_local_context(str(base), max_chars=100000)

    # Assert — conteúdo do arquivo de fora da raiz não vaza.
    assert _SEGREDO not in contexto, (
        "symlink de arquivo apontando pra fora teve conteúdo lido/injetado"
    )


# ---------------------------------------------------------------------
# REGRESSÃO ZERO — árvore só com conteúdo interno continua sendo lida
# ---------------------------------------------------------------------

def test_dado_projeto_so_interno_quando_read_local_context_entao_le_normalmente(tmp_path: Path):
    # Arrange — projeto normal, nada apontando pra fora.
    base = tmp_path / "Projetos"
    projeto = base / "Normal"
    sub = projeto / "docs"
    sub.mkdir(parents=True)
    (projeto / "Roadmap_de_Necessidades.md").write_text("plano interno\n", encoding="utf-8")
    (sub / "notas.md").write_text("CONTEUDO_INTERNO_VISIVEL\n", encoding="utf-8")

    # Act
    contexto = read_local_context(str(base), max_chars=100000)

    # Assert — projeto e conteúdo interno aparecem; subárvore foi varrida.
    assert "Normal" in contexto
    assert "plano interno" in contexto
    assert "CONTEUDO_INTERNO_VISIVEL" in contexto
