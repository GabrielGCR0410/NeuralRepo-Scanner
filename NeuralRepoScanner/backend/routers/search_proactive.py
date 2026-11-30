"""Router: busca proativa e processamento de roadmaps/radares (Sprint 23, Onda 7).

Endpoints:
- POST /api/proactive_search — descoberta agentic via LLM + GitHub
- POST /api/directed_search — busca focada em projeto específico
- POST /api/process_roadmaps — varredura e processamento de Roadmap_de_Necessidades.md
- POST /api/push_suggestions — motor de sugestões proativas baseado no DNA
- POST /api/translate_responses — traduz nomes/descrições gravados nos Radares para pt-BR

Os runners ficam neste módulo porque são pequenos e não compartilham state
com nada além de `active_tasks`.
"""
from __future__ import annotations

import logging
import uuid

from fastapi import APIRouter, BackgroundTasks, Depends
from pydantic import BaseModel

from backend.config import PROJECTS_PATH
from backend.local_context import read_local_context
from backend.roadmap_broker import scan_and_process_roadmaps
from backend.search_agent import directed_search, discover_new_resources
from backend.services.auth import require_admin  # gate de efeito pesado
from backend.services.idempotent import require_idempotent  # Sprint 41.C
from backend.state import active_tasks, find_active_task_by_kind
from backend.suggestion_engine import generate_proactive_suggestions
from backend.translate_broker import translate_existing_responses

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["search-proactive"])


# ---------------------------------------------------------------------
# Request schemas
# ---------------------------------------------------------------------

class ProactiveSearchRequest(BaseModel):
    language: str = ""
    min_stars: int = 0
    tema: str = ""


class DirectedSearchRequest(BaseModel):
    descricao: str
    projeto: str = ""
    language: str = ""
    min_stars: int = 0


# ---------------------------------------------------------------------
# Runners (background)
# ---------------------------------------------------------------------

def _concluir_task_de_broker(task_id: str, results, mensagem_ok: str) -> None:
    """Encerra a task de um broker (roadmap/radar/translate) conforme o retorno.

    brokers#24: os brokers devolvem `{'error': ...}` (ex.: PROJECTS_PATH
    inexistente/D: desmontado) ou `{'message': ...}` (nenhum arquivo) em vez de
    levantar. Antes a task ficava 'completed' com error=None e a UI mostrava
    'RESPONDIDOS: nenhum'; agora o erro vira status 'error' (o frontend exibe
    `error`) e a mensagem do broker vira a mensagem da task.
    """
    if isinstance(results, dict) and results.get("error"):
        active_tasks[task_id].update({"status": "error", "error": str(results["error"]), "result": results})
        return
    mensagem = results.get("message") if isinstance(results, dict) else None
    active_tasks[task_id].update({
        "status": "completed", "progress": 100,
        "message": mensagem or mensagem_ok,
        "result": results,
    })


def proactive_task_runner(task_id: str, language: str = "", min_stars: int = 0, tema: str = ""):
    """Executa a descoberta proativa de repositórios em background."""
    from backend.state import current_task_id
    current_task_id.set(task_id)  # Sprint 29: telemetria LLM por task
    active_tasks[task_id] = {
        "status": "running", "progress": 10,
        "message": "Lendo ambiente local...", "result": None, "error": None,
        "kind": "proactive_search",  # preserva o marcador de dedup (Sprint 41.C)
    }
    try:
        local_context = read_local_context(base_path=PROJECTS_PATH)
        active_tasks[task_id].update({
            "progress": 40,
            "message": "Gerando queries com Ollama e buscando no GitHub...",
        })
        suggestions = discover_new_resources(
            local_context,
            language=language or None,
            min_stars=min_stars,
            tema=tema or None,
        )
        active_tasks[task_id].update({
            "status": "completed", "progress": 100,
            "message": "Busca finalizada!",
            "result": {"success": True, "suggestions": suggestions},
        })
    except Exception as e:
        active_tasks[task_id].update({"status": "error", "error": f"Erro na busca proativa: {str(e)}"})


