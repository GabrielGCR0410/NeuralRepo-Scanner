"""Sprint 52 — estágio 2: desminificador de JavaScript via `humanify` + Ollama LOCAL.

Quando NÃO há source map (`.map`) para a recuperação determinística do estágio 1,
este estágio reconstrói nomes legíveis com LLM. Usa o binário `humanify` v3.0.1
(Rust, single-file) no modo air-gapped `humanify ollama <f> --base-url
http://host:11434/v1 -m <modelo>` — nenhuma API externa em runtime.

Verificado em primeira mão (smoke test contra o host remoto, qwen2.5-coder:7b):
identificadores minificados (`a/b/c`) viram nomes semânticos
(`calculateModifiedValue/inputValue/...`). Resolve o item antes não-auditado da
Tabela 3.2 da `/deep-research`.

GATE + degradação graciosa (regressão zero):
  - `ENABLE_JS_DEMINIFY` default OFF → o ramo Electron nem chama este módulo.
  - `humanify` ausente (`HUMANIFY_PATH`/PATH) → `is_available()` False → Inventário
    honesto, como antes.
  - falha por arquivo → aquele `.js` é copiado CRU (não derruba o lote).

Custo: humanify faz ~1 chamada LLM por identificador; bundles grandes são caros
(minutos a horas). Por isso há CAPS agressivos (nº de arquivos + tamanho por
arquivo) e tudo é env-configurável. Arquivos acima do cap são copiados crus
(survey ainda os vê, só não des-minificados) — sem corte silencioso.

Segurança (espelha `external_tool`): subprocess SEM shell, timeout obrigatório,
env mínimo (M-2, sem segredos), saída contida por `safe_join` (anti path
traversal), walk hardened contra junction/reparse (Windows).
"""
from __future__ import annotations

import logging
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

# Binding patchável (B2): importados por NOME NU para o monkeypatch dos testes pegar.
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

_TOOL_NAME = "humanify"
_ENV_PATH = "HUMANIFY_PATH"

# Defaults env-configuráveis.
_DEF_MODEL = os.environ.get("JS_DEMINIFY_MODEL", "qwen2.5-coder:7b")
_DEF_BASE_URL = os.environ.get("JS_DEMINIFY_OLLAMA_URL", "http://127.0.0.1:11434/v1")
_DEF_MAX_FILES = int(os.environ.get("JS_DEMINIFY_MAX_FILES", "12"))
_DEF_MAX_FILE_BYTES = int(os.environ.get("JS_DEMINIFY_MAX_FILE_BYTES", str(512 * 1024)))
_DEF_FILE_TIMEOUT = int(os.environ.get("JS_DEMINIFY_FILE_TIMEOUT_S", "1800"))
_DEF_REQ_TIMEOUT = int(os.environ.get("JS_DEMINIFY_REQUEST_TIMEOUT_S", "1800"))

_JS_EXTS = (".js", ".mjs", ".cjs")
_IGNORAR = {".git", "node_modules", "__pycache__", ".reversa", "venv", ".venv"}


@dataclass
class DeminifyResult:
    ok: bool = False
    files_processed: int = 0          # .js efetivamente des-minificados
    files_copied: int = 0             # demais arquivos copiados crus (contexto)
    out_dir: Path | None = None
    error: str = ""


def deminify_enabled() -> bool:
    """Kill-switch (default OFF). Só liga com valor explicitamente verdadeiro."""
    return os.environ.get("ENABLE_JS_DEMINIFY", "false").strip().lower() in (
        "1", "true", "yes", "on",
    )


def is_available() -> bool:
    """`True` se o binário `humanify` for resolvível (degradação graciosa air-gapped)."""
    return which_tool(_TOOL_NAME, env_override=os.environ.get(_ENV_PATH)) is not None


def _copiar_cru(origem: Path, destino: Path) -> bool:
    try:
        destino.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(origem, destino)
        return True
    except OSError as exc:
        logger.debug("Falha ao copiar %s: %s", origem, exc)
        return False


def deminify(
    src_dir: str | os.PathLike,
    out_dir: str | os.PathLike,
    *,
    timeout: int | None = None,
    model: str | None = None,
    base_url: str | None = None,
    max_files: int | None = None,
    max_file_bytes: int | None = None,
    per_request_timeout: int | None = None,
) -> DeminifyResult:
    """Des-minifica os `.js` de `src_dir` em `out_dir` via humanify+Ollama local.

    Copia os demais arquivos crus (contexto para o survey). Nunca levanta: falha
    por arquivo cai para cópia crua; ferramenta ausente → `ok=False`.
    """
    src_dir = Path(src_dir)
    out_dir = Path(out_dir)
    if not is_available():
        return DeminifyResult(ok=False, error="humanify indisponível (defina HUMANIFY_PATH ou ponha no PATH)")

    tool = which_tool(_TOOL_NAME, env_override=os.environ.get(_ENV_PATH))
    model = model or _DEF_MODEL
    base_url = base_url or _DEF_BASE_URL
    max_files = _DEF_MAX_FILES if max_files is None else max_files
    max_file_bytes = _DEF_MAX_FILE_BYTES if max_file_bytes is None else max_file_bytes
    timeout = _DEF_FILE_TIMEOUT if timeout is None else timeout
    per_request_timeout = _DEF_REQ_TIMEOUT if per_request_timeout is None else per_request_timeout

    force_clean_dir(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # Coleta determinística e contida (junction/reparse no Windows).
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
    skipped_grandes = 0
    for p in arquivos:
        rel = p.relative_to(src_dir)
        try:
            destino = safe_join(out_dir, str(rel))
        except PathEscapeError:
            continue

        eh_js = p.suffix.lower() in _JS_EXTS
        try:
            tamanho = p.stat().st_size
        except OSError:
            tamanho = 0

        if eh_js and tamanho <= max_file_bytes and processed < max_files:
            destino.parent.mkdir(parents=True, exist_ok=True)
            cmd = [
                tool, "ollama", str(p),
                "-o", str(destino),
                "-m", model,
                "--base-url", base_url,
                "--timeout-seconds", str(per_request_timeout),
            ]
            res = run_external_tool(cmd, timeout=timeout)
            if res.ok and destino.is_file():
                processed += 1
                continue
            # Falhou: cai para cópia crua deste arquivo (fail-secure, não derruba o lote).
            logger.debug("humanify falhou em %s (%s); copiando cru.", rel, res.error or "sem saída")
            if _copiar_cru(p, destino):
                copied += 1
            continue

        # Não-JS, grande demais, ou cap de des-minificação atingido → copia cru.
        if eh_js and tamanho > max_file_bytes:
            skipped_grandes += 1
        if _copiar_cru(p, destino):
            copied += 1

    if skipped_grandes:
        logger.info(
            "Desminificação: %d arquivo(s) .js acima de %d bytes copiados crus (não des-minificados).",
            skipped_grandes, max_file_bytes,
        )

    ok = processed > 0
    return DeminifyResult(
        ok=ok,
        files_processed=processed,
        files_copied=copied,
        out_dir=out_dir if ok else None,
        error="" if ok else "nenhum arquivo .js des-minificado",
    )
