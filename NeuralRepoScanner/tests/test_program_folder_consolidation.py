"""Testes TDD — Sprint 54: pasta ÚNICA por programa em `_reversa_sdd/<programa>/`.

Quando um programa é selecionado para RE, todo o trabalho transitório (extração do
asar, source-map, des-minify, decompile) passa a viver em
`sdd_base/<programa>/_work/`, ao lado do Blueprint final — não num `_workspaces`
compartilhado. O nome do programa é resolvido ANTES de extrair (header do asar).

Determinismo: asar real via `build_asar`; orch FALSO; sem LLM.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from backend.unpackers.asar_reader import build_asar, read_asar_package_name


def _asar(product: str | None = None) -> bytes:
    pkg = {"name": "demo", "main": "main.js"}
    if product:
        pkg["productName"] = product
    tree = {"files": {
        "main.js": {"__content__": b"function a(){return 1}"},
        "package.json": {"__content__": json.dumps(pkg).encode("utf-8")},
    }}
    return build_asar(tree)


def _fake_orch(tmp_path: Path, *, blueprint_ok: bool = True) -> MagicMock:
    orch = MagicMock()
    orch.workspace_dir = tmp_path / "ws"
    orch.sdd_base = tmp_path / "sdd"
    orch.workspace_dir.mkdir(parents=True, exist_ok=True)
    orch.sdd_base.mkdir(parents=True, exist_ok=True)
    orch.execute_full_pipeline = MagicMock(
        return_value={"status": "Sucesso", "blueprint_ok": blueprint_ok}
    )
    return orch


def _survey() -> dict:
    return {
        "project_type": "", "total_files": 2, "binary_count": 1,
        "binaries_detected": [{"name": "App.exe", "path": "App.exe"}],
        "code_files_by_lang": {},
    }


# ---------------------------------------------------------------------
# read_asar_package_name — nome resolvido pelo header, antes de extrair
# ---------------------------------------------------------------------

def test_read_asar_package_name_prefere_productname(tmp_path):
    p = tmp_path / "app.asar"
    p.write_bytes(_asar(product="MeuApp"))
    assert read_asar_package_name(p) == "MeuApp"


def test_read_asar_package_name_cai_para_name(tmp_path):
    p = tmp_path / "app.asar"
    p.write_bytes(_asar())
    assert read_asar_package_name(p) == "demo"


def test_read_asar_package_name_corrompido_devolve_none(tmp_path):
    p = tmp_path / "bad.asar"
    p.write_bytes(b"\x01\x02\x03 isso nao e um asar")
    assert read_asar_package_name(p) is None


# ---------------------------------------------------------------------
# _program_work_base — sob sdd_base, contido, idempotente
# ---------------------------------------------------------------------

def test_program_work_base_fica_sob_sdd_base(tmp_path):
    import backend.unpackers.router as r
    orch = _fake_orch(tmp_path)
    base = r._program_work_base(orch, "Prog")
    assert base == orch.sdd_base / "Prog" / "_work"
    assert base.is_dir()
    assert r._program_work_base(orch, "Prog") == base  # idempotente


def test_program_work_base_rejeita_escape(tmp_path):
    import backend.unpackers.router as r
    orch = _fake_orch(tmp_path)
    with pytest.raises(ValueError):
        # Separador da plataforma: `..\..\evil` no Windows, `../../evil` no POSIX
        # (no POSIX a barra invertida é caractere comum e não sai de sdd_base).
        r._program_work_base(orch, os.path.join("..", "..", "evil"))


# ---------------------------------------------------------------------
# Integração: trabalho na pasta do programa, sem temporários no workspace
# ---------------------------------------------------------------------

def test_extracao_vive_na_pasta_do_programa(tmp_path):
    import backend.unpackers.router as r
    container = tmp_path / "AppC"
    (container / "resources").mkdir(parents=True)
    (container / "resources" / "app.asar").write_bytes(_asar(product="Programa"))
    (container / "App.exe").write_bytes(b"MZ\x00\x00")
    orch = _fake_orch(tmp_path)

    result, token = r.route_local_target(str(container), _survey(), orch, "completo")

    _, kwargs = orch.execute_full_pipeline.call_args
    # Tudo sob a pasta ÚNICA do programa.
    assert Path(kwargs["local_path"]) == orch.sdd_base / token / "_work" / "src"
    assert (orch.sdd_base / token / "_work" / "src").is_dir()
    assert {"main.js"} <= {p.name for p in (orch.sdd_base / token / "_work" / "src").rglob("*.js")}


def test_nenhum_temporario_no_workspace_compartilhado(tmp_path):
    """O `_workspaces` compartilhado NÃO recebe mais asar_/recovered_/deminified_."""
    import backend.unpackers.router as r
    container = tmp_path / "AppD"
    (container / "resources").mkdir(parents=True)
    (container / "resources" / "app.asar").write_bytes(_asar(product="Programa"))
    (container / "App.exe").write_bytes(b"MZ\x00\x00")
    orch = _fake_orch(tmp_path)

    r.route_local_target(str(container), _survey(), orch, "completo")

    nomes = [p.name for p in orch.workspace_dir.iterdir()]
    assert not any(
        n.startswith(("asar_", "recovered_", "deminified_", "decomp_", "skeleton_"))
        for n in nomes
    ), f"workspace compartilhado poluído: {nomes}"