def directed_search_runner(task_id: str, descricao: str, projeto: str, language: str, min_stars: int):
    """Busca repositórios que complementam um projeto específico em background."""
    try:
        active_tasks[task_id].update({"progress": 10, "message": "Lendo contexto do projeto..."})
        full_context = read_local_context(base_path=PROJECTS_PATH)

        project_context = full_context
        if projeto and projeto.lower() not in ("", "todos"):
            lines = full_context.splitlines()
            in_project, relevant = False, []
            for line in lines:
                if projeto.lower() in line.lower():
                    in_project = True
                if in_project:
                    relevant.append(line)
                    if len(relevant) > 50:
                        break
            if relevant:
                project_context = "\n".join(relevant)

        active_tasks[task_id].update({"progress": 30, "message": "Gerando queries direcionadas com IA..."})
        suggestions = directed_search(descricao, projeto or "geral", project_context, language, min_stars)

        active_tasks[task_id].update({
            "status": "completed", "progress": 100,
            "message": f"{len(suggestions)} repositorio(s) encontrado(s).",
            "result": {"suggestions": suggestions},
        })
    except Exception as e:
        active_tasks[task_id].update({"status": "error", "error": str(e)})


def roadmap_task_runner(task_id: str):
    """Executa a varredura e processamento de roadmaps em background."""
    from backend.state import current_task_id
    current_task_id.set(task_id)
    active_tasks[task_id] = {
        "status": "running", "progress": 0,
        "message": "Iniciando varredura de roadmaps...",
        "result": None, "error": None,
        "kind": "process_roadmaps",  # preserva o marcador de dedup (Sprint 41.C)
    }
    try:
        def update_progress(prog, msg):
            active_tasks[task_id].update({"progress": prog, "message": msg})

        results = scan_and_process_roadmaps(task_id, progress_callback=update_progress)
        _concluir_task_de_broker(task_id, results, "Processamento de roadmaps concluído!")
    except Exception as e:
        active_tasks[task_id].update({"status": "error", "error": str(e)})


def radar_task_runner(task_id: str):
    """Executa a varredura e processamento dos Radares em background."""  # D-8
    from backend.state import current_task_id
    current_task_id.set(task_id)  # D-8: telemetria LLM por task
    active_tasks[task_id] = {
        "status": "running", "progress": 0,
        "message": "Iniciando varredura de Radares...",
        "result": None, "error": None,
        "kind": "process_radars",  # D-8
        "runner_kind": "process_radars",  # D-8
    }
    try:
        def update_progress(prog, msg):
            active_tasks[task_id].update({"progress": prog, "message": msg})

        # D-8: import tardio do broker — mesmo estilo do roadmap_task_runner.
        # scan_and_process_radars(_task_id=None, progress_callback=None) em
        # backend/radar_broker.py:11 chama progress_callback(prog, msg).
        from backend import radar_broker  # D-8
        results = radar_broker.scan_and_process_radars(
            task_id, progress_callback=update_progress
        )  # D-8
        _concluir_task_de_broker(task_id, results, "Processamento de Radares concluído!")
    except Exception as e:
        active_tasks[task_id].update({"status": "error", "error": str(e)})


def push_suggestions_task_runner(task_id: str):
    """Executa o motor de sugestões proativas em background."""
    from backend.state import current_task_id
    current_task_id.set(task_id)
    active_tasks[task_id] = {
        "status": "running", "progress": 0,
        "message": "Iniciando motor de sugestoes proativas...",
        "result": None, "error": None,
        "kind": "push_suggestions",  # preserva o marcador de dedup (Sprint 41.C)
    }
    try:
        generate_proactive_suggestions(task_id, active_tasks)
    except Exception as e:
        active_tasks[task_id].update({"status": "error", "error": str(e)})


def translate_task_runner(task_id: str):
    """Traduz para pt-BR os campos Nome e Descricao gravados nos Roadmap/Radar."""
    from backend.state import current_task_id
    current_task_id.set(task_id)
    active_tasks[task_id] = {
        "status": "running", "progress": 0,
        "message": "Iniciando traducao para pt-BR...",
        "result": None, "error": None,
    }
    try:
        def update_progress(prog, msg):
            active_tasks[task_id].update({"progress": prog, "message": msg})
        results = translate_existing_responses(task_id, progress_callback=update_progress)
        _concluir_task_de_broker(task_id, results, "Traducao para pt-BR concluida!")
    except Exception as e:
        active_tasks[task_id].update({"status": "error", "error": str(e)})


# ---------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------

