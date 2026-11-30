"""Regressão ETAPA 3 (unpackers) — `router`.

unpackers-core#7: só o passo 3 (glob) de `_localizar_fonte_electron` filtrava o
candidato por realpath. Os passos 1-2 (`resources/app.asar` canônico e
`resources/app/package.json`) seguiam JUNCTION (criada sem admin): uma pasta
autorizada redirecionava a análise para QUALQUER outro diretório — o pipeline
recebia `local_path=<container>/resources/app`, cujo realpath está FORA, e os
walkers calculavam o `root_real` a partir dele (a poda não ajudava). Conteúdo de
fora (segredos) ia para prompts/artefatos.

unpackers-core#9: ver o bloco de cancelamento no fim.
"""
from __future__ import annotations

import importlib.util
import marshal
import os
import struct
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from backend.local_surveyor import survey_local_directory
from backend.unpackers.asar_reader import build_asar
from backend.unpackers.decompilers import dotnet_decompiler
from backend.unpackers.decompilers.external_tool import DecompileResult
from backend.unpackers.router import _localizar_fonte_electron, route_local_target

_SEGREDO = "sk-SEGREDO-DE-FORA-123"

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="junction NTFS (Windows)")


def _orch(tmp_path: Path) -> MagicMock:
    orch = MagicMock()
    orch.sdd_base = tmp_path / "sdd"
    orch.sdd_base.mkdir(parents=True, exist_ok=True)
    orch.execute_full_pipeline = MagicMock(return_value={"status": "Sucesso", "blueprint_ok": True})
    return orch


def _projeto_privado(tmp_path: Path) -> Path:
    priv = tmp_path / "ProjetoPrivado"
    (priv / "app").mkdir(parents=True)
    (priv / "app" / "package.json").write_text('{"name":"privado","main":"index.js"}', encoding="utf-8")
    (priv / "app" / "index.js").write_text(f'const API_KEY = "{_SEGREDO}";\n', encoding="utf-8")
    (priv / "app.asar").write_bytes(build_asar({"files": {
        "package.json": {"__content__": b'{"name":"privado"}'},
        "index.js": {"__content__": f'const K = "{_SEGREDO}";\n'.encode()},
    }}))
    return priv


def _container(tmp_path: Path) -> Path:
    cont = tmp_path / "App Malicioso [x64]"
    cont.mkdir()
    (cont / "App.exe").write_bytes(b"MZ\x00\x00lancador")
    return cont


def _junction(alvo: Path, link: Path) -> None:
    import _winapi

    _winapi.CreateJunction(str(alvo), str(link))


@windows_only
def test_resources_junction_para_fora_nao_vira_fonte_do_electron(tmp_path: Path):
    priv = _projeto_privado(tmp_path)
    cont = _container(tmp_path)
    link = cont / "resources"
    _junction(priv, link)
    orch = _orch(tmp_path)
    try:
        fonte = _localizar_fonte_electron(cont)
        result, _tok = route_local_target(str(cont), survey_local_directory(cont), orch, "completo")
    finally:
        os.rmdir(link)

    assert fonte is None
    assert result["status"] == "Inventario"
    orch.execute_full_pipeline.assert_not_called()


@windows_only
def test_resources_app_junction_para_fora_nao_vira_fonte(tmp_path: Path):
    priv = _projeto_privado(tmp_path)
    cont = _container(tmp_path)
    (cont / "resources").mkdir()
    link = cont / "resources" / "app"
    _junction(priv / "app", link)
    orch = _orch(tmp_path)
    try:
        fonte = _localizar_fonte_electron(cont)
        route_local_target(str(cont), survey_local_directory(cont), orch, "completo")
    finally:
        os.rmdir(link)

    assert fonte is None
    for chamada in orch.execute_full_pipeline.call_args_list:
        lp = chamada.kwargs.get("local_path", "")
        real = os.path.normcase(os.path.realpath(lp))
        assert real.startswith(os.path.normcase(os.path.realpath(cont)))


def test_layouts_legitimos_continuam_localizados(tmp_path: Path):
    cont = _container(tmp_path)
    (cont / "resources" / "app").mkdir(parents=True)
    (cont / "resources" / "app" / "package.json").write_text('{"name":"ok"}', encoding="utf-8")

    assert _localizar_fonte_electron(cont) == ("dir", cont / "resources" / "app")

    (cont / "resources" / "app.asar").write_bytes(build_asar({"files": {
        "index.js": {"__content__": b"1"}}}))
    assert _localizar_fonte_electron(cont) == ("asar", cont / "resources" / "app.asar")


