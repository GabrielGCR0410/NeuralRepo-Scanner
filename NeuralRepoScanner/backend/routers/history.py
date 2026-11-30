"""Router: histórico de repositórios analisados (Sprint 23, Onda 5).

Endpoints extraídos de `backend/app.py`:
- GET /api/history — listagem completa
- DELETE /api/history/{repo_id}
- GET /api/history/stats
- POST /api/history/cleanup

Não compartilha estado com outros routers — extração isolada.
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import func
from sqlalchemy.orm import Session

from backend.database import RepositorioAnalisado, SkillAnalisada, get_db
from backend.services.auth import require_admin  # gate de escrita (loopback + anti-CSRF)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["history"])


class HistoryCleanupRequest(BaseModel):
    """Identifica entradas de URL invalida no historico."""
    delete: bool = False


class TagsRequest(BaseModel):
    """Sprint 33.B: payload para atualizar tags de um repo.

    Pode receber lista (frontend) ou string CSV. Tags vazias filtradas.
    """
    tags: list[str] | str


def _repo_to_dict(r: RepositorioAnalisado) -> dict:
    """Serializa um repo para JSON, com defaults para campos opcionais."""
    return {
        "id": r.id,
        "url": r.url,
        "nome": r.nome,
        "descricao": r.descricao,
        "seguro": r.seguro,
        "nivel_risco": r.nivel_risco,
        "observacoes_seguranca": r.observacoes_seguranca,
        "aplicabilidade": r.aplicabilidade,
        "cuidados": r.cuidados,
        "analisado_em": r.analisado_em.isoformat() if r.analisado_em else "",
        "atualizado_em": r.atualizado_em.isoformat() if r.atualizado_em else "",
        "ultima_verificacao": r.ultima_verificacao.isoformat() if r.ultima_verificacao else "",
        "ultimas_atualizacoes": r.ultimas_atualizacoes or "",
        "fonte": r.fonte or "github",
        "licenca_comercial": r.licenca_comercial or "",
        "vram_estimada": r.vram_estimada or "",
        "c4_mermaid_diagram": r.c4_mermaid_diagram or "",
        "erd_mermaid_diagram": r.erd_mermaid_diagram or "",
        "regras_negocio_json": r.regras_negocio_json or "",
        "reconstruction_plan_md": r.reconstruction_plan_md or "",
        "confidence_report_md": r.confidence_report_md or "",
        "sdd_spec_md": r.sdd_spec_md or "",
        "domain_md": r.domain_md or "",
        "state_machines_md": r.state_machines_md or "",
        "permissions_md": r.permissions_md or "",
        "data_master_md": r.data_master_md or "",
        "design_system_md": r.design_system_md or "",
        "visor_md": r.visor_md or "",
        "openapi_md": r.openapi_md or "",
        "user_stories_md": r.user_stories_md or "",
        "reversa_doc_level": r.reversa_doc_level or "completo",
        "reversa_status": r.reversa_status or "",
        "reversa_artifacts_dir": r.reversa_artifacts_dir or "",
        # Sprint 26 (Bloco 1)
        "soul_md": getattr(r, "soul_md", "") or "",
        # Sprint 29: telemetria do LLM usado na análise
        "modelo_usado": getattr(r, "modelo_usado", "") or "",
        "provider_usado": getattr(r, "provider_usado", "") or "",
        # Sprint 33.B: tags manuais (CSV)
        "tags": [t.strip() for t in (getattr(r, "tags", "") or "").split(",") if t.strip()],
        # Sprint 33.C: análise de licença (parse JSON ou retorna {})
        "licenca_info": _parse_license_json(getattr(r, "licenca_info_json", "")),
    }


def _parse_license_json(raw: str) -> dict:
    """Decodifica licenca_info_json em dict; retorna {} em caso de erro."""
    if not raw:
        return {}
    try:
        import json as _json
        return _json.loads(raw)
    except Exception:
        return {}


@router.get("/history")
def get_history(
    db: Session = Depends(get_db),
    limit: int | None = Query(None, ge=1, le=500, description="Máximo de itens (1-500). Sem limit = retorna tudo (retrocompat)."),
    offset: int = Query(0, ge=0, description="Quantos itens pular (paginação)."),
    fonte: str | None = Query(None, description="Filtra por fonte exata: github | huggingface | local | local_skill. Sem o parâmetro, devolve todas."),
):
    """Retorna repositórios analisados, ordenados alfabeticamente por nome.

    **Retrocompat (Sprint 24):** sem `?limit=` nem `?offset=`, retorna **lista pura**
    de repos (comportamento original do frontend).

    **Com paginação:** quando `limit` ou `offset` é passado, retorna envelope
    `{total, limit, offset, items: [...]}` para permitir UIs paginadas.

    **Filtro por fonte (Sprint 60, lacuna #7):** `?fonte=github` restringe o
    resultado. Antes o parâmetro era ACEITO e silenciosamente IGNORADO pelo
    FastAPI — quem filtrasse pela API recebia a lista inteira achando que estava
    filtrada (a filtragem só existia no frontend). O casamento é exato e
    case-insensitive; valor desconhecido devolve lista vazia (não erro), para
    que o cliente distinga "sem resultado" de "parâmetro inválido". O filtro é
    aplicado ANTES da contagem, então o `total` do envelope reflete o subconjunto.
    """
    base_query = db.query(RepositorioAnalisado).order_by(RepositorioAnalisado.nome)

    if fonte is not None and fonte.strip():
        # `func.lower` no lado do banco: casa 'GitHub'/'github' sem carregar
        # tudo em memória e sem depender do collation da coluna.
        base_query = base_query.filter(
            func.lower(RepositorioAnalisado.fonte) == fonte.strip().lower()
        )

    # Caminho retrocompat: nenhum query param → lista pura
    if limit is None and offset == 0:
        return [_repo_to_dict(r) for r in base_query.all()]

    total = base_query.count()
    effective_limit = limit if limit is not None else 100  # default quando só offset
    items = base_query.offset(offset).limit(effective_limit).all()
    return {
        "total": total,
        "limit": effective_limit,
        "offset": offset,
        "items": [_repo_to_dict(r) for r in items],
    }


@router.delete("/history/{repo_id}")
def delete_repo(repo_id: int, db: Session = Depends(get_db),
                _admin: None = Depends(require_admin)):
    """Remove um repositório do histórico pelo ID.

    Gateado por `require_admin` como os demais endpoints de escrita: apaga um
    registro por ID e, sem a guarda, era chamável por um par da rede quando
    ADMIN_ALLOW_REMOTE está ligado.
    """
    repo = db.query(RepositorioAnalisado).filter(RepositorioAnalisado.id == repo_id).first()
    if not repo:
        raise HTTPException(status_code=404, detail="Repositório não encontrado.")
    db.delete(repo)
    db.commit()
    return {"message": "Repositório removido do histórico."}


@router.put("/history/{repo_id}/tags")
def set_repo_tags(repo_id: int, request: TagsRequest, db: Session = Depends(get_db),
                  _admin: None = Depends(require_admin)):
    """Sprint 33.B: atualiza as tags manuais de um repositório.

    Aceita lista ou CSV. Persiste como CSV no campo `tags`. Tags vazias e
    duplicadas são removidas. Retorna a lista normalizada.
    """
    repo = db.query(RepositorioAnalisado).filter(RepositorioAnalisado.id == repo_id).first()
    if not repo:
        raise HTTPException(status_code=404, detail="Repositório não encontrado.")

    raw = request.tags
    if isinstance(raw, str):
        items = [t.strip() for t in raw.split(",")]
    else:
        # data-routers#19: item com ',' também é quebrado — o campo é CSV e o GET
        # o separa por ',': 'prod,backend' voltava como UM tag no PUT e DOIS no
        # GET (e ['a,b', 'a'] passava pela deduplicação).
        items = [p.strip() for t in raw for p in str(t).split(",")]
    # Normaliza: dedup preservando ordem, descarta vazios
    seen, normalized = set(), []
    for t in items:
        if t and t not in seen:
            seen.add(t)
            normalized.append(t)

    repo.tags = ",".join(normalized)
    db.commit()
    return {"repo_id": repo_id, "nome": repo.nome, "tags": normalized}


@router.get("/history/stats")
def history_stats(db: Session = Depends(get_db)):
    """Retorna estatisticas do historico (total de repos, com Reversa, por fonte)."""
    total = db.query(RepositorioAnalisado).count()
    com_reversa = db.query(RepositorioAnalisado).filter(RepositorioAnalisado.reconstruction_plan_md != "").count()
    sem_reversa = total - com_reversa
    por_fonte = {
        "github": db.query(RepositorioAnalisado).filter(RepositorioAnalisado.fonte == "github").count(),
        "huggingface": db.query(RepositorioAnalisado).filter(RepositorioAnalisado.fonte == "huggingface").count(),
    }
    skills_total = db.query(SkillAnalisada).count()
    return {
        "total_repositorios": total,
        "com_reversa": com_reversa,
        "sem_reversa_pendentes": sem_reversa,
        "por_fonte": por_fonte,
        "total_skills": skills_total,
    }


@router.post("/history/cleanup")
def history_cleanup(request: HistoryCleanupRequest, db: Session = Depends(get_db),
                    _admin: None = Depends(require_admin)):
    """Lista (ou remove) entradas do historico cuja URL aponta para arquivos individuais."""
    from backend.file_parser import _eh_url_de_arquivo, _eh_url_de_navegacao
    suspeitas = []
    todos = db.query(RepositorioAnalisado).all()
    for r in todos:
        url = (r.url or "").strip()
        motivo = None
        if not url:
            motivo = "url vazia"
        elif _eh_url_de_arquivo(url):
            motivo = "url termina em extensao de arquivo"
        elif _eh_url_de_navegacao(url):
            motivo = "url aponta para sub-pagina"
        if motivo:
            suspeitas.append({"id": r.id, "nome": r.nome, "url": url, "motivo": motivo})
    removidos = 0
    if request.delete and suspeitas:
        ids = [s["id"] for s in suspeitas]
        db.query(RepositorioAnalisado).filter(RepositorioAnalisado.id.in_(ids)).delete(synchronize_session=False)
        db.commit()
        removidos = len(ids)
    return {
        "total_suspeitas": len(suspeitas),
        "removidos": removidos,
        "delete_aplicado": request.delete,
        "suspeitas": suspeitas[:200],
    }
