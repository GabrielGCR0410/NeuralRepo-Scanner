"""Descompilador .NET gerenciado — IL -> C# via `ilspycmd` (ILSpy CLI) (v2-S2).

Programa instalado classificado como `dotnet` raramente e codigo-fonte: e um
assembly gerenciado (IL). Esta camada tenta recuperar C# legivel para que o
pipeline Reversa rode sobre a FONTE (igual ao ramo Electron com o `.asar`).

`ilspycmd` e uma ferramenta externa OPCIONAL (.NET global tool). O sistema e
air-gapped: nunca a baixamos em runtime. Se faltar, `is_available()` devolve
`False` e o roteamento (v2-S5) cai para o Inventario de Binario honesto —
degradacao graciosa, comportamento identico a v1.

Contrato (espelha os outros descompiladores e os unpackers da v1):
  - Fail-secure: `decompile` NUNCA levanta. Ferramenta ausente, timeout, crash
    ou 0 arquivos -> `DecompileResult(ok=False)`.
  - `ok := tool_result.ok AND files_recovered > 0` (B6): ferramenta que sai 0
    mas nao emite nenhum `.cs` util e tratada como falha.

Binding patchavel (B2): importamos `which_tool`/`run_external_tool` e os
chamamos por NOME NU, para que sejam atributos deste modulo e os testes possam
intercepta-los com `monkeypatch.setattr`. Proibido qualificar via
`external_tool.run_external_tool(...)` — o patch nao pegaria.
"""
from __future__ import annotations

import logging
import os
import struct
from pathlib import Path

from .external_tool import (
    which_tool,
    run_external_tool,
    force_clean_dir,
    output_within_caps,
    ToolResult,
    DecompileResult,
)
from ..classifier import _glob_shallow
from ..safe_extract import path_within_root

logger = logging.getLogger(__name__)

# Nome canonico da ferramenta e variavel de ambiente do override de caminho.
_TOOL_NAME = "ilspycmd"
_ENV_PATH = "ILSPYCMD_PATH"

# Extensoes de assembly gerenciado que o ilspycmd descompila.
_ASSEMBLY_EXTS = (".dll", ".exe")

# unpackers-js-decomp#2 — marcadores do assembly de ENTRADA e o teto da busca. O
# classifier decide DOTNET por um `*.runtimeconfig.json`/`*.deps.json` ate 3
# niveis (ex.: Velopack/Squirrel com o app em `current/`); procuramos no MESMO
# layout (mesmo `_glob_shallow`, mesma poda de dirs de build).
_ENTRY_MARKERS = (".runtimeconfig.json", ".deps.json")
_MARKER_DEPTH = 3

# Indice do data directory CLR (IMAGE_DIRECTORY_ENTRY_COM_DESCRIPTOR) no PE.
_CLR_DIR_INDEX = 14


def is_available() -> bool:
    """`True` se o `ilspycmd` for resolvivel (degradacao graciosa air-gapped).

    Prefere um override explicito valido (`ILSPYCMD_PATH` apontando para arquivo
    existente); senao cai para o PATH via `shutil.which`. Override invalido nunca
    finge disponibilidade (fail-closed, garantido por `which_tool`).
    """
    return which_tool(_TOOL_NAME, env_override=os.environ.get(_ENV_PATH)) is not None


