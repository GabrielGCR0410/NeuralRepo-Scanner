"""Descompilador Java (v2) — distribuicao `.class`/`.jar` -> codigo Java via CFR.

Espelha a forma do `dotnet_decompiler` (mesmo contrato `DecompileResult`):
CFR e um `cfr.jar` single-jar que roda em qualquer JRE (`java -jar cfr.jar`),
entao a ferramenta externa aqui e na verdade o proprio `java` + o caminho do
`cfr.jar`. Como toda a 3a capacidade, e fail-secure e air-gapped:

  - `is_available()` so e True quando o executavel `java` resolve E o `cfr.jar`
    aponta para um arquivo REAL (`CFR_JAR_PATH`). Sem qualquer um dos dois, a
    feature cai para o Inventario honesto (degradacao graciosa).
  - `decompile()` NUNCA levanta: guarda em `is_available()` no inicio (B3) e
    delega a execucao a `run_external_tool` (subprocess sem shell, timeout
    obrigatorio). Ferramenta ausente/travada/sem saida -> `ok=False`.
  - `ok := tool_result.ok AND files_recovered > 0` (B6): CFR pode sair 0 sem
    emitir `.java` util — isso e falha, nao sucesso.

BINDING PATCHAVEL (B2): os nomes `which_tool`/`run_external_tool`/`ToolResult`/
`DecompileResult` sao importados de `.external_tool` por nome nu e chamados sem
qualificar, para que `monkeypatch.setattr(<modulo>, "which_tool"/"is_available"/
"run_external_tool", ...)` intercepte (determinismo da suite, sem `java` real).
"""
from __future__ import annotations

import os
from pathlib import Path

from .external_tool import (
    which_tool,
    run_external_tool,
    force_clean_dir,
    output_within_caps,
    ToolResult,
    DecompileResult,
)

# Identificador curto da ferramenta, gravado no `DecompileResult.tool`.
_TOOL_NAME = "cfr"

# Limites anti-DoS para a resolucao recursiva de alvos do CFR. O cap de volume
# da SAIDA fica a cargo de `output_within_caps`; estes capam a ENTRADA (numero de
# invocacoes do CFR) para uma arvore adversaria/enorme nao explodir o tempo.
_MAX_JARS = 50
_MAX_CLASSES = 500


def _find_targets(target_dir: Path) -> list[Path]:
    """Resolve os ARQUIVOS (.jar/.class) que o CFR consegue descompilar.

    CFR aceita um `.jar` (descompila o jar inteiro de uma vez) ou um `.class`
    isolado (segue as classes irmas/aninhadas), mas NUNCA um diretorio — apontado
    a uma pasta ele falha ("Acesso negado"). Por isso resolvemos arquivos reais:
    preferimos os `.jar` (cobrem o app de uma vez); na ausencia deles, caimos para
    os `.class` soltos. Busca recursiva limitada (anti-DoS), `followlinks=False`
    (nao segue symlink, evita laco), ordem estavel (determinismo).
    """
    td = Path(target_dir)
    jars: list[Path] = []
    classes: list[Path] = []
    try:
        for raiz, _dirs, arquivos in os.walk(td, followlinks=False):
            for nome in arquivos:
                low = nome.lower()
                if low.endswith(".jar"):
                    jars.append(Path(raiz) / nome)
                elif low.endswith(".class"):
                    classes.append(Path(raiz) / nome)
            if len(jars) >= _MAX_JARS and len(classes) >= _MAX_CLASSES:
                break
    except OSError:
        pass
    if jars:
        return sorted(jars)[:_MAX_JARS]
    return sorted(classes)[:_MAX_CLASSES]


def _cfr_jar_path() -> str | None:
    """Resolve o `cfr.jar` via `CFR_JAR_PATH`, exigindo arquivo REAL (fail-closed).

    Sem a env, ou com a env apontando para caminho inexistente, devolve `None`
    -> a feature fica indisponivel e o roteamento cai para o Inventario.
    """
    jar = os.environ.get("CFR_JAR_PATH")
    if jar and os.path.isfile(jar):
        return jar
    return None


def is_available() -> bool:
    """True somente se o `java` resolve E o `cfr.jar` existe (degradacao graciosa).

    `which_tool` (nome nu, patchavel) procura `java` no PATH, com override por
    `JAVA_PATH` quando este aponta para um arquivo real. O `cfr.jar` e validado
    a parte por `CFR_JAR_PATH`. Falta de qualquer um -> indisponivel.
    """
    java_exe = which_tool("java", env_override=os.environ.get("JAVA_PATH"))
    return java_exe is not None and _cfr_jar_path() is not None


