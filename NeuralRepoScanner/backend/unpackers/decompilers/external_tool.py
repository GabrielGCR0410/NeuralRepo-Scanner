"""Runner de ferramenta externa seguro — infra compartilhada dos descompiladores (v2).

Base de seguranca da 3a capacidade (descompilar .NET/Java/Python congelado):
roda ferramentas externas sobre binario NAO confiavel. Por isso, tudo aqui e
fail-secure (espelha o contrato de `archive_handler.py` e `asar_reader.py`):

  - NUNCA `shell=True`; `cmd` e SEMPRE lista de args (sem interpolar nome de
    arquivo numa string de shell -> sem command injection, A03).
  - `timeout` OBRIGATORIO, repassado a `subprocess.run` (binario travado morre
    em vez de pendurar o servidor — DoS/LLM10).
  - `subprocess.TimeoutExpired` -> `ToolResult(ok=False, timed_out=True)`.
  - QUALQUER outra excecao (OSError, etc.) -> `ToolResult(ok=False, error=...)`:
    nunca levanta, nunca derruba o servidor (A10).
  - `ok := (returncode == 0)`.
  - Truncamento de stdout/stderr medido em BYTES utf-8 (nao em len(str)): um
    binario malicioso que emita UTF-8 multibyte nao fura o orcamento anunciado.
  - ENV MINIMO (M-2): por padrao a ferramenta externa NAO herda o ambiente do
    servidor. Montamos um env de allowlist (`PATH`/`SYSTEMROOT`/...) e JAMAIS
    propagamos segredos (`*_TOKEN`/`*_API_KEY`/`*_KEY`). O caller pode injetar
    overrides legitimos (ex.: `JAVA_HOME`, `DOTNET_*`) via `env=`.

`which_tool` faz deteccao de disponibilidade (degradacao graciosa air-gapped):
um `env_override` so vence o PATH se apontar para um arquivo REAL; senao cai
para `shutil.which` (fail-closed — override invalido nunca finge que existe).
"""
from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass
class ToolResult:
    """Resultado de UMA execucao de ferramenta externa (subprocess).

    `ok` reflete apenas o exit code (== 0). `timed_out` distingue o caso em
    que o processo foi morto por estouro de timeout; `error` carrega o motivo
    curto de qualquer outra falha (sem vazar stack para o usuario).
    """

    ok: bool = False
    stdout: str = ""
    stderr: str = ""
    returncode: int | None = None
    timed_out: bool = False
    error: str = ""


@dataclass
class DecompileResult:
    """Contrato comum dos 3 descompiladores (.NET/Java/Python congelado).

    `ok := tool_result.ok AND files_recovered > 0` (definido por cada
    descompilador): ferramenta que sai 0 mas nao emite fonte util e falha.
    `out_dir` e o diretorio onde os arquivos foram realmente escritos;
    `partial=True` quando parte da entrada falhou (comum no Python congelado).
    """

    ok: bool = False
    out_dir: Path | None = None
    files_recovered: int = 0
    tool: str = ""
    tool_version: str = ""
    partial: bool = False
    error: str = ""


# Variaveis de ambiente da allowlist (M-2): so estas atravessam para a
# ferramenta externa por padrao, e SO se ja existirem em os.environ. Nada de
# segredos (vide _is_secret_key) nem o ambiente inteiro do servidor.
_ENV_ALLOWLIST = (
    "PATH",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "PATHEXT",
    "TEMP",
    "TMP",
    "USERPROFILE",
)

# Sufixos de chave que NUNCA podem vazar para um subprocess, mesmo via override
# explicito do caller (defesa-em-profundidade: um override descuidado nao
# reintroduz segredo).
_SECRET_SUFFIXES = ("_TOKEN", "_API_KEY", "_KEY")


