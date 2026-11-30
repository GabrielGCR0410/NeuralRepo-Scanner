"""Testes "golden" dos 3 descompiladores (v2) + native -> Inventario VERIFICAVEL.

A suite congelada (test_external_tool/dotnet/java/python_decompiler/
route_local_target) trava CONTRATO e SEAM com mocks — determinismo total, sem
ferramenta externa. Estes testes sao o complemento de ALTO NIVEL: exercitam o
caminho REAL ponta-a-ponta de cada descompilador (`is_available` REAL, ferramenta
REAL, fixture gerada em RUNTIME), guardados por `skipif` para nao quebrarem no
ambiente air-gapped que nao tem a ferramenta instalada.

Filosofia (honesta sobre o ambiente):
  - PYTHON/JAVA/DOTNET golden: SKIP quando a ferramenta correspondente esta
    ausente (reason claro via `-rs`). Quando presente, asseveram o CONTRATO
    (`decompile` nao levanta, devolve `DecompileResult`) e, no caminho feliz, que
    fonte foi recuperada com conteudo.
  - NATIVE: NAO depende de ferramenta nenhuma -> roda VERDE neste ambiente.
    Prova que o roteamento de um programa nativo cai no Inventario SEM tentar
    qualquer descompilador (patcha os 3 `is_available` para LEVANTAR) e SEM
    chamar o pipeline.

Reuso deliberado: o `_build_pyinstaller_exe` (CArchive PyInstaller sintetico) e
o `_fake_orch` vem do mesmo padrao de `test_python_extractor.py` — aqui o
`_build_pyinstaller_exe` e IMPORTADO de la (fonte unica da verdade do layout do
CArchive), evitando divergencia de formato entre os dois arquivos.

Estilo: AAA, nomes comportamentais em PT-BR; identificadores em ingles.
"""
from __future__ import annotations

import importlib.util
import marshal
import os
import py_compile
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from backend.unpackers.decompilers import dotnet_decompiler
from backend.unpackers.decompilers import external_tool
from backend.unpackers.decompilers import java_decompiler
from backend.unpackers.decompilers import python_decompiler as python_dec

# Reusa o gerador de CArchive PyInstaller sintetico do teste do extrator — UMA
# fonte da verdade do layout `[data][toc][cookie]` (se o formato mudar, muda num
# lugar so e os dois arquivos acompanham).
from tests.test_python_extractor import _build_pyinstaller_exe


# ---------------------------------------------------------------------
# Orquestrador FALSO (mesmo padrao de test_python_extractor / route_local_target)
# ---------------------------------------------------------------------

def _fake_orch(tmp_path: Path) -> MagicMock:
    """Orquestrador FALSO: `execute_full_pipeline` e um Mock observavel.

    `workspace_dir`/`sdd_base` apontam para tmp_path. Como o router recebe `orch`
    por parametro, este mock basta — sem rede, sem Ollama, sem import circular.
    O default de retorno simula Blueprint OK, mas no caminho NATIVE o pipeline
    NUNCA deve ser chamado (asseverado com `assert_not_called`).
    """
    orch = MagicMock()
    orch.workspace_dir = tmp_path / "ws"
    orch.sdd_base = tmp_path / "sdd"
    orch.workspace_dir.mkdir(parents=True, exist_ok=True)
    orch.sdd_base.mkdir(parents=True, exist_ok=True)
    orch.execute_full_pipeline = MagicMock(
        return_value={"status": "Sucesso", "blueprint_ok": True}
    )
    return orch


# ---------------------------------------------------------------------
# 1) PYTHON golden — .pyc REAL embrulhado num CArchive sintetico
# ---------------------------------------------------------------------

