"""Sprint 53 — refino LLM do pseudo-C do Ghidra (descompilação nativa).

O `native_decompiler` emite pseudo-C CRU do Ghidra (`sub_401000`, `loc_...`, tipos
imprecisos). Este estágio opcional consome esse pseudo-C e o reescreve em C mais
legível via um modelo LOCAL (ex.: `LLM4Binary/llm4decompile-6.7b-v2` servido pelo
Ollama) — espelhando o padrão Ghidra→LLM4Decompile-Ref da pesquisa (Tabela 3.1).

GATE + degradação graciosa (regressão zero):
  - `ENABLE_NATIVE_REFINE` default OFF → no-op (mantém o pseudo-C cru).
  - sem `MODELO_NATIVE_REFINE` configurado → no-op.
  - falha/vazio do LLM por arquivo → mantém aquele arquivo cru (fail-secure).

HONESTIDADE: o refino MELHORA LEGIBILIDADE, não garante correção. O ganho de
re-executabilidade medido em benchmarks sintéticos (HumanEval-Decompile) cai no
mundo real (~40%, software multi-módulo). Por isso todo arquivo refinado recebe um
disclaimer "pode divergir do binário". Air-gap: modelo LOCAL only — nunca API
externa em runtime (o `llm_call` default usa o Ollama local via `llm_analyzer`).

E2E com modelo real fica para quando o host remoto voltar; os testes usam
mock injetado.
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

_ENABLE_ENV = "ENABLE_NATIVE_REFINE"
_MODEL_ENV = "MODELO_NATIVE_REFINE"

# Tetos anti-custo: não refina arquivos absurdos nem o binário inteiro de uma vez.
_MAX_FILES = int(os.environ.get("NATIVE_REFINE_MAX_FILES", "40"))
_MAX_CHARS = int(os.environ.get("NATIVE_REFINE_MAX_CHARS", "16000"))
_NUM_PREDICT = int(os.environ.get("NATIVE_REFINE_NUM_PREDICT", "4096"))

_DISCLAIMER = (
    "// 🟡 Refinado por LLM a partir do pseudo-C do Ghidra — melhora legibilidade, "
    "pode divergir do binário. Não é fonte original.\n"
)


@dataclass
class RefineResult:
    files_refined: int
    used_llm: bool
    note: str


def refine_enabled() -> bool:
    """Kill-switch (default OFF). Só liga com valor explicitamente verdadeiro."""
    return os.environ.get(_ENABLE_ENV, "false").strip().lower() in ("1", "true", "yes", "on")


def refine_model() -> str:
    return (os.environ.get(_MODEL_ENV) or "").strip()


def _default_llm_call(prompt: str, *, model: str, timeout: int = 120) -> str:
    """Chamada LLM padrão — Ollama LOCAL via `llm_analyzer` (air-gapped).

    Import tardio: mantém o módulo importável/testável sem tocar a stack LLM.
    """
    from backend.llm_analyzer import _call_ollama_text

    # local_model_hint=True: o pseudo-C de um binário do usuário nunca pode cair num
    # provider de nuvem por causa de um nome de modelo não reconhecido como local.
    return _call_ollama_text(prompt, model=model, num_predict=_NUM_PREDICT, local_model_hint=True)


def _prompt(pseudo_c: str) -> str:
    return (
        "Você é um especialista em engenharia reversa. Abaixo está PSEUDO-C cru gerado "
        "pelo Ghidra (nomes sintéticos como sub_401000/loc_..., tipos imprecisos). "
        "Reescreva-o em C mais LEGÍVEL: nomeie variáveis e funções pelo que fazem, "
        "corrija tipos óbvios e adicione comentários curtos. NÃO invente lógica que "
        "não esteja no pseudo-C; preserve o comportamento. Responda APENAS com o código C.\n\n"
        "```c\n" + pseudo_c + "\n```"
    )


def _strip_fences(s: str) -> str:
    """Remove cercas Markdown ```c ... ``` que o LLM costuma adicionar."""
    t = (s or "").strip()
    if t.startswith("```"):
        nl = t.find("\n")
        if nl != -1:
            t = t[nl + 1:]
        if t.rstrip().endswith("```"):
            t = t.rstrip()[:-3]
    return t.strip()


def refine_dir(
    out_dir: str | os.PathLike,
    *,
    llm_call=None,
    model: str | None = None,
    timeout: int = 120,
    max_files: int = _MAX_FILES,
    max_chars: int = _MAX_CHARS,
) -> RefineResult:
    """Refina in-place os `.c` (pseudo-C) sob `out_dir` via LLM local.

    No-op (regressão zero) quando o gate está desligado ou não há modelo. Nunca
    levanta: erro por arquivo mantém aquele arquivo cru. `llm_call` é injetável
    (testes); por padrão usa o Ollama local.
    """
    out_dir = Path(out_dir)
    if not refine_enabled():
        return RefineResult(0, False, "refino nativo desligado (ENABLE_NATIVE_REFINE)")
    model = (model or refine_model())
    if not model:
        return RefineResult(0, False, "modelo de refino não configurado (MODELO_NATIVE_REFINE)")
    if not out_dir.is_dir():
        return RefineResult(0, False, "out_dir inexistente")

    chamar = llm_call or _default_llm_call
    arquivos = sorted(out_dir.rglob("*.c"))[:max_files]
    refinados = 0
    for c in arquivos:
        try:
            bruto = c.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if not bruto.strip() or len(bruto) > max_chars:
            continue
        try:
            saida = chamar(_prompt(bruto), model=model, timeout=timeout)
        except Exception as exc:  # fail-secure: mantém o pseudo-C cru deste arquivo.
            logger.debug("Refino LLM falhou em %s: %s", c, exc)
            continue
        saida = _strip_fences(saida or "")
        if not saida:
            continue
        try:
            c.write_text(_DISCLAIMER + saida + "\n", encoding="utf-8")
        except OSError as exc:
            logger.debug("Falha ao gravar refino de %s: %s", c, exc)
            continue
        refinados += 1

    if refinados:
        return RefineResult(refinados, True, "refinado por LLM (pode divergir do binário)")
    return RefineResult(0, False, "nenhum arquivo refinado (LLM vazio/falha)")
