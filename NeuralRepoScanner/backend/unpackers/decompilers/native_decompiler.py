"""Descompilador NATIVO — binário (C/C++/Rust/Go) -> pseudo-C via Ghidra headless.

Programa instalado classificado como `native` não tem runtime gerenciado e, até
a Pendência 1, sofria short-circuit direto para o Inventário. Esta camada tenta
recuperar pseudo-C legível (Ghidra `analyzeHeadless`) para que o pipeline Reversa
rode sobre a FONTE recuperada — espelhando os ramos Electron (.asar) e .NET/Java
(descompiladores v2).

HONESTIDADE: descompilação nativa produz pseudo-C SINTÉTICO (`sub_401000`,
`loc_...`), não a fonte original. É melhor que um Inventário vazio, mas não é
código-fonte fiel — o ramo de fallback do router deixa isso explícito na nota.

`analyzeHeadless` é ferramenta externa OPCIONAL. O sistema é air-gapped: nunca a
baixamos em runtime. Ausente -> `is_available()` False -> o roteamento degrada
para o Inventário honesto (idêntico ao comportamento pré-Pendência 1).

Contrato (espelha dotnet/java/python_decompiler):
  - Fail-secure: `decompile` NUNCA levanta. Ferramenta ausente, timeout, crash
    ou 0 arquivos -> `DecompileResult(ok=False)`.
  - `ok := tool_result.ok AND files_recovered > 0`.

Binding patchável (B2): `which_tool`/`run_external_tool` importados por NOME NU,
para que `monkeypatch.setattr(<modulo>, ...)` dos testes pegue.
"""
from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path

from .external_tool import (
    which_tool,
    run_external_tool,
    force_clean_dir,
    output_within_caps,
    ToolResult,
    DecompileResult,
)

logger = logging.getLogger(__name__)

# Nome canônico do runner headless do Ghidra e variável de override de caminho.
_TOOL_NAME = "analyzeHeadless"
_ENV_PATH = "GHIDRA_HEADLESS_PATH"

# Extensões de binário nativo elegíveis para descompilação.
_NATIVE_EXTS = (".exe", ".dll", ".so", ".dylib", ".bin")

# postScript do Ghidra que exporta o pseudo-C, VERSIONADO junto do wrapper. O
# headless só acha o script se `-scriptPath` apontar para o diretório que o
# contém — por isso ambos derivam destas constantes (sem isso, 0 .c -> Inventário).
_SCRIPT_NAME = "ExportDecompiledC.java"
_SCRIPT_DIR = Path(__file__).parent / "ghidra_scripts"


def is_available() -> bool:
    """`True` se o `analyzeHeadless` for resolvível (degradação graciosa air-gapped).

    Prefere o override explícito válido (`GHIDRA_HEADLESS_PATH` apontando para
    arquivo existente); senão cai no PATH via `shutil.which`. Override inválido
    nunca finge disponibilidade (fail-closed, garantido por `which_tool`).
    """
    return which_tool(_TOOL_NAME, env_override=os.environ.get(_ENV_PATH)) is not None


def _find_binary(target_dir: Path) -> Path | None:
    """Localiza o binário nativo principal de `target_dir`.

    Heurística barata e determinística: dentre os arquivos com extensão nativa,
    devolve o MAIOR (tipicamente o executável principal carrega o grosso do
    código), com desempate por ordem estável. `None` se nada elegível.
    """
    try:
        candidatos = [
            p for p in target_dir.iterdir()
            if p.is_file() and p.suffix.lower() in _NATIVE_EXTS
        ]
    except OSError:
        return None
    if not candidatos:
        return None

    def _chave(p: Path):
        try:
            tamanho = p.stat().st_size
        except OSError:
            tamanho = 0
        return (-tamanho, p.name)  # maior primeiro; nome desempata (determinístico)

    return sorted(candidatos, key=_chave)[0]


# Nome do binário SEGURO (sem metacaractere) passado ao `-import`. O arquivo real
# do alvo (nome controlado por programa NÃO confiável) NUNCA vai ao Ghidra.
_SAFE_IMPORT_STEM = "nr_import"