@pytest.mark.skipif(
    not python_dec.is_available(),
    reason="decompyle3 ausente (pip install decompyle3 no venv)",
)
def test_python_golden_descompila_carchive_de_pyc_real(tmp_path: Path):
    """Caminho REAL do `python_decompiler.decompile` sobre um `.pyc` GENUINO.

    Gera um `.pyc` real via `py_compile`, extrai o CODE OBJECT marshalado (o
    PyInstaller grava o bytecode SEM o cabecalho `.pyc` de 16 bytes; o extrator
    reanexa um via `_ensure_pyc_header`), embrulha esse corpo num `.exe`
    PyInstaller sintetico e roda o descompilador REAL (`is_available` real, NAO
    mockado).

    NOTA HONESTA: `decompyle3` so descompila bytecode <= Python 3.9. Em Python
    3.12 a stage-2 pode falhar para TODOS os `.pyc` (partial/0 recuperados) — e
    isso e ESPERADO, nao um bug do nosso codigo. O teste TOLERA: assere o
    CONTRATO (nao levanta + `DecompileResult` + extracao stage-1 ocorreu) e, SE
    `files_recovered > 0`, exige que o `.py` emitido tenha conteudo. Nunca exige
    sucesso de descompilacao que a versao da ferramenta nao suporta.
    """
    # Arrange — compila um .py minimo para um .pyc REAL e isola o code object.
    src = tmp_path / "mod_alvo.py"
    src.write_text(
        textwrap.dedent(
            """\
            def saudacao(nome):
                return f"ola {nome}"
            """
        ),
        encoding="utf-8",
    )
    pyc_path = tmp_path / "mod_alvo.pyc"
    py_compile.compile(str(src), cfile=str(pyc_path), doraise=True)

    # O .pyc real = [16 bytes de cabecalho][code object marshalado]. O CArchive
    # do PyInstaller guarda SO o code object; `_ensure_pyc_header` reanexa o
    # cabecalho na extracao. Entao passamos o corpo marshalado como payload.
    pyc_bytes = pyc_path.read_bytes()
    code_obj_body = pyc_bytes[16:]
    # Sanidade da fixture: o corpo deve comecar com TYPE_CODE ('c') ou FLAG_REF
    # ('\xe3'), senao `_ensure_pyc_header` nao reanexaria o cabecalho.
    assert code_obj_body[0:1] in (b"c", b"\xe3"), "fixture: corpo nao e code object"
    # E deve ser re-marshalavel (garante que isolamos o code object correto).
    marshal.loads(code_obj_body)

    app = tmp_path / "app"
    app.mkdir()
    (app / "App.exe").write_bytes(
        _build_pyinstaller_exe(code_obj_body, "mod_alvo", compressed=False)
    )
    out = tmp_path / "out"

    # Act — descompilador REAL (is_available ja True pelo skipif).
    res = python_dec.decompile(app, out, timeout=120)

    # Assert (CONTRATO) — nao levantou e devolveu o tipo certo.
    assert isinstance(res, external_tool.DecompileResult)
    assert res.tool == "decompyle3"
    # Stage-1 (extracao pura struct/zlib) NAO pode ter falhado por erro estrutural.
    assert "extracao PyInstaller falhou" not in (res.error or "")
    # O .pyc real foi extraido pela stage-1 (independe da stage-2 decompyle3).
    assert (out / "_pyc" / "mod_alvo.pyc").is_file(), "stage-1 deveria extrair o .pyc"

    # Assert (TOLERANTE) — se a stage-2 recuperou algo (bytecode <= 3.9), o .py
    # emitido tem conteudo; se nao recuperou (3.12 nao suportado), aceitamos.
    if res.files_recovered > 0:
        assert res.ok is True
        recuperados = list(out.rglob("*.py"))
        assert recuperados, "files_recovered>0 mas nenhum .py em disco"
        assert any(p.read_text(encoding="utf-8", errors="ignore").strip() for p in recuperados), (
            "um .py recuperado deveria ter conteudo"
        )
    else:
        # Degradacao graciosa esperada no Python 3.12 (decompyle3 nao suporta).
        assert res.ok is False


# ---------------------------------------------------------------------
# 2) JAVA golden — .java -> javac -> .class -> CFR
# ---------------------------------------------------------------------

