"""Sprint 55 — de-bundler de JavaScript via `webcrack` (determinístico, zero-LLM).

`webcrack` (Node, v2.16) faz três coisas SEM LLM e SEM rede: desempacota bundles
webpack/browserify em módulos individuais, unminifica (estrutura legível) e
deobfusca. É o estágio do MEIO do pipeline JS, ANTES do humanify:

    source-map  →  webcrack (este: desempacota + unminifica)  →  humanify (renomeia via LLM)

Verificado em primeira mão: bundle webpack → módulos (`1.js`, `2.js`, `index.js`);
bundle Vite/rollup (sem module-map) → `deobfuscated.js` unminificado (estrutura
legível, nomes ainda curtos que o humanify renomeia depois).

Invocação: `node <cli-wrapper.js> <input.js> -o <out_dir> -f`. is_available exige
`node` (PATH) + `WEBCRACK_CLI` (caminho do cli-wrapper.js). GATE `ENABLE_JS_DEBUNDLE`
(default ON — determinístico/barato; só roda se a ferramenta existir). Fail-secure:
ferramenta ausente/falha por arquivo → degrada (copia cru), nunca levanta.

Segurança (espelha `external_tool`): subprocess SEM shell, timeout, env mínimo,
saída contida por `safe_join`, walk hardened contra junction/reparse.
"""
from __future__ import annotations

import logging
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

# Binding patchável (B2): NU para o monkeypatch dos testes pegar.
from backend.unpackers.decompilers.external_tool import (
    which_tool,
    run_external_tool,
    force_clean_dir,
)
from backend.unpackers.safe_extract import (
    PathEscapeError,
    path_within_root,
    prune_walk_dirs,
    safe_join,
)

logger = logging.getLogger(__name__)

_NODE_ENV = "NODE_BIN"        # override opcional do executável node
_CLI_ENV = "WEBCRACK_CLI"     # caminho do node_modules/webcrack/src/cli-wrapper.js

_DEF_MAX_FILES = int(os.environ.get("JS_DEBUNDLE_MAX_FILES", "60"))
_DEF_MAX_FILE_BYTES = int(os.environ.get("JS_DEBUNDLE_MAX_FILE_BYTES", str(16 * 1024 * 1024)))
_DEF_TIMEOUT = int(os.environ.get("JS_DEBUNDLE_TIMEOUT_S", "300"))

_JS_EXTS = (".js", ".mjs", ".cjs")
_IGNORAR = {".git", "node_modules", "__pycache__", ".reversa", "venv", ".venv"}


@dataclass
class DebundleResult:
    ok: bool = False
    files_processed: int = 0
    files_copied: int = 0
    out_dir: Path | None = None
    error: str = ""


def debundle_enabled() -> bool:
    """Kill-switch (default ON; determinístico e barato)."""
    return os.environ.get("ENABLE_JS_DEBUNDLE", "true").strip().lower() not in (
        "0", "false", "no", "off",
    )


def _cli() -> str | None:
    p = (os.environ.get(_CLI_ENV) or "").strip()
    return p if p and os.path.isfile(p) else None


def is_available() -> bool:
    """`True` se `node` e o cli do webcrack forem resolvíveis (degradação graciosa)."""
    return which_tool("node", env_override=os.environ.get(_NODE_ENV)) is not None and _cli() is not None


def _copiar_cru(origem: Path, destino: Path) -> bool:
    try:
        destino.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(origem, destino)
        return True
    except OSError as exc:
        logger.debug("Falha ao copiar %s: %s", origem, exc)
        return False


