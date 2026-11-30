"""Descompilador de Python congelado (PyInstaller/cx_Freeze) — fluxo de 2 estagios (v2).

Recupera fonte legivel de um executavel Python congelado em dois passos:

  1. **Extracao** do arquivo PyInstaller (CArchive embutido no `.exe`) -> `.pyc`,
     com um extrator PROPRIO puro-Python (so `struct`/`zlib`). O CArchive guarda
     cada entrada com `(offset, tamanho_comprimido, tamanho_descomprimido, flag)`;
     entradas comprimidas usam zlib. Diferente do ASAR (nao comprimido), aqui o
     vetor de zip-bomb existe -> a descompressao e INCREMENTAL com aborto ao
     exceder o cap (nunca `zlib.decompress` de uma vez).
  2. **Descompilacao** de cada `.pyc` -> `.py` via `decompyle3`, invocado SEMPRE
     como subprocess isolado (`run_external_tool`), 1 `.pyc` por chamada, com
     timeout proprio. `partial=True` quando alguns `.pyc` falham mas >0 sao
     recuperados (comum: bytecode de versao nao suportada).

Contrato comum dos descompiladores (`DecompileResult`):
  `ok := tool_result_util AND files_recovered > 0` — emitir 0 arquivos e falha.

Seguranca (espelha `asar_reader.py`/`archive_handler.py`, Regra 27 — T3):
  - Containment de escrita por `safe_join`/`is_within_root` de `safe_extract`
    (publicos), com constantes de limite PROPRIAS (nao importa os `_DEFAULT_*`
    privados do asar_reader).
  - `st_size` lido UMA vez; `(offset, size)` validado contra ele ANTES de fatiar;
    exige `len(lido) == size` (pega truncamento).
  - Caps proprios: total / numero de arquivos / por-arquivo / profundidade.
  - A05: extracao usa SO `struct`/`zlib`; JAMAIS `marshal.loads`/`pickle.loads`/
    `import` de conteudo nao confiavel no processo do servidor.
  - LAZY (B11): `decompyle3` NUNCA e importado no nivel de modulo (quebraria o
    import de quem nao o tem instalado) — so dentro de `is_available()`.

Degradacao graciosa (A10): `decompyle3` ausente, extracao vazia, timeout ou
crash -> `DecompileResult(ok=False)` SEM levantar; o router cai no Inventario.
"""
from __future__ import annotations

import importlib.util
import logging
import os
import struct
import sys
import zlib
from pathlib import Path

# Binding patchavel (B2): nomes NUS de `external_tool` -> viram atributos
# patchaveis deste modulo (o monkeypatch dos testes intercepta). Proibido
# `from . import external_tool; external_tool.run_external_tool(...)`.
from .external_tool import (  # noqa: F401  (DecompileResult/ToolResult expostos p/ patch)
    DecompileResult,
    ToolResult,
    force_clean_dir,
    output_within_caps,
    run_external_tool,
    which_tool,
)
from ..safe_extract import PathEscapeError, is_within_root, safe_join

logger = logging.getLogger(__name__)


# Limites proprios (mesma ordem de grandeza do asar_reader; constantes locais,
# NAO reuso dos `_DEFAULT_*` privados do asar_reader — B12).
_MAX_TOTAL_BYTES = 500 * 1024 * 1024   # 500 MB descomprimido no total
_MAX_FILES = 10_000                    # 10k entradas extraidas
_MAX_FILE_BYTES = 100 * 1024 * 1024    # 100 MB por entrada (comprimida E descomprimida)
_MAX_DEPTH = 64                        # profundidade de diretorios logicos

# Cookie do CArchive PyInstaller. O arquivo termina (ou quase) com esta magic.
# Layout do cookie (a partir da magic): magic[8] + lengthofPackage(u32) +
# toc_offset(u32) + toc_size(u32) + pyvers(u32) [+ pylibname[64] nas versoes
# 2.1+]. Suportamos as duas larguras (24 e 88 bytes).
_PYINST_MAGIC = b"MEI\014\013\012\013\016"
_COOKIE_FMT_NOLIB = "!8sIIii"      # magic, lengthofPackage, toc, tocLen, pyvers
_COOKIE_SIZE_NOLIB = struct.calcsize(_COOKIE_FMT_NOLIB)        # 24
_COOKIE_FMT_LIB = "!8sIIii64s"     # + pylibname[64]
_COOKIE_SIZE_LIB = struct.calcsize(_COOKIE_FMT_LIB)            # 88

