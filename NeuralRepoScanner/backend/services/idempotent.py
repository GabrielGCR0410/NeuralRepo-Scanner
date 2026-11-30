"""Decorator de idempotência para endpoints de disparo de task (Sprint 32.E + 41.C).

Centraliza o pattern de dedup repetido em /api/analyze, /api/reversa/analyze,
etc.: quando já existe uma task ativa para o mesmo target, devolve o task_id
existente em vez de criar competição pelo `_llm_lock`.

Dois modos de operação:

1. **Por target** (Sprint 32.E): dedup baseado num campo do payload Pydantic
   (URL, path). Use quando cada task opera sobre um alvo único.

       @router.post("/analyze")
       @require_idempotent(target_field="url")
       def analyze_repo(request: AnalyzeRequest, ...): ...

2. **Por kind** (Sprint 41.C): dedup por TIPO da operação — só pode haver
   1 task daquele tipo ativa por vez. Use para endpoints que varrem todo o
   histórico/banco sem target específico.

       @router.get("/check_updates")
       @require_idempotent(runner_kind="check_updates")
       def check_updates(background_tasks: BackgroundTasks): ...

   O `kind` é gravado pelo endpoint na entrada 'pending'; o runner que recebe
   `task_id` precisa PRESERVÁ-LO (merge — `app._iniciar_task`), nunca trocar o
   dict inteiro, senão o dedup some assim que o runner começa.

No modo por target, o próprio decorator REGISTRA o alvo na task que o endpoint
criou (campo `target`, Etapa 3): o dedup compara esse campo, não o texto de
`message` — que o runner reescreve (a duplicata passava durante a execução) e
que casava alvos alheios (o projeto 'IA' em 'Iniciando...').
"""
from __future__ import annotations

import functools
import logging
from typing import Callable

from backend.state import find_active_task_for, find_active_task_by_kind, registrar_alvo

logger = logging.getLogger(__name__)


def require_idempotent(
    target_field: str = "url",
    message: str | None = None,
    runner_kind: str | None = None,
    extra_on_dedup: Callable[[str], dict] | None = None,
    target_kind: str | None = None,
) -> Callable:
    """Cria um decorator que dedupa requests.

    Args:
        target_field: nome do campo no Pydantic request a usar como chave de
                      dedup (ex: "url", "path"). Ignorado se `runner_kind` for
                      passado.
        message: mensagem opcional retornada ao cliente quando dedup acontece.
        runner_kind: NOVO (Sprint 41.C). Quando passado, dedup por TIPO da
                     operação — só pode existir 1 task com esse `kind` ativa
                     por vez. Use para endpoints que varrem todo o histórico
                     sem target específico.
        extra_on_dedup: opcional. Recebe o `task_id` da task JÁ ativa e devolve
                     campos extras para a resposta de dedup — para endpoints
                     cujo frontend lê mais que `task_id` (ex.: /api/update_all,
                     cujo front faz `renderFileTable(urls)`). Falha no hook não
                     derruba o dedup.
        target_kind: opcional (modo por target). Tipo do trabalho do endpoint
                     (ex.: "scan_projects"): com ele, o dedup só casa tasks do
                     MESMO tipo sobre o alvo (um scan e uma busca direcionada do
                     mesmo projeto não se confundem). Sem ele, casa qualquer
                     task do alvo; o registro usa o nome do endpoint como tipo.
    """
    def _com_extras(resposta: dict, existing: str) -> dict:
        if extra_on_dedup is not None:
            try:
                resposta.update(extra_on_dedup(existing) or {})
            except Exception:  # nosec B110 - campos extras são best-effort; o dedup vale
                pass
        return resposta

    def _registrar_alvo_da_task_criada(resposta, alvo, tipo: str) -> None:
        """Grava o alvo na entrada que o endpoint acabou de criar. Roda ANTES do
        runner (BackgroundTasks só executam depois da resposta), e o runner o
        mantém (merge) — o dedup vale durante toda a execução."""
        try:
            if isinstance(resposta, dict) and resposta.get("task_id") and not resposta.get("dedup"):
                registrar_alvo(resposta["task_id"], alvo, tipo)
        except Exception as e:  # nosec B110 - registro best-effort; não derruba o endpoint
            logger.debug(f"require_idempotent: falha ao registrar o alvo: {e}")

    def decorator(fn: Callable) -> Callable:
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            # Modo "por kind" — não depende do payload
            if runner_kind:
                existing = find_active_task_by_kind(runner_kind)
                if existing:
                    return _com_extras({
                        "task_id": existing,
                        "dedup": True,
                        "message": message or (
                            f"Já existe uma operação '{runner_kind}' em andamento. "
                            f"Acompanhe via /api/status/{existing} ou cancele com "
                            f"DELETE /api/status/{existing}."
                        ),
                    }, existing)
                return fn(*args, **kwargs)

            # Modo "por target" (legado Sprint 32.E)
            # Aceita request como 1º posicional OU como kwarg "request"
            request = kwargs.get("request") if "request" in kwargs else (args[0] if args else None)
            target = getattr(request, target_field, None) if request else None
            if target:
                existing = (find_active_task_for(target, task_kind=target_kind)
                            if target_kind else find_active_task_for(target))
                if existing:
                    return _com_extras({
                        "task_id": existing,
                        "dedup": True,
                        "message": message or (
                            f"Já existe uma análise em andamento para {target_field}={target}. "
                            f"Acompanhe via /api/status/{existing}."
                        ),
                    }, existing)
            resposta = fn(*args, **kwargs)
            if target:
                _registrar_alvo_da_task_criada(resposta, target, target_kind or fn.__name__)
            return resposta
        return wrapper
    return decorator