def _is_secret_key(name: str) -> bool:
    """`True` se `name` parece carregar segredo (`*_TOKEN`/`*_API_KEY`/`*_KEY`).

    Comparacao case-insensitive: cobre `GITHUB_TOKEN`, `OPENAI_API_KEY`,
    `XAI_API_KEY`, `google_generative_ai_api_key`, etc. Usado tanto na montagem
    do env minimo quanto na higienizacao de overrides do caller.
    """
    upper = name.upper()
    return any(upper.endswith(suf) for suf in _SECRET_SUFFIXES)


def _build_minimal_env(override: dict[str, str] | None = None) -> dict[str, str]:
    """Monta o ambiente minimo (allowlist) para a ferramenta externa (M-2).

    Parte de um dict VAZIO (nao herda `os.environ`), copia apenas as chaves de
    `_ENV_ALLOWLIST` que existam no ambiente do servidor, e aplica os `override`
    legitimos do caller (ex.: `JAVA_HOME`, `JAVA_PATH`, `DOTNET_ROOT`). Em ambas
    as etapas, qualquer chave que pareca segredo (`_is_secret_key`) e descartada
    — um subprocess de descompilacao nunca precisa de token/API key, e um binario
    NAO confiavel jamais deve enxerga-los.
    """
    env: dict[str, str] = {}
    for chave in _ENV_ALLOWLIST:
        if _is_secret_key(chave):  # paranoia: allowlist nunca traz segredo
            continue
        valor = os.environ.get(chave)
        if valor is not None:
            env[chave] = valor
    if override:
        for chave, valor in override.items():
            if _is_secret_key(chave):
                continue  # override nunca reintroduz segredo
            if valor is not None:
                env[chave] = str(valor)
    return env


def _truncar_bytes(s: str, max_output_bytes: int) -> str:
    """Trunca `s` para caber em `max_output_bytes` bytes UTF-8.

    Mede em BYTES (nao em caracteres) e descarta de forma tolerante qualquer
    sequencia multibyte cortada na fronteira ("ignore"), de modo que o
    resultado seja sempre str valida e dentro do orcamento anunciado.
    """
    if not s or max_output_bytes is None or max_output_bytes < 0:
        return s
    bruto = s.encode("utf-8", "ignore")
    if len(bruto) <= max_output_bytes:
        return s
    return bruto[:max_output_bytes].decode("utf-8", "ignore")


# Caps de VOLUME de saida (M-8): teto do que UMA descompilacao pode emitir em
# disco. Um descompilador apontado a um binario adversario (ou simplesmente
# enorme) poderia explodir o disco; ao exceder qualquer um dos dois, o resultado
# vira ok=False e o out_dir e apagado -> o router cai para o Inventario.
_DEFAULT_MAX_TOTAL_BYTES = 500 * 1024 * 1024   # 500 MB total emitido
_DEFAULT_MAX_FILES = 20_000                    # 20k arquivos emitidos


def force_clean_dir(path: Path) -> None:
    """Remove `path` recursivamente, tolerando arquivos read-only (Windows) (M-13).

    Antes do `mkdir` do destino DETERMINISTICO de cada descompilacao, removemos
    qualquer residuo de uma execucao anterior para que `files_recovered` reflita
    SOMENTE a corrida atual (nunca arquivos stale de uma run passada que poderiam
    inflar a contagem ou contaminar o re-survey). No-op se `path` nao existe.

    Reusa o `force_remove_dir` (com `onerror`/chmod) ja consolidado no projeto;
    se ele faltar (improvavel), cai para `shutil.rmtree(ignore_errors=True)`.
    """
    if not path.exists():
        return
    try:
        from backend.vcs.base import force_remove_dir

        force_remove_dir(path)
    except Exception:  # fail-secure: limpeza nunca derruba o fluxo
        shutil.rmtree(path, ignore_errors=True)