# Quanto da cauda do arquivo varremos atras da magic (o cookie fica perto do
# fim; este teto evita varrer um .exe inteiro em memoria).
_TAIL_SEARCH_BYTES = 4 * 1024 * 1024

# Chunk da descompressao incremental (aborta ao exceder o cap por-arquivo).
_INFLATE_CHUNK = 256 * 1024

# unpackers-js-decomp#3 — magic `.pyc` (2 bytes LE + b"\r\n") da versao FINAL de
# cada CPython. O decompyle3/xdis escolhe o desassemblador pela magic; com magic
# zerada NENHUM modulo extraido era identificado (stage-2 recuperava 0). A versao
# vem do `pyvers` do cookie. A versao do interpretador atual usa
# `importlib.util.MAGIC_NUMBER` (cobre um host mais novo que a tabela).
_PYC_MAGIC_POR_VERSAO = {
    (2, 7): 62211,
    (3, 0): 3131, (3, 1): 3151, (3, 2): 3180, (3, 3): 3230, (3, 4): 3310,
    (3, 5): 3351, (3, 6): 3379, (3, 7): 3394, (3, 8): 3413, (3, 9): 3425,
    (3, 10): 3439, (3, 11): 3495, (3, 12): 3531, (3, 13): 3571,
}


class PyInstallerError(Exception):
    """Erro ESTRUTURAL do CArchive: cookie/TOC ausente ou inconsistente.

    Espelha `AsarError`: erro estrutural levanta; entrada INDIVIDUAL perigosa
    (escapa, comprimida demais, truncada) e pulada, nao levanta.
    """


# ---------------------------------------------------------------------------
# Disponibilidade + descompilacao
# ---------------------------------------------------------------------------
def is_available() -> bool:
    """True se `decompyle3` esta importavel (degradacao graciosa air-gapped).

    LAZY de proposito (B11): o import vive AQUI, nunca no topo do modulo — assim
    o servidor que nao tem `decompyle3` ainda consegue importar este modulo
    (e cair no Inventario), em vez de estourar no import.
    """
    try:
        import decompyle3  # noqa: F401  — so para checar presenca
    except Exception:  # ImportError e qualquer falha de import de C-ext
        return False
    return True