def _materializar_entrada_segura(origem: Path, destino: Path) -> None:
    """Materializa `origem` em `destino` (nome SEGURO) para passar ao Ghidra (A03).

    O `analyzeHeadless` de produção é um `.bat`; o Windows o roda via `cmd.exe`,
    que RE-PARSEIA os argumentos. Um nome de binário controlado pelo alvo com
    metacaractere (`a&calc.exe`) injetaria comando. Por isso o `-import` recebe
    SEMPRE um caminho de nome gerado por nós (`nr_import<ext>`), nunca o nome
    original. Tenta hardlink (barato, sem copiar bytes de um binário grande) e,
    em volumes distintos / FS sem suporte, copia o conteúdo.
    """
    try:
        os.link(origem, destino)
        return
    except OSError:
        pass  # volumes distintos / FS sem hardlink / destino já existe -> copia
    shutil.copy2(origem, destino)


# Variáveis de ambiente que o Ghidra precisa ALÉM da allowlist mínima do
# `run_external_tool` (M-2). APPDATA/LOCALAPPDATA apontam para o cache de usuário
# do Ghidra (`%APPDATA%\ghidra\...\symbols`, `%LOCALAPPDATA%\ghidra\packed-db-cache`,
# `fscache2`). SEM elas o Ghidra recomputa TODO o cache a cada execução (gera os
# símbolos das DLLs de novo) — lento ao ponto de estourar o timeout e degradar
# para Inventário mesmo com a ferramenta instalada. Não são segredos.
_GHIDRA_ENV_KEYS = ("APPDATA", "LOCALAPPDATA", "USERNAME", "USERDOMAIN")


def _ghidra_user_env() -> dict[str, str]:
    """Env override (caches de usuário do Ghidra) para o `run_external_tool`.

    Copia só `_GHIDRA_ENV_KEYS` presentes em `os.environ`, preservando o ENV
    MÍNIMO M-2 para todo o resto (nenhum segredo é propagado). É o que torna a
    descompilação nativa repetível e rápida (cache persistente entre execuções).
    """
    env: dict[str, str] = {}
    for chave in _GHIDRA_ENV_KEYS:
        valor = os.environ.get(chave)
        if valor:
            env[chave] = valor
    return env


def _count_c(out_dir: Path) -> int:
    """Conta recursivamente os `.c` (pseudo-C) emitidos em `out_dir` (0 se inexistente)."""
    if not out_dir.exists():
        return 0
    return sum(1 for _ in out_dir.rglob("*.c"))


