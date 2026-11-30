"""Router: health checks e diagnóstico (Sprint 22).

Endpoints extraídos de `backend/app.py`:
- GET /api/health/llm
- GET /api/llm/providers
- GET /api/reversa/diagnose

Não compartilha estado mutável com outros routers (todos read-only) — extração segura.
"""
from __future__ import annotations

import logging
import os
import subprocess  # nosec B404 - apenas `git --version` no diagnose, sem shell=True

from fastapi import APIRouter

logger = logging.getLogger(__name__)

router = APIRouter(tags=["diagnose"])

# Espera curta pelo lock do Ollama no quick test do diagnose: se outra chamada LLM
# está gerando, o teste é marcado 'ocupado' em vez de prender o endpoint até ela
# terminar (o lock cobre o plano de failover inteiro).
_DIAG_ESPERA_LOCK_S = 2.0


@router.get("/api/health/llm")
def health_llm():
    """Retorna o status dos hosts de LLM (host remoto primário + host local fallback).

    Expõe a função `get_llm_health()` de `llm_analyzer.py` ao frontend e ao
    monitoramento externo. Sempre responde 200, mesmo quando os dois hosts
    estão offline (o cliente decide o que fazer com `hosts.remoto=false`
    e `hosts.local=false`).
    """
    from backend.llm_analyzer import get_llm_health
    return get_llm_health()


@router.get("/api/llm/providers")
def llm_providers_status():
    """Lista o status de todos os providers LLM disponíveis (Sprint 15).

    Para cada provider: `name`, `configured` (chave preenchida no .env),
    `available` (responde a um ping rápido), `latency_ms`, e a cadeia
    efetiva resolvida via `LLM_PROVIDER_ORDER` / `LLM_PROVIDER_PIN`.
    """
    from concurrent.futures import ThreadPoolExecutor
    from backend.llm_providers import all_providers
    from backend.llm_analyzer import _resolve_provider_chain
    from backend.config import (LLM_LOCAL_ONLY, LLM_PROVIDER_ORDER, LLM_PROVIDER_PIN,
                                QUARANTINE_ALLOWED_PROVIDERS)
    from backend.state import llm_usage_stats

    providers = all_providers()
    names = list(providers.keys())

    # Sprint 32.D: faz health() de TODOS os providers em paralelo. Antes era
    # serial: cada provider podia esperar até `_ping` timeout (5s+), totalizando
    # 25s+ para os 5 providers. Em paralelo cai para o tempo do mais lento.
    def _safe_health(name: str, prov) -> dict:
        try:
            return prov.health()
        except Exception as e:
            return {"name": name, "configured": prov.is_configured(),
                    "available": False, "last_error": str(e)}

    providers_list = []
    with ThreadPoolExecutor(max_workers=max(2, len(names))) as pool:
        futures = {pool.submit(_safe_health, n, providers[n]): n for n in names}
        # Mantém ordem original (não a de conclusão das threads)
        info_by_name: dict = {}
        for fut in futures:
            n = futures[fut]
            info_by_name[n] = fut.result()
        for n in names:
            info = info_by_name[n]
            # Sprint 29: anexa estatísticas de uso desde o boot
            info["usage"] = llm_usage_stats.get(n, {
                "calls": 0, "success": 0, "failed": 0,
                "fallback_triggered": 0, "last_model": "", "last_at": None,
            })
            providers_list.append(info)

    # Sprint 41.E: anexa report de validação de modelos (gerado no boot pelo
    # lifespan async). Se ainda não rodou, retorna stub.
    try:
        from backend import app as _appmod
        models_validation = getattr(_appmod, "_models_validation_report", None)
    except Exception:
        models_validation = None

    return {
        "providers": providers_list,
        "active_chain": _resolve_provider_chain(),
        "order_configured": LLM_PROVIDER_ORDER,
        "pin": LLM_PROVIDER_PIN or None,
        "local_only": LLM_LOCAL_ONLY,
        "allowed_providers": sorted(QUARANTINE_ALLOWED_PROVIDERS),
        "models_validation": models_validation,  # Sprint 41.E
    }


@router.get("/api/llm/cost_stats")
def llm_cost_stats(window_minutes: int = 60) -> dict:
    """Sprint 42.A4 — Telemetria de custo.

    Retorna estatísticas agregadas das chamadas LLM externas (paid providers)
    na janela de tempo solicitada:
    - `cumulative_usd`: custo total na janela
    - `per_request`: min/max/mean/p50/p95/p99/stdev por requisição PAGA
    - `attribution`: custo agregado por provider, modelo e endpoint
    - `anomalies`: chamadas pagas acima de mean + 3*stdev das DEMAIS chamadas pagas

    Provedores locais (Ollama, LM Studio) sempre custam $0 e ficam fora de
    `per_request`/`anomalies` (contam em `total_calls`). `window_minutes` é limitado
    a 10 anos (o valor efetivo volta na resposta).
    """
    from backend.services.cost_telemetry import cost_stats
    return cost_stats(window_minutes=window_minutes)