def decompile(
    target_dir: str | os.PathLike,
    out_dir: str | os.PathLike,
    *,
    timeout: int = 120,
    max_files: int | None = None,
    max_total_bytes: int | None = None,
) -> DecompileResult:
    """Descompila um app PyInstaller em `target_dir` para `.py` em `out_dir`.

    Guard uniforme (B3): se `is_available()` (nome nu, patchavel) for `False`,
    retorna `DecompileResult(ok=False, files_recovered=0)` SEM levantar — o
    router cai no Inventario honesto.

    Fluxo: extrai os `.pyc` do(s) executavel(eis) PyInstaller para uma pasta de
    staging dentro de `out_dir`; depois roda `decompyle3` por `.pyc` (subprocess
    isolado, 1 arquivo/chamada). `partial=True` quando alguns falham mas >0 sao
    recuperados. `ok := <houve util> AND files_recovered > 0`.
    """
    out_path = Path(out_dir)
    target_path = Path(target_dir)

    if not is_available():
        return DecompileResult(
            ok=False,
            out_dir=out_path,
            files_recovered=0,
            tool="decompyle3",
            tool_version="",
            partial=False,
            error="decompyle3 indisponivel (instale no venv: pip install decompyle3)",
        )

    # (M-13) Limpa residuo de execucao anterior ANTES do mkdir (inclui o staging
    # `_pyc`): `files_recovered` conta SO o que esta corrida emitiu.
    force_clean_dir(out_path)
    out_path.mkdir(parents=True, exist_ok=True)
    out_resolved = out_path.resolve()

    # Caps None (ou ausentes) -> defaults seguros proprios. Uniformiza a
    # assinatura com dotnet/java (int | None = None) e e robusto a chamador que
    # passe None: o cap de zip-bomb/contagem (B9) NUNCA fica desligado por engano
    # nem estoura TypeError no extrator (que consome os caps em aritmetica).
    if max_files is None:
        max_files = _MAX_FILES
    if max_total_bytes is None:
        max_total_bytes = _MAX_TOTAL_BYTES

    # --- Estagio 1: extrair os .pyc do(s) arquivo(s) PyInstaller ---
    staging = out_path / "_pyc"
    try:
        pyc_files = _extract_all_pyinstaller(
            target_path,
            staging,
            max_files=max_files,
            max_total_bytes=max_total_bytes,
        )
    except Exception as exc:  # fail-secure: extracao jamais derruba o servidor
        logger.debug("python_decompiler: extracao falhou: %s", exc)
        return DecompileResult(
            ok=False,
            out_dir=out_path,
            files_recovered=0,
            tool="decompyle3",
            tool_version="",
            partial=False,
            error=f"extracao PyInstaller falhou: {type(exc).__name__}",
        )

    if not pyc_files:
        return DecompileResult(
            ok=False,
            out_dir=out_path,
            files_recovered=0,
            tool="decompyle3",
            tool_version="",
            partial=False,
            error="nenhum .pyc recuperado do executavel PyInstaller",
        )

    # --- Estagio 2: decompyle3 por .pyc (subprocess isolado, B11) ---
    recovered = 0
    failed = 0
    for pyc in pyc_files:
        rel = pyc.relative_to(staging)
        try:
            dest = safe_join(out_resolved, rel.with_suffix(".py").as_posix())
        except PathEscapeError:
            failed += 1
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)

        # decompyle3 escreve a fonte no STDOUT; redirecionamos para o .py.
        res = run_external_tool(
            [sys.executable, "-m", "decompyle3", str(pyc)],
            cwd=str(out_resolved),
            timeout=timeout,
        )
        if res.ok and res.stdout and not res.timed_out:
            try:
                dest.write_text(res.stdout, encoding="utf-8")
            except OSError:
                failed += 1
                continue
            if not is_within_root(dest, out_resolved):
                # Defesa pos-escrita (parent symlink): remove e contabiliza falha.
                try:
                    dest.unlink()
                except OSError:
                    pass
                failed += 1
                continue
            recovered += 1
        else:
            failed += 1

    # (M-8) Cap de volume da fonte `.py` RECUPERADA. Medimos so os `.py` emitidos
    # (`pattern="*.py"`), nao o staging `_pyc` (intermediario, ja capeado pela
    # EXTRACAO acima — _MAX_TOTAL_BYTES/_MAX_FILES). Estourou -> apaga a saida e
    # falha (o router degrada para o Inventario). Caps default do external_tool,
    # independentes do orcamento da extracao.
    dentro, motivo = output_within_caps(out_path, pattern="*.py")
    if not dentro:
        force_clean_dir(out_path)
        return DecompileResult(
            ok=False,
            out_dir=out_path,
            files_recovered=0,
            tool="decompyle3",
            tool_version="",
            partial=False,
            error=motivo,
        )

    partial = recovered > 0 and failed > 0
    return DecompileResult(
        ok=recovered > 0,
        out_dir=out_path,
        files_recovered=recovered,
        tool="decompyle3",
        tool_version="",
        partial=partial,
        error="" if recovered > 0 else f"{failed} .pyc falharam, nenhum recuperado",
    )