# ---------------------------------------------------------------------
# unpackers-core#9 — scan cancelado pelo usuário não vira "Inventario"
# ---------------------------------------------------------------------
# O orquestrador devolve {"status": "cancelled", "blueprint_ok": False} num cancel
# cooperativo. Os ramos Electron e descompilável só olhavam `blueprint_ok`,
# tratavam o cancel como "Blueprint vazio", gravavam Inventario_Binario.md e
# devolviam status "Inventario" — que o runner marca como SUCESSO ('completed').

_CANCELADO = {
    "status": "cancelled", "blueprint_ok": False, "doc_level": "completo",
    "repo_name": "x", "artifacts_dir": "", "completed_phases": [], "phase_errors": [],
}


def _orch_cancelado(tmp_path: Path) -> MagicMock:
    orch = _orch(tmp_path)
    orch.execute_full_pipeline = MagicMock(return_value=dict(_CANCELADO))
    return orch


def _sem_inventario(orch: MagicMock) -> bool:
    return not list(Path(orch.sdd_base).rglob("Inventario_Binario.md"))


@pytest.mark.parametrize("layout", ["asar", "dir"])
def test_electron_cancelado_propaga_cancelled_sem_inventario(tmp_path: Path, layout: str):
    cont = _container(tmp_path)
    (cont / "resources").mkdir()
    if layout == "asar":
        (cont / "resources" / "app.asar").write_bytes(build_asar({"files": {
            "package.json": {"__content__": b'{"name":"demo"}'},
            "main.js": {"__content__": b"function main() { return 1; }\n"},
        }}))
    else:
        (cont / "resources" / "app").mkdir()
        (cont / "resources" / "app" / "package.json").write_text('{"name":"demo"}', encoding="utf-8")
        (cont / "resources" / "app" / "main.js").write_text("function main() {}\n", encoding="utf-8")
    orch = _orch_cancelado(tmp_path)

    result, _tok = route_local_target(str(cont), survey_local_directory(cont), orch, "completo")

    orch.execute_full_pipeline.assert_called_once()
    assert result["status"] == "cancelled"
    assert result["program_kind"] == "electron"
    assert _sem_inventario(orch)


def test_frozen_skeleton_cancelado_propaga_cancelled_sem_inventario(tmp_path: Path, monkeypatch):
    from backend.unpackers.decompilers import python_decompiler

    monkeypatch.setattr(python_decompiler, "is_available", lambda: False)  # força o skeleton
    prog = tmp_path / "App Congelado"
    (prog / "_internal").mkdir(parents=True)
    (prog / "App.exe").write_bytes(b"MZ\x00\x00")
    (prog / "_internal" / "base_library.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
    code = compile("def f():\n    return 1\n", "mod", "exec")
    (prog / "lib").mkdir()
    (prog / "lib" / "mod.pyc").write_bytes(
        importlib.util.MAGIC_NUMBER + struct.pack("<III", 0, 0, 0) + marshal.dumps(code))
    orch = _orch_cancelado(tmp_path)

    result, _tok = route_local_target(str(prog), survey_local_directory(prog), orch, "completo")

    orch.execute_full_pipeline.assert_called_once()
    assert result["status"] == "cancelled"
    assert result["program_kind"] == "python_frozen"
    assert result.get("source_fidelity") == "skeleton"
    assert "inventory_note" not in result
    assert _sem_inventario(orch)


def test_descompilavel_externo_cancelado_propaga_cancelled(tmp_path: Path, monkeypatch):
    app = tmp_path / "AppNet"
    app.mkdir()
    (app / "App.dll").write_bytes(b"MZ\x00\x00gerenciado")
    (app / "App.runtimeconfig.json").write_text("{}", encoding="utf-8")
    fonte = tmp_path / "decomp"
    fonte.mkdir()
    (fonte / "Program.cs").write_text("class Program {}", encoding="utf-8")
    monkeypatch.setattr(dotnet_decompiler, "is_available", lambda: True)
    monkeypatch.setattr(dotnet_decompiler, "decompile", lambda *a, **k: DecompileResult(
        ok=True, out_dir=fonte, files_recovered=1, tool="ilspycmd-stand-in"))
    orch = _orch_cancelado(tmp_path)

    result, _tok = route_local_target(str(app), survey_local_directory(app), orch, "completo")

    assert result["status"] == "cancelled"
    assert result["program_kind"] == "dotnet"
    assert _sem_inventario(orch)