def _contar_java(out_dir: Path) -> int:
    """Conta recursivamente os arquivos `.java` emitidos pelo CFR em `out_dir`."""
    if not out_dir.exists():
        return 0
    return sum(1 for _ in out_dir.rglob("*.java"))


def decompile(
    target_dir: Path,
    out_dir: Path,
    *,
    timeout: int = 120,
    max_files: int | None = None,
    max_total_bytes: int | None = None,
) -> DecompileResult:
    """Descompila `target_dir` (`.class`/`.jar`) para Java em `out_dir` via CFR.

    Guarda uniforme (B3): se `is_available()` for False, devolve
    `DecompileResult(ok=False, files_recovered=0)` SEM levantar — a ferramenta
    real nunca roda. Caso contrario, monta o comando como LISTA (nunca shell,
    A03):

        [java_exe, "-jar", <cfr_jar>, <alvo>, "--outputdir", <out_dir>]

    `java_exe = which_tool("java", JAVA_PATH) or "java"` — fallback ao literal
    porque os testes patcham apenas `is_available`+`run_external_tool` (nao
    `which_tool`). Conta os `.java` emitidos e aplica B6:
    `ok := tool_result.ok AND files_recovered > 0`.
    """
    out_dir = Path(out_dir)

    if not is_available():
        return DecompileResult(
            ok=False,
            out_dir=out_dir,
            files_recovered=0,
            tool=_TOOL_NAME,
            tool_version="",
            partial=False,
            error="descompilador java indisponivel (java/cfr.jar ausente)",
        )

    # Resolve os ARQUIVOS .jar/.class — CFR rejeita um diretorio. Sem alvo util
    # -> falha graciosa (o router degrada para o Inventario).
    alvos = _find_targets(Path(target_dir))
    if not alvos:
        return DecompileResult(
            ok=False, out_dir=out_dir, files_recovered=0, tool=_TOOL_NAME,
            tool_version="", partial=False,
            error="nenhum .class/.jar encontrado para descompilar",
        )

    # (M-13) Limpa residuo de execucao anterior ANTES do mkdir — `files_recovered`
    # conta SO o que esta corrida emitiu.
    force_clean_dir(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # Prefere o override explicito `JAVA_PATH` (validado por `which_tool`); na
    # ausencia dele, usa o literal "java" e deixa o subprocess (sem shell) o
    # resolver pelo PATH. Nao injetamos o caminho cru do PATH no comando para
    # nao depender de extensoes especificas de plataforma (ex.: `java.EXE` no
    # Windows). `which_tool` segue chamado por nome nu para preservar o seam.
    java_override = os.environ.get("JAVA_PATH")
    resolved = which_tool("java", env_override=java_override)
    java_exe = resolved if (resolved and resolved == java_override) else "java"
    cfr_jar = _cfr_jar_path() or "cfr.jar"

    # CFR roda 1x por ARQUIVO-alvo (jar inteiro ou .class isolado), sempre como
    # LISTA (sem shell, A03), acumulando os .java em out_dir.
    algum_ok = False
    for alvo in alvos:
        cmd = [java_exe, "-jar", cfr_jar, str(alvo), "--outputdir", str(out_dir)]
        tool_result: ToolResult = run_external_tool(cmd, cwd=str(out_dir), timeout=timeout)
        algum_ok = algum_ok or bool(tool_result.ok)

        # (M-8) Cap de volume da saida verificado a cada passo — uma arvore com
        # muitos jars nao pode explodir o disco. Estourou -> apaga tudo e falha.
        dentro, motivo = output_within_caps(
            out_dir, max_total_bytes=max_total_bytes, max_files=max_files
        )
        if not dentro:
            force_clean_dir(out_dir)
            return DecompileResult(
                ok=False, out_dir=out_dir, files_recovered=0, tool=_TOOL_NAME,
                tool_version="", partial=False, error=motivo,
            )

    files_recovered = _contar_java(out_dir)
    # (B6) ok exige ao menos uma invocacao OK *e* fonte util emitida.
    ok = algum_ok and files_recovered > 0

    return DecompileResult(
        ok=ok,
        out_dir=out_dir,
        files_recovered=files_recovered,
        tool=_TOOL_NAME,
        tool_version="",
        partial=False,
        error="" if ok else "descompilacao java sem fonte recuperavel",
    )