@router.post("/proactive_search")
@require_idempotent(runner_kind="proactive_search")  # Sprint 41.C
def proactive_search(request: ProactiveSearchRequest, background_tasks: BackgroundTasks,
                     _admin: None = Depends(require_admin)):
    """Inicia a descoberta proativa de repositórios em background."""
    task_id = str(uuid.uuid4())
    active_tasks[task_id] = {
        "status": "pending", "progress": 0,
        "message": "Agente de busca agendado...", "result": None, "error": None,
        "kind": "proactive_search",  # Sprint 41.C
    }
    background_tasks.add_task(
        proactive_task_runner, task_id, request.language, request.min_stars, request.tema,
    )
    return {"task_id": task_id, "dedup": False}


@router.post("/directed_search")
def directed_search_endpoint(request: DirectedSearchRequest, background_tasks: BackgroundTasks,
                             _admin: None = Depends(require_admin)):
    """Inicia busca direcionada de repositórios que complementam um projeto específico."""
    # Sprint 41.C — dedup por projeto. brokers#15: pelo `kind` da PRÓPRIA
    # operação; o antigo `require_idempotent(target_field="projeto")` procurava
    # o nome do projeto como substring no `message` de QUALQUER task — nunca
    # achava a própria busca (as mensagens não citam o projeto) e devolvia uma
    # task alheia que citasse o nome (ex.: o pipeline Reversa x projeto 'Reversa').
    kind = f"directed_search:{request.projeto}"
    existente = find_active_task_by_kind(kind)
    if existente:
        return {
            "task_id": existente, "dedup": True,
            "message": (f"Já existe uma busca direcionada em andamento para o projeto "
                        f"'{request.projeto}'. Acompanhe via /api/status/{existente}."),
        }
    task_id = str(uuid.uuid4())
    active_tasks[task_id] = {
        "status": "running", "progress": 0,
        "message": "Iniciando busca direcionada...", "result": None, "error": None,
        "kind": kind,  # Sprint 41.C
    }
    background_tasks.add_task(
        directed_search_runner, task_id, request.descricao,
        request.projeto, request.language, request.min_stars,
    )
    return {"task_id": task_id, "dedup": False}


@router.post("/process_roadmaps")
@require_idempotent(runner_kind="process_roadmaps")  # Sprint 41.C
def process_roadmaps(background_tasks: BackgroundTasks,
                     _admin: None = Depends(require_admin)):
    """Inicia o processamento manual de roadmaps."""
    task_id = str(uuid.uuid4())
    active_tasks[task_id] = {
        "status": "pending", "progress": 0,
        "message": "Roadmaps em fila...", "result": None, "error": None,
        "kind": "process_roadmaps",  # Sprint 41.C
    }
    background_tasks.add_task(roadmap_task_runner, task_id)
    return {"task_id": task_id, "dedup": False}


@router.post("/process_radars")
@require_idempotent(runner_kind="process_radars")  # D-8
def process_radars(background_tasks: BackgroundTasks,
                   _admin: None = Depends(require_admin)):
    """Inicia o processamento manual dos Radares de reaproveitamento."""  # D-8
    task_id = str(uuid.uuid4())  # D-8
    active_tasks[task_id] = {
        "status": "pending", "progress": 0,
        "message": "Radares em fila...", "result": None, "error": None,
        "kind": "process_radars",  # D-8
        "runner_kind": "process_radars",  # D-8
    }
    background_tasks.add_task(radar_task_runner, task_id)  # D-8
    return {"task_id": task_id, "dedup": False}


@router.post("/push_suggestions")
@require_idempotent(runner_kind="push_suggestions")  # Sprint 41.C
def push_suggestions_endpoint(background_tasks: BackgroundTasks,
                              _admin: None = Depends(require_admin)):
    """Inicia a análise proativa de portfolio para sugestões."""
    task_id = str(uuid.uuid4())
    active_tasks[task_id] = {
        "status": "pending", "progress": 0,
        "message": "Sugestoes em fila...", "result": None, "error": None,
        "kind": "push_suggestions",  # Sprint 41.C
    }
    background_tasks.add_task(push_suggestions_task_runner, task_id)
    return {"task_id": task_id, "dedup": False}


@router.post("/translate_responses")
def translate_responses_endpoint(background_tasks: BackgroundTasks,
                                 _admin: None = Depends(require_admin)):
    """Traduz para pt-BR os nomes e descrições existentes nos arquivos Roadmap e Radar."""
    task_id = str(uuid.uuid4())
    background_tasks.add_task(translate_task_runner, task_id)
    return {"task_id": task_id}
