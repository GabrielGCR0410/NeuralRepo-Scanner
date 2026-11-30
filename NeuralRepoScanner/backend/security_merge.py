# SPDX-License-Identifier: Apache-2.0
# Camada de segurança determinística — política de merge fail-closed.
"""Mescla achados determinísticos no veredito de segurança do LLM (fail-closed).

A camada determinística (:mod:`backend.security_rules`) produz uma lista de
achados. Aqui aplicamos a política sobre o dict ``data`` retornado pelo LLM:

POLÍTICA (só ENDURECE, nunca afrouxa):
  - Achado HIGH/CRITICAL determinístico força ``seguro="Não"`` (sobrepõe "Sim").
  - Nível de risco final = max(rank do LLM, rank do pior achado).
  - HIGH garante no mínimo "Alto"; CRITICAL garante "Crítico".
  - MEDIUM/LOW NÃO sobrepõem ``seguro`` (só podem elevar o nível, nunca rebaixar
    o veredito de segurança).
  - Nunca eleva o veredito do LLM para "mais seguro": só aumenta rank, só muda
    ``seguro`` de "Sim"→"Não".

Os achados são antepostos em ``observacoes_seguranca`` (preservando o texto do
LLM) com um marcador idempotente. Reanálises não duplicam o bloco.

100% PT-BR, puro: sem rede, sem LLM.
"""
from __future__ import annotations

from backend.security_taxonomy import Severity, severidade_de_rank

# Marcador idempotente — se já estiver presente, não reinjetamos o bloco.
_MARCADOR = "[Auditoria determinística]"

# Mapeamento rótulo -> rank (espelha a escala do frontend/persistência).
# Inclui aliases em INGLÊS: modelos (sobretudo 3B) frequentemente ignoram o
# idioma do prompt e devolvem nivel_risco="High"/"Critical". Sem estes aliases,
# o rótulo do LLM virava rank 0 e um achado MEDIUM REBAIXAVA "Critical"->"Médio".
_ROTULO_PARA_RANK: dict[str, int] = {
    "baixo": 1,
    "médio": 2,
    "medio": 2,
    "alto": 3,
    "crítico": 4,
    "critico": 4,
    # aliases em inglês
    "low": 1,
    "medium": 2,
    "moderate": 2,
    "high": 3,
    "critical": 4,
}

# Mapeamento rank -> rótulo PT-BR canônico (com acento, igual ao usado no LLM).
_RANK_PARA_ROTULO: dict[int, str] = {
    0: "Baixo",
    1: "Baixo",
    2: "Médio",
    3: "Alto",
    4: "Crítico",
}

# Severidade do achado -> rank.
_SEVERIDADE_PARA_RANK: dict[str, int] = {
    "INFO": 0,
    "LOW": 1,
    "MEDIUM": 2,
    "HIGH": 3,
    "CRITICAL": 4,
}


def _rank_do_rotulo(rotulo: str | None) -> int:
    """Converte rótulo de risco do LLM em rank numérico (0 se ausente/inválido)."""
    if not rotulo or not isinstance(rotulo, str):
        return 0
    return _ROTULO_PARA_RANK.get(rotulo.strip().lower(), 0)


def _rank_dos_findings(findings: list[dict]) -> int:
    """Rank do PIOR achado determinístico (0 se lista vazia)."""
    pior = 0
    for f in findings or []:
        sev = str(f.get("severidade", "INFO")).upper()
        pior = max(pior, _SEVERIDADE_PARA_RANK.get(sev, 0))
    return pior


def _formatar_bloco(findings: list[dict]) -> str:
    """Monta o bloco PT-BR de achados para anteposição em observacoes_seguranca."""
    linhas = [f"{_MARCADOR} {len(findings)} achado(s) determinístico(s):"]
    for f in findings:
        cat = f.get("categoria", "?")
        sev = f.get("severidade", "?")
        desc = f.get("descricao", "")
        ev = f.get("evidencia", "")
        linhas.append(f"- [{sev}/{cat}] {desc} (evidência: {ev})")
    return "\n".join(linhas)


