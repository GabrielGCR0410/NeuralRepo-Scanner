"""Regressão ETAPA 3 (unpackers) — unpackers-js-decomp#2 (`_find_assembly`).

`dotnet_decompiler._find_assembly` só olhava o TOPO de `target_dir` e, sem um
`<stem>.runtimeconfig.json` irmão, devolvia o PRIMEIRO `.dll/.exe` em ordem
alfabética:
  - Velopack/Squirrel (`Update.exe` nativo na raiz, app gerenciado em
    `current/MyApp.dll` + `current/MyApp.runtimeconfig.json`): o classifier diz
    DOTNET (glob até 3 níveis), mas o ilspycmd era chamado no `Update.exe`
    NATIVO -> falha -> Inventário, perdendo um app que descompila bem;
  - dependência que ordena antes do app (`Microsoft.Win32.Primitives.dll` antes
    de `MyApp.exe`): documentava a dependência em vez do programa.

Correção: procura o marcador de entrada (`*.runtimeconfig.json`/`*.deps.json`)
no MESMO layout do classifier (até 3 níveis), prefere o assembly do stem do
marcador, descarta PE NATIVO (sem cabeçalho CLR) e, sem marcador, prefere o
`.exe` gerenciado às DLLs de dependência. Sem ilspycmd real: o comando é
capturado por um stand-in de `run_external_tool`.
"""
from __future__ import annotations

import os
import struct
import sys
from pathlib import Path

import pytest

from backend.local_surveyor import survey_local_directory
from backend.unpackers.classifier import ProgramKind, classify_program_kind
from backend.unpackers.decompilers import dotnet_decompiler as dotnet
from backend.unpackers.decompilers.external_tool import ToolResult


def _pe(gerenciado: bool, *, pe32plus: bool = True) -> bytes:
    """PE mínimo: DOS header + 'PE\\0\\0' + COFF + optional header com 16 data
    directories. `gerenciado=True` preenche o diretório 14 (CLR/COM descriptor)."""
    dos = bytearray(64)
    dos[0:2] = b"MZ"
    struct.pack_into("<I", dos, 0x3C, 64)
    tam_opt = 240 if pe32plus else 224
    coff = struct.pack("<HHIIIHH", 0x8664 if pe32plus else 0x14C, 0, 0, 0, 0, tam_opt, 0x22)
    opt = bytearray(tam_opt)
    struct.pack_into("<H", opt, 0, 0x20B if pe32plus else 0x10B)
    n_off, dd_off = (108, 112) if pe32plus else (92, 96)
    struct.pack_into("<I", opt, n_off, 16)
    if gerenciado:
        struct.pack_into("<II", opt, dd_off + 14 * 8, 0x2008, 0x48)
    return bytes(dos) + b"PE\x00\x00" + coff + bytes(opt) + b"\x00" * 64


def _mk(root: Path, rel: str, conteudo: bytes | str) -> Path:
    alvo = root / rel
    alvo.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(conteudo, str):
        alvo.write_text(conteudo, encoding="utf-8")
    else:
        alvo.write_bytes(conteudo)
    return alvo


def _layout_velopack(root: Path) -> None:
    _mk(root, "Update.exe", _pe(False))                      # nativo, ordena antes
    _mk(root, "current/MyApp.exe", _pe(False))               # apphost nativo
    _mk(root, "current/MyApp.dll", _pe(True))                # o app gerenciado
    _mk(root, "current/MyApp.runtimeconfig.json", "{}")
    _mk(root, "current/Aaa.Dependency.dll", _pe(True))


@pytest.mark.parametrize("pasta", ["MyApp", "Meu App [x64] ç"])
def test_velopack_escolhe_o_app_gerenciado_em_current(tmp_path: Path, pasta: str):
    root = tmp_path / pasta
    _layout_velopack(root)
    assert classify_program_kind(survey_local_directory(root), root).kind == ProgramKind.DOTNET

    escolhido = dotnet._find_assembly(root)

    assert escolhido == root / "current" / "MyApp.dll"


def test_decompile_chama_o_ilspycmd_no_assembly_certo(monkeypatch, tmp_path: Path):
    root = tmp_path / "MyApp"
    _layout_velopack(root)
    monkeypatch.setattr(dotnet, "which_tool", lambda *a, **k: "ilspycmd-stand-in")
    chamadas: list[list[str]] = []

    def _fake_run(cmd, **kwargs):
        chamadas.append(cmd)
        return ToolResult(ok=True, returncode=0)

    monkeypatch.setattr(dotnet, "run_external_tool", _fake_run)

    dotnet.decompile(root, tmp_path / "out", timeout=5)

    assert chamadas and chamadas[0][1] == str(root / "current" / "MyApp.dll")


def test_sem_marcador_prefere_exe_gerenciado_a_dll_de_dependencia(tmp_path: Path):
    root = tmp_path / "app"
    _mk(root, "Microsoft.Win32.Primitives.dll", _pe(True))   # ordena antes do app
    _mk(root, "Newtonsoft.Json.dll", _pe(True, pe32plus=False))
    _mk(root, "MyApp.exe", _pe(True, pe32plus=False))

    assert dotnet._find_assembly(root) == root / "MyApp.exe"


def test_stem_do_deps_json_vence_dependencia_que_ordena_antes(tmp_path: Path):
    root = tmp_path / "app"
    _mk(root, "Aaa.Dependency.dll", _pe(True))
    _mk(root, "MyApp.dll", _pe(True))
    _mk(root, "MyApp.deps.json", "{}")

    assert dotnet._find_assembly(root) == root / "MyApp.dll"


def test_pe_nativo_nunca_e_escolhido(tmp_path: Path):
    root = tmp_path / "app"
    _mk(root, "e_sqlite3.dll", _pe(False))   # nativo, ordena primeiro
    _mk(root, "Zeta.exe", _pe(True))
    _mk(root, "Outra.deps.json", "{}")        # marcador sem assembly do mesmo stem

    assert dotnet._find_assembly(root) == root / "Zeta.exe"


def test_so_binarios_nativos_devolve_none(tmp_path: Path):
    root = tmp_path / "app"
    _mk(root, "Update.exe", _pe(False))
    _mk(root, "e_sqlite3.dll", _pe(False))
    _mk(root, "App.runtimeconfig.json", "{}")

    assert dotnet._find_assembly(root) is None


def test_layout_classico_com_apphost_continua_escolhendo_a_dll(tmp_path: Path):
    # Controle: .NET Core com apphost nativo MyApp.exe + MyApp.dll gerenciada.
    root = tmp_path / "app"
    _mk(root, "e_sqlite3.dll", _pe(False))
    _mk(root, "MyApp.exe", _pe(False))
    _mk(root, "MyApp.dll", _pe(True))
    _mk(root, "MyApp.runtimeconfig.json", "{}")

    assert dotnet._find_assembly(root) == root / "MyApp.dll"


@pytest.mark.skipif(sys.platform != "win32", reason="junction NTFS (Windows)")
def test_marcador_via_junction_para_fora_da_raiz_e_ignorado(tmp_path: Path):
    import _winapi

    fora = tmp_path / "Fora"
    _mk(fora, "Segredo.dll", _pe(True))
    _mk(fora, "Segredo.runtimeconfig.json", "{}")
    root = tmp_path / "app"
    _mk(root, "Local.exe", _pe(True))
    link = root / "current"
    _winapi.CreateJunction(str(fora), str(link))
    try:
        escolhido = dotnet._find_assembly(root)
    finally:
        os.rmdir(link)

    assert escolhido == root / "Local.exe"
