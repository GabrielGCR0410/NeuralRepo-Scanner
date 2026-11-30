"""Bug-to-test (Regra 5a.7) — barra de progresso travada em 60% na reversa.

BUG: cb dos runners de reversa gravavam progress=60 FIXO -> barra parada em 60%
do início ao fim. FIX: phase_pct_from_label deriva um pct MONOTÔNICO do rótulo
"Fase X/7" emitido pelo orquestrador. Teste puro, sem rede/sem Ollama.
"""
from __future__ import annotations

import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from backend.progress_phase import phase_pct_from_label


# Sequência REAL de rótulos sequenciais emitidos por execute_full_pipeline.
_LABELS = [
    "Fase 1/7: Scout — mapeando estrutura...",
    "Fase 2/7: Archaeologist — extraindo módulos...",
    "Fase 3/7: Detective — analisando histórico git...",
    "Fase 4/7: Architect — gerando diagramas C4 e ERD...",
    "Fase 5/7: Writer — criando Blueprint v2.1...",
    "Fase 7/7: Reconstructor — gerando plano de reconstrução...",
]


def test_dado_sequencia_de_fases_quando_processa_entao_progresso_avanca_monotonico():
    # Arrange/Act — aplica o helper acumulando como o cb fará (clamp via max).
    pcts = []
    last = 5
    for lbl in _LABELS:
        last = max(last, phase_pct_from_label(lbl, last))
        pcts.append(last)

    # Assert — ESTRITAMENTE crescente: a barra AVANÇA, não fica fixa.
    assert all(b > a for a, b in zip(pcts, pcts[1:])), f"esperava avanço monotônico, veio {pcts}"
    # Refuta o congelamento: nem todos os pcts são 60.
    assert not all(p == 60 for p in pcts)
    # Faixa sã: primeiro > status inicial (5), último < 100 (100 é só no fim).
    assert pcts[0] > 5
    assert pcts[-1] < 100


def test_dado_label_sem_fase_quando_deriva_entao_mantem_ultimo_pct():
    # Clone, batch paralelo, agente independente, resume — não regridem a barra.
    for label in (
        "Clonando repositório...",
        "Fases 3.6-3.9: heurísticos (executando 4 agentes em paralelo: ...)",
        "Agente Independente: Visor — inventariando telas...",
        "",
    ):
        assert phase_pct_from_label(label, 70) == 70


def test_dado_subfases_decimais_quando_deriva_entao_reconhece_e_avanca():
    # As sub-fases (3.5..4.6) precisam casar e ficar ENTRE as inteiras vizinhas.
    p_detective = phase_pct_from_label("Fase 3/7: Detective...", 0)
    p_explorer = phase_pct_from_label("Fase 3.5/7: Explorer...", p_detective)
    p_architect = phase_pct_from_label("Fase 4/7: Architect...", p_explorer)
    assert p_detective < p_explorer < p_architect


def test_dado_label_de_resume_com_sufixo_quando_deriva_entao_ainda_casa():
    # "Fase X/7: ... — retomando do checkpoint." deve casar o regex.
    assert phase_pct_from_label("Fase 5/7: Writer... — retomando do checkpoint.", 10) == 80
