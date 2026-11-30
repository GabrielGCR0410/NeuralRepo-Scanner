"""Classificacao DETERMINISTICA do tipo de um diretorio local (Sprint 2).

Antes de rotear a Engenharia Reversa, precisamos decidir o que ha numa pasta:
um PROGRAMA INSTALADO (Electron, .NET, Java, Python congelado, binario nativo)
ou CODIGO-FONTE. A decisao precisa ser barata, reproduzivel e a prova de
falhas — esta camada roda antes de qualquer LLM e jamais pode derrubar o
pipeline.

Duas fontes de sinal:
  1. `survey` — dict ja calculado por `survey_local_directory` (binary_count,
     binaries_detected, code_files_by_lang, project_type, total_files).
  2. Disco, via `root` — os marcadores dos formatos empacotados (ex.: o nome
     `app.asar`, `*.runtimeconfig.json`) NAO aparecem em nenhum campo do
     survey. Entao fazemos checagens PONTUAIS e BARATAS (os.path.exists / glob
     com profundidade limitada), nunca um re-walk completo da arvore.

Contrato (espelha os outros unpackers — fail-safe, sem surpresas):
  - Determinismo total: sem LLM, sem rede.
  - NUNCA levanta excecao. Qualquer erro interno (I/O, marcador ilegivel) e
    absorvido e o resultado vira NATIVE. Pasta vazia tambem -> NATIVE.

PRECEDENCIA em colisao (um app instalado real costuma ter um .exe lancador
JUNTO de um app.asar; um build .NET tem .exe + .runtimeconfig.json):

    SOURCE(dominante) > ELECTRON > PYTHON_FROZEN > DOTNET > JAVA > NATIVE > SOURCE(puro)

REGRA DE DOMINANCIA (Sprint 3, Peca E): um repo de codigo-fonte pode
vendorizar 1 binario (.jar/.pyd/.dll de dependencia). Sem tratamento, qualquer
`binary_count>0` rotearia esse repo FONTE para o Inventario de Binario
(regressao). Por isso SOURCE vence ANTES dos detectores de familia binaria —
MESMO com binarios vendorizados — quando a fonte DOMINA:
  (a) ha layout/project_type de projeto reconhecido (nao "" nem "mixed") ou um
      manifesto de build no disco (.sln/.csproj/Makefile/CMakeLists.txt/...); E
  (b) code_files_total >= 5 * binary_count, com piso de 5 arquivos de codigo.
Programa instalado (muitos binarios, fonte minima) NAO satisfaz (b) e cai nos
detectores de familia abaixo, preservando a precedencia de app empacotado.
SOURCE(puro) no fim cobre o caso classico SEM nenhum binario. A ordem acima e
aplicada em `classify_program_kind` e coberta pelos testes de colisao/dominancia.
"""
from __future__ import annotations

import glob
import logging
import os
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------
# Tipos publicos
# ---------------------------------------------------------------------

class ProgramKind(str, Enum):
    """Familia de empacotamento de uma pasta local.

    Herdar de `str` torna o valor JSON-serializavel e comparavel a strings
    cruas (`kind == "electron"`), seguindo o mesmo padrao dos demais enums do
    projeto.
    """

    SOURCE = "source"          # codigo-fonte (rota normal da Reversa)
    ELECTRON = "electron"      # app Electron (Chromium + Node empacotados)
    DOTNET = "dotnet"          # binario gerenciado .NET (CLR)
    JAVA = "java"              # distribuicao Java (.jar / MANIFEST)
    PYTHON_FROZEN = "python_frozen"  # PyInstaller / cx_Freeze
    NATIVE = "native"          # binario nativo sem runtime gerenciado conhecido


@dataclass
class ClassificationResult:
    """Resultado da classificacao: o tipo + as evidencias que o sustentam.

    `evidence` lista, em linguagem curta, os sinais que levaram a decisao —
    util para o log e para o roteador da Reversa explicar a escolha.
    """

    kind: ProgramKind
    evidence: list[str] = field(default_factory=list)

    # Conveniencias de desempacotamento: `kind, evid = resultado`.
    def __iter__(self):
        yield self.kind
        yield self.evidence


# ---------------------------------------------------------------------
# Constantes de profundidade do glob (checagens BARATAS, nao re-walk)
# ---------------------------------------------------------------------