def decompile(
    target_dir: Path,
    out_dir: Path,
    *,
    timeout: int = 120,
    max_files: int | None = None,
    max_total_bytes: int | None = None,
) -> DecompileResult:
    """Descompila o binário nativo de `target_dir` em `out_dir` (binário -> pseudo-C).

    Fluxo (espelha dotnet_decompiler.decompile):
      1. Guard: `analyzeHeadless` indisponível -> `DecompileResult(ok=False)`.
      2. Localiza o binário principal; sem binário -> falha graciosa.
      3. Monta `cmd` (LISTA, sem shell) com o project-dir, o import do binário e
         o postScript que exporta o pseudo-C para `out_dir`; executa via
         `run_external_tool` (timeout obrigatório, env mínimo sem segredos).
      4. Cap de volume (M-8) sobre os `.c`. Conta os `.c`. `ok := tool.ok AND
         files_recovered > 0`.

    Fail-secure: qualquer indisponibilidade/falha/0-arquivos -> ok=False (o
    router degrada para o Inventário honesto).
    """
    if not is_available():
        return DecompileResult(
            ok=False, out_dir=out_dir, files_recovered=0, tool=_TOOL_NAME,
            tool_version="", partial=False,
            error="descompilador nativo indisponivel — instale Ghidra e defina GHIDRA_HEADLESS_PATH",
        )

    tool = which_tool(_TOOL_NAME, env_override=os.environ.get(_ENV_PATH))

    binario = _find_binary(Path(target_dir))
    if binario is None:
        return DecompileResult(
            ok=False, out_dir=out_dir, files_recovered=0, tool=_TOOL_NAME,
            tool_version="", partial=False,
            error="nenhum binario nativo (.exe/.dll/.so/.dylib/.bin) encontrado",
        )

    out_dir = Path(out_dir)

    # (M-13) Limpa resíduo anterior ANTES do mkdir, para `files_recovered` contar
    # SÓ o que esta corrida emitiu.
    force_clean_dir(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # (A03 — unpackers-js-decomp#0) O `analyzeHeadless` de produção é um `.bat`
    # (GHIDRA_HEADLESS_PATH=...\\analyzeHeadless.bat). O Windows roda .bat via
    # cmd.exe, que RE-PARSEIA os argumentos: um nome de binário controlado pelo
    # alvo com metacaractere (`a&calc.exe`) injetaria comando. O binário vem de um
    # programa NÃO confiável, então NUNCA passamos o caminho original ao Ghidra:
    # copiamos para um nome SEGURO, gerado por nós, sem metacaractere. Nomes
    # legítimos (com espaços/acentos) também passam a ser inofensivos.
    import_dir = out_dir / "_nr_import"
    force_clean_dir(import_dir)
    import_dir.mkdir(parents=True, exist_ok=True)
    binario_seguro = import_dir / f"{_SAFE_IMPORT_STEM}{binario.suffix.lower()}"
    try:
        _materializar_entrada_segura(binario, binario_seguro)
    except OSError as exc:  # fail-secure: preparo do input nunca derruba o fluxo
        force_clean_dir(import_dir)
        return DecompileResult(
            ok=False, out_dir=out_dir, files_recovered=0, tool=_TOOL_NAME,
            tool_version="", partial=False,
            error=f"falha ao preparar binario para descompilacao: {type(exc).__name__}",
        )

    # cmd SEMPRE lista (sem shell=True). O `-import` aponta para a CÓPIA SEGURA
    # (nome gerado por nós), nunca o nome do alvo -> sem A03 mesmo com Ghidra .bat.
    # Ghidra headless: <project_dir> <proj_name> -import <bin> -scriptPath <dir do
    # postScript> -postScript <script> <out_dir> -deleteProject. O `-scriptPath` é
    # OBRIGATÓRIO: sem ele o headless não localiza o ExportDecompiledC.java e sai
    # com 0 .c (-> Inventário). O project-dir é o próprio out_dir; -deleteProject
    # remove o projeto residual ao final, deixando só o pseudo-C.
    cmd = [
        tool, str(out_dir), "nr_decomp",
        "-import", str(binario_seguro),
        "-scriptPath", str(_SCRIPT_DIR),
        "-postScript", _SCRIPT_NAME, str(out_dir),
        "-deleteProject",
    ]
    tool_result: ToolResult = run_external_tool(
        cmd, cwd=str(out_dir), timeout=timeout, env=_ghidra_user_env()
    )

    # A cópia de entrada já foi consumida pelo Ghidra -> remove (não polui os
    # artefatos nem o re-survey; o pseudo-C fica em out_dir).
    force_clean_dir(import_dir)

    # (M-8) Cap de volume da saída (só os .c contam — staging do Ghidra à parte).
    dentro, motivo = output_within_caps(
        out_dir, max_total_bytes=max_total_bytes, max_files=max_files, pattern="*.c"
    )
    if not dentro:
        force_clean_dir(out_dir)
        return DecompileResult(
            ok=False, out_dir=out_dir, files_recovered=0, tool=_TOOL_NAME,
            tool_version="", partial=False, error=motivo,
        )

    files_recovered = _count_c(out_dir)
    ok = bool(tool_result.ok) and files_recovered > 0

    # Sprint 53: refino opcional do pseudo-C via LLM local (gated, fail-secure).
    # Desligado por padrão -> no-op (regressão zero — o pseudo-C cru do Ghidra
    # permanece). O refino jamais derruba uma descompilação já bem-sucedida.
    if ok:
        try:
            from .llm_refiner import refine_dir

            rr = refine_dir(out_dir, timeout=timeout)
            if rr.used_llm:
                logger.info(
                    "Refino LLM nativo: %d/%d arquivo(s) refinado(s) — %s",
                    rr.files_refined, files_recovered, rr.note,
                )
        except Exception as exc:  # fail-secure: refino opcional nunca derruba o fluxo.
            logger.debug("Refino LLM nativo ignorado: %s", exc)

    return DecompileResult(
        ok=ok,
        out_dir=out_dir,
        files_recovered=files_recovered,
        tool=_TOOL_NAME,
        tool_version="",
        partial=False,
        error="" if ok else (tool_result.error or "descompilacao nativa sem pseudo-C recuperavel"),
    )