def _pe_gerenciado(caminho: Path) -> bool | None:
    """Le o cabecalho PE e diz se o arquivo e um assembly .NET (tem diretorio CLR).

    `True` = PE com cabecalho CLR (gerenciado); `False` = PE valido SEM CLR
    (nativo: apphost, `Update.exe`, `e_sqlite3.dll`...); `None` = nao deu para
    decidir (nao e PE legivel). Le so os primeiros ~300 bytes; nunca levanta.
    """
    try:
        with caminho.open("rb") as fh:
            dos = fh.read(64)
            if len(dos) < 64 or dos[:2] != b"MZ":
                return None
            e_lfanew = struct.unpack_from("<I", dos, 0x3C)[0]
            if e_lfanew < 64 or e_lfanew > 64 * 1024 * 1024:
                return None
            fh.seek(e_lfanew)
            nt = fh.read(4 + 20 + 240)  # assinatura + COFF + optional header (PE32+)
    except OSError:
        return None
    if len(nt) < 4 + 20 + 2 or nt[:4] != b"PE\x00\x00":
        return None
    opt = nt[24:]
    magic = struct.unpack_from("<H", opt, 0)[0]
    if magic == 0x10B:        # PE32
        n_off, dd_off = 92, 96
    elif magic == 0x20B:      # PE32+
        n_off, dd_off = 108, 112
    else:
        return None
    fim_clr = dd_off + (_CLR_DIR_INDEX + 1) * 8
    if len(opt) < n_off + 4:
        return None
    if struct.unpack_from("<I", opt, n_off)[0] <= _CLR_DIR_INDEX or len(opt) < fim_clr:
        return False  # sem espaco para o diretorio CLR -> nativo
    rva, tamanho = struct.unpack_from("<II", opt, dd_off + _CLR_DIR_INDEX * 8)
    return rva != 0 and tamanho != 0


def _escolher_assembly(candidatos: list[Path]) -> Path | None:
    """Melhor candidato: gerenciado > indeterminado; PE nativo e DESCARTADO.

    A ordem de entrada e a preferencia de desempate (a primeira vence).
    """
    indeterminado: Path | None = None
    for asm in candidatos:
        tipo = _pe_gerenciado(asm)
        if tipo is True:
            return asm
        if tipo is None and indeterminado is None:
            indeterminado = asm
    return indeterminado


def _find_assembly(target_dir: Path) -> Path | None:
    """Localiza o assembly principal (`*.dll`/`*.exe`) do app em `target_dir`.

    Heuristica barata e deterministica (unpackers-js-decomp#2):
      1. Marcador de ENTRADA (`<stem>.runtimeconfig.json`/`<stem>.deps.json`) no
         MESMO layout que o classifier usou (ate `_MARKER_DEPTH` niveis — cobre
         Velopack/Squirrel, com o app em `current/`), do mais raso ao mais fundo:
         o assembly `<stem>.dll`/`<stem>.exe` ao lado do marcador vence.
      2. Sem marcador casando: `.dll`/`.exe` do topo, preferindo o `.exe` (o app)
         as DLLs de dependencia que ordenam antes (`Microsoft.*`, `Aaa.*`).
    PE NATIVO (sem cabecalho CLR: apphost, `Update.exe`, `e_sqlite3.dll`) nunca e
    escolhido — o ilspycmd falharia e o app cairia no Inventario. Candidato cujo
    realpath sai da raiz (junction) e ignorado. `None` se nada gerenciado.
    """
    try:
        root_real = os.path.realpath(target_dir)
    except (OSError, ValueError):
        return None

    def _contido(p: Path) -> bool:
        try:
            return p.is_file() and path_within_root(p, root_real)
        except (OSError, ValueError):
            return False

    # 1) Assembly do stem de um marcador de entrada (mais raso primeiro).
    marcadores: list[str] = []
    for sufixo in _ENTRY_MARKERS:
        marcadores.extend(_glob_shallow(target_dir, f"*{sufixo}", _MARKER_DEPTH))
    marcadores.sort(key=lambda m: (os.path.relpath(m, target_dir).count(os.sep), m.lower()))
    for m in marcadores:
        nome = os.path.basename(m)
        sufixo = next(s for s in _ENTRY_MARKERS if nome.lower().endswith(s))
        stem = nome[: -len(sufixo)]
        pasta = Path(m).parent
        do_stem = [pasta / f"{stem}{ext}" for ext in _ASSEMBLY_EXTS]
        escolhido = _escolher_assembly([p for p in do_stem if _contido(p)])
        if escolhido is not None:
            return escolhido

    # 2) Sem marcador casando: candidatos do topo, `.exe` antes de `.dll`.
    try:
        candidatos = sorted(
            (p for p in target_dir.iterdir()
             if p.suffix.lower() in _ASSEMBLY_EXTS and _contido(p)),
            key=lambda p: (p.suffix.lower() != ".exe", p.name.lower()),
        )
    except OSError:
        return None
    return _escolher_assembly(candidatos)