# ---------------------------------------------------------------------------
# Extrator PyInstaller (puro struct/zlib — A05/B9/B11/B12)
# ---------------------------------------------------------------------------
def _extract_all_pyinstaller(
    target_dir: Path,
    dest_dir: Path,
    *,
    max_files: int,
    max_total_bytes: int,
) -> list[Path]:
    """Extrai os `.pyc` de TODO executavel PyInstaller sob `target_dir`.

    Varre os candidatos a executavel (`.exe` e arquivos sem extensao) procurando
    o cookie do CArchive; para cada um que tiver, extrai as entradas de codigo
    para `dest_dir`. Retorna a lista de `.pyc` escritos (contidos em `dest_dir`).
    Orcamentos `max_files`/`max_total_bytes` sao COMPARTILHADOS entre todos os
    executaveis (o teto e global, nao por-arquivo).
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest_dir.resolve()

    written: list[Path] = []
    budget = {"files": 0, "bytes": 0}

    for exe in _iter_candidate_executables(target_dir):
        try:
            _extract_one_pyinstaller(
                exe,
                dest_resolved,
                written,
                budget,
                max_files=max_files,
                max_total_bytes=max_total_bytes,
            )
        except PyInstallerError:
            # Candidato sem CArchive valido — ignora e tenta o proximo.
            continue
        except Exception as exc:  # fail-secure por executavel
            logger.debug("python_decompiler: falha ao extrair %s: %s", exe, exc)
            continue

    return written


def _iter_candidate_executables(root: Path):
    """Itera candidatos a executavel PyInstaller sob `root` (top-level apenas).

    PyInstaller emite o CArchive no `.exe` da raiz do app (onedir/onefile).
    Mantemos a varredura rasa (sem descer) para nao gastar orcamento varrendo
    a arvore inteira: o cookie vive no executavel principal.
    """
    if root.is_file():
        yield root
        return
    if not root.is_dir():
        return
    try:
        entries = sorted(root.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return
    for p in entries:
        if not p.is_file():
            continue
        suf = p.suffix.lower()
        if suf in ("", ".exe", ".bin"):
            yield p


def _find_cookie(fh, file_size: int) -> tuple[int, int, int, int, int]:
    """Localiza o cookie do CArchive na cauda do arquivo.

    Retorna `(archive_start, toc_offset, toc_size, cookie_pos, pyvers)`:
      - `archive_start`: offset (no arquivo) onde o CArchive logico comeca; todos
        os offsets do TOC sao relativos a ele.
      - `toc_offset`/`toc_size`: posicao do TOC DENTRO do CArchive.
      - `cookie_pos`: offset do cookie (para sanidade).
      - `pyvers`: versao do Python congelado gravada no cookie (ex.: 308, 312;
        PyInstaller antigo: 27, 36). Usada para a magic do `.pyc` reconstruido
        (unpackers-js-decomp#3).
    Levanta `PyInstallerError` se a magic nao for achada ou os campos forem
    inconsistentes.
    """
    tail = min(file_size, _TAIL_SEARCH_BYTES)
    fh.seek(file_size - tail)
    blob = fh.read(tail)
    idx = blob.rfind(_PYINST_MAGIC)
    if idx < 0:
        raise PyInstallerError("cookie PyInstaller (magic MEI) nao encontrado")

    cookie_pos = (file_size - tail) + idx

    # Le o cookie a partir da magic; tenta a forma com pylibname e sem.
    fh.seek(cookie_pos)
    raw = fh.read(_COOKIE_SIZE_LIB)
    if len(raw) >= _COOKIE_SIZE_LIB:
        _, length_pkg, toc_off, toc_len, pyvers, _lib = struct.unpack(
            _COOKIE_FMT_LIB, raw[:_COOKIE_SIZE_LIB]
        )
        cookie_size = _COOKIE_SIZE_LIB
    elif len(raw) >= _COOKIE_SIZE_NOLIB:
        _, length_pkg, toc_off, toc_len, pyvers = struct.unpack(
            _COOKIE_FMT_NOLIB, raw[:_COOKIE_SIZE_NOLIB]
        )
        cookie_size = _COOKIE_SIZE_NOLIB
    else:
        raise PyInstallerError("cookie PyInstaller truncado")

    # Sanidade dos campos declarados (defesa contra valores absurdos).
    if length_pkg <= 0 or length_pkg > file_size:
        raise PyInstallerError("lengthofPackage do cookie fora de faixa")
    if toc_len <= 0 or toc_off < 0 or toc_off + toc_len > length_pkg:
        raise PyInstallerError("TOC do cookie fora de faixa")

    # O CArchive logico termina no fim do cookie e tem `length_pkg` bytes.
    archive_start = (cookie_pos + cookie_size) - length_pkg
    if archive_start < 0:
        raise PyInstallerError("inicio do CArchive calculado e negativo")

    return archive_start, toc_off, toc_len, cookie_pos, pyvers


def _parse_toc(toc_bytes: bytes):
    """Itera as entradas do TOC do CArchive.

    Cada entrada: `entry_len(!I)` + `data_pos(!I)` + `compressed_size(!I)` +
    `uncompressed_size(!I)` + `compress_flag(!B)` + `typecode(!c)` + nome
    (`entry_len - 18` bytes, terminado/preenchido com NUL). Emite
    `(data_pos, comp_size, uncomp_size, comp_flag, typecode, name)`.
    """
    cursor = 0
    total = len(toc_bytes)
    entry_hdr = struct.calcsize("!IIIIBc")  # 18
    while cursor + entry_hdr <= total:
        (
            entry_len,
            data_pos,
            comp_size,
            uncomp_size,
            comp_flag,
            typecode,
        ) = struct.unpack("!IIIIBc", toc_bytes[cursor:cursor + entry_hdr])
        if entry_len < entry_hdr or cursor + entry_len > total:
            break  # TOC truncado/inconsistente — para de forma segura
        name_raw = toc_bytes[cursor + entry_hdr:cursor + entry_len]
        name = name_raw.split(b"\x00", 1)[0].decode("utf-8", "ignore")
        cursor += entry_len
        yield data_pos, comp_size, uncomp_size, comp_flag, typecode, name


def _extract_one_pyinstaller(
    exe_path: Path,
    dest_resolved: Path,
    written: list[Path],
    budget: dict,
    *,
    max_files: int,
    max_total_bytes: int,
) -> None:
    """Extrai as entradas de codigo de UM executavel PyInstaller para `dest`.

    Mutaciona `written` (paths escritos) e `budget` (orcamento global). Entradas
    perigosas (escapam, grandes demais, truncadas, tipo nao-codigo) sao puladas
    sem levantar; so erro ESTRUTURAL (sem cookie/TOC) levanta `PyInstallerError`.
    """
    file_size = os.stat(exe_path).st_size  # st_size lido UMA vez (invariante T3)

    with exe_path.open("rb") as fh:
        archive_start, toc_off, toc_len, _cookie_pos, pyvers = _find_cookie(fh, file_size)

        # TOC validado contra o tamanho real antes de ler.
        toc_abs = archive_start + toc_off
        if toc_abs < 0 or toc_abs + toc_len > file_size:
            raise PyInstallerError("TOC ultrapassa o fim do arquivo")
        fh.seek(toc_abs)
        toc_bytes = fh.read(toc_len)
        if len(toc_bytes) != toc_len:
            raise PyInstallerError("leitura curta do TOC")

        for data_pos, comp_size, uncomp_size, comp_flag, typecode, name in _parse_toc(toc_bytes):
            # Apenas entradas de CODIGO Python: 's' (script), 'm'/'M' (modulo).
            # 'z'/'Z' (PYZ) sao tratados a parte no futuro; demais sao dados.
            tc = typecode if isinstance(typecode, bytes) else bytes(typecode)
            if tc not in (b"s", b"m", b"M"):
                continue

            if not name:
                continue

            # --- Profundidade logica ---
            logical = name.replace("\\", "/")
            if logical.count("/") > _MAX_DEPTH:
                continue

            # --- Caps de quantidade ---
            if budget["files"] >= max_files:
                break

            # --- Validacao de (offset, size) contra o tamanho REAL (B9) ---
            data_abs = archive_start + data_pos
            if (
                comp_size <= 0
                or comp_size > _MAX_FILE_BYTES
                or data_abs < 0
                or data_abs + comp_size > file_size
            ):
                continue
            if uncomp_size < 0 or uncomp_size > _MAX_FILE_BYTES:
                continue

            # --- Le os bytes comprimidos e confere o comprimento ---
            fh.seek(data_abs)
            raw = fh.read(comp_size)
            if len(raw) != comp_size:
                continue  # truncado em disco

            # --- Descompressao incremental com aborto ao exceder o cap (B9) ---
            if comp_flag:
                data = _inflate_capped(raw, _MAX_FILE_BYTES)
                if data is None:
                    continue  # excedeu o cap ou zlib invalido -> pula
            else:
                data = raw

            if len(data) > _MAX_FILE_BYTES:
                continue
            if budget["bytes"] + len(data) > max_total_bytes:
                break  # estourou o orcamento total -> para

            # --- PyInstaller grava .pyc SEM o cabecalho de magic+timestamp;
            # reanexamos um cabecalho com a magic da versao congelada (pyvers do
            # cookie) para o decompyle3 reconhecer (unpackers-js-decomp#3). ---
            payload = _ensure_pyc_header(data, pyvers)

            # --- Destino contido (safe_join + revalidacao de realpath) ---
            rel_name = logical
            if not rel_name.endswith(".pyc"):
                rel_name = rel_name + ".pyc"
            try:
                target = safe_join(dest_resolved, rel_name)
            except PathEscapeError:
                continue

            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                with target.open("wb") as out:
                    out.write(payload)
            except OSError:
                continue
            if not is_within_root(target, dest_resolved):
                try:
                    target.unlink()
                except OSError:
                    pass
                continue

            written.append(target)
            budget["files"] += 1
            budget["bytes"] += len(data)


def _inflate_capped(raw: bytes, max_bytes: int) -> bytes | None:
    """Descomprime `raw` (zlib) de forma INCREMENTAL, abortando se exceder o cap.

    NUNCA `zlib.decompress(raw)` de uma vez: um stream malicioso poderia explodir
    em GBs. Alimenta o descompressor em blocos e para assim que o acumulado
    ultrapassa `max_bytes` (retorna `None`). `None` tambem em zlib invalido.
    """
    decompressor = zlib.decompressobj()
    out = bytearray()
    try:
        view = memoryview(raw)
        pos = 0
        n = len(view)
        while pos < n:
            chunk = decompressor.decompress(
                view[pos:pos + _INFLATE_CHUNK], _INFLATE_CHUNK
            )
            out.extend(chunk)
            if len(out) > max_bytes:
                return None
            # `unconsumed_tail` realimenta quando o limite de saida foi atingido.
            pos += _INFLATE_CHUNK
            while decompressor.unconsumed_tail:
                chunk = decompressor.decompress(
                    decompressor.unconsumed_tail, _INFLATE_CHUNK
                )
                out.extend(chunk)
                if len(out) > max_bytes:
                    return None
        out.extend(decompressor.flush())
        if len(out) > max_bytes:
            return None
    except zlib.error:
        return None
    return bytes(out)


def _versao_de_pyvers(pyvers) -> tuple[int, int] | None:
    """`pyvers` do cookie -> `(major, minor)`, ou None se fora de faixa.

    PyInstaller >= 4 grava `major*100 + minor` (308, 312); os antigos gravavam
    `major*10 + minor` (27, 36, 37) — mesma decodificacao do pyinstxtractor.
    """
    if not isinstance(pyvers, int) or isinstance(pyvers, bool) or pyvers <= 0:
        return None
    major, minor = divmod(pyvers, 100) if pyvers >= 100 else divmod(pyvers, 10)
    if major not in (2, 3):
        return None
    return major, minor


def _cabecalho_pyc(pyvers) -> bytes:
    """Cabecalho `.pyc` da versao congelada: magic certa + campos zerados.

    Tamanho da epoca (e o que o xdis le apos a magic): 16 bytes em >= 3.7
    (flags + mtime + tamanho), 12 em 3.3-3.6 (mtime + tamanho), 8 antes (mtime).
    Versao desconhecida -> placeholder de 16 bytes zerados (comportamento antigo).
    """
    versao = _versao_de_pyvers(pyvers)
    magic = None
    if versao is not None:
        if versao == tuple(sys.version_info[:2]):
            magic = importlib.util.MAGIC_NUMBER
        elif versao in _PYC_MAGIC_POR_VERSAO:
            magic = _PYC_MAGIC_POR_VERSAO[versao].to_bytes(2, "little") + b"\r\n"
    if versao is None or magic is None:
        return b"\x00" * 16
    if versao >= (3, 7):
        return magic + b"\x00" * 12
    if versao >= (3, 3):
        return magic + b"\x00" * 8
    return magic + b"\x00" * 4


def _ensure_pyc_header(data: bytes, pyvers: int | None = None) -> bytes:
    """Garante um cabecalho `.pyc` a frente do bytecode bruto.

    O CArchive grava o bytecode dos modulos SEM o cabecalho `.pyc` (magic +
    bit-field + timestamp + tamanho). Se o payload ja comeca com um marshal de
    code object (`b"c"` ou `b"\\xe3"`), prefixamos o cabecalho da VERSAO
    CONGELADA (`pyvers` do cookie, unpackers-js-decomp#3): a magic certa e o que
    permite ao decompyle3/xdis identificar o bytecode — com magic zerada nenhum
    modulo era reconhecido. Se o conteudo ja parecer um `.pyc` completo, deixamos
    como esta. Heuristica conservadora: o decompyle3 valida o resto.
    """
    if not data:
        return data
    # Code object marshalado comeca com 'c' (TYPE_CODE) ou '\xe3' (FLAG_REF).
    if data[0:1] in (b"c", b"\xe3"):
        return _cabecalho_pyc(pyvers) + data
    return data
