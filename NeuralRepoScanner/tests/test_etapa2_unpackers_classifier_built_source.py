"""Regressão ETAPA 2 (unpackers) — unpackers-core#1 (HIGH).

Repos de CÓDIGO-FONTE que já foram COMPILADOS eram classificados como
JAVA/DOTNET/PYTHON_FROZEN/ELECTRON em vez de SOURCE. Causa: as saídas de build
ficam em pastas que o survey PODA (target/bin/obj/build/dist/out/node_modules),
então `binary_count` fica 0 e a regra de source-dominance (que só rodava com
`binary_count>0`) não protegia o repo; os detectores de família varriam o disco
com glob de profundidade 3 SEM honrar esses ignores, achavam o artefato de build
e venciam antes de `_detect_source`.

Efeitos: JAVA/DOTNET -> Inventário (pipeline nunca roda); PYTHON_FROZEN -> pipeline
sobre esqueletos de __pycache__; ELECTRON -> extrai o asar de dist/ em vez da fonte.

Correção (fecha os 6 cenários):
  1. Os detectores de família honram os _IGNORE_DIRS do survey (descartam matches
     sob target/bin/obj/build/dist/out/node_modules/...).
  2. Source-dominance também vence quando `binary_count==0` E há project_type
     reconhecido E código suficiente (pega o OSGi com META-INF/MANIFEST.MF na raiz,
     que não está sob dir ignorado).

As fixtures são árvores REAIS (o survey real é exercitado), como test_classifier.py.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from backend.local_surveyor import survey_local_directory
from backend.unpackers.classifier import ProgramKind, classify_program_kind


def _f(root: Path, rel: str, content: bytes | str = b"") -> Path:
    alvo = root / rel
    alvo.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, str):
        alvo.write_text(content, encoding="utf-8")
    else:
        alvo.write_bytes(content)
    return alvo


def _pe() -> bytes:
    head = bytearray(b"MZ" + b"\x00" * 0x3E)
    head[0x3C:0x40] = (0x40).to_bytes(4, "little")
    head += b"PE\x00\x00" + b"\x00" * 16
    return bytes(head)


def _kind(survey, root) -> ProgramKind:
    return classify_program_kind(survey, root).kind


def _muitos_fontes(raiz: Path, subdir: str, ext: str, n: int = 12) -> None:
    for i in range(n):
        _f(raiz, f"{subdir}/mod{i}{ext}", f"// unidade de fonte {i}\n")


# ---------------------------------------------------------------------
# Maven já compilado: pom.xml + 12 .java + target/*.jar -> SOURCE
# ---------------------------------------------------------------------

def test_maven_compilado_com_target_jar_e_source(tmp_path):
    raiz = tmp_path / "MavenBuilt"
    _f(raiz, "pom.xml", "<project><groupId>com.app</groupId></project>")
    for nome in ("Main", "Service", "Model", "Util", "Api", "Repo", "Dao", "Dto"):
        _f(raiz, f"src/main/java/com/app/{nome}.java", f"package com.app;\npublic class {nome} {{}}\n")
    _f(raiz, "target/app-1.0.jar", b"PK\x03\x04 saida de build")
    _f(raiz, "target/classes/com/app/Main.class", b"\xca\xfe\xba\xbe")
    survey = survey_local_directory(str(raiz))

    assert _kind(survey, raiz) == ProgramKind.SOURCE


# ---------------------------------------------------------------------
# .NET já compilado: App.csproj + 12 .cs + bin/**/App.runtimeconfig.json -> SOURCE
# (project_type = "mixed" p/ .csproj, então quem resolve é o filtro de ignore-dirs)
# ---------------------------------------------------------------------

def test_dotnet_compilado_com_bin_runtimeconfig_e_source(tmp_path):
    raiz = tmp_path / "DotnetBuilt"
    _f(raiz, "App.csproj", "<Project Sdk=\"Microsoft.NET.Sdk\"></Project>")
    _muitos_fontes(raiz, "src", ".cs", 12)
    _f(raiz, "bin/Debug/net8.0/App.runtimeconfig.json", '{"runtimeOptions":{}}')
    _f(raiz, "bin/Debug/net8.0/App.deps.json", '{"runtimeTarget":{}}')
    survey = survey_local_directory(str(raiz))

    assert _kind(survey, raiz) == ProgramKind.SOURCE


# ---------------------------------------------------------------------
# PyInstaller já buildado: setup.py + .py + build/**/base_library.zip -> SOURCE
# ---------------------------------------------------------------------

def test_python_com_build_base_library_e_source(tmp_path):
    raiz = tmp_path / "PyBuilt"
    _f(raiz, "setup.py", "from setuptools import setup\nsetup(name='app')\n")
    _muitos_fontes(raiz, "app", ".py", 12)
    _f(raiz, "build/meu_app/base_library.zip", b"PK\x03\x04 stdlib congelada")
    survey = survey_local_directory(str(raiz))

    assert _kind(survey, raiz) == ProgramKind.SOURCE


# ---------------------------------------------------------------------
# Electron já buildado: package.json + .js + dist/**/app.asar -> SOURCE
# ---------------------------------------------------------------------

def test_electron_com_dist_app_asar_e_source(tmp_path):
    raiz = tmp_path / "ElectronBuilt"
    _f(raiz, "package.json", '{"name":"app","main":"src/main.js"}')
    _muitos_fontes(raiz, "src", ".js", 12)
    _f(raiz, "dist/win-unpacked/resources/app.asar", b"\x04\x00\x00\x00 bundle buildado")
    survey = survey_local_directory(str(raiz))

    assert _kind(survey, raiz) == ProgramKind.SOURCE


# ---------------------------------------------------------------------
# Node com dependência .jar em node_modules -> SOURCE (não JAVA)
# ---------------------------------------------------------------------

def test_node_com_jar_em_node_modules_e_source(tmp_path):
    raiz = tmp_path / "NodeBuilt"
    _f(raiz, "package.json", '{"name":"app"}')
    _muitos_fontes(raiz, "src", ".js", 12)
    _f(raiz, "node_modules/some-dep/compiler.jar", b"PK\x03\x04 dep java")
    survey = survey_local_directory(str(raiz))

    assert _kind(survey, raiz) == ProgramKind.SOURCE


# ---------------------------------------------------------------------
# OSGi source com META-INF/MANIFEST.MF na raiz -> SOURCE (source-dominance sem binários)
# ---------------------------------------------------------------------

def test_osgi_source_com_manifest_na_raiz_e_source(tmp_path):
    raiz = tmp_path / "OsgiSource"
    _f(raiz, "pom.xml", "<project><groupId>com.osgi</groupId></project>")
    _muitos_fontes(raiz, "src/main/java/com/osgi", ".java", 12)
    _f(raiz, "META-INF/MANIFEST.MF", "Manifest-Version: 1.0\nBundle-SymbolicName: com.osgi\n")
    survey = survey_local_directory(str(raiz))

    assert _kind(survey, raiz) == ProgramKind.SOURCE


# ---------------------------------------------------------------------
# GUARDAS DE REGRESSÃO — programa instalado REAL continua na família certa
# ---------------------------------------------------------------------

def test_app_dotnet_instalado_com_runtimeconfig_na_raiz_continua_dotnet(tmp_path):
    # Marcador na RAIZ (não sob dir ignorado) + binário contado -> DOTNET, não SOURCE.
    _f(tmp_path, "App.exe", _pe())
    _f(tmp_path, "App.runtimeconfig.json", '{"runtimeOptions":{}}')
    survey = survey_local_directory(str(tmp_path))

    assert _kind(survey, tmp_path) == ProgramKind.DOTNET


def test_app_electron_instalado_com_resources_asar_continua_electron(tmp_path):
    _f(tmp_path, "MeuApp.exe", _pe())
    _f(tmp_path, "resources/app.asar", b"\x04\x00\x00\x00asar")
    survey = survey_local_directory(str(tmp_path))

    assert _kind(survey, tmp_path) == ProgramKind.ELECTRON


def test_app_nativo_instalado_com_fonte_minima_continua_native(tmp_path):
    _f(tmp_path, "app.exe", _pe())
    _f(tmp_path, "core.dll", _pe())
    _f(tmp_path, "plugin.dll", _pe())
    _f(tmp_path, "postinstall.py", "print('done')\n")  # 1 script solto não domina
    survey = survey_local_directory(str(tmp_path))

    assert _kind(survey, tmp_path) == ProgramKind.NATIVE
