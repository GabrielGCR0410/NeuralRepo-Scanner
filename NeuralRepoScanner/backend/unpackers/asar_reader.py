"""Parser ASAR seguro em Python puro (Sprint 1).

ASAR e o formato de empacotamento do Electron: um unico arquivo com um
cabecalho JSON (arvore de metadados) seguido de todos os payloads
concatenados.

Layout do cabecalho (Chromium Pickle) — 4 x uint32 little-endian:

    [4][header_size][header_object_size][json_len]

seguido de `json_len` bytes de JSON UTF-8 + padding de alinhamento.
A base do conteudo e `8 + header_size`. Cada arquivo no JSON tem
`{"size": N, "offset": "O"}`, onde **offset e uma STRING decimal**; os
bytes do arquivo sao `conteudo_total[base + int(O) : base + int(O) + N]`.
Diretorios sao `{"files": {...}}` (recursivo).

O Pickle alinha cada payload a 4 bytes; como os offsets sao explicitos e a
base ja inclui `header_size` (com seu proprio padding), nao precisamos
recalcular alinhamento na leitura — confiamos no par (offset, size) e o
validamos contra o tamanho real do arquivo em disco.

Contrato (espelha `archive_handler.py`):
  - Erro ESTRUTURAL (header/json invalido, arquivo nao e asar) -> AsarError.
  - Entrada INDIVIDUAL perigosa (.., absoluto, `link`, `unpacked`,
    offset/size invalido, escapa da raiz, truncado) -> pula + registra em
    `skipped` (NAO levanta).

Casos NAO suportados na v1 (pulados, nunca executados):
  - `unpacked: true`  -> o arquivo vive FORA do asar (reason "unpacked, v1.1").
  - `link`            -> symlink; jamais criado (reason "symlink rejeitado").
"""
from __future__ import annotations

import json
import logging
import os
import re
import struct
from pathlib import Path

from backend.unpackers.safe_extract import PathEscapeError, is_within_root, safe_join

logger = logging.getLogger(__name__)


# Limites padrao (mesma ordem de grandeza de archive_handler.py).
_DEFAULT_MAX_TOTAL_BYTES = 500 * 1024 * 1024   # 500 MB extraido no total
_DEFAULT_MAX_FILES = 10_000                     # 10k arquivos
_DEFAULT_MAX_FILE_BYTES = 100 * 1024 * 1024     # 100 MB por arquivo
_DEFAULT_MAX_DEPTH = 64                          # profundidade de diretorios

# offset deve ser um inteiro DECIMAL puro: "0", "5", "123" (sem sinal, sem
# espacos, sem "0x", sem ".0"). String vazia tambem e invalida.
_DECIMAL_RE = re.compile(r"^[0-9]+$")

# unpackers-core#5 — teto de digitos do offset ANTES do int(): nenhum arquivo real
# passa de 20 digitos (2**64 ~ 1.8e19), e um literal com milhares de digitos faria
# o int() levantar ValueError ("Exceeds the limit (4300 digits)") e abortar TODA a
# extracao em vez de pular so a entrada.
_MAX_OFFSET_DIGITS = 20

# Teto de aninhamento (dict/list) do JSON do cabecalho: acima disso o header e
# erro ESTRUTURAL. Antes o corte era implicito, o RecursionError do json.loads, que
# no CPython 3.12/3.13 depende da plataforma (Py_C_RECURSION_LIMIT: 3000 no Windows
# x64, 10000 no Linux): o mesmo asar com ~4000 niveis virava AsarError no Windows
# e era extraido em parte no Linux. 2500 fica abaixo do menor desses limites (o
# corte e sempre este) e muito acima de um asar real (cada diretorio soma 2 niveis;
# o extrator ja pula arquivos com mais de _DEFAULT_MAX_DEPTH diretorios).
_MAX_HEADER_NESTING = 2500

_HEADER_PREAMBLE = struct.calcsize("<IIII")  # 16 bytes


class AsarError(Exception):
    """Erro ESTRUTURAL do asar: cabecalho/JSON invalido ou nao e um asar."""


