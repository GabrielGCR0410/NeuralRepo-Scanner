"""Router: validação dinâmica de repositórios (Sprint 58 — repo-validator portado).

Dois passos (gate humano do SKILL.md):
- `POST /api/validate/plan` — discovery + plano (não executa nada). Pasta local: read-only
  e offline. Alvo do GitHub (owner/repo, URL): CLONA para o cache (rede + disco, só com
  `VALIDATOR_ALLOW_NETWORK`) — por isso esse caso exige `require_admin`, como o run.
- `POST /api/validate/run` — instala+roda em sandbox APÓS aprovação. Gateado por
  `require_admin` + opt-in `VALIDATOR_ALLOW_EXEC`/`VALIDATOR_ALLOW_NETWORK` (default OFF).
  Com `background=true` (Sprint 58.2) roda como tarefa de fundo (devolve `task_id`;
  progresso em `GET /api/status/{task_id}`), em vez de segurar o request.
- `GET /api/validate/history`, `POST /api/validate/cleanup`.
"""
from __future__ import annotations

import uuid
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Body, Depends, Header, HTTPException, Request

from backend.services import repo_validator as rv
from backend.services.auth import require_admin
from backend.state import active_tasks

router = APIRouter(tags=["validate"])


def _executar_e_persistir(repo_dir: str, *, aprovado: bool, timeout: int,
                          repo: str | None, cleanup: bool) -> dict:
    """Núcleo compartilhado (sync e background): executa, gera relatório, persiste."""
    out = rv.executar(repo_dir, aprovado=aprovado, timeout=timeout)
    if out.get("status") == "ok":
        out["report_md"] = rv.render_report_md({**out, "repo": repo or repo_dir})
        rv.registrar_avaliacao({"repo": repo or repo_dir, "verdict": out.get("veredito"),
                                "metrics": out.get("metrics", {})})
    if cleanup:
        out["cleanup"] = rv.limpar(repo_dir)
    return out


def _validate_runner(task_id: str, repo_dir: str, aprovado: bool, timeout: int,
                     repo: str | None, cleanup: bool) -> None:
    try:
        active_tasks[task_id].update({"status": "running", "progress": 10, "message": "validando..."})
        out = _executar_e_persistir(repo_dir, aprovado=aprovado, timeout=timeout, repo=repo, cleanup=cleanup)
        active_tasks[task_id].update({"status": "completed", "progress": 100, "result": out,
                                      "message": "validação concluída"})
    except Exception as e:  # noqa: BLE001 — runner nunca derruba o servidor
        active_tasks[task_id].update({"status": "error", "error": str(e), "message": "falha na validação"})


def _vai_clonar(repo_dir: str) -> bool:
    """Mesma decisão do `planejar()`: não é pasta local e é um alvo do GitHub → clone."""
    if not repo_dir.strip() or Path(repo_dir).is_dir():
        return False
    owner, _repo = rv.normalizar_alvo(repo_dir)
    return bool(owner)


@router.post("/api/validate/plan")
def validate_plan(request: Request, payload: dict = Body(default={}),
                  x_admin_token: str | None = Header(default=None)) -> dict:
    """Discovery + plano de testes (não executa nada — gate humano).

    Com alvo do GitHub o `planejar()` CLONA (rede + escrita no cache): esse caso passa
    por `require_admin` como /run e /cleanup — antes um peer remoto (bind além do
    loopback) fazia o servidor clonar repositórios arbitrários (achado services-misc#26).
    Pasta local segue livre (read-only)."""
    repo_dir = str(payload.get("repo_dir") or "")
    if _vai_clonar(repo_dir):
        require_admin(request, x_admin_token)
    return rv.planejar(repo_dir, resumo=str(payload.get("resumo") or ""))


_TIMEOUT_PADRAO_S = 600
_TIMEOUT_MAX_S = 3600


def _timeout_do_payload(valor) -> int:
    """`timeout` (segundos por etapa) do body: ausente → 600; inteiro de 1 a 3600.

    Antes era `int(payload.get('timeout') or 600)` sem validação: "10m"/[1] davam 500
    "Erro interno" e um negativo passava calado (achado services-misc#24). Agora 422,
    com uma mensagem fixa que não repete o valor recebido."""
    if valor is None or valor == "":
        return _TIMEOUT_PADRAO_S
    try:
        if isinstance(valor, (bool, list, dict)):
            raise TypeError(type(valor).__name__)
        timeout = int(valor)
        if isinstance(valor, float) and timeout != valor:
            raise ValueError(valor)
    except (TypeError, ValueError, OverflowError):
        timeout = None
    if timeout is None or not 1 <= timeout <= _TIMEOUT_MAX_S:
        raise HTTPException(
            status_code=422,
            detail=("timeout inválido: informe um inteiro de segundos "
                    f"entre 1 e {_TIMEOUT_MAX_S} (padrão {_TIMEOUT_PADRAO_S})."))
    return timeout


@router.post("/api/validate/run")
def validate_run(payload: dict = Body(default={}), background_tasks: BackgroundTasks = None,
                 _admin: None = Depends(require_admin)) -> dict:
    """Executa o plano APÓS aprovação humana, em sandbox. `background=true` → tarefa de fundo."""
    repo_dir = str(payload.get("repo_dir") or "")
    aprovado = bool(payload.get("aprovado"))
    timeout = _timeout_do_payload(payload.get("timeout"))
    repo = payload.get("repo")
    cleanup = bool(payload.get("cleanup"))
    if payload.get("background") and background_tasks is not None:
        task_id = str(uuid.uuid4())
        active_tasks[task_id] = {"status": "pending", "progress": 0, "message": "fila de validação",
                                 "result": None, "error": None, "kind": "validate"}
        background_tasks.add_task(_validate_runner, task_id, repo_dir, aprovado, timeout, repo, cleanup)
        return {"task_id": task_id, "background": True}
    return _executar_e_persistir(repo_dir, aprovado=aprovado, timeout=timeout, repo=repo, cleanup=cleanup)


@router.get("/api/validate/history")
def validate_history() -> dict:
    """Histórico de avaliações + tabela comparativa."""
    hist = rv.ler_historico()
    return {"status": "ok", "total": len(hist), "historico": hist, "comparacao_md": rv.comparar_md(hist)}


@router.post("/api/validate/cleanup")
def validate_cleanup(payload: dict = Body(default={}), _admin: None = Depends(require_admin)) -> dict:
    """Remove um repo do cache isolado (containment estrito)."""
    return rv.limpar(str(payload.get("repo_dir") or ""))
