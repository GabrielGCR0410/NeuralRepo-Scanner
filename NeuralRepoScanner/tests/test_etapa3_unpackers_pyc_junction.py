"""Regressão ETAPA 3 (unpackers) — unpackers-core#8 (`_iter_loose_pyc`).

`_iter_loose_pyc` usava `os.walk` sem a poda por realpath dos walkers endurecidos
(Regra 27c). No Windows o `os.walk` DESCE em junction (criada sem admin), então
um `.pyc` FORA da pasta analisada (com suas constantes — segredos) virava
esqueleto e ia para o pipeline (o survey do mesmo alvo, endurecido, nem o via).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from backend.unpackers.extractors import python_bytecode
from tests.test_etapa3_unpackers_skeleton import _gravar_pyc


# ---------------------------------------------------------------------
# unpackers-core#8 — junction para fora da raiz não é seguida
# ---------------------------------------------------------------------

@pytest.mark.skipif(sys.platform != "win32", reason="junction NTFS (Windows)")
def test_pyc_fora_da_raiz_via_junction_nao_vira_esqueleto(tmp_path: Path):
    import _winapi

    fora = tmp_path / "Fora"
    _gravar_pyc(fora / "segredo.pyc", 'TOKEN = "ghp_SEGREDO_DE_FORA_456"\n', "segredo")
    prog = tmp_path / "App Congelado"
    _gravar_pyc(prog / "lib" / "own.pyc", "def own():\n    return 1\n", "own")
    link = prog / "lib" / "ext"
    _winapi.CreateJunction(str(fora), str(link))
    out = tmp_path / "skel"
    try:
        vistos = [p.relative_to(prog).as_posix() for p in python_bytecode._iter_loose_pyc(prog)]
        res = python_bytecode.extract(prog, out)
    finally:
        os.rmdir(link)

    assert vistos == ["lib/own.pyc"]
    assert res.files_recovered == 1
    for p in out.rglob("*.py"):
        assert "ghp_SEGREDO_DE_FORA_456" not in p.read_text(encoding="utf-8")