# ---------------------------------------------------------------------------
# Parse
# ---------------------------------------------------------------------------
def _read_header(raw: bytes) -> tuple[dict, int]:
    """Le o cabecalho e retorna (arvore_json, base_do_conteudo).

    Levanta `AsarError` em qualquer inconsistencia estrutural.
    """
    if len(raw) < _HEADER_PREAMBLE:
        raise AsarError("Arquivo pequeno demais para conter um cabecalho ASAR.")

    magic, header_size, header_object_size, json_len = struct.unpack(
        "<IIII", raw[:_HEADER_PREAMBLE]
    )

    # O primeiro u32 e sempre 4 (tamanho do campo header_size no Pickle).
    if magic != 4:
        raise AsarError(f"Magic invalido no cabecalho ASAR: {magic} (esperado 4).")

    # Coerencia entre os campos de tamanho declarados.
    if json_len <= 0 or header_object_size < json_len or header_size < header_object_size:
        raise AsarError("Campos de tamanho do cabecalho ASAR sao inconsistentes.")

    json_start = _HEADER_PREAMBLE
    json_end = json_start + json_len
    if json_end > len(raw):
        raise AsarError("JSON do cabecalho ultrapassa o tamanho do arquivo.")

    try:
        tree = json.loads(raw[json_start:json_end].decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        # unpackers-core#5: alem do JSONDecodeError (subclasse de ValueError), o
        # json.loads levanta ValueError num inteiro com milhares de digitos e
        # RecursionError num aninhamento absurdo — ambos sao erro ESTRUTURAL.
        raise AsarError(f"JSON do cabecalho ASAR invalido: {exc}") from exc

    if not isinstance(tree, dict) or "files" not in tree:
        raise AsarError("Cabecalho ASAR nao contem a arvore 'files'.")
    if _aninhamento_excede(tree, _MAX_HEADER_NESTING):
        raise AsarError(
            f"JSON do cabecalho ASAR aninhado demais (acima de {_MAX_HEADER_NESTING} niveis)."
        )

    base = 8 + header_size  # inicio dos payloads (padding ja absorvido)
    return tree, base


def _aninhamento_excede(obj: object, limite: int) -> bool:
    """True se `obj` tem mais de `limite` niveis de dict/list aninhados.

    Iterativo (pilha explicita), pelo mesmo motivo do `_iter_files`: a arvore pode
    ser funda demais para recursao. Para no primeiro ramo que passa do limite.
    """
    pilha: list[tuple[object, int]] = [(obj, 1)]
    while pilha:
        atual, nivel = pilha.pop()
        if isinstance(atual, dict):
            filhos = atual.values()
        elif isinstance(atual, list):
            filhos = atual
        else:
            continue
        if nivel > limite:
            return True
        pilha.extend((filho, nivel + 1) for filho in filhos)
    return False


def parse_asar(asar_path: str | os.PathLike) -> dict:
    """Le o cabecalho de um asar e retorna a arvore de metadados {"files": ...}.

    Cabecalho malformado / JSON invalido / arquivo inexistente -> AsarError.
    """
    path = Path(asar_path)
    if not path.is_file():
        raise AsarError(f"Arquivo ASAR nao encontrado: {asar_path}")

    # Le apenas o suficiente para o cabecalho: preambulo -> header_size -> JSON.
    with path.open("rb") as fh:
        preamble = fh.read(_HEADER_PREAMBLE)
        if len(preamble) < _HEADER_PREAMBLE:
            raise AsarError("Arquivo pequeno demais para conter um cabecalho ASAR.")
        _, header_size, _, _ = struct.unpack("<IIII", preamble)
        # header_size conta a partir do byte 8; somando 8 chegamos a base.
        # Sanidade defensiva contra header_size absurdo (evita read gigante).
        if header_size <= 0 or header_size > 256 * 1024 * 1024:
            raise AsarError("header_size do cabecalho ASAR fora de faixa.")
        rest = fh.read(header_size)  # cobre header_object_size + json + padding

    raw = preamble + rest
    tree, _ = _read_header(raw)
    return tree


def read_asar_package_name(asar_path: str | os.PathLike) -> str | None:
    """Lê `productName`/`name` do `package.json` de um asar SEM extrair tudo (Sprint 54).

    Permite nomear a pasta de artefatos ANTES da extração, de modo que toda a
    extração/recuperação/des-minify e o Blueprint final fiquem num único lugar
    (`sdd_base/<programa>/`), sem o vai-e-volta de pasta-token → rename.

    Procura `package.json` na raiz da árvore e um nível abaixo (apps que aninham).
    Fail-safe: qualquer erro estrutural/leitura/JSON → None (o caller cai no token
    de caminho, regressão zero).
    """
    # unpackers-core#5: o contrato é "qualquer erro -> None" — o corpo inteiro fica
    # sob o fail-safe (antes, offset absurdo/aninhamento profundo levantavam cru).
    try:
        return _ler_package_name(Path(asar_path))
    except Exception:  # noqa: BLE001 - fail-safe deliberado (asar não confiável)
        return None


def _ler_package_name(path: Path) -> str | None:
    """Corpo de `read_asar_package_name` (pode levantar; o wrapper absorve)."""
    try:
        st_size = os.stat(path).st_size
        tree, base = _read_header(_read_header_bytes(path))
    except (AsarError, OSError):
        return None

    files = tree.get("files")
    if not isinstance(files, dict):
        return None

    # Candidatos: package.json na raiz, depois 1 nível abaixo (cap defensivo).
    candidatos: list[dict] = []
    raiz = files.get("package.json")
    if isinstance(raiz, dict) and "files" not in raiz:
        candidatos.append(raiz)
    for _nome, meta in files.items():
        if len(candidatos) >= 6:
            break
        if isinstance(meta, dict) and isinstance(meta.get("files"), dict):
            sub = meta["files"].get("package.json")
            if isinstance(sub, dict) and "files" not in sub:
                candidatos.append(sub)

    for meta in candidatos:
        offset, motivo = _validate_offset_size(meta, base, st_size, _DEFAULT_MAX_FILE_BYTES)
        if motivo is not None:
            continue
        size = meta["size"]
        try:
            with path.open("rb") as fh:
                fh.seek(base + offset)
                data = fh.read(size)
            if len(data) != size:
                continue
            info = json.loads(data.decode("utf-8", "ignore"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            continue
        if isinstance(info, dict):
            nome = info.get("productName") or info.get("name") or ""
            nome = nome.strip() if isinstance(nome, str) else ""
            if nome:
                return nome
    return None


# ---------------------------------------------------------------------------
# Extract
# ---------------------------------------------------------------------------
def _member_name_is_safe(name: str) -> bool:
    """True se o nome relativo do membro nao tenta escapar (defesa rapida).

    A contencao definitiva e `safe_join`; este filtro barata pega os casos
    obvios cedo: vazio, absoluto, drive-letter, componente `..`.
    """
    if not name:
        return False
    normalized = name.replace("\\", "/")
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        return False
    return not any(part == ".." for part in normalized.split("/"))


def _member_name_is_valid(name: str) -> bool:
    """True se nenhum componente do nome e vazio, `.` ou contem NUL.

    unpackers-core#5: uma entrada `.` resolvia para a PROPRIA raiz de destino (o
    `open("wb")` levantava PermissionError e abortava tudo) e `sub/.` virava um
    ARQUIVO `sub`; NUL faz o `resolve()` levantar ValueError. Esses nomes nao
    descrevem um arquivo -> a entrada e pulada (registrada em `skipped`).
    """
    if "\x00" in name:
        return False
    return not any(part in ("", ".") for part in name.replace("\\", "/").split("/"))


def _iter_files(node: dict, prefix: str, depth: int):
    """Percorre a arvore em profundidade, emitindo (rel_path, meta, depth).

    `rel_path` usa `/` como separador logico (convertido na escrita).
    `depth` e a profundidade de DIRETORIOS ate o arquivo (raiz = 0).

    ITERATIVO (pilha explicita de iteradores, mesma ordem da versao recursiva):
    um header com ~1000+ niveis de aninhamento (que o json.loads ainda aceita)
    estourava a pilha com RecursionError no `yield from` recursivo e abortava a
    extracao inteira (unpackers-core#5). O corte por `max_depth` continua no
    caller (cada arquivo profundo vira um `skipped`).
    """
    files = node.get("files")
    if not isinstance(files, dict):
        return
    pilha = [(iter(files.items()), prefix, depth)]
    while pilha:
        itens, pfx, prof = pilha[-1]
        try:
            name, meta = next(itens)
        except StopIteration:
            pilha.pop()
            continue
        if not isinstance(meta, dict):
            continue
        rel = f"{pfx}/{name}" if pfx else name
        if "files" in meta:
            # Diretorio — desce um nivel.
            sub = meta.get("files")
            if isinstance(sub, dict):
                pilha.append((iter(sub.items()), rel, prof + 1))
        else:
            yield rel, meta, prof


def _validate_offset_size(
    meta: dict, base: int, st_size: int, max_file_bytes: int
) -> tuple[int | None, str | None]:
    """Valida offset/size de um arquivo. Retorna (offset_int, motivo_de_pular).

    Se `motivo_de_pular` nao for None, a entrada deve ser pulada.
    """
    offset_raw = meta.get("offset")
    size = meta.get("size")

    if not isinstance(offset_raw, str) or not _DECIMAL_RE.match(offset_raw):
        return None, "offset nao e inteiro decimal valido"
    if len(offset_raw) > _MAX_OFFSET_DIGITS:
        # Antes do int(): literal gigante levantaria ValueError (unpackers-core#5).
        return None, "offset+size ultrapassa o fim do arquivo"
    if not isinstance(size, int) or isinstance(size, bool) or size < 0:
        return None, "size invalido"
    if size > max_file_bytes:
        return None, "size acima de max_file_bytes"

    offset = int(offset_raw)
    # base + offset + size precisa caber no arquivo real (lido UMA vez).
    if base + offset + size > st_size:
        return None, "offset+size ultrapassa o fim do arquivo"

    return offset, None


def extract_asar(
    asar_path: str | os.PathLike,
    dest_dir: str | os.PathLike,
    *,
    max_total_bytes: int = _DEFAULT_MAX_TOTAL_BYTES,
    max_files: int = _DEFAULT_MAX_FILES,
    max_file_bytes: int = _DEFAULT_MAX_FILE_BYTES,
    max_depth: int = _DEFAULT_MAX_DEPTH,
) -> dict:
    """Extrai o conteudo de um asar para `dest_dir` com defesa em profundidade.

    Returns:
        {"extracted": [str], "skipped": [{"name","reason"}], "total_bytes": int}

    Erros ESTRUTURAIS levantam `AsarError`. Entradas individuais perigosas
    sao puladas e registradas em `skipped`.
    """
    path = Path(asar_path)
    if not path.is_file():
        raise AsarError(f"Arquivo ASAR nao encontrado: {asar_path}")

    # st_size lido UMA vez no inicio (invariante de seguranca T3).
    st_size = os.stat(path).st_size

    # Le cabecalho UMA vez: obtem a arvore E a base do conteudo juntos.
    tree, base = _read_header(_read_header_bytes(path))

    dest_root = Path(dest_dir)
    dest_root.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest_root.resolve()

    extracted: list[str] = []
    skipped: list[dict] = []
    total_bytes = 0
    files_written = 0

    with path.open("rb") as fh:
        for rel, meta, depth in _iter_files(tree, "", 0):
            # --- Profundidade de diretorios ---
            if depth > max_depth:
                skipped.append({"name": rel, "reason": "profundidade acima de max_depth"})
                continue

            # --- Symlink (campo link) — jamais criado ---
            if "link" in meta:
                skipped.append({"name": rel, "reason": "symlink rejeitado"})
                continue

            # --- unpacked: vive fora do asar; v1 nao le ---
            if meta.get("unpacked") is True:
                skipped.append({"name": rel, "reason": "unpacked, v1.1"})
                continue

            # --- Nome do membro (defesa rapida antes do safe_join) ---
            if not _member_name_is_safe(rel):
                skipped.append({"name": rel, "reason": "path traversal ou absoluto"})
                continue
            if not _member_name_is_valid(rel):
                skipped.append({"name": rel, "reason": "nome de membro invalido"})
                continue

            # --- Limite de quantidade de arquivos ---
            # M-7: ao atingir o cap, registramos UMA entrada-resumo e
            # interrompemos o loop (break) em vez de continuar iterando sobre
            # toda a arvore. Isso mantem o custo em O(max_files) — uma arvore
            # com milhoes de entradas nao consegue mais inflar `skipped` nem
            # gastar CPU varrendo o restante apos o limite.
            if files_written >= max_files:
                skipped.append(
                    {"name": rel, "reason": "numero de arquivos acima de max_files"}
                )
                break

            # --- offset / size ---
            offset, motivo = _validate_offset_size(meta, base, st_size, max_file_bytes)
            if motivo is not None:
                skipped.append({"name": rel, "reason": motivo})
                continue
            size = meta["size"]

            # --- Limite total acumulado ---
            if total_bytes + size > max_total_bytes:
                skipped.append({"name": rel, "reason": "extracao total excederia o limite"})
                continue

            # --- Resolve o destino com contencao obrigatoria ---
            try:
                target = safe_join(dest_resolved, rel.replace("/", os.sep))
            except PathEscapeError:
                skipped.append({"name": rel, "reason": "escaparia da raiz de destino"})
                continue
            except (OSError, ValueError):
                # Nome que o SO nem consegue resolver (unpackers-core#5).
                skipped.append({"name": rel, "reason": "nome invalido no sistema de arquivos de destino"})
                continue

            # --- Le os bytes e confere o comprimento (pega truncamento) ---
            fh.seek(base + offset)
            data = fh.read(size)
            if len(data) != size:
                skipped.append({"name": rel, "reason": "arquivo truncado em disco (read curto)"})
                continue

            # --- Escreve e revalida o realpath final ---
            # unpackers-core#5: um asar gerado no Linux/macOS pode ter nomes
            # validos la e invalidos no Windows ('what?.md', 'a*b', 'a|b', 'x<y>',
            # aspas) ou colisao de caixa arquivo x diretorio ('a' e 'A/b'). Isso e
            # problema DE UMA entrada: pula e registra, sem abortar a extracao.
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("wb") as out:
                    out.write(data)
            except (OSError, ValueError) as exc:
                skipped.append({
                    "name": rel,
                    "reason": f"nao gravavel no destino ({type(exc).__name__})",
                })
                continue

            if not is_within_root(target, dest_resolved):
                # Defesa pos-escrita: se algo escapou via symlink de parent,
                # remove o arquivo e registra.
                try:
                    target.unlink()
                except OSError:
                    pass
                skipped.append({"name": rel, "reason": "destino final fora da raiz"})
                continue

            extracted.append(rel.replace("/", os.sep))
            total_bytes += size
            files_written += 1

    return {"extracted": extracted, "skipped": skipped, "total_bytes": total_bytes}


def _read_header_bytes(path: Path) -> bytes:
    """Le do disco apenas os bytes do cabecalho (preambulo + header_size)."""
    with path.open("rb") as fh:
        preamble = fh.read(_HEADER_PREAMBLE)
        if len(preamble) < _HEADER_PREAMBLE:
            raise AsarError("Arquivo pequeno demais para conter um cabecalho ASAR.")
        _, header_size, _, _ = struct.unpack("<IIII", preamble)
        if header_size <= 0 or header_size > 256 * 1024 * 1024:
            raise AsarError("header_size do cabecalho ASAR fora de faixa.")
        rest = fh.read(header_size)
    return preamble + rest


# ---------------------------------------------------------------------------
# Build (INVERSO de parse) — usado SO nos testes property-based.
# ---------------------------------------------------------------------------
def build_asar(tree_com_conteudo: dict) -> bytes:
    """Inverso de `parse_asar`: monta bytes ASAR de uma arvore com conteudo.

    A arvore de entrada usa nos de arquivo como `{"__content__": b"..."}` e
    diretorios como `{"files": {...}}`. Atribui offsets sequenciais, gera o
    cabecalho JSON com `{"size","offset"}` e empacota no layout canonico.

    NAO e usado para gerar a fixture-ancora dos testes (apenas round-trip).
    """
    content = bytearray()
    cursor = 0

    def _convert(node: dict) -> dict:
        nonlocal cursor
        if "files" in node:
            return {"files": {k: _convert(v) for k, v in node["files"].items()}}
        data: bytes = node["__content__"]
        meta = {"size": len(data), "offset": str(cursor)}
        content.extend(data)
        cursor += len(data)
        return meta

    header_obj = _convert(tree_com_conteudo)

    json_bytes = json.dumps(header_obj, separators=(",", ":")).encode("utf-8")
    json_len = len(json_bytes)
    pad = (-json_len) % 4  # alinha o JSON em multiplo de 4
    header_object_size = 4 + json_len + pad
    header_size = 4 + header_object_size
    head = struct.pack("<IIII", 4, header_size, header_object_size, json_len)
    return bytes(head + json_bytes + (b"\x00" * pad) + bytes(content))
