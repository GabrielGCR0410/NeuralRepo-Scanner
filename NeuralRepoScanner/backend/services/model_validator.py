"""Validação de modelos Ollama no boot (Sprint 41.E).

Detecta no startup quando `MODELO_ANALISE`/`MODELO_BUSCA` referenciam modelos
que NÃO existem em nenhum host Ollama configurado. Esse cenário acontecia
silenciosamente: o `_resolve_model_and_host` caía em match parcial via
`split(":")[0]` e usava um modelo qualquer com nome semelhante (ex: pedia
`llama3.2:3b` e usava `llama3.2:latest` que pode ser 1B/8B/qualquer coisa).

Sem este validador, o usuário só percebia o problema MUITO depois — quando
análises ficavam estranhas ou demoravam muito (modelo errado em VRAM).

Uso:
    from backend.services.model_validator import validate_models
    report = validate_models()
    # report = {
    #   "analise": {"requested": [...], "available": [...], "missing": [...], "fallback": "..."},
    #   "busca":   {...},
    #   "all_ok":  True/False,
    # }

Não bloqueia o boot — apenas loga warning + expõe o report via
`/api/llm/providers["models_validation"]`.
"""
from __future__ import annotations

import logging
from typing import Iterable

import requests

from backend import hosts_sem_resposta

logger = logging.getLogger(__name__)


def _list_remote_models(host: str, timeout: tuple[float, float] = (1.0, 3.0)) -> list[str]:
    """Lista modelos de um host Ollama via `/api/tags`. Retorna lista vazia em erro."""
    if not host or hosts_sem_resposta.em_espera(host):
        return []
    inicio = hosts_sem_resposta.relogio()
    try:
        r = requests.get(f"{host}/api/tags", timeout=timeout)
        hosts_sem_resposta.registrar_resposta(host)
        if r.status_code != 200:
            return []
        return [m.get("name", "") for m in r.json().get("models", []) if m.get("name")]
    except Exception as e:
        hosts_sem_resposta.registrar_falha(host, e, hosts_sem_resposta.relogio() - inicio)
        logger.debug(f"_list_remote_models({host}) falhou: {e}")
        return []


def _check_one(label: str, requested_csv: str, all_models: set[str]) -> dict:
    """Para uma variável (MODELO_ANALISE ou MODELO_BUSCA), verifica quais dos
    modelos pedidos existem nos hosts e qual será o fallback efetivo.
    """
    requested = [m.strip() for m in (requested_csv or "").split(",") if m.strip()]
    missing: list[str] = []
    matched: list[str] = []
    fallback_partial: dict[str, str] = {}

    for req in requested:
        if req in all_models:
            matched.append(req)
            continue
        # Etapa 4 (llm-providers#17): nome sem tag é o ':latest' para o Ollama —
        # 'bge-m3' contra 'bge-m3:latest' é o MESMO modelo, não fallback parcial.
        if ":" not in req.rsplit("/", 1)[-1] and f"{req}:latest" in all_models:
            matched.append(f"{req}:latest")
            continue
        # Match parcial (mesmo comportamento do `_resolve_model_and_host`)
        base = req.split(":")[0]
        # Ordenado: determinístico e na ordem em que build_ollama_attempt_plan
        # tenta os matches por família (antes dependia da ordem do set).
        candidates_partial = sorted(m for m in all_models if m.split(":")[0] == base)
        if candidates_partial:
            # Vai usar o primeiro encontrado — registra para o usuário ver
            fallback_partial[req] = candidates_partial[0]
            matched.append(candidates_partial[0])
        else:
            missing.append(req)

    return {
        "label": label,
        "requested": requested,
        "matched": matched,
        "missing": missing,
        "partial_fallback": fallback_partial,  # ex: {"llama3.2:3b": "llama3.2:latest"}
        "ok": len(missing) == 0 and len(fallback_partial) == 0,
    }


def validate_models(
    modelo_analise: str | None = None,
    modelo_busca: str | None = None,
    hosts: Iterable[str] | None = None,
) -> dict:
    """Valida MODELO_ANALISE e MODELO_BUSCA contra os modelos reais nos hosts Ollama.

    Args:
        modelo_analise: CSV de modelos para análise. None → lê de config.
        modelo_busca: CSV de modelos para busca. None → lê de config.
        hosts: lista de URLs Ollama. None → lê de config (host remoto + host local).

    Returns:
        dict com `analise`, `busca`, `hosts_alive` (subset), `all_ok` (bool).
    """
    if modelo_analise is None or modelo_busca is None or hosts is None:
        from backend.config import MODELO_ANALISE, MODELO_BUSCA, OLLAMA_REMOTO_URL, OLLAMA_LOCAL_URL
        if modelo_analise is None:
            modelo_analise = MODELO_ANALISE
        if modelo_busca is None:
            modelo_busca = MODELO_BUSCA
        if hosts is None:
            hosts = [h for h in (OLLAMA_REMOTO_URL, OLLAMA_LOCAL_URL) if h]

    # Coleta união dos modelos disponíveis em qualquer host vivo
    all_models: set[str] = set()
    hosts_alive: list[str] = []
    for host in hosts:
        models = _list_remote_models(host)
        if models:
            hosts_alive.append(host)
            all_models.update(models)

    analise_report = _check_one("MODELO_ANALISE", modelo_analise, all_models)
    busca_report = _check_one("MODELO_BUSCA", modelo_busca, all_models)

    all_ok = analise_report["ok"] and busca_report["ok"]
    return {
        "all_ok": all_ok,
        "hosts_alive": hosts_alive,
        "hosts_total": len(list(hosts)) if not isinstance(hosts, list) else len(hosts),
        "analise": analise_report,
        "busca": busca_report,
    }


def log_validation_warnings(report: dict) -> None:
    """Emite warnings claros no log para cada problema detectado."""
    if not report.get("hosts_alive"):
        logger.warning(
            "[validate_models] NENHUM host Ollama respondeu: sem ele, as análises e a Engenharia "
            "Reversa só funcionam com um provedor de nuvem permitido e configurado. Abra o Ollama "
            "e confira o endereço do host local na aba Conexões."
        )
        return

    for key in ("analise", "busca"):
        sub = report.get(key, {})
        label = sub.get("label", key)
        for missing in sub.get("missing", []):
            logger.warning(
                f"[validate_models] {label}: modelo '{missing}' NAO existe em nenhum "
                f"host Ollama e nao tem match parcial — chamadas vao falhar."
            )
        for req, used in (sub.get("partial_fallback") or {}).items():
            logger.warning(
                f"[validate_models] {label}: modelo '{req}' nao existe exato, "
                f"vai usar fallback '{used}' (cuidado: pode ser tamanho/versao diferente!)"
            )