def measure_output_dir(out_dir: Path, *, pattern: str = "*") -> tuple[int, int]:
    """Mede `(total_bytes, total_files)` dos arquivos sob `out_dir` (recursivo).

    Conta apenas arquivos regulares casados por `pattern` (default `"*"` = tudo;
    o python_decompiler passa `"*.py"` para medir so a fonte recuperada, sem o
    staging `.pyc` intermediario). Entradas inacessiveis sao ignoradas
    (fail-secure). `(0, 0)` se `out_dir` nao existe.
    """
    if not out_dir.exists():
        return (0, 0)
    total_bytes = 0
    total_files = 0
    for p in out_dir.rglob(pattern):
        try:
            if p.is_file():
                total_bytes += p.stat().st_size
                total_files += 1
        except OSError:
            continue
    return (total_bytes, total_files)


def output_within_caps(
    out_dir: Path,
    *,
    max_total_bytes: int | None = None,
    max_files: int | None = None,
    pattern: str = "*",
) -> tuple[bool, str]:
    """Valida o volume de `out_dir` contra os caps (M-8).

    Caps `None` caem nos defaults seguros (`_DEFAULT_MAX_TOTAL_BYTES`/
    `_DEFAULT_MAX_FILES`). `pattern` restringe quais arquivos contam (default
    tudo). Retorna `(ok, motivo)`: `ok=False` com motivo curto quando qualquer
    teto e excedido (o chamador apaga o `out_dir` e degrada para o Inventario),
    `(True, "")` quando dentro do orcamento.
    """
    cap_bytes = _DEFAULT_MAX_TOTAL_BYTES if max_total_bytes is None else max_total_bytes
    cap_files = _DEFAULT_MAX_FILES if max_files is None else max_files
    total_bytes, total_files = measure_output_dir(out_dir, pattern=pattern)
    if total_files > cap_files:
        return (False, f"saida excede o cap de arquivos ({total_files} > {cap_files})")
    if total_bytes > cap_bytes:
        return (False, f"saida excede o cap de bytes ({total_bytes} > {cap_bytes})")
    return (True, "")


# Command injection via ferramenta .bat/.cmd (A03). Um `.bat`/`.cmd` NAO e um
# executavel PE: o Windows o roda via `cmd.exe /c`, e o cmd.exe RE-PARSEIA a
# string de argumentos ANTES de repassa-la ao script. `subprocess.list2cmdline`
# (usado pelo Python no `shell=False`) cita espacos e aspas, mas NAO os
# metacaracteres do cmd — entao um argumento SEM espaco como `a&calc.exe`
# atravessa sem aspas e o cmd.exe executa o texto apos o `&`. Para um `.exe` real
# nada disso ocorre (o mesmo `&` e literal). Por isso, quando o executavel for um
# script de shell do Windows, um argumento com qualquer destes caracteres e
# RECUSADO (fail-secure) — nunca escapamos "na mao" (fragil), e os callers que
# possam receber nome de arquivo hostil (ex.: native_decompiler + Ghidra .bat)
# copiam a entrada para um nome seguro ANTES de chegar aqui.
_CMD_METACHAR = frozenset('&|<>^"%')
_BATCH_SUFFIXES = (".bat", ".cmd")


def _e_script_de_shell_windows(executavel: str) -> bool:
    """`True` se `executavel` e um `.bat`/`.cmd` (rodado via cmd.exe, que re-parseia).

    Compara so o sufixo (case-insensitive). Independe do SO: um `.bat` so injeta
    no Windows, mas recusar o mesmo argumento perigoso em qualquer plataforma e
    inofensivo (ninguem roda `.bat` fora do Windows) e torna a garantia uniforme.
    """
    return os.path.splitext(str(executavel))[1].lower() in _BATCH_SUFFIXES


def _arg_perigoso_para_shell_windows(arg: str) -> bool:
    """`True` se `arg` contem metacaractere que o cmd.exe re-interpretaria num .bat."""
    return any(ch in _CMD_METACHAR for ch in str(arg))


