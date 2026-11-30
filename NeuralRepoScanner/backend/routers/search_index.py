"""Router: busca trigram cross-repo (Sprint 22, endpoints da Sprint 16).

Endpoints extraídos:
- POST /api/search/cross_repo
- GET /api/search/index_stats
- POST /api/search/rebuild_index

Sem dependência de `active_tasks` — extração 100% isolada.
"""
from __future__ import annotations

import logging
import re
import time as _time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend.services.auth import require_admin  # gate dos rebuild (efeito pesado)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/search", tags=["search"])


class CrossRepoSearchRequest(BaseModel):
    """Payload do POST /api/search/cross_repo (Sprint 16)."""
    regex: str
    max_results: int = 50
    fontes: list[str] | None = None  # ["github", "huggingface", "local"] ou None


class RepoSearchRequest(BaseModel):
    """Payload do POST /api/search/repos (Sprint 44/45 — busca unificada/semântica)."""
    query: str
    max_results: int = 50
    fontes: list[str] | None = None     # ["github", "huggingface", "local"] ou None
    status: str | None = None           # "reversa" | "escaneado" | None (ambos)
    regex: bool = False                 # modo avançado: trata query como regex
    semantic: bool = True               # Sprint 45: busca por intenção (embeddings)
    refine: bool = True                 # Sprint 45: LLM reordena por relevância + motivo
    expand: bool = True                 # Sprint 45: LLM expande a query antes de embedar


@router.post("/cross_repo")
def search_cross_repo(request: CrossRepoSearchRequest):
    """Busca regex instantânea sobre todos os Blueprints já gerados.

    Usa o índice trigram persistido em `_workspaces/.trigram_index/`. Aceita
    qualquer regex Python válida e filtros opcionais por fonte.

    Retorna `{regex, fontes, total, elapsed_ms, hits: [...]}`.
    """
    from backend.trigram_index import (
        search_index, MAX_PATTERN_LEN, PatternTooLongError, PatternTimeoutError,
    )

    if not request.regex or not request.regex.strip():
        raise HTTPException(status_code=400, detail="Parâmetro 'regex' não pode ser vazio.")
    # M-5 (anti-ReDoS): rejeita padrões longos com 400 antes de tocar o índice.
    if len(request.regex) > MAX_PATTERN_LEN:
        raise HTTPException(
            status_code=400,
            detail=f"Padrão 'regex' excede {MAX_PATTERN_LEN} caracteres (proteção anti-ReDoS).",
        )
    try:
        t0 = _time.time()
        hits = search_index(
            pattern=request.regex,
            max_results=max(1, min(request.max_results, 500)),
            fontes=request.fontes,
        )
        elapsed_ms = (_time.time() - t0) * 1000
        return {
            "regex": request.regex,
            "fontes": request.fontes,
            "total": len(hits),
            "elapsed_ms": round(elapsed_ms, 2),
            "hits": [h.to_dict() for h in hits],
        }
    except PatternTooLongError as e:
        # Defesa em profundidade: se o cap acima for contornado, ainda barra aqui.
        raise HTTPException(status_code=400, detail=str(e))
    except PatternTimeoutError as e:
        # search#4: regex catastrófica estourou o prazo da busca — aborta com 400.
        raise HTTPException(status_code=400, detail=str(e))
    except re.error as e:
        raise HTTPException(status_code=400, detail=f"Regex inválida: {e}")


@router.post("/repos")
def search_repos_unificada(request: RepoSearchRequest):
    """Busca unificada: banco (TODOS os repos escaneados) + Blueprints (conteúdo).

    Diferente de /cross_repo (que só vê Blueprints), esta inclui os repositórios
    apenas ESCANEADOS e marca o status de cada um ('reversa' ou 'escaneado').
    Aceita TEXTO SIMPLES (default, ranqueado por relevância) ou REGEX (avançado).

    Retorna `{query, regex, total, total_escaneados, total_reversa, results: [...]}`.
    """
    from backend.services.repo_search import search_repos
    from backend.trigram_index import MAX_PATTERN_LEN

    if not request.query or not request.query.strip():
        raise HTTPException(status_code=400, detail="Parâmetro 'query' não pode ser vazio.")
    # M-5 (anti-ReDoS): no modo regex, a query é compilada como regex do cliente
    # — barra padrões longos com 400. No modo texto, a query é tratada como
    # substring/escapada, sem risco de ReDoS, então não se aplica o cap.
    if request.regex and len(request.query) > MAX_PATTERN_LEN:
        raise HTTPException(
            status_code=400,
            detail=f"Padrão 'query' (regex) excede {MAX_PATTERN_LEN} caracteres (proteção anti-ReDoS).",
        )
    try:
        t0 = _time.time()
        res = search_repos(
            query=request.query,
            max_results=request.max_results,
            fontes=request.fontes,
            status=request.status,
            regex=request.regex,
            semantic=request.semantic,
            refine=request.refine,
            expand=request.expand,
        )
        res["elapsed_ms"] = round((_time.time() - t0) * 1000, 2)
        return res
    except ValueError as e:  # regex inválida
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/embed_stats")
def search_embed_stats():
    """Status do índice de embeddings (busca semântica): itens, dim, modelo, host."""
    from backend.embed_index import get_embed_stats
    return get_embed_stats().to_dict()


@router.post("/rebuild_embeddings")
def search_rebuild_embeddings(_admin: None = Depends(require_admin)):
    """(Re)constrói o índice de embeddings a partir de todos os repos do banco.

    Requer o modelo de embedding instalado no Ollama (ver EMBED_MODEL). Se não
    estiver, retorna stats com `model_disponivel=false` e orienta o pull.
    """
    import datetime as _dt
    from backend.embed_index import build_embed_index
    stats = build_embed_index(built_at_iso=_dt.datetime.now(_dt.timezone.utc).isoformat())
    return stats.to_dict()


@router.get("/index_stats")
def search_index_stats():
    """Estatísticas do índice trigram: total de docs, trigramas, tamanho, último rebuild."""
    from backend.trigram_index import get_index_stats
    return get_index_stats().to_dict()


@router.post("/rebuild_index")
def search_rebuild_index(_admin: None = Depends(require_admin)):
    """Reconstrói o índice trigram completo a partir de todos os Blueprints existentes."""
    from backend.trigram_index import build_trigram_index
    stats = build_trigram_index()
    return stats.to_dict()
