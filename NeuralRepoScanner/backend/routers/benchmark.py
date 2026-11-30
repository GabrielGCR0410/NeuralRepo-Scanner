"""Router: benchmark A/B de ruleset (Sprint 58 — skill-ab-benchmark portado).

`POST /api/benchmark/run` — roda os braços via a camada LLM agnóstica do sistema
(`config.modelo_benchmark()` → Ollama, nunca um provedor de nuvem), mede, faz o
checklist de segurança, devolve JSON + report MD/HTML e persiste.
`background=true` → tarefa de fundo (devolve `task_id`; progresso em
`GET /api/status/{task_id}`). `GET /api/benchmark/history` lista o histórico.
"""
from __future__ import annotations

import logging
import uuid
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Body, Depends, HTTPException

from backend.services import skill_ab_benchmark as bench
from backend.services.auth import require_admin  # gate de efeito pesado (roda LLM)
from backend.state import active_tasks

router = APIRouter(tags=["benchmark"])
logger = logging.getLogger(__name__)

# O template mora em <v1>/skills/... — parents[2] a partir de backend/routers/.
# (Antes parents[1] = backend/, pasta inexistente: o OSError era engolido e o
# relatório HTML nunca aparecia na UI.)
_TEMPLATE_PATH = (Path(__file__).resolve().parents[2] / "skills" / "skill-ab-benchmark"
                  / "report-template.html")


def _rodar_e_renderizar(payload: dict) -> dict:
    """Núcleo compartilhado (sync e background): roda, renderiza MD/HTML, persiste."""
    res = bench.run_benchmark(
        str(payload.get("ruleset") or ""),
        list(payload.get("tasks") or []),
        role=str(payload.get("role") or "software"),
        n=int(payload.get("n") or 1),
        tipo=str(payload.get("tipo") or "codigo"),
        com_seguranca=bool(payload.get("com_seguranca", True)),
    )
    if res.get("status") == "ok":
        res["report_md"] = bench.render_report_md(res)
        try:
            tpl = _TEMPLATE_PATH.read_text(encoding="utf-8")
            res["report_html"] = bench.render_html(
                res, tpl, ruleset_nome=str(payload.get("ruleset_nome") or "ruleset"),
                repo=str(payload.get("repo") or "local"), data=str(payload.get("data") or ""))
        except OSError as e:
            logger.warning(f"benchmark: template HTML indisponível ({_TEMPLATE_PATH}): {e}")
        bench.registrar_benchmark({
            "ruleset": payload.get("ruleset_nome") or "", "tipo": res.get("tipo"),
            "gate": res.get("gate"), "n": res.get("n"), "modelo": res.get("modelo"),
            "media_delta": res.get("media_delta"), "date": payload.get("data") or "",
        })
    return res


def _benchmark_runner(task_id: str, payload: dict) -> None:
    try:
        active_tasks[task_id].update({"status": "running", "progress": 10, "message": "rodando benchmark..."})
        res = _rodar_e_renderizar(payload)
        active_tasks[task_id].update({"status": "completed", "progress": 100, "result": res,
                                      "message": "benchmark concluído"})
    except Exception as e:  # noqa: BLE001 — runner nunca derruba o servidor
        active_tasks[task_id].update({"status": "error", "error": str(e), "message": "falha no benchmark"})


_N_MAX = 10  # repetições por braço; a UI oferece 1..4


def _validar_payload(payload: dict) -> None:
    """Valida o body cru ANTES de gerar qualquer coisa (sync ou background).

    Antes `int(payload.get('n') or 1)` rodava sem validação: n="abc" dava 500 "Erro
    interno" (no background, uma task que só falhava depois) e n=100000 enfileirava
    centenas de milhares de gerações sequenciais (achado llm-providers#15). Agora:
    `n` inteiro de 1 a `_N_MAX` (ausente → 1) e `tasks` lista — senão 422, com
    uma mensagem fixa que não repete o valor recebido."""
    n = payload.get("n")
    if n is not None and n != "":
        try:
            if isinstance(n, (bool, list, dict)):
                raise TypeError(type(n).__name__)
            valor = int(n)
            if isinstance(n, float) and valor != n:
                raise ValueError(n)
        except (TypeError, ValueError, OverflowError):
            valor = None
        if valor is None or not 1 <= valor <= _N_MAX:
            raise HTTPException(status_code=422, detail=(
                f"n inválido: informe um inteiro de repetições entre 1 e {_N_MAX}."))
        payload["n"] = valor
    tasks = payload.get("tasks")
    if tasks is not None and not isinstance(tasks, list):
        raise HTTPException(status_code=422, detail=(
            "tasks inválido: informe uma lista de tarefas [{nome, spec, armadilha?}]."))


@router.post("/api/benchmark/run")
def benchmark_run(payload: dict = Body(default={}), background_tasks: BackgroundTasks = None,
                  _admin: None = Depends(require_admin)) -> dict:
    """Body: {ruleset, tasks:[{nome,spec,armadilha?}], role?, n?, tipo?, com_seguranca?,
    ruleset_nome?, repo?, data?, background?}. `background=true` → tarefa de fundo.
    `n` (1..10) e `tasks` (lista) inválidos → 422, antes de gerar qualquer coisa."""
    _validar_payload(payload)
    if payload.get("background") and background_tasks is not None:
        task_id = str(uuid.uuid4())
        active_tasks[task_id] = {"status": "pending", "progress": 0, "message": "fila de benchmark",
                                 "result": None, "error": None, "kind": "benchmark"}
        background_tasks.add_task(_benchmark_runner, task_id, dict(payload))
        return {"task_id": task_id, "background": True}
    return _rodar_e_renderizar(payload)


@router.get("/api/benchmark/history")
def benchmark_history() -> dict:
    """Histórico de benchmarks rodados (evaluations.json)."""
    h = bench.ler_historico()
    return {"status": "ok", "total": len(h), "historico": h}