# Profundidade maxima ao procurar marcadores soltos na arvore (ex.: app.asar
# pode estar em `resources/app.asar`, mas tambem em layouts levemente aninhados
# de instaladores). Limitamos a 3 niveis para nao reintroduzir um walk caro.
_MAX_GLOB_DEPTH = 3

# unpackers-core#1 — os detectores de familia varrem o DISCO com glob e NAO
# enxergam a poda do survey. Um repo de codigo-fonte JA COMPILADO tem suas saidas
# de build em target/bin/obj/build/dist/out/node_modules — dirs que o
# `survey_local_directory` PODA (logo `binary_count==0`), mas cujo glob acha o
# artefato (target/*.jar, bin/**/runtimeconfig.json, build/**/base_library.zip,
# dist/**/app.asar, node_modules/*.jar) e o classifica como programa empacotado.
# Espelhamos os _IGNORE_DIRS do local_surveyor (unica fonte da verdade; fallback
# local so se o import falhar) e descartamos matches sob esses dirs, alinhando a
# deteccao de familia ao que o survey de fato conta.
try:  # fail-safe: nunca quebra o import do classifier
    from backend.local_surveyor import _IGNORE_DIRS as _SURVEY_IGNORE_DIRS
except Exception:  # pragma: no cover - espelho de local_surveyor._IGNORE_DIRS
    _SURVEY_IGNORE_DIRS = {
        ".git", ".hg", ".svn", ".bzr",
        "node_modules", "__pycache__", ".reversa", "venv", ".venv", "env",
        "dist", "build", ".next", ".nuxt", "out", "target", "bin", "obj",
        "coverage", ".pytest_cache", ".mypy_cache", ".cache",
        ".idea", ".vscode", ".gradle",
    }

# Sprint 3 (Peca E) — SOURCE-DOMINANCE. Um repo de codigo-fonte pode trazer
# alguns binarios vendorizados (1 .jar/.pyd/.dll de dependencia). Antes, qualquer
# `binary_count>0` abortava a deteccao de SOURCE e o repo era roteado para o
# Inventario de Binario (regressao: fonte legitima tratada como JAVA/NATIVE).
# A regra de dominancia: SOURCE vence — MESMO com binarios vendorizados — quando
#   (a) ha layout/project_type de projeto reconhecido (nao "" nem "mixed"); E
#   (b) o codigo-fonte DOMINA: code_files_total >= _SOURCE_DOMINANCE_FACTOR *
#       binary_count, com um piso de _MIN_SOURCE_FILES_DOMINANCE arquivos de
#       codigo (evita disparar com 1-2 scripts soltos ao lado de um instalador).
# Programa instalado (muitos binarios, fonte minima) NAO satisfaz (b) -> segue
# para os detectores de familia (Electron/.../Native), preservando a precedencia.
_SOURCE_DOMINANCE_FACTOR = 5
_MIN_SOURCE_FILES_DOMINANCE = 5

# unpackers-core#2 — MANIFESTOS DE BUILD que o `_detect_project_type` do survey NAO
# reconhece (ele so conhece pyproject/setup.py/cargo/pom/gradle/package.json). Sem
# eles, um repo C#/C/C++ (ou Java Ant) com 1 DLL vendorizada ou .o de um `make`
# ficava com project_type "mixed" e a dominancia (a) nunca disparava -> NATIVE
# (Ghidra/Inventario) em vez do pipeline de fonte — a mesma regressao que a Peca E
# fechou para o Maven. Checados no DISCO (glob raso ate _MAX_MANIFEST_DEPTH, mesma
# poda de dirs de build) como layout de projeto reconhecido; a razao (b) continua
# exigida, entao programa instalado (muitos binarios, pouca fonte) nao vira SOURCE.
_MANIFESTOS_DE_BUILD = (
    "*.sln", "*.csproj", "*.fsproj", "*.vbproj", "*.vcxproj",   # .NET / MSBuild
    "Makefile", "makefile", "GNUmakefile", "CMakeLists.txt",    # C/C++
    "meson.build", "configure.ac", "SConstruct",
    "build.xml",                                                # Java Ant
)
# App.sln na raiz; App/App.csproj um nivel abaixo; src/App/App.csproj dois niveis.
_MAX_MANIFEST_DEPTH = 2