def which_tool(nome: str, env_override: str | None = None) -> str | None:
    """Resolve o executavel `nome`, preferindo um override explicito valido.

    Um `env_override` (ex.: `ILSPYCMD_PATH`) so vence o PATH se for truthy E
    apontar para um arquivo existente (`os.path.isfile`). Caso contrario
    (vazio, ou caminho inexistente) cai para `shutil.which(nome)`. Um override
    invalido NUNCA finge disponibilidade (fail-closed). Retorna o caminho
    resolvido ou `None` se a ferramenta nao for encontrada.
    """
    if env_override and os.path.isfile(env_override):
        return env_override
    return shutil.which(nome)


def run_external_tool(
    cmd: list[str],
    *,
    cwd: str | os.PathLike | None = None,
    timeout: int = 120,
    max_output_bytes: int = 1_000_000,
    env: dict[str, str] | None = None,
) -> ToolResult:
    """Executa `cmd` (lista de args) em subprocess seguro e devolve `ToolResult`.

    NUNCA usa `shell=True`; `cmd` e sempre lista, entao um argumento perigoso
    (`a; rm -rf /`) permanece UM token e jamais e interpretado pelo shell.
    `timeout` e obrigatorio e repassado a `subprocess.run` para que um binario
    travado seja morto. stdout/stderr sao capturados e truncados em BYTES
    UTF-8 por `max_output_bytes`.

    RESSALVA .bat/.cmd (A03): `shell=False`+lista protege contra injecao APENAS
    para executaveis PE reais. Um `.bat`/`.cmd` e rodado pelo Windows via
    `cmd.exe /c`, que RE-PARSEIA os argumentos (e o `list2cmdline` do Python nao
    cita os metacaracteres do cmd). Por isso, se `cmd[0]` for um script de shell
    do Windows, um argumento com metacaractere (`& | < > ^ " %`) e RECUSADO
    (fail-secure, `ok=False`, sem executar) — fecho da classe de command
    injection para qualquer ferramenta `.bat`/`.cmd`.

    ENV MINIMO (M-2): a ferramenta NUNCA herda o `os.environ` do servidor. O env
    efetivo e sempre construido por `_build_minimal_env` (allowlist + `override`),
    de modo que segredos (`*_TOKEN`/`*_API_KEY`/`*_KEY`) jamais cheguem ao
    subprocess. `env` (keyword-only) carrega overrides legitimos do caller (ex.:
    `JAVA_HOME`, `JAVA_PATH`, `DOTNET_ROOT`); ele e MESCLADO sobre a allowlist —
    nao substitui o env inteiro — e tambem higienizado contra segredos.

    Fail-secure: estouro de timeout -> `timed_out=True`; qualquer outra
    excecao -> `error=<msg curta>`. Nunca levanta — o servidor jamais cai por
    causa de uma ferramenta externa.
    """
    # (A03) Backstop de classe: ferramenta .bat/.cmd + argumento com metacaractere
    # de cmd.exe -> recusa sem executar (o cmd.exe re-parsearia o argumento). Nunca
    # levanta: devolve ToolResult fail-secure, coerente com o resto do contrato.
    if cmd and _e_script_de_shell_windows(cmd[0]):
        for arg in cmd[1:]:
            if _arg_perigoso_para_shell_windows(arg):
                return ToolResult(
                    ok=False,
                    error="argumento com metacaractere de cmd.exe recusado para ferramenta .bat/.cmd (A03)",
                )

    proc_env = _build_minimal_env(env)
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd) if cwd is not None else None,
            capture_output=True,
            text=True,
            timeout=timeout,
            shell=False,
            env=proc_env,
        )
    except subprocess.TimeoutExpired:
        # Binario travado foi morto pelo timeout — sem hang, sem derrubar nada.
        return ToolResult(ok=False, timed_out=True, error="timeout")
    except Exception as exc:  # OSError, etc. — fail-secure, sem vazar stack.
        return ToolResult(ok=False, error=f"{type(exc).__name__}: {exc}")

    return ToolResult(
        ok=(proc.returncode == 0),
        stdout=_truncar_bytes(proc.stdout or "", max_output_bytes),
        stderr=_truncar_bytes(proc.stderr or "", max_output_bytes),
        returncode=proc.returncode,
        timed_out=False,
    )