def merge_security_findings(data: dict, findings: list[dict]) -> dict:
    """Mescla ``findings`` determinísticos em ``data`` aplicando fail-closed.

    Args:
        data: dict de análise do LLM (contém ``seguro``, ``nivel_risco``,
              ``observacoes_seguranca``). Mutado in-place e também retornado.
        findings: lista de achados de :mod:`backend.security_rules`.

    Returns:
        O mesmo ``data``, endurecido conforme a política. Se ``data`` não for
        dict, devolve-o inalterado (no-op defensivo).
    """
    if not isinstance(data, dict):
        return data

    findings = findings or []
    rank_det = _rank_dos_findings(findings)
    pior_sev = severidade_de_rank(rank_det).value if findings else None

    # Telemetria (compat com o badge opcional do frontend) + chave canônica
    # `deterministic_security` (contrato pedido pela camada). Sempre anexadas,
    # mesmo sem achados, para o consumidor saber que a varredura rodou.
    data["cisco_findings"] = findings
    data["cisco_max_severity"] = pior_sev
    data["deterministic_security"] = {
        "findings": findings,
        "max_severity": pior_sev,
        "total": len(findings),
        "fail_closed": rank_det >= _SEVERIDADE_PARA_RANK["HIGH"],
    }

    if not findings:
        # Sem achados: no-op no veredito (não afrouxa nada).
        return data

    rotulo_llm = data.get("nivel_risco")
    rank_llm = _rank_do_rotulo(rotulo_llm)
    # Rótulo não-vazio mas não-mapeado (ex.: "Severe"): não sabemos ranqueá-lo,
    # então não podemos rebaixá-lo para um rótulo canônico potencialmente menor.
    rotulo_desconhecido = bool(rotulo_llm) and rank_llm == 0
    rank_final = max(rank_llm, rank_det)

    tem_high_ou_critical = rank_det >= _SEVERIDADE_PARA_RANK["HIGH"]
    if tem_high_ou_critical:
        # Fail-closed: rebaixa o veredito de segurança e garante >= Alto.
        data["seguro"] = "Não"
        rank_final = max(rank_final, 3)
        if rank_det >= _SEVERIDADE_PARA_RANK["CRITICAL"]:
            rank_final = max(rank_final, 4)

    # Escreve o nível só se SUBIR; nunca rebaixa o que o LLM disse. Um rótulo
    # desconhecido não-vazio só é sobrescrito quando um achado HIGH/CRITICAL
    # EXIGE escalonamento (evita trocar p.ex. "Severe" por um "Médio" menor).
    if not rotulo_llm:
        escrever_nivel = rank_final > 0
    elif rotulo_desconhecido:
        escrever_nivel = tem_high_ou_critical
    else:
        escrever_nivel = rank_final > rank_llm
    if escrever_nivel:
        data["nivel_risco"] = _RANK_PARA_ROTULO[rank_final]

    # Antepõe o bloco de achados — idempotente (não duplica em reanálise).
    obs_atual = data.get("observacoes_seguranca") or ""
    if _MARCADOR not in obs_atual:
        bloco = _formatar_bloco(findings)
        data["observacoes_seguranca"] = (bloco + "\n\n" + obs_atual).strip() if obs_atual else bloco

    return data


def construir_data_fail_closed(findings: list[dict], identificador: str = "") -> dict | None:
    """Constrói um ``data`` mínimo a partir SÓ dos achados (caminho de erro do LLM).

    Usado quando o LLM falhou mas há achados HIGH/CRITICAL determinísticos —
    garante que um alvo perigoso nunca passe por falha de inferência.

    Returns:
        dict de análise mínimo se houver achado HIGH/CRITICAL; senão None
        (sem achado relevante, deixamos o fluxo de erro original seguir).
    """
    rank_det = _rank_dos_findings(findings)
    if rank_det < _SEVERIDADE_PARA_RANK["HIGH"]:
        return None
    data = {
        "repositorio": identificador,
        "seguro": "Não",
        "nivel_risco": _RANK_PARA_ROTULO[rank_det],
        "observacoes_seguranca": "",
    }
    return merge_security_findings(data, findings)
