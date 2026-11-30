"""Sprint 52 — recuperação determinística de fonte JS via source maps (`.map`).

Apps Electron/webpack/Vite frequentemente embarcam `*.js.map` com o campo
`sourcesContent`: o código-fonte ORIGINAL (não-minificado, com nomes reais). Quando
presente, reconstruímos a árvore original SEM LLM, SEM rede e SEM executar nada —
só `json` da stdlib. É a recuperação de MAIOR fidelidade e o primeiro estágio
(melhor caso) do tratamento de JavaScript minificado/bundlado.

Fail-secure (T3 — conteúdo externo não confiável):
  - `.map` malformado/sem `sourcesContent` é pulado, nunca derruba o ramo Electron.
  - cada caminho de `sources` é sanitizado e contido sob `out_dir` via
    `safe_join` (anti path traversal — mesmo guard dos demais unpackers).
  - fontes de `node_modules` (terceiros, ruído) são ignoradas.
  - tetos anti-DoS por nº de arquivos e bytes totais (env-configuráveis).

Quando não há `.map` útil, `files_recovered == 0` e o caller segue com o bundle
minificado (comportamento atual — regressão zero).
"""
from __future__ import annotations

import json
import logging
import os
import re
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

from backend.unpackers.safe_extract import (
    PathEscapeError,
    path_within_root,
    prune_walk_dirs,
    safe_join,
)

logger = logging.getLogger(__name__)

# Tetos anti-DoS (env-configuráveis; espelham os extratores in-house).
_MAX_FILES = int(os.environ.get("JS_SOURCEMAP_MAX_FILES", "20000"))
_MAX_TOTAL_BYTES = int(os.environ.get("JS_SOURCEMAP_MAX_TOTAL_BYTES", str(200 * 1024 * 1024)))

# Diretórios podados durante o walk (ruído / não-fonte).
_IGNORAR = {".git", "__pycache__", ".reversa"}


@dataclass
class SourceMapResult:
    ok: bool
    files_recovered: int
    out_dir: Path | None
    error: str = ""


def _rel_source_path(raw: str) -> str | None:
    """Normaliza um caminho de `sources` para um path relativo seguro, ou None.

    Trata schemes do webpack (`webpack://pkg/./src/x.js`), drive do Windows,
    barras invertidas e segmentos `.`/`..`/vazios. Retorna None para entradas sem
    valor (vazias, só `..`, com NUL) ou de `node_modules`.

    unpackers-js-decomp#5: `file://` é URI de verdade — o caminho sai de
    `urlsplit` (sem query/fragmento) e é percent-decodificado; o drive é removido
    também na forma `/C:/` (o que sobra de `file:///C:/...`), que antes ficava e
    o `safe_join` rejeitava. E o `?query` de fontes virtuais (Vue SFC
    `Card.vue?vue&type=script`, Next `index.tsx?1234`) é cortado: '?' é inválido
    em nome de arquivo no Windows e o original era descartado.
    """
    if not raw or "\x00" in raw:
        return None
    s = raw.replace("\\", "/")
    if s[:7].lower() == "file://":
        try:
            s = urllib.parse.unquote(urllib.parse.urlsplit(s).path).replace("\\", "/")
        except ValueError:
            return None
        if "\x00" in s:
            return None
    elif "://" in s:  # webpack:// etc. — descarta o scheme/host-pseudo.
        s = s.split("://", 1)[1]
    s = s.split("?", 1)[0]  # ?query de fonte virtual (Vue/Next)
    s = re.sub(r"^/*[A-Za-z]:", "", s)  # remove drive do Windows (C: ou /C:)
    partes = [seg for seg in s.split("/") if seg not in ("", ".", "..")]
    if not partes:
        return None
    if any(seg == "node_modules" for seg in partes):
        return None  # fonte de terceiro — ruído, não documenta o app.
    return "/".join(partes)


def _coletar_maps(src_dir: Path) -> list[Path]:
    """Coleta `*.map` sob `src_dir` com contenção (junction/reparse no Windows)."""
    maps: list[Path] = []
    root_real = os.path.realpath(src_dir)
    for root, dirs, files in os.walk(src_dir):
        prune_walk_dirs(dirs, root, root_real, _IGNORAR)
        for f in files:
            if not f.endswith(".map"):
                continue
            p = Path(root) / f
            if path_within_root(p, root_real):
                maps.append(p)
    return maps


def recover_from_sourcemaps(
    src_dir: str | os.PathLike,
    out_dir: str | os.PathLike,
    *,
    max_files: int = _MAX_FILES,
    max_total_bytes: int = _MAX_TOTAL_BYTES,
) -> SourceMapResult:
    """Reconstrói a fonte original a partir de `sourcesContent` dos `.map` em `src_dir`.

    Escreve os arquivos recuperados sob `out_dir` (criado se preciso) e devolve o
    nº recuperado. Idempotente por caminho (primeiro conteúdo vence; duplicatas são
    ignoradas). Nunca levanta — erros viram `ok=False`/`error` ou são pulados.
    """
    src_dir = Path(src_dir)
    out_dir = Path(out_dir)
    if not src_dir.is_dir():
        return SourceMapResult(ok=False, files_recovered=0, out_dir=None, error="src_dir inexistente")

    try:
        maps = _coletar_maps(src_dir)
    except Exception as exc:  # walk jamais derruba o caller
        logger.debug("Falha ao coletar .map em %s: %s", src_dir, exc)
        return SourceMapResult(ok=False, files_recovered=0, out_dir=None, error=str(exc))

    escritos: set[str] = set()
    total_bytes = 0
    recuperados = 0

    for mp in maps:
        if recuperados >= max_files or total_bytes >= max_total_bytes:
            break
        try:
            data = json.loads(mp.read_text(encoding="utf-8", errors="ignore"))
        except Exception:
            continue  # .map malformado — pula (fail-secure)
        if not isinstance(data, dict):
            continue
        sources = data.get("sources")
        contents = data.get("sourcesContent")
        if not isinstance(sources, list) or not isinstance(contents, list):
            continue
        for i, src in enumerate(sources):
            if recuperados >= max_files or total_bytes >= max_total_bytes:
                break
            if i >= len(contents):
                break
            conteudo = contents[i]
            if not isinstance(conteudo, str) or not conteudo:
                continue
            if not isinstance(src, str):
                continue
            rel = _rel_source_path(src)
            if rel is None or rel in escritos:
                continue
            try:
                destino = safe_join(out_dir, rel)
            except PathEscapeError:
                logger.debug("Source path escaparia do out_dir, pulado: %r", src)
                continue
            try:
                destino.parent.mkdir(parents=True, exist_ok=True)
                destino.write_text(conteudo, encoding="utf-8")
            except OSError as exc:
                logger.debug("Falha ao gravar %s: %s", destino, exc)
                continue
            escritos.add(rel)
            recuperados += 1
            total_bytes += len(conteudo.encode("utf-8", errors="ignore"))

    return SourceMapResult(
        ok=True,
        files_recovered=recuperados,
        out_dir=out_dir if recuperados else None,
    )