def _tidy(sub: Path) -> None:
    """Remove redundâncias da saída do webcrack: `bundle.json` (metadado) sempre; e
    `deobfuscated.js` (monolito) QUANDO houve desempacotamento em módulos (há outros
    `.js` além dele), evitando dupla-contagem no knowledge graph."""
    for bj in sub.rglob("bundle.json"):
        try:
            bj.unlink()
        except OSError:
            pass
    js = [p for p in sub.rglob("*.js") if p.is_file()]
    outros = {p.name for p in js} - {"deobfuscated.js"}
    if outros:
        deo = sub / "deobfuscated.js"
        try:
            if deo.is_file():
                deo.unlink()
        except OSError:
            pass


def debundle(
    src_dir: str | os.PathLike,
    out_dir: str | os.PathLike,
    *,
    timeout: int | None = None,
    max_files: int | None = None,
    max_file_bytes: int | None = None,
) -> DebundleResult:
    """Desempacota/unminifica os `.js` de `src_dir` em `out_dir` via webcrack.

    Cada `.js` vira um subdiretório (`out_dir/<rel-sem-ext>/`) com os módulos
    desempacotados (webpack) ou o `deobfuscated.js` (rollup/Vite). Copia os demais
    arquivos crus (contexto). Nunca levanta: falha por arquivo cai para cópia crua.
    """
    src_dir = Path(src_dir)
    out_dir = Path(out_dir)
    if not is_available():
        return DebundleResult(ok=False, error="webcrack indisponível (defina WEBCRACK_CLI e tenha node no PATH)")

    node = which_tool("node", env_override=os.environ.get(_NODE_ENV))
    cli = _cli()
    max_files = _DEF_MAX_FILES if max_files is None else max_files
    max_file_bytes = _DEF_MAX_FILE_BYTES if max_file_bytes is None else max_file_bytes
    timeout = _DEF_TIMEOUT if timeout is None else timeout

    force_clean_dir(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    root_real = os.path.realpath(src_dir)
    arquivos: list[Path] = []
    for root, dirs, files in os.walk(src_dir):
        prune_walk_dirs(dirs, root, root_real, _IGNORAR)
        for f in files:
            p = Path(root) / f
            if path_within_root(p, root_real):
                arquivos.append(p)
    arquivos.sort()

    processed = 0
    copied = 0
    for p in arquivos:
        rel = p.relative_to(src_dir)
        eh_js = p.suffix.lower() in _JS_EXTS
        try:
            tamanho = p.stat().st_size
        except OSError:
            tamanho = 0

        if eh_js and tamanho <= max_file_bytes and processed < max_files:
            try:
                sub = safe_join(out_dir, str(rel.with_suffix("")))
            except PathEscapeError:
                continue
            try:
                sub.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                # unpackers-js-decomp#1: o subdir de saida colide com um ARQUIVO ja
                # copiado (ex.: `index` sem extensao ao lado de `index.js`) — so
                # ESTE .js cai para copia crua; o lote segue ("nunca levanta").
                logger.debug("Subdir de saida de %s indisponivel (%s); copiando cru.", rel, exc)
                try:
                    if _copiar_cru(p, safe_join(out_dir, str(rel))):
                        copied += 1
                except PathEscapeError:
                    pass
                continue
            cmd = [node, cli, str(p), "-o", str(sub), "-f"]
            res = run_external_tool(cmd, timeout=timeout)
            if res.ok and any(sub.rglob("*.js")):
                _tidy(sub)
                processed += 1
                continue
            logger.debug("webcrack falhou/sem saída em %s (%s); copiando cru.", rel, res.error or "")
            try:
                if _copiar_cru(p, safe_join(out_dir, str(rel))):
                    copied += 1
            except PathEscapeError:
                pass
            continue

        # Não-JS, grande demais, ou cap atingido → copia cru (contexto).
        try:
            if _copiar_cru(p, safe_join(out_dir, str(rel))):
                copied += 1
        except PathEscapeError:
            pass

    ok = processed > 0
    return DebundleResult(
        ok=ok,
        files_processed=processed,
        files_copied=copied,
        out_dir=out_dir if ok else None,
        error="" if ok else "nenhum bundle processado",
    )