@router.get("/api/reversa/diagnose")
def reversa_diagnose():
    """Faz diagnostico end-to-end do pipeline Reversa.

    Cobertura: PROJECTS_PATH, sdd_base/workspace_dir/state_base, git instalado,
    todos os VCSs (Sprint 17), Ollama resolvido e hosts respondendo, LLM
    providers configurados (Sprint 15), quick test Ollama (SÓ o provider Ollama —
    nunca a chain, que com OpenRouter na frente respondia o teste no lugar do
    Ollama), sumário de blueprints gerados.
    """
    from backend.config import OLLAMA_REMOTO_URL, OLLAMA_LOCAL_URL, MODELO_ANALISE, PROJECTS_PATH
    from backend.llm_analyzer import _resolve_model_and_host, get_llm_health
    from backend.reversa_orchestrator import get_default_orchestrator

    diag = {"status": "ok", "checks": {}}
    diag["checks"]["projects_path"] = {"value": PROJECTS_PATH, "exists": os.path.exists(PROJECTS_PATH)}
    orch = get_default_orchestrator()
    diag["checks"]["sdd_base"] = {
        "value": str(orch.sdd_base),
        "exists": orch.sdd_base.exists(),
        "writable": os.access(str(orch.sdd_base.parent), os.W_OK),
    }
    diag["checks"]["workspace_dir"] = {"value": str(orch.workspace_dir), "exists": orch.workspace_dir.exists()}
    diag["checks"]["state_base"] = {
        "value": str(orch.state_base),
        "exists": orch.state_base.exists(),
        "checkpoints_count": len(list(orch.state_base.glob("*.json"))) if orch.state_base.exists() else 0,
    }
    git_check = {"installed": False, "version": ""}
    try:
        # Args fixos (git --version), sem input do usuario, sem shell
        r = subprocess.run(["git", "--version"], capture_output=True, text=True, timeout=5)  # nosec B603 B607
        git_check["installed"] = r.returncode == 0
        git_check["version"] = r.stdout.strip()
    except Exception as e:
        git_check["error"] = str(e)
    diag["checks"]["git"] = git_check

    # Sprint 17: status de TODOS os VCSs
    try:
        from backend.vcs import installed_status as _vcs_installed_status
        diag["checks"]["vcs"] = _vcs_installed_status()
    except Exception as e:
        diag["checks"]["vcs"] = {"error": str(e)}

    ollama_check = {}
    try:
        active_model, active_host = _resolve_model_and_host(MODELO_ANALISE)
        ollama_check["resolved_model"] = active_model
        ollama_check["resolved_host"] = active_host
        ollama_check["remoto"] = OLLAMA_REMOTO_URL
        ollama_check["local"] = OLLAMA_LOCAL_URL
        # _resolve_model_and_host SEMPRE devolve algo (fallback: 1º candidato no
        # host local), então o check precisa ver se algum host responde de fato.
        hosts_online = dict(get_llm_health().get("hosts") or {})
        ollama_check["hosts_online"] = hosts_online
        if not any(hosts_online.values()):
            ollama_check["error"] = "nenhum host Ollama respondeu em /api/tags"
    except Exception as e:
        ollama_check["error"] = str(e)
    diag["checks"]["ollama"] = ollama_check

    # Sprint 15: providers
    try:
        from backend.llm_providers import all_providers
        from backend.llm_analyzer import _resolve_provider_chain
        diag["checks"]["llm_providers"] = {
            "active_chain": _resolve_provider_chain(),
            "configured": [n for n, p in all_providers().items() if p.is_configured()],
            "registered": list(all_providers().keys()),
        }
    except Exception as e:
        diag["checks"]["llm_providers"] = {"error": str(e)}

    # Quick test do OLLAMA: fala só com o provider Ollama. Antes passava pela chain
    # (_call_ollama_text sem modelo): com OpenRouter na frente, o teste era
    # respondido (e cobrado) pela nuvem e dava 'ok' com os dois hosts fora.
    quick = {}
    try:
        from backend import llm_analyzer as _la
        from backend.llm_providers import get_provider
        ollama = get_provider("ollama")
        if ollama is None:
            raise RuntimeError("provider 'ollama' fora da allowlist (LLM_ALLOWED_PROVIDERS)")
        lock = _la._provider_locks["ollama"]
        if not lock.acquire(timeout=_DIAG_ESPERA_LOCK_S):
            # Outra chamada LLM está gerando no Ollama: não é falha — o estado dos
            # hosts está no check 'ollama'.
            quick["ok"] = None
            quick["ocupado"] = True
            quick["detalhe"] = "Ollama ocupado por outra chamada LLM; teste rápido não executado."
        else:
            try:
                resp = ollama.call_text("Diga apenas PONG.", num_predict=10)
            finally:
                lock.release()
            texto = resp.get("text") or ""
            quick["resposta"] = texto[:80]
            quick["ok"] = bool(resp.get("success") and texto)
            if quick["ok"]:
                quick["modelo"] = resp.get("model", "")
                quick["host"] = resp.get("host", "")
            else:
                quick["error"] = str(resp.get("error") or "Ollama não respondeu")[:300]
    except Exception as e:
        quick["error"] = str(e)
        quick["ok"] = False
    diag["checks"]["ollama_quick_test"] = quick

    sdd_count = com_conteudo = 0
    if orch.sdd_base.exists():
        for d in orch.sdd_base.iterdir():
            if d.is_dir():
                sdd_count += 1
                arquivos_uteis = [p for p in d.iterdir() if p.is_file() and p.stat().st_size > 200]
                if len(arquivos_uteis) >= 5:
                    com_conteudo += 1
    diag["checks"]["sdd_summary"] = {
        "pastas_total": sdd_count,
        "pastas_com_conteudo": com_conteudo,
        "pastas_vazias_ou_placeholder": sdd_count - com_conteudo,
    }

    falhas = []
    for nome, c in diag["checks"].items():
        if not isinstance(c, dict):
            continue
        if c.get("ok") is False or "error" in c:
            falhas.append(nome)
        if nome == "git" and not c.get("installed"):
            falhas.append(nome)
        if nome in ("projects_path", "sdd_base", "workspace_dir") and not c.get("exists"):
            falhas.append(nome)
    diag["status"] = "ok" if not falhas else "degraded"
    diag["falhas"] = list(set(falhas))
    return diag