@pytest.mark.skipif(
    not java_decompiler.is_available() or shutil.which("javac") is None,
    reason="CFR/JDK ausente (defina CFR_JAR_PATH + javac/JAVA_PATH no ambiente)",
)
def test_java_golden_descompila_class_compilado_via_cfr(tmp_path: Path):
    """Caminho REAL do `java_decompiler.decompile` (CFR) sobre um `.class` real.

    Compila um `.java` minimo com `javac` para `.class` e roda o CFR REAL,
    asseverando que >= 1 `.java` foi recuperado contendo o nome da classe.
    Guardado por skipif (CFR_JAR_PATH + JDK presentes).
    """
    # Arrange — fonte Java minima -> .class via javac (ferramenta real).
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    java_src = src_dir / "Saudacao.java"
    java_src.write_text(
        textwrap.dedent(
            """\
            public class Saudacao {
                public static String mensagem() {
                    return "ola mundo";
                }
            }
            """
        ),
        encoding="utf-8",
    )
    classes_dir = tmp_path / "classes"
    classes_dir.mkdir()
    compilacao = subprocess.run(
        ["javac", "-d", str(classes_dir), str(java_src)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert compilacao.returncode == 0, f"javac falhou: {compilacao.stderr}"
    assert (classes_dir / "Saudacao.class").is_file(), "javac nao emitiu o .class"

    out = tmp_path / "out"

    # Act — CFR REAL (is_available ja True pelo skipif).
    res = java_decompiler.decompile(classes_dir, out, timeout=120)

    # Assert — contrato + caminho feliz: >= 1 .java com o nome da classe.
    assert isinstance(res, external_tool.DecompileResult)
    assert res.tool == "cfr"
    assert res.ok is True, f"CFR deveria recuperar fonte; erro: {res.error}"
    assert res.files_recovered >= 1
    java_files = list(out.rglob("*.java"))
    assert java_files, "CFR deveria emitir ao menos 1 .java"
    juntado = "\n".join(p.read_text(encoding="utf-8", errors="ignore") for p in java_files)
    assert "Saudacao" in juntado, "o .java recuperado deveria conter o nome da classe"


# ---------------------------------------------------------------------
# 3) DOTNET golden — projeto minimo -> dotnet build -> .dll -> ilspycmd
# ---------------------------------------------------------------------

def _dotnet_com_sdk() -> str | None:
    """Resolve um executavel `dotnet` que tenha um SDK instalado, ou None.

    `shutil.which("dotnet")` acha o launcher GLOBAL, que pode ter so o runtime
    (sem SDK) -> `dotnet build` falha com "No .NET SDKs were found". Aqui exigimos
    um dotnet cujo `--list-sdks` retorne ao menos uma SDK. Candidatos, em ordem: o
    do PATH, o de `DOTNET_ROOT` (setado no .env apontando para a SDK do projeto).
    Sem nenhum com SDK -> None (o teste SKIPA, nao falha).
    """
    candidatos: list[str] = []
    do_path = shutil.which("dotnet")
    if do_path:
        candidatos.append(do_path)
    root = os.environ.get("DOTNET_ROOT")
    if root:
        candidatos.append(str(Path(root) / "dotnet.exe"))
    for exe in candidatos:
        try:
            if not Path(exe).is_file() and shutil.which(exe) is None:
                continue
            r = subprocess.run([exe, "--list-sdks"], capture_output=True, text=True, timeout=60)
        except Exception:
            continue
        if r.returncode == 0 and r.stdout.strip():
            return exe
    return None


_DOTNET_SDK = _dotnet_com_sdk()


@pytest.mark.skipif(
    not dotnet_decompiler.is_available() or _DOTNET_SDK is None,
    reason="ilspycmd/.NET SDK ausente (instale ilspycmd + dotnet SDK com `dotnet --list-sdks` nao-vazio)",
)
def test_dotnet_golden_descompila_dll_compilada_via_ilspycmd(tmp_path: Path):
    """Caminho REAL do `dotnet_decompiler.decompile` (ilspycmd) sobre uma `.dll`.

    Faz `dotnet build` de uma class library minima -> `.dll` gerenciada e roda o
    ilspycmd REAL, asseverando que >= 1 `.cs` foi recuperado. Guardado por skipif
    (ilspycmd + .NET SDK presentes). `dotnet build` pode ser lento na 1a vez —
    timeout generoso.
    """
    # Arrange — projeto .NET minimo (class library) + uma classe trivial.
    proj_dir = tmp_path / "LibMinima"
    proj_dir.mkdir()
    (proj_dir / "LibMinima.csproj").write_text(
        textwrap.dedent(
            """\
            <Project Sdk="Microsoft.NET.Sdk">
              <PropertyGroup>
                <TargetFramework>net8.0</TargetFramework>
                <ImplicitUsings>disable</ImplicitUsings>
                <Nullable>disable</Nullable>
              </PropertyGroup>
            </Project>
            """
        ),
        encoding="utf-8",
    )
    (proj_dir / "Saudacao.cs").write_text(
        textwrap.dedent(
            """\
            namespace LibMinima
            {
                public class Saudacao
                {
                    public static string Mensagem() => "ola mundo";
                }
            }
            """
        ),
        encoding="utf-8",
    )
    build_dir = tmp_path / "bin_out"
    build = subprocess.run(
        [_DOTNET_SDK, "build", str(proj_dir / "LibMinima.csproj"),
         "-c", "Release", "-o", str(build_dir)],
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert build.returncode == 0, f"dotnet build falhou: {build.stdout}\n{build.stderr}"
    assert (build_dir / "LibMinima.dll").is_file(), "build nao emitiu a .dll"

    out = tmp_path / "out"

    # Act — ilspycmd REAL (is_available ja True pelo skipif).
    res = dotnet_decompiler.decompile(build_dir, out, timeout=300)

    # Assert — contrato + caminho feliz: >= 1 .cs recuperado.
    assert isinstance(res, external_tool.DecompileResult)
    assert res.tool == "ilspycmd"
    assert res.ok is True, f"ilspycmd deveria recuperar fonte; erro: {res.error}"
    assert res.files_recovered >= 1
    cs_files = list(out.rglob("*.cs"))
    assert cs_files, "ilspycmd deveria emitir ao menos 1 .cs"


# ---------------------------------------------------------------------
# 4) NATIVE (VERIFICAVEL aqui) — Inventario SEM tentar descompilador nem pipeline
# ---------------------------------------------------------------------

def _explode(*_args, **_kwargs):  # pragma: no cover - so e chamado se o teste falhar
    """Sentinela: se QUALQUER descompilador for consultado no ramo NATIVE, esta
    funcao levanta e derruba o teste — provando que nenhum foi tentado."""
    raise AssertionError(
        "nenhum descompilador deveria ser consultado no ramo NATIVE"
    )


def _survey_native() -> dict:
    """Survey de um programa nativo (so binarios, sem fonte dominante).

    Espelha o `_survey_native` da suite de roteamento: `binary_count>0`,
    `code_files_by_lang` vazio, `project_type` "" — nenhum marcador
    electron/dotnet/java/python_frozen. O ramo NATIVE usa este survey DIRETO via
    `build_binary_inventory` (funcao pura), sem re-survey/walk do disco.
    """
    return {
        "project_type": "",
        "total_files": 2,
        "binary_count": 2,
        "binaries_detected": [
            {"name": "app.exe", "path": "app.exe", "size": 1024, "is_pe": True},
            {"name": "lib.dll", "path": "lib.dll", "size": 2048, "is_pe": True},
        ],
        "configs": [],
        "assets": {},
        "code_files_by_lang": {},
    }


def test_native_roteia_para_inventario_sem_tocar_descompilador_nem_pipeline(
    monkeypatch, tmp_path: Path
):
    """Programa NATIVO -> Inventario, sem tentar descompilar nem chamar o pipeline.

    Diferente dos golden, este NAO depende de ferramenta externa — roda VERDE em
    qualquer ambiente. Monta uma pasta com SO `.exe`/`.dll` (sem marcadores
    electron/dotnet/java/python), patcha os 3 `is_available` para LEVANTAR (prova
    de que nenhum descompilador foi tentado — NATIVE nao entra em
    `_DESCOMPILAVEIS`) e roteia.

    Importa o `route_local_target` LOCALMENTE (depois dos patches) por higiene; o
    despacho real e por OBJETO-MODULO (`mod.is_available()` por atributo em
    runtime), entao `monkeypatch.setattr(<modulo>, "is_available", ...)` intercepta.
    """
    from backend.unpackers.router import route_local_target

    # Arrange — pasta nativa: so binarios, nenhum marcador de runtime gerenciado.
    nativo = tmp_path / "ProgramaNativo"
    nativo.mkdir()
    (nativo / "app.exe").write_bytes(b"MZ\x00\x00app nativo")
    (nativo / "lib.dll").write_bytes(b"MZ\x00\x00lib nativa")
    survey = _survey_native()
    orch = _fake_orch(tmp_path)

    # Sentinela: qualquer consulta a um descompilador no ramo NATIVE explode.
    monkeypatch.setattr(python_dec, "is_available", _explode)
    monkeypatch.setattr(java_decompiler, "is_available", _explode)
    monkeypatch.setattr(dotnet_decompiler, "is_available", _explode)

    # Act
    result, token = route_local_target(str(nativo), survey, orch, "completo")

    # Assert — Inventario honesto, kind native, pipeline NUNCA chamado.
    assert result["status"] == "Inventario"
    assert result["program_kind"] == "native"
    assert result.get("blueprint_ok") is False
    orch.execute_full_pipeline.assert_not_called()

    # Assert — Inventario_Binario.md gravado em sdd_base/<token>/.
    inv = orch.sdd_base / token / "Inventario_Binario.md"
    assert inv.is_file(), f"esperava Inventario_Binario.md em {inv}"
    assert result["inventory_md"] == inv.read_text(encoding="utf-8")


def test_python_is_available_e_consistente_com_decompyle3_instalado():
    """`python_decompiler.is_available()` reflete a presenca REAL de `decompyle3`.

    Trava o seam que os golden usam no skipif: o resultado de `is_available` bate
    EXATAMENTE com `importlib.util.find_spec('decompyle3')`. Roda em qualquer
    ambiente (assere a equivalencia, nao um valor fixo) e protege contra um
    `is_available` que mintatisse disponibilidade (e rodasse a ferramenta a seco).
    """
    esperado = importlib.util.find_spec("decompyle3") is not None
    assert python_dec.is_available() is esperado