def _count_cs(out_dir: Path) -> int:
    """Conta recursivamente os `.cs` emitidos em `out_dir` (0 se inexistente)."""
    if not out_dir.exists():
        return 0
    return sum(1 for _ in out_dir.rglob("*.cs"))


def decompile(
    target_dir: Path,
    out_dir: Path,
    *,
    timeout: int = 120,
    max_files: int | None = None,
    max_total_bytes: int | None = None,
) -> DecompileResult:
    """Descompila o assembly gerenciado de `target_dir` em `out_dir` (IL -> C#).

    Fluxo:
      1. Guard (B3): se `ilspycmd` indisponivel -> `DecompileResult(ok=False)`,
         sem levantar.
      2. Localiza o assembly principal; sem assembly -> falha graciosa.
      3. Monta `cmd = [tool, <asm>, "-o", str(out_dir), "-p"]` (lista, sem shell)
         e executa via `run_external_tool` (timeout obrigatorio).
      4. Conta os `.cs` emitidos. `ok := tool_result.ok AND files_recovered > 0`
         (B6): exit 0 com 0 arquivos = falha.

    `max_files`/`max_total_bytes` (M-8): teto do volume emitido em disco. `None`
    cai nos defaults seguros de `external_tool`. Excedido -> apaga `out_dir` e
    devolve `ok=False` (o router degrada para o Inventario).
    """
    # (B3) Guard uniforme — sempre primeiro, deriva o seam de `is_available`.
    if not is_available():
        return DecompileResult(
            ok=False, out_dir=out_dir, files_recovered=0, tool=_TOOL_NAME,
            tool_version="", partial=False,
            error="descompilador .NET indisponivel — instale ilspycmd e defina ILSPYCMD_PATH",
        )

    tool = which_tool(_TOOL_NAME, env_override=os.environ.get(_ENV_PATH))

    assembly = _find_assembly(Path(target_dir))
    if assembly is None:
        return DecompileResult(
            ok=False, out_dir=out_dir, files_recovered=0, tool=_TOOL_NAME,
            tool_version="", partial=False,
            error="nenhum assembly gerenciado (.dll/.exe) encontrado",
        )

    # (M-13) Limpa qualquer residuo de uma execucao anterior ANTES do mkdir, para
    # que `files_recovered` conte SO o que esta corrida emitiu.
    force_clean_dir(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # cmd SEMPRE lista (sem shell=True): assembly e um token unico -> sem A03.
    cmd = [tool, str(assembly), "-o", str(out_dir), "-p"]
    tool_result: ToolResult = run_external_tool(cmd, cwd=str(out_dir), timeout=timeout)

    # (M-8) Cap de volume da saida: ferramenta apontada a binario adversario/enorme
    # poderia explodir o disco. Estourou o teto -> apaga tudo e falha (-> Inventario).
    dentro, motivo = output_within_caps(
        out_dir, max_total_bytes=max_total_bytes, max_files=max_files
    )
    if not dentro:
        force_clean_dir(out_dir)
        return DecompileResult(
            ok=False, out_dir=out_dir, files_recovered=0, tool=_TOOL_NAME,
            tool_version="", partial=False, error=motivo,
        )

    files_recovered = _count_cs(out_dir)
    # (B6) ok exige ferramenta OK *e* fonte util emitida.
    ok = bool(tool_result.ok) and files_recovered > 0

    return DecompileResult(
        ok=ok,
        out_dir=out_dir,
        files_recovered=files_recovered,
        tool=_TOOL_NAME,
        tool_version="",
        partial=False,
        error="" if ok else (tool_result.error or "descompilacao sem fonte recuperavel"),
    )
