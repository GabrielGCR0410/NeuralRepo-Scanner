"""Router: projetos locais (Sprint 23, Onda 6).

Endpoints:
- GET /api/projects — lista projetos em PROJECTS_PATH
- POST /api/scan_projects — dispara varredura em background

O `scan_projects_runner` continua em `app.py` por ora (dependências de
helpers Reversa). Aqui só expomos o endpoint que enfileira a task.
"""
from __future__ import annotations

import logging
import uuid

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel

from backend.config import PROJECTS_PATH
from backend.project_scanner import list_local_projects
from backend.services.auth import require_admin  # gate de efeito pesado
from backend.state import active_tasks, find_active_task_by_kind

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["projects"])


class ScanProjectRequest(BaseModel):
    project: str


@router.get("/projects")
def get_projects():
    """Lista os projetos disponíveis em PROJECTS_PATH."""
    return list_local_projects(PROJECTS_PATH)


@router.post("/scan_projects")
def scan_projects(request: ScanProjectRequest, background_tasks: BackgroundTasks,
                  _admin: None = Depends(require_admin)):
    """Inicia a varredura de um projeto local em background e retorna o task_id para polling."""
    # Sprint 41.C — dedup por projeto. brokers#15: pelo `kind` da PRÓPRIA
    # varredura; o antigo `require_idempotent(target_field="project")` casava o
    # nome como substring no `message` de QUALQUER task e devolvia, p.ex., o
    # pipeline Reversa ('Reversa: ...') para a varredura do projeto 'Reversa'.
    kind = f"scan_projects:{request.project}"
    existente = find_active_task_by_kind(kind)
    if existente:
        return {
            "task_id": existente, "dedup": True,
            "message": (f"Já existe uma varredura em andamento para o projeto "
                        f"'{request.project}'. Acompanhe via /api/status/{existente}."),
        }

    # Import tardio para evitar import circular com app.py
    from backend.app import scan_projects_runner

    # Segurança (path traversal): valida o nome do projeto contra a allowlist de
    # projetos reais em PROJECTS_PATH. Sem isto, valores como '..\\..\\Users' ou
    # 'C:\\Users\\...\\.ssh' escapam a raiz (os.path.join no Windows segue drive
    # absoluto / '..') e o scanner lê arquivos arbitrários do disco. Aceita o
    # valor especial "todos" já tratado pelo runner.
    if request.project.lower() != "todos" and request.project not in list_local_projects(PROJECTS_PATH):
        raise HTTPException(status_code=400, detail="Projeto inválido ou inexistente.")

    task_id = str(uuid.uuid4())
    active_tasks[task_id] = {
        "status": "pending", "progress": 0,
        "message": f"Varredura em fila ({request.project})...", "result": None, "error": None,
        "kind": kind,  # Sprint 41.C
    }
    background_tasks.add_task(scan_projects_runner, task_id, request.project)
    return {"task_id": task_id, "dedup": False}