# Pendência 3 — nomes de asar reconhecidos como container Electron. Além do
# canônico `app.asar`, alguns apps distribuem `electron.asar`. Usado tanto nos
# marcadores diretos quanto no glob de fallback.
_ELECTRON_ASAR_NAMES = ("app.asar", "electron.asar")

# Marcadores Electron (relativos a raiz) checados por os.path.exists — o
# caminho canonico de um app empacotado e `resources/app.asar` (ou
# `resources/electron.asar`); o app desempacotado expoe
# `resources/app/package.json`.
_ELECTRON_DIRECT_MARKERS = (
    os.path.join("resources", "app.asar"),
    os.path.join("resources", "electron.asar"),
    os.path.join("resources", "app", "package.json"),
)


# ---------------------------------------------------------------------
# Helpers de disco — todos a prova de excecao, sempre devolvendo bool/list
# ---------------------------------------------------------------------

def _exists(root: Path, rel: str) -> bool:
    """True se `root/rel` existe. Absorve qualquer OSError -> False."""
    try:
        return os.path.exists(os.path.join(str(root), rel))
    except OSError:  # pragma: no cover - I/O exotico
        return False


def _sob_dir_ignorado(caminho: str, root: Path) -> bool:
    """True se `caminho` esta sob algum diretorio que o survey PODA (build/dist/...).

    Compara componente-a-componente do caminho relativo a `root` (case-sensitive,
    igual a poda do survey). O ultimo componente (o proprio arquivo) e ignorado na
    checagem — so os DIRETORIOS intermediarios contam. Fail-safe: qualquer erro de
    caminho -> False (nao filtra). Fecha unpackers-core#1: um marcador de familia
    dentro de target/bin/obj/build/dist/out/node_modules nao vence a fonte, pois o
    survey nem conta os binarios de la.
    """
    try:
        rel = os.path.relpath(caminho, str(root))
    except (ValueError, OSError):  # pragma: no cover - drives distintos no Windows
        return False
    partes = rel.replace("\\", "/").split("/")
    return any(p in _SURVEY_IGNORE_DIRS for p in partes[:-1])


def _glob_shallow(root: Path, filename: str, max_depth: int = _MAX_GLOB_DEPTH) -> list[str]:
    """Procura `filename` ate `max_depth` niveis abaixo de `root`.

    Faz um glob por nivel (root, root/*, root/*/*, ...), evitando o `**`
    recursivo ilimitado — mantem a checagem barata e previsivel. DESCARTA matches
    sob dirs que o survey poda (`_sob_dir_ignorado`), para nao rotear um repo-fonte
    ja compilado como programa empacotado (unpackers-core#1). Devolve a lista de
    caminhos encontrados (pode ser vazia). Nunca levanta.

    A RAIZ entra no padrao via `glob.escape` (unpackers-core#3): um '[' no caminho
    analisado ('Tools [x64]', 'Jogo (v2) [GOG]') viraria classe de caracteres e o
    glob nao casaria nada, cegando os detectores. So `filename` e padrao.
    """
    achados: list[str] = []
    base = glob.escape(str(root))
    try:
        for depth in range(max_depth + 1):
            padrao = os.path.join(base, *(["*"] * depth), filename)
            for match in glob.glob(padrao):
                if not _sob_dir_ignorado(match, root):
                    achados.append(match)
    except OSError:  # pragma: no cover - I/O exotico
        return achados
    return achados


def _glob_any(root: Path, filename: str, max_depth: int = _MAX_GLOB_DEPTH) -> bool:
    """True se existe ao menos um `filename` ate `max_depth` niveis."""
    return bool(_glob_shallow(root, filename, max_depth))


# ---------------------------------------------------------------------
# Helpers de survey — leitura tolerante do dict
# ---------------------------------------------------------------------

def _binary_count(survey: dict[str, Any]) -> int:
    """Quantos binarios o survey detectou (tolerante a campo ausente)."""
    valor = survey.get("binary_count")
    if isinstance(valor, int):
        return valor
    binaries = survey.get("binaries_detected")
    return len(binaries) if isinstance(binaries, list) else 0


