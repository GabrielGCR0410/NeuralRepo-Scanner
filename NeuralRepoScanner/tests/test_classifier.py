"""Testes TDD para `backend/unpackers/classifier.py` (Sprint 2).

Classificacao DETERMINISTICA do tipo de um diretorio local, para rotear a
Engenharia Reversa entre "programa instalado" (Electron/.NET/Java/Python
congelado/native) e "codigo-fonte" (SOURCE). Contrato:
  - Determinismo total: sem LLM, sem rede.
  - NUNCA levanta excecao: qualquer falha interna -> NATIVE (fail-safe).
  - Precedencia em colisao: ELECTRON > PYTHON_FROZEN > DOTNET > JAVA > NATIVE;
    SOURCE so quando NAO ha marcador de binario/instalador.

As fixtures sao ARVORES REAIS em `tmp_path` (criamos os arquivos de verdade),
nao dicts stub — assim as checagens de disco do classifier (os.path.exists,
glob) sao efetivamente exercitadas. O `survey` e montado a partir da arvore
real via `survey_local_directory`, mantendo coerencia com a producao.

Estilo: AAA, nomes comportamentais em PT-BR.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from backend.local_surveyor import survey_local_directory
from backend.unpackers.classifier import (
    ProgramKind,
    classify_program_kind,
)


# ---------------------------------------------------------------------
# Helpers para fabricar arvores reais em tmp_path
# ---------------------------------------------------------------------

def _make_file(root: Path, rel: str, content: bytes | str = b"") -> Path:
    """Cria `root/rel` (com diretorios intermediarios) e retorna o Path."""
    alvo = root / rel
    alvo.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, str):
        alvo.write_text(content, encoding="utf-8")
    else:
        alvo.write_bytes(content)
    return alvo


# Mini stub de header PE (MZ + e_lfanew apontando para "PE\0\0"). Suficiente
# para que o survey marque is_pe=True nos .exe/.dll sem uma lib externa.
def _pe_bytes() -> bytes:
    head = bytearray(b"MZ" + b"\x00" * 0x3E)  # 0x40 bytes
    pe_offset = 0x40
    head[0x3C:0x40] = pe_offset.to_bytes(4, "little")
    head += b"PE\x00\x00" + b"\x00" * 16
    return bytes(head)


def _kind_de(resultado) -> ProgramKind:
    """Aceita ClassificationResult OU tuple (kind, evidencias)."""
    if isinstance(resultado, tuple):
        return resultado[0]
    return getattr(resultado, "kind", resultado)


def _evidencias_de(resultado) -> list[str]:
    if isinstance(resultado, tuple):
        return list(resultado[1])
    return list(getattr(resultado, "evidence", []) or [])


# ---------------------------------------------------------------------
# ELECTRON
# ---------------------------------------------------------------------

def test_dado_pasta_com_resources_app_asar_quando_classifica_entao_electron(tmp_path: Path):
    # Arrange — app Electron empacotado: launcher .exe + resources/app.asar
    _make_file(tmp_path, "MeuApp.exe", _pe_bytes())
    _make_file(tmp_path, "resources/app.asar", b"\x04\x00\x00\x00fake-asar-bytes")
    survey = survey_local_directory(tmp_path)

    # Act
    resultado = classify_program_kind(survey, tmp_path)

    # Assert
    assert _kind_de(resultado) == ProgramKind.ELECTRON


def test_dado_pasta_com_resources_app_package_json_desempacotado_quando_classifica_entao_electron(tmp_path: Path):
    # Arrange — Electron com app DESEMPACOTADO (resources/app/package.json)
    _make_file(tmp_path, "MeuApp.exe", _pe_bytes())
    _make_file(tmp_path, "resources/app/package.json", '{"name":"meu-app","main":"index.js"}')
    _make_file(tmp_path, "resources/app/index.js", "console.log('hi')")
    survey = survey_local_directory(tmp_path)

    # Act
    resultado = classify_program_kind(survey, tmp_path)

    # Assert
    assert _kind_de(resultado) == ProgramKind.ELECTRON


# ---------------------------------------------------------------------
# DOTNET
# ---------------------------------------------------------------------

def test_dado_pasta_com_runtimeconfig_json_quando_classifica_entao_dotnet(tmp_path: Path):
    # Arrange — app .NET gerenciado: .exe + App.runtimeconfig.json + App.deps.json
    _make_file(tmp_path, "App.exe", _pe_bytes())
    _make_file(tmp_path, "App.runtimeconfig.json", '{"runtimeOptions":{}}')
    _make_file(tmp_path, "App.deps.json", '{"runtimeTarget":{}}')
    survey = survey_local_directory(tmp_path)

    # Act
    resultado = classify_program_kind(survey, tmp_path)

    # Assert
    assert _kind_de(resultado) == ProgramKind.DOTNET


# ---------------------------------------------------------------------
# JAVA
# ---------------------------------------------------------------------

def test_dado_pasta_com_jar_ou_manifest_quando_classifica_entao_java(tmp_path: Path):
    # Arrange — distribuicao Java: um .jar + META-INF/MANIFEST.MF
    _make_file(tmp_path, "app.jar", b"PK\x03\x04fake-jar")
    _make_file(tmp_path, "META-INF/MANIFEST.MF", "Manifest-Version: 1.0\n")
    survey = survey_local_directory(tmp_path)

    # Act
    resultado = classify_program_kind(survey, tmp_path)

    # Assert
    assert _kind_de(resultado) == ProgramKind.JAVA


# ---------------------------------------------------------------------
# PYTHON_FROZEN (PyInstaller / cx_Freeze)
# ---------------------------------------------------------------------

def test_dado_pasta_com_marcador_pyinstaller_quando_classifica_entao_python_frozen(tmp_path: Path):
    # Arrange — build PyInstaller onedir: python3X.dll + *.pyd + base_library.zip
    _make_file(tmp_path, "MeuTool.exe", _pe_bytes())
    _make_file(tmp_path, "python311.dll", _pe_bytes())
    _make_file(tmp_path, "select.pyd", _pe_bytes())
    _make_file(tmp_path, "base_library.zip", b"PK\x03\x04stdlib")
    survey = survey_local_directory(tmp_path)

    # Act
    resultado = classify_program_kind(survey, tmp_path)

    # Assert
    assert _kind_de(resultado) == ProgramKind.PYTHON_FROZEN


# ---------------------------------------------------------------------
# NATIVE
# ---------------------------------------------------------------------

def test_dado_pasta_com_exe_sem_marcadores_quando_classifica_entao_native(tmp_path: Path):
    # Arrange — apenas .exe/.dll nativos, sem nenhum marcador de runtime gerenciado
    _make_file(tmp_path, "tool.exe", _pe_bytes())
    _make_file(tmp_path, "helper.dll", _pe_bytes())
    survey = survey_local_directory(tmp_path)

    # Act
    resultado = classify_program_kind(survey, tmp_path)

    # Assert
    assert _kind_de(resultado) == ProgramKind.NATIVE


# ---------------------------------------------------------------------
# SOURCE
# ---------------------------------------------------------------------

def test_dado_pasta_com_predominio_de_codigo_fonte_quando_classifica_entao_source(tmp_path: Path):
    # Arrange — projeto Python de codigo-fonte, sem nenhum binario/instalador
    _make_file(tmp_path, "pyproject.toml", "[project]\nname='x'\n")
    _make_file(tmp_path, "src/app/__init__.py", "")
    _make_file(tmp_path, "src/app/main.py", "def main():\n    return 1\n")
    _make_file(tmp_path, "src/app/utils.py", "VALUE = 42\n")
    _make_file(tmp_path, "tests/test_main.py", "def test_x():\n    assert True\n")
    _make_file(tmp_path, "README.md", "# Projeto fonte\n")
    survey = survey_local_directory(tmp_path)

    # Act
    resultado = classify_program_kind(survey, tmp_path)

    # Assert
    assert _kind_de(resultado) == ProgramKind.SOURCE


# ---------------------------------------------------------------------
# BOUNDARY — pasta vazia
# ---------------------------------------------------------------------

def test_dado_pasta_vazia_quando_classifica_entao_native(tmp_path: Path):
    # Arrange — pasta existente porem totalmente vazia
    survey = survey_local_directory(tmp_path)

    # Act
    resultado = classify_program_kind(survey, tmp_path)

    # Assert — fail-safe boundary: nada que indique fonte -> NATIVE
    assert _kind_de(resultado) == ProgramKind.NATIVE


# ---------------------------------------------------------------------
# FAIL-SAFE — excecao interna nunca propaga
# ---------------------------------------------------------------------

def test_dado_checagem_interna_lanca_excecao_quando_classifica_entao_retorna_native(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # Arrange — uma arvore que SERIA Electron, mas sabotamos as checagens de
    # disco para levantar excecao. O classifier deve absorver e cair em NATIVE.
    _make_file(tmp_path, "MeuApp.exe", _pe_bytes())
    _make_file(tmp_path, "resources/app.asar", b"fake")
    survey = survey_local_directory(tmp_path)

    import backend.unpackers.classifier as classifier_mod

    # Levanta RuntimeError (NAO OSError) de proposito: os guard-clauses locais
    # dos helpers so absorvem OSError, entao um RuntimeError ATRAVESSA ate o
    # try/except de topo de `classify_program_kind` — e exatamente o fail-safe
    # de ultimo recurso que queremos exercitar (e nao um caminho lateral).
    def _boom(*args, **kwargs):  # pragma: no cover - corpo trivial
        raise RuntimeError("checagem interna sabotada")

    # `os.path.join` e usado por TODAS as portas de disco do classifier.
    monkeypatch.setattr(classifier_mod.os.path, "join", _boom)

    # Act
    resultado = classify_program_kind(survey, tmp_path)

    # Assert — nunca propaga; fail-safe -> NATIVE
    kind = _kind_de(resultado)
    assert kind == ProgramKind.NATIVE
    # A evidencia deve sinalizar que foi o fail-safe pos-excecao, nao um
    # match legitimo de NATIVE — prova que o try/except de topo atuou.
    evid = " ".join(_evidencias_de(resultado)).lower()
    assert "fail-safe" in evid or "excecao" in evid


# ---------------------------------------------------------------------
# COLISAO / PRECEDENCIA — .exe + app.asar juntos => ELECTRON ganha de NATIVE
# ---------------------------------------------------------------------

def test_dado_exe_e_app_asar_na_mesma_pasta_quando_classifica_entao_precedencia_eletron(tmp_path: Path):
    # Arrange — app instalado real: launcher .exe (sinal NATIVE) + DLLs +
    # resources/app.asar (sinal ELECTRON). ELECTRON precede NATIVE.
    _make_file(tmp_path, "MeuApp.exe", _pe_bytes())
    _make_file(tmp_path, "ffmpeg.dll", _pe_bytes())
    _make_file(tmp_path, "libGLESv2.dll", _pe_bytes())
    _make_file(tmp_path, "resources/app.asar", b"\x04\x00\x00\x00asar")
    survey = survey_local_directory(tmp_path)

    # Act
    resultado = classify_program_kind(survey, tmp_path)

    # Assert
    kind = _kind_de(resultado)
    assert kind == ProgramKind.ELECTRON, (
        f"esperava ELECTRON por precedencia, veio {kind}"
    )
    # E a evidencia deve mencionar o asar (rastreabilidade da decisao).
    evid = " ".join(_evidencias_de(resultado)).lower()
    assert "asar" in evid


# ---------------------------------------------------------------------
# SOURCE-DOMINANCE (Sprint 3, Peca E) — fonte domina mesmo com binario vendorizado
# ---------------------------------------------------------------------

def test_dado_repo_fonte_com_jar_vendorizado_quando_classifica_entao_source(tmp_path: Path):
    # Arrange — projeto FONTE Python real (layout de projeto + muitos .py),
    # com APENAS 1 .jar vendorizado em lib/. Antes da Peca E, o glob de *.jar
    # roteava para JAVA -> Inventario (regressao); agora a fonte que DOMINA
    # vence, e o repo segue para o pipeline normal (SOURCE).
    _make_file(tmp_path, "pyproject.toml", "[project]\nname='app'\n")
    _make_file(tmp_path, "src/app/__init__.py", "")
    _make_file(tmp_path, "src/app/main.py", "def main():\n    return 1\n")
    _make_file(tmp_path, "src/app/service.py", "class Service:\n    pass\n")
    _make_file(tmp_path, "src/app/models.py", "class Model:\n    pass\n")
    _make_file(tmp_path, "src/app/utils.py", "VALUE = 42\n")
    _make_file(tmp_path, "src/app/api.py", "def handler():\n    return None\n")
    _make_file(tmp_path, "tests/test_main.py", "def test_x():\n    assert True\n")
    _make_file(tmp_path, "README.md", "# Projeto fonte\n")
    # 1 binario vendorizado (uma dependencia Java empacotada junto do projeto)
    _make_file(tmp_path, "lib/vendor.jar", b"PK\x03\x04fake-jar")
    survey = survey_local_directory(tmp_path)

    # Act
    resultado = classify_program_kind(survey, tmp_path)

    # Assert — codigo-fonte domina (muitos .py vs 1 .jar) -> SOURCE
    kind = _kind_de(resultado)
    assert kind == ProgramKind.SOURCE, (
        f"esperava SOURCE (fonte dominante apesar do .jar vendorizado), veio {kind}"
    )


def test_dado_repo_maven_com_jar_vendorizado_quando_classifica_entao_source(tmp_path: Path):
    # Arrange — projeto FONTE Java/Maven: pom.xml na raiz, 6 classes .java em
    # src/main/java/** e UM .jar vendorizado em libs/. Antes de ensinar Maven
    # ao surveyor, project_type vinha "mixed" e a regra de source-dominance NAO
    # protegia o repo -> o glob de *.jar o rotearia como JAVA (Inventario).
    # Com o fix, project_type="library" e a fonte (6 .java) domina o binario (1).
    raiz = tmp_path / "MeuProjetoMaven"
    _make_file(raiz, "pom.xml", "<project><groupId>com.app</groupId></project>")
    for nome in ("Main", "Service", "Model", "Util", "Api", "Repo"):
        _make_file(raiz, f"src/main/java/com/app/{nome}.java",
                   f"package com.app;\npublic class {nome} {{}}\n")
    _make_file(raiz, "libs/vendor.jar", b"PK\x03\x04 jar de dependencia")
    survey = survey_local_directory(str(raiz))

    # Assert — o surveyor reconhece o layout Maven (project_type util, nao "mixed").
    assert survey["project_type"] == "library", (
        f"esperava project_type='library' p/ Maven, veio {survey['project_type']!r}"
    )
    # E a classificacao roteia para SOURCE (fonte domina o .jar vendorizado).
    kind = _kind_de(classify_program_kind(survey, raiz))
    assert kind == ProgramKind.SOURCE, (
        f"esperava SOURCE p/ repo Maven com .jar vendorizado, veio {kind}"
    )


def test_dado_repo_gradle_com_jar_vendorizado_quando_classifica_entao_source(tmp_path: Path):
    # Arrange — variante Gradle do caso acima (build.gradle + settings.gradle).
    raiz = tmp_path / "MeuProjetoGradle"
    _make_file(raiz, "build.gradle", "plugins { id 'java' }\n")
    _make_file(raiz, "settings.gradle", "rootProject.name = 'app'\n")
    for nome in ("Main", "Service", "Model", "Util", "Api", "Repo"):
        _make_file(raiz, f"src/main/java/com/app/{nome}.java",
                   f"package com.app;\npublic class {nome} {{}}\n")
    _make_file(raiz, "libs/vendor.jar", b"PK\x03\x04 jar de dependencia")
    survey = survey_local_directory(str(raiz))

    # Assert
    assert survey["project_type"] == "library", survey["project_type"]
    assert _kind_de(classify_program_kind(survey, raiz)) == ProgramKind.SOURCE


def test_dado_app_nativo_com_pouca_fonte_quando_classifica_entao_native(tmp_path: Path):
    # Arrange — PRESERVA o comportamento: um programa instalado (muitos
    # binarios, pouquissima fonte) NAO deve virar SOURCE so porque tem um
    # scriptzinho .py solto ao lado. A dominancia exige fonte MUITO maior.
    _make_file(tmp_path, "app.exe", _pe_bytes())
    _make_file(tmp_path, "core.dll", _pe_bytes())
    _make_file(tmp_path, "plugin.dll", _pe_bytes())
    _make_file(tmp_path, "runtime.dll", _pe_bytes())
    # 1 unico script solto (fonte minima — nao domina os 4 binarios)
    _make_file(tmp_path, "postinstall.py", "print('done')\n")
    survey = survey_local_directory(tmp_path)

    # Act
    resultado = classify_program_kind(survey, tmp_path)

    # Assert — binarios dominam -> NATIVE (precedencia de programa instalado)
    kind = _kind_de(resultado)
    assert kind == ProgramKind.NATIVE, (
        f"esperava NATIVE (programa instalado com fonte minima), veio {kind}"
    )
