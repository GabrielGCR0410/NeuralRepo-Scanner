"""Regressão ETAPA 3 (unpackers) — classifier/router.

unpackers-core#3: `_glob_shallow` (classifier) e o passo 3 de
`_localizar_fonte_electron` (router) montavam o padrão do glob com a RAIZ sem
`glob.escape`. Um '[' no caminho analisado ('Tools [x64]', 'Jogo (v2) [GOG]')
virava classe de caracteres e o glob não casava nada: os detectores .NET/Java/
PyInstaller/Electron-aninhado ficavam cegos e o programa caía em NATIVE (e o
locator do Electron devolvia None -> Inventário).

unpackers-core#2: a regra de dominância exigia um `project_type` reconhecido
pelo survey, que não conhece .sln/.csproj/Makefile/CMakeLists.txt. Um repo C#
com 1 DLL vendorizada ou um repo C com .o de um `make` virava NATIVE (Ghidra ou
Inventário) em vez de SOURCE, mesmo com 30 fontes contra 1-3 binários.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from backend.local_surveyor import survey_local_directory
from backend.unpackers.asar_reader import build_asar
from backend.unpackers.classifier import ProgramKind, classify_program_kind
from backend.unpackers.router import _localizar_fonte_electron, route_local_target


def _pe_bytes() -> bytes:
    head = bytearray(b"MZ" + b"\x00" * 0x3E)
    head[0x3C:0x40] = (0x40).to_bytes(4, "little")
    head += b"PE\x00\x00" + b"\x00" * 16
    return bytes(head)


def _mk(root: Path, rel: str, conteudo: bytes | str = b"") -> Path:
    alvo = root / rel
    alvo.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(conteudo, str):
        alvo.write_text(conteudo, encoding="utf-8")
    else:
        alvo.write_bytes(conteudo)
    return alvo


_ASAR_MIN = build_asar({"files": {
    "package.json": {"__content__": b'{"name":"chat"}'},
    "main.js": {"__content__": b"function main() { return 1; }\n"},
}})

_LAYOUTS = {
    "dotnet": ({"App.exe": _pe_bytes(), "App.dll": _pe_bytes(),
                "App.runtimeconfig.json": "{}"}, ProgramKind.DOTNET),
    "electron_aninhado": ({"Update.exe": _pe_bytes(),
                           "app-2.0/resources/app.asar": _ASAR_MIN}, ProgramKind.ELECTRON),
    "java": ({"launcher.exe": _pe_bytes(), "lib/app.jar": b"PK\x03\x04jar"}, ProgramKind.JAVA),
    "pyinstaller": ({"App.exe": _pe_bytes(),
                     "_internal/base_library.zip": b"PK\x05\x06" + b"\x00" * 18},
                    ProgramKind.PYTHON_FROZEN),
}


def _montar(tmp_path: Path, pasta_pai: str, layout: str) -> Path:
    root = tmp_path / pasta_pai / f"prog_{layout}"
    arquivos, _ = _LAYOUTS[layout]
    for rel, conteudo in arquivos.items():
        _mk(root, rel, conteudo)
    return root


# ---------------------------------------------------------------------
# unpackers-core#3 — '[' no caminho não pode cegar os detectores
# ---------------------------------------------------------------------

@pytest.mark.parametrize("pasta_pai", ["plain", "Tools [x64]", "Jogo (v2) [GOG]", "Apps [portátil] ç"])
@pytest.mark.parametrize("layout", sorted(_LAYOUTS))
def test_classificacao_nao_depende_de_metacaracteres_de_glob_no_caminho(
    tmp_path: Path, pasta_pai: str, layout: str,
):
    root = _montar(tmp_path, pasta_pai, layout)
    survey = survey_local_directory(root)

    kind = classify_program_kind(survey, root).kind

    assert kind == _LAYOUTS[layout][1], f"{pasta_pai}/{layout} -> {kind}"


def test_localizador_electron_acha_asar_aninhado_sob_caminho_com_colchetes(tmp_path: Path):
    root = _montar(tmp_path, "Apps [portable]", "electron_aninhado")

    fonte = _localizar_fonte_electron(root)

    assert fonte is not None
    tipo, alvo = fonte
    assert tipo == "asar"
    assert alvo == root / "app-2.0" / "resources" / "app.asar"


# ---------------------------------------------------------------------
# unpackers-core#2 — manifesto de build (.sln/.csproj/Makefile/CMake) conta como
# layout de projeto na regra de dominância
# ---------------------------------------------------------------------

def _repo_csharp_com_dll_vendorizada(root: Path) -> None:
    _mk(root, "App.sln", "Microsoft Visual Studio Solution File, Format Version 12.00\n")
    _mk(root, "App/App.csproj", '<Project Sdk="Microsoft.NET.Sdk"></Project>\n')
    for i in range(30):
        _mk(root, f"App/Classe{i}.cs", f"namespace App {{ public class Classe{i} {{ }} }}\n")
    _mk(root, "libs/Newtonsoft.Json.dll", _pe_bytes())


def _repo_c_depois_do_make(root: Path) -> None:
    _mk(root, "Makefile", "all:\n\tcc -o app src/*.c\n")
    _mk(root, "CMakeLists.txt", "project(app C)\n")
    for i in range(30):
        _mk(root, f"src/mod{i}.c", f"int f{i}(void) {{ return {i}; }}\n")
    for i in range(3):
        _mk(root, f"src/mod{i}.o", b"\x7fELF\x02\x01\x01" + b"\x00" * 32)


@pytest.mark.parametrize("montar", [_repo_csharp_com_dll_vendorizada, _repo_c_depois_do_make],
                         ids=["csharp_dll_vendorizada", "c_apos_make"])
@pytest.mark.parametrize("pasta", ["repo", "Meu Repo [v2] ç"])
def test_repo_fonte_com_manifesto_de_build_e_binario_vendorizado_e_source(
    tmp_path: Path, montar, pasta: str,
):
    root = tmp_path / pasta
    montar(root)
    survey = survey_local_directory(root)
    assert survey["binary_count"] >= 1 and survey["project_type"] in ("", "mixed")

    resultado = classify_program_kind(survey, root)

    assert resultado.kind == ProgramKind.SOURCE, resultado.evidence
    assert any("manifesto" in e for e in resultado.evidence)


def test_repo_cpp_so_com_vcxproj_em_subpasta_e_source(tmp_path: Path):
    root = tmp_path / "engine"
    _mk(root, "Engine/Engine.vcxproj", "<Project></Project>\n")
    for i in range(12):
        _mk(root, f"Engine/src/m{i}.cpp", f"int g{i}() {{ return {i}; }}\n")
    _mk(root, "third_party/zlib.dll", _pe_bytes())
    survey = survey_local_directory(root)

    assert classify_program_kind(survey, root).kind == ProgramKind.SOURCE


def test_programa_instalado_com_makefile_mas_binarios_demais_continua_native(tmp_path: Path):
    # A razão 5x continua valendo: manifesto sozinho não faz um programa instalado
    # (muitos binários, pouca fonte) virar SOURCE.
    root = tmp_path / "Programa"
    _mk(root, "Makefile", "all:\n")
    for i in range(6):
        _mk(root, f"plugins/p{i}.c", "int x;\n")
    for i in range(10):
        _mk(root, f"lib{i}.dll", _pe_bytes())
    _mk(root, "Programa.exe", _pe_bytes())
    survey = survey_local_directory(root)

    assert classify_program_kind(survey, root).kind == ProgramKind.NATIVE


def test_router_roda_pipeline_do_electron_aninhado_sob_caminho_com_colchetes(tmp_path: Path):
    root = _montar(tmp_path, "Apps [portable]", "electron_aninhado")
    survey = survey_local_directory(root)
    orch = MagicMock()
    orch.sdd_base = tmp_path / "sdd"
    orch.sdd_base.mkdir()
    orch.execute_full_pipeline = MagicMock(return_value={"status": "Sucesso", "blueprint_ok": True})

    result, _token = route_local_target(str(root), survey, orch, "completo")

    assert result["program_kind"] == "electron"
    assert result["status"] == "Sucesso"
    orch.execute_full_pipeline.assert_called_once()