def _binary_names(survey: dict[str, Any]) -> list[str]:
    """Nomes (lowercase) dos binarios detectados no survey."""
    nomes: list[str] = []
    for b in survey.get("binaries_detected") or []:
        if isinstance(b, dict):
            nome = b.get("name")
            if isinstance(nome, str):
                nomes.append(nome.lower())
    return nomes


def _code_file_total(survey: dict[str, Any]) -> int:
    """Soma de arquivos de codigo-fonte por linguagem."""
    by_lang = survey.get("code_files_by_lang")
    if not isinstance(by_lang, dict):
        return 0
    return sum(v for v in by_lang.values() if isinstance(v, int))


# ---------------------------------------------------------------------
# Detectores por familia — cada um devolve (bool, evidencias)
# ---------------------------------------------------------------------

def _detect_electron(survey: dict[str, Any], root: Path) -> tuple[bool, list[str]]:
    """ELECTRON: `resources/app.asar` | `resources/electron.asar` |
    `resources/app/package.json` (desempacotado) OU qualquer asar reconhecido
    (`app.asar`/`electron.asar`) ate profundidade limitada."""
    evid: list[str] = []
    for marker in _ELECTRON_DIRECT_MARKERS:
        if _exists(root, marker):
            evid.append(f"electron: encontrado {marker.replace(os.sep, '/')}")
    if not evid:
        for nome in _ELECTRON_ASAR_NAMES:
            if _glob_any(root, nome):
                evid.append(f"electron: {nome} encontrado em profundidade <=3")
                break
    return bool(evid), evid


def _detect_python_frozen(survey: dict[str, Any], root: Path) -> tuple[bool, list[str]]:
    """PYTHON_FROZEN (PyInstaller/cx_Freeze): `base_library.zip`, OU
    `lib/library.zip`, OU `python3*.dll` junto de algum `*.pyd`, OU um
    marcador `_MEI` (one-file extraido)."""
    evid: list[str] = []

    if _exists(root, "base_library.zip") or _glob_any(root, "base_library.zip"):
        evid.append("python_frozen: base_library.zip presente")

    if _exists(root, os.path.join("lib", "library.zip")):
        evid.append("python_frozen: lib/library.zip presente")

    # python3*.dll + *.pyd: assinatura classica do interpretador congelado.
    tem_pydll = bool(_glob_shallow(root, "python3*.dll"))
    tem_pyd = bool(_glob_shallow(root, "*.pyd"))
    if tem_pydll and tem_pyd:
        evid.append("python_frozen: python3*.dll + *.pyd presentes")

    if _glob_any(root, "*_MEI*") or _glob_any(root, "_MEI*"):
        evid.append("python_frozen: marcador _MEI presente")

    return bool(evid), evid


def _detect_dotnet(survey: dict[str, Any], root: Path) -> tuple[bool, list[str]]:
    """DOTNET: existe algum `*.runtimeconfig.json` OU `*.deps.json` (tipico ao
    lado de um .exe gerenciado)."""
    evid: list[str] = []
    if _glob_any(root, "*.runtimeconfig.json"):
        evid.append("dotnet: *.runtimeconfig.json presente")
    if _glob_any(root, "*.deps.json"):
        evid.append("dotnet: *.deps.json presente")
    return bool(evid), evid


def _detect_java(survey: dict[str, Any], root: Path) -> tuple[bool, list[str]]:
    """JAVA: existe algum `*.jar` OU `META-INF/MANIFEST.MF`."""
    evid: list[str] = []
    if _glob_any(root, "*.jar"):
        evid.append("java: *.jar presente")
    if _exists(root, os.path.join("META-INF", "MANIFEST.MF")) or _glob_any(
        root, "MANIFEST.MF"
    ):
        evid.append("java: META-INF/MANIFEST.MF presente")
    return bool(evid), evid


def _detect_native(survey: dict[str, Any], root: Path) -> tuple[bool, list[str]]:
    """NATIVE: ha `.exe`/`.dll` (binary_count>0), mas nenhum marcador acima.

    Este detector so e consultado depois de Electron/Python/DOTNET/Java terem
    falhado (ver a ordem em `classify_program_kind`), entao basta confirmar a
    presenca de binarios.
    """
    count = _binary_count(survey)
    if count > 0:
        nomes = _binary_names(survey)
        amostra = ", ".join(nomes[:3]) if nomes else f"{count} binario(s)"
        return True, [f"native: {count} binario(s) sem runtime gerenciado ({amostra})"]
    return False, []


