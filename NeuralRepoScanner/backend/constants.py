"""Constantes compartilhadas (Sprint 32.C).

Centraliza strings repetidas e magic numbers usados em múltiplos módulos.
Antes de criar uma constante aqui, verifique se ela é REALMENTE compartilhada
(pelo menos 3 lugares). Constantes locais de um módulo devem ficar no módulo.
"""
from __future__ import annotations

# ---------------------------------------------------------------------
# Status de Background Tasks (persistidos em background_tasks.status)
# ---------------------------------------------------------------------
TASK_STATUS_PENDING = "pending"
TASK_STATUS_RUNNING = "running"
TASK_STATUS_COMPLETED = "completed"
TASK_STATUS_ERROR = "error"
TASK_STATUS_INTERRUPTED = "interrupted"
TASK_STATUS_CANCELLED = "cancelled"

TASK_TERMINAL_STATES = (TASK_STATUS_COMPLETED, TASK_STATUS_ERROR,
                         TASK_STATUS_INTERRUPTED, TASK_STATUS_CANCELLED)
TASK_ACTIVE_STATES = (TASK_STATUS_PENDING, TASK_STATUS_RUNNING)

# ---------------------------------------------------------------------
# Fontes de repositório
# ---------------------------------------------------------------------
FONTE_GITHUB = "github"
FONTE_HUGGINGFACE = "huggingface"
FONTE_LOCAL = "local"
FONTES_VALIDAS = (FONTE_GITHUB, FONTE_HUGGINGFACE, FONTE_LOCAL)

# ---------------------------------------------------------------------
# Doc Levels do pipeline Reversa
# ---------------------------------------------------------------------
DOC_LEVEL_BLUEPRINT_ONLY = "blueprint_only"
DOC_LEVEL_ESSENCIAL = "essencial"
DOC_LEVEL_COMPLETO = "completo"
DOC_LEVEL_DETALHADO = "detalhado"
DOC_LEVELS = (DOC_LEVEL_BLUEPRINT_ONLY, DOC_LEVEL_ESSENCIAL,
              DOC_LEVEL_COMPLETO, DOC_LEVEL_DETALHADO)

# ---------------------------------------------------------------------
# Nomes de arquivos artefatos (Reversa)
# ---------------------------------------------------------------------
ARTIFACT_BLUEPRINT_PREFIX = "Blueprint_Reversa_"
ARTIFACT_CLARIFICATIONS = "clarifications.json"
ARTIFACT_TIMELINE = "timeline.md"
ARTIFACT_TRACEABILITY = "traceability_matrix.md"
ARTIFACT_CODE_GRAPH = "code_graph.json"
ARTIFACT_MANIFEST = "manifest.json"
ARTIFACT_PLAN = "plan.md"

# ---------------------------------------------------------------------
# Limites operacionais
# ---------------------------------------------------------------------
LLM_LOCK_TIMEOUT_SECONDS = 600  # Sprint 25.1
TASK_DEDUP_WINDOW_MINUTES = 30  # Sprint 25.1
BACKGROUND_TASK_CLEANUP_DAYS = 7  # Sprint 32.B
COMPLETED_TASK_TTL_SECONDS = 60  # Sprint 24 — TTL em memória

# ---------------------------------------------------------------------
# Níveis de risco (avaliação LLM)
# ---------------------------------------------------------------------
NIVEL_RISCO_BAIXO = "Baixo"
NIVEL_RISCO_MEDIO = "Médio"
NIVEL_RISCO_ALTO = "Alto"
NIVEL_RISCO_CRITICO = "Crítico"
NIVEIS_RISCO = (NIVEL_RISCO_BAIXO, NIVEL_RISCO_MEDIO,
                NIVEL_RISCO_ALTO, NIVEL_RISCO_CRITICO)
