"""Sprint 57 — de-bundler de JavaScript via `wakaru` (Rust, esbuild-aware, zero-LLM).

`wakaru` (v1.5, binário nativo) desempacota bundles **webpack/browserify/esbuild/Bun/
SystemJS/AMD** em módulos individuais — é um SUPERSET do webcrack, que só lê
webpack/rollup. O ganho decisivo: o `index.js` esbuild de 14 MB (main process de apps
Electron/Vite) que o webcrack só rendia em 6 fragmentos, o wakaru racha em ~1000
módulos com domínio real (validado contra um app Electron instalado).

Posição no pipeline (router): é o debundler PREFERIDO; webcrack fica de fallback.

    source-map → [wakaru (este) | webcrack] → humanify (renomeia via LLM) → RE

Invocação: `wakaru --unpack -o <out_dir> --force <input.js>`. O wakaru sai com
exit code 1 em "parser recovery" (top-level await etc.) AINDA produzindo a saída —
por isso o sucesso é medido por ARQUIVOS EMITIDOS, não pelo exit code.

is_available exige `WAKARU_BIN` (caminho do wakaru.exe) ou `wakaru` no PATH. GATE
`ENABLE_JS_DEBUNDLE` (compartilhado com o webcrack; default ON). Fail-secure:
ferramenta ausente/falha por arquivo → degrada (copia cru), nunca levanta.

Segurança (espelha `external_tool`/`js_debundler`): subprocess SEM shell, timeout,
env mínimo, saída contida por `safe_join`, walk hardened contra junction/reparse.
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

_TOOL_NAME = "wakaru"
_BIN_ENV = "WAKARU_BIN"  # caminho do wakaru.exe (ou nome no PATH)

_DEF_MAX_FILES = int(os.environ.get("JS_WAKARU_MAX_FILES", "60"))
_DEF_MAX_FILE_BYTES = int(os.environ.get("JS_WAKARU_MAX_FILE_BYTES", str(64 * 1024 * 1024)))
_DEF_TIMEOUT = int(os.environ.get("JS_WAKARU_TIMEOUT_S", "300"))

_JS_EXTS = (".js", ".mjs", ".cjs")
_IGNORAR = {".git", "node_modules", "__pycache__", ".reversa", "venv", ".venv"}


@dataclass
class WakaruResult:
    ok: bool = False
    files_processed: int = 0
    files_copied: int = 0
    out_dir: Path | None = None
    error: str = ""


def wakaru_enabled() -> bool:
    """Kill-switch (compartilhado com o webcrack; default ON — determinístico/barato)."""
    return os.environ.get("ENABLE_JS_DEBUNDLE", "true").strip().lower() not in (
        "0", "false", "no", "off",
    )


def is_available() -> bool:
    """`True` se o binário `wakaru` for resolvível (WAKARU_BIN ou PATH)."""
    return which_tool(_TOOL_NAME, env_override=os.environ.get(_BIN_ENV)) is not None


def _copiar_cru(origem: Path, destino: Path) -> bool:
    try:
        destino.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(origem, destino)
        return True
    except OSError as exc:
        logger.debug("Falha ao copiar %s: %s", origem, exc)
        return False


def debundle(
    src_dir: str | os.PathLike,
    out_dir: str | os.PathLike,
    *,
    timeout: int | None = None,
    max_files: int | None = None,
    max_file_bytes: int | None = None,
) -> WakaruResult:
    """Desempacota os `.js` de `src_dir` em `out_dir` via wakaru `--unpack`.

    Cada `.js` vira um subdiretório (`out_dir/<rel-sem-ext>/`) com os módulos
    desempacotados. Copia os demais arquivos crus (contexto). Nunca levanta:
    falha por arquivo cai para cópia crua. Sucesso = arquivos `.js` emitidos
    (o wakaru pode sair com exit!=0 em parser-recovery e ainda emitir saída).
    """
    src_dir = Path(src_dir)
    out_dir = Path(out_dir)
    if not is_available():
        return WakaruResult(ok=False, error="wakaru indisponível (defina WAKARU_BIN ou ponha no PATH)")

    tool = which_tool(_TOOL_NAME, env_override=os.environ.get(_BIN_ENV))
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
                # copiado (ex.: `bin/cli` sem extensao ao lado de `bin/cli.js`) —
                # so ESTE .js cai para copia crua; o lote segue ("nunca levanta").
                logger.debug("Subdir de saida de %s indisponivel (%s); copiando cru.", rel, exc)
                try:
                    if _copiar_cru(p, safe_join(out_dir, str(rel))):
                        copied += 1
                except PathEscapeError:
                    pass
                continue
            cmd = [tool, "--unpack", "-o", str(sub), "--force", str(p)]
            res = run_external_tool(cmd, timeout=timeout)
            # Sucesso medido por SAÍDA, não exit code: o wakaru sai 1 em parser-recovery
            # (ex.: top-level await) ainda emitindo os módulos.
            if any(sub.rglob("*.js")):
                processed += 1
                continue
            logger.debug("wakaru sem saída em %s (%s); copiando cru.", rel, getattr(res, "error", "") or "")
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
    return WakaruResult(
        ok=ok,
        files_processed=processed,
        files_copied=copied,
        out_dir=out_dir if ok else None,
        error="" if ok else "nenhum bundle processado",
    )