def _tem_layout_de_projeto(survey: dict[str, Any]) -> bool:
    """True se o survey reconheceu um layout de projeto (project_type util).

    `project_type` vem de `_detect_project_type`; "" e "mixed" significam que
    nenhum layout claro foi identificado e portanto NAO contam como projeto.
    """
    project_type = survey.get("project_type")
    return isinstance(project_type, str) and project_type not in ("", "mixed")


def _manifesto_de_build(root: Path) -> str | None:
    """Nome do primeiro manifesto de build (`_MANIFESTOS_DE_BUILD`) achado no disco.

    Glob raso ate `_MAX_MANIFEST_DEPTH`, descartando dirs podados pelo survey
    (via `_glob_shallow`). `None` se nenhum — nunca levanta (unpackers-core#2).
    """
    for padrao in _MANIFESTOS_DE_BUILD:
        achados = _glob_shallow(root, padrao, _MAX_MANIFEST_DEPTH)
        if achados:
            return os.path.basename(achados[0])
    return None


def _detect_source_dominance(survey: dict[str, Any], root: Path) -> tuple[bool, list[str]]:
    """SOURCE-DOMINANCE (Peca E + unpackers-core#1): fonte vence os detectores de familia.

    Consultado ANTES dos detectores de familia binaria. Dois ramos:
      - COM binarios contados (`binary_count>0`): fonte vence se DOMINA — ha
        project_type reconhecido e `code_files_total >= _SOURCE_DOMINANCE_FACTOR *
        binary_count` (piso `_MIN_SOURCE_FILES_DOMINANCE`). Um repo fonte com 1
        .jar/.pyd/.dll vendorizado segue para o pipeline; um programa instalado
        (muitos binarios, fonte minima) NAO satisfaz a razao e cai nos detectores
        de familia (precedencia de programa instalado preservada).
      - SEM binarios contados (`binary_count==0`, unpackers-core#1): um repo-fonte
        JA COMPILADO tem as saidas de build em dirs podados pelo survey, entao
        nenhum binario e contado. Se ha project_type reconhecido e codigo
        suficiente (piso `_MIN_SOURCE_FILES_DOMINANCE`), e FONTE — vence os
        detectores de familia que, varrendo o disco, achariam o artefato de build.
    """
    binary_count = _binary_count(survey)
    total_code = _code_file_total(survey)

    if binary_count <= 0:
        # unpackers-core#1 — repo-fonte JA COMPILADO: as saidas de build vivem em
        # dirs que o survey poda, entao `binary_count==0` mesmo havendo target/*.jar,
        # bin/**/runtimeconfig.json, build/**/base_library.zip, dist/**/app.asar, etc.
        # Sem esta regra, os detectores de familia (que varrem o disco) achariam o
        # artefato e classificariam como JAVA/DOTNET/PYTHON_FROZEN/ELECTRON. Se ha
        # layout de projeto reconhecido e codigo suficiente, isto e FONTE. Pega
        # tambem o OSGi (META-INF/MANIFEST.MF na raiz, fora de dir ignorado).
        if total_code >= _MIN_SOURCE_FILES_DOMINANCE and _tem_layout_de_projeto(survey):
            return True, [
                f"source: projeto-fonte reconhecido sem binarios contados "
                f"({total_code} arquivo(s) de codigo; project_type="
                f"{survey.get('project_type')})"
            ]
        return False, []  # sem binarios e sem layout/codigo -> `_detect_source` no fim

    if total_code < _MIN_SOURCE_FILES_DOMINANCE:
        return False, []  # fonte minima -> nao domina (ex.: script solto)

    if total_code < _SOURCE_DOMINANCE_FACTOR * binary_count:
        return False, []  # binarios demais frente a fonte -> nao domina

    # (a) layout de projeto: project_type do survey OU (unpackers-core#2) um
    # manifesto de build no disco que o survey nao reconhece (.sln/.csproj/
    # Makefile/CMakeLists.txt/...). Checado por ultimo: e o unico passo com I/O.
    manifesto = None
    if not _tem_layout_de_projeto(survey):
        manifesto = _manifesto_de_build(root)
        if manifesto is None:
            return False, []  # sem layout de projeto -> nao e fonte dominante

    detalhe_layout = f"project_type={survey.get('project_type')}"
    if manifesto:
        detalhe_layout += f", manifesto de build {manifesto}"
    return True, [
        f"source: codigo-fonte domina ({total_code} arquivo(s) de codigo vs "
        f"{binary_count} binario(s) vendorizado(s); {detalhe_layout})"
    ]


