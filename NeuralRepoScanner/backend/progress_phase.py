"""Progresso por-fase do pipeline Reversa (fix do "60% travado").

BUG: os callbacks `cb` dos runners de reversa em `app.py` gravavam
`progress=60` FIXO para qualquer notificação de fase. Como a barra do front é
dirigida só por `task.progress`, ela ficava parada em 60% do início ao fim,
mesmo o pipeline avançando de Fase 1/7 a Fase 7/7 — daí "3h em 60%".

Este módulo é PURO (sem rede, sem Ollama, sem state): mapeia o rótulo de fase
emitido pelo orquestrador (`notify("Fase X/7: ...")`) para uma porcentagem
monotônica. Rótulos sem "Fase X/7" (clone, survey, batch paralelo "Fases
3.6-3.9", "Agente Independente: ...", "— retomando do checkpoint") NÃO casam o
regex e devolvem `last_pct` — nunca regridem a barra.

Converge com a Pendência 2 (cancelamento + heartbeat): o heartbeat reemite o
MESMO rótulo durante uma inferência longa; o clamp `max()` no call-site garante
que a barra só sobe.
"""
from __future__ import annotations

import re

# Captura o número da fase em "Fase X/7" (X pode ser decimal: 3.5, 4.6, ...).
_FASE_RE = re.compile(r"Fase\s+([0-9.]+)\s*/\s*7")

# Mapa determinístico fase -> pct, MONOTÔNICO na ordem real de execução do
# pipeline (reversa_orchestrator.execute_full_pipeline). 0-25 fica reservado p/
# clone/survey; 100 p/ o desfecho. Os 3 agentes independentes (DataMaster/
# DesignSystem/Visor) e o batch paralelo não casam "Fase X/7" -> mantêm o último.
_PHASE_PCT = {
    "1": 28,    # Scout
    "2": 33,    # Archaeologist
    "3": 38,    # Detective
    "3.5": 42,  # Explorer
    "3.6": 46,  # ExtractSoul
    "3.7": 49,  # Clarify
    "3.8": 52,  # Tracer
    "3.9": 55,  # Chronicler
    "4": 62,    # Architect
    "4.5": 66,  # Security Auditor
    "4.6": 70,  # Privacy Auditor
    "5": 80,    # Writer
    "6": 87,    # Reviewer
    "7": 92,    # Reconstructor
}


def phase_pct_from_label(label: str, last_pct: int) -> int:
    """Deriva a porcentagem da fase a partir do rótulo emitido pelo orquestrador.

    Retorna o pct mapeado quando o rótulo casa "Fase X/7" e X é conhecido;
    caso contrário (rótulo sem fase, fase desconhecida, label vazio) devolve
    `last_pct` (sem regressão). O resultado é sempre `>= last_pct` (clamp
    monotônico via `max`), de modo que a barra nunca recue.
    """
    try:
        base = int(last_pct)
    except (TypeError, ValueError):
        base = 0
    if not label:
        return base
    m = _FASE_RE.search(label)
    if not m:
        return base
    pct = _PHASE_PCT.get(m.group(1))
    if pct is None:
        return base
    return max(base, pct)
