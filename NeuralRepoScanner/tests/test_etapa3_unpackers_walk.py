"""Regressão ETAPA 3 (unpackers) — agents-b#20 (`safe_extract.prune_walk_dirs`).

`prune_walk_dirs` só descartava diretórios cujo realpath ESCAPA da raiz. Uma
junction (criada sem admin) de volta para a raiz — ou para qualquer ancestral
dentro dela — passava: o `os.walk` (que no Windows desce em junction mesmo com
`followlinks=False`) recursava até o limite de 63 reparse points, e o mesmo
arquivo era coletado dezenas de vezes (Scout, code_graph, survey, Tracer). Com
DUAS junctions assim a árvore dobra a cada nível e o walk efetivamente trava.

Correção: diretório que é um REDIRECIONAMENTO (junction/symlink: realpath !=
posição lógica sob o realpath do walk_root) não é seguido — equivale ao
`followlinks=False` do POSIX. Todos os walkers endurecidos herdam a defesa.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from backend.agents._helpers import _coletar_arquivos
from backend.code_graph import build_graph
from backend.local_surveyor import survey_local_directory
from backend.unpackers.extractors import python_bytecode
from backend.unpackers.safe_extract import prune_walk_dirs
from tests.test_etapa3_unpackers_skeleton import _gravar_pyc

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="junction NTFS (Windows)")


def _junction(alvo: Path, link: Path) -> Path:
    import _winapi

    _winapi.CreateJunction(str(alvo), str(link))
    return link


def _remover(*links: Path) -> None:
    for link in links:
        try:
            os.rmdir(link)  # remove SÓ a junction, nunca o alvo
        except OSError:
            pass


def _walk_limitado(raiz: Path, limite: int = 200) -> list[str]:
    """os.walk + prune_walk_dirs com teto de diretórios (não trava se houver laço)."""
    root_real = os.path.realpath(raiz)
    visitados: list[str] = []
    for r, dirs, _files in os.walk(raiz):
        prune_walk_dirs(dirs, r, root_real, set())
        visitados.append(r)
        if len(visitados) > limite:
            break
    return visitados


def test_junction_de_volta_para_a_raiz_nao_duplica_arquivos(tmp_path: Path):
    repo = tmp_path / "Meu Repo [x64] ç"
    (repo / "sub").mkdir(parents=True)
    (repo / "app.py").write_text("def main():\n    return 1\n", encoding="utf-8")
    link = _junction(repo, repo / "sub" / "back")
    try:
        coletados = _coletar_arquivos(repo)
        grafo = build_graph(repo)
        survey = survey_local_directory(repo)
        visitados = _walk_limitado(repo)
    finally:
        _remover(link)

    assert len(coletados) == 1
    assert grafo.arquivos_analisados == 1
    assert survey["total_files"] == 1
    assert len(visitados) == 2  # raiz + sub (a junction não é seguida)


def test_duas_junctions_para_a_raiz_nao_explodem_o_walk(tmp_path: Path):
    repo = tmp_path / "repo"
    (repo / "a").mkdir(parents=True)
    (repo / "b").mkdir()
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    links = (_junction(repo, repo / "a" / "j"), _junction(repo, repo / "b" / "j"))
    try:
        visitados = _walk_limitado(repo)
    finally:
        _remover(*links)

    assert len(visitados) == 3  # raiz, a, b


def test_junction_para_irmao_dentro_da_raiz_nao_duplica(tmp_path: Path):
    repo = tmp_path / "repo"
    (repo / "comum").mkdir(parents=True)
    (repo / "modulos").mkdir()
    (repo / "comum" / "util.py").write_text("def u():\n    return 2\n", encoding="utf-8")
    link = _junction(repo / "comum", repo / "modulos" / "atalho")
    try:
        coletados = [os.path.normcase(os.path.realpath(p)) for p in _coletar_arquivos(repo)]
    finally:
        _remover(link)

    assert len(coletados) == len(set(coletados)) == 1


def test_iter_loose_pyc_nao_cicla_em_junction_de_volta(tmp_path: Path):
    prog = tmp_path / "App"
    _gravar_pyc(prog / "lib" / "own.pyc", "def own():\n    return 1\n", "own")
    link = _junction(prog, prog / "lib" / "loop")
    try:
        vistos = [p.relative_to(prog).as_posix() for p in python_bytecode._iter_loose_pyc(prog)]
    finally:
        _remover(link)

    assert vistos == ["lib/own.pyc"]


def test_diretorios_normais_e_raiz_que_e_junction_continuam_percorridos(tmp_path: Path):
    real = tmp_path / "Projeto Real"
    (real / "src" / "pkg").mkdir(parents=True)
    (real / "src" / "pkg" / "m.py").write_text("y = 2\n", encoding="utf-8")
    raiz_link = _junction(real, tmp_path / "Atalho do Projeto")
    try:
        coletados = _coletar_arquivos(raiz_link)
    finally:
        _remover(raiz_link)

    assert [p.name for p in coletados] == ["m.py"]