def _detect_source(survey: dict[str, Any], root: Path) -> tuple[bool, list[str]]:
    """SOURCE: predominio de codigo-fonte e SEM binarios/instaladores.

    So chega aqui quando nenhum marcador binario foi disparado. Confirmamos
    que ha de fato codigo-fonte (ou um layout de projeto reconhecido pelo
    survey via `project_type`).
    """
    if _binary_count(survey) > 0:
        return False, []  # ha binario -> nao e fonte pura

    total_code = _code_file_total(survey)
    layout_de_projeto = _tem_layout_de_projeto(survey)

    if total_code > 0 or layout_de_projeto:
        detalhe = (
            f"{total_code} arquivo(s) de codigo"
            if total_code > 0
            else f"project_type={survey.get('project_type')}"
        )
        return True, [f"source: predominio de codigo-fonte ({detalhe})"]
    return False, []


# Ordem de precedencia. O PRIMEIRO detector que casar define o tipo.
# SOURCE-DOMINANCE primeiro (Peca E): so dispara quando a fonte DOMINA apesar de
# binarios vendorizados (razao + piso + layout), nunca para programa instalado.
# Em seguida ELECTRON > PYTHON_FROZEN > DOTNET > JAVA > NATIVE; SOURCE puro por
# ultimo, so quando nenhum marcador binario apareceu (`_detect_source`).
_DETECTORS_EM_ORDEM: tuple[tuple[ProgramKind, Any], ...] = (
    (ProgramKind.SOURCE, _detect_source_dominance),
    (ProgramKind.ELECTRON, _detect_electron),
    (ProgramKind.PYTHON_FROZEN, _detect_python_frozen),
    (ProgramKind.DOTNET, _detect_dotnet),
    (ProgramKind.JAVA, _detect_java),
    (ProgramKind.NATIVE, _detect_native),
    (ProgramKind.SOURCE, _detect_source),
)


# ---------------------------------------------------------------------
# API publica
# ---------------------------------------------------------------------

def classify_program_kind(survey: dict[str, Any], root: str | os.PathLike) -> ClassificationResult:
    """Decide o `ProgramKind` de uma pasta de forma deterministica e fail-safe.

    Combina o `survey` (dict de `survey_local_directory`) com checagens
    pontuais e baratas no disco (`root`). Aplica a precedencia
    ELECTRON > PYTHON_FROZEN > DOTNET > JAVA > NATIVE, com SOURCE por ultimo.

    Args:
        survey: dict produzido por `survey_local_directory` (pode estar
            incompleto — todos os acessos sao tolerantes).
        root: caminho da pasta analisada.

    Returns:
        ClassificationResult (desempacotavel como `kind, evidence = resultado`).
        Em QUALQUER falha interna, devolve NATIVE com evidencia do erro —
        nunca propaga excecao.
    """
    try:
        root_path = Path(root)
        if not isinstance(survey, dict):
            survey = {}

        for kind, detector in _DETECTORS_EM_ORDEM:
            casou, evidencias = detector(survey, root_path)
            if casou:
                return ClassificationResult(kind=kind, evidence=evidencias)

        # Nenhum detector casou (ex.: pasta vazia, ou so docs/assets) ->
        # fail-safe NATIVE, a rota mais conservadora para a Reversa.
        return ClassificationResult(
            kind=ProgramKind.NATIVE,
            evidence=["native: nenhum marcador de fonte ou runtime reconhecido"],
        )
    except Exception as e:  # noqa: BLE001 - fail-safe deliberado
        # Contrato: jamais derruba o pipeline. Loga em debug e cai em NATIVE.
        logger.debug("classify_program_kind absorveu excecao -> NATIVE: %s", e)
        return ClassificationResult(
            kind=ProgramKind.NATIVE,
            evidence=[f"native: fail-safe apos excecao interna ({type(e).__name__})"],
        )
