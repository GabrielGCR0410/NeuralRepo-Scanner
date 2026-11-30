"""Roteamento de modelo POR AGENTE (Sprint 48).

Antes desta Sprint, todos os ~17 agentes da Engenharia Reversa usavam a mesma
cadeia `MODELO_REVERSA`. Como `deepseek-r1:32b` é um modelo de raciocínio denso,
ele fazia TODO agente "pensar" antes de responder, empurrando a reversa para
55-60 min. A maioria dos agentes (extração/mapeamento) não precisa disso.

Este módulo roteia cada FASE para um modelo do tamanho da sua necessidade, em
quatro camadas (tiers):

  - FAST       (mecânicos: inventário, descrição, cross-ref, timeline)
  - SYNTHESIS  (síntese: regras de negócio, C4/ERD, Blueprint) — = MODELO_REVERSA
  - REVIEW     (revisão crítica / reconstrução / ameaças — raciocínio rende aqui)
  - VISION     (telas — modelo multimodal; visão real é follow-up)

REGRA DE OURO (regressão zero): se o env do tier NÃO estiver setado, ele cai para
`MODELO_REVERSA`. Sem configurar nada, o comportamento é byte-idêntico ao de
antes — o usuário OPTA pela aceleração setando os tiers no `.env`.

Mecânica de aplicação: cada tier é resolvido por NOME de fase em
`modelo_para_agente`. O override é propagado aos agentes via a contextvar
`_modelo_fase_atual`: o orquestrador a seta antes de cada fase
(`_executar_fase_core`) e os shims `_call_ollama`/`_call_ollama_text` de
`backend/agents/_helpers.py` a consultam — assim NENHUM dos 15 arquivos de agente
precisa mudar. contextvar é por-thread, então funciona também nas fases paralelas.

Determinismo/testabilidade: env e `config.MODELO_REVERSA` são lidos em tempo de
CHAMADA (lazy), não congelados no import — o monkeypatch dos testes pega.
"""
from __future__ import annotations

import contextvars
import os

# Override do modelo da fase atual. None = sem override (usa o `model=` que o
# agente passou). Setada/limpa pelo orquestrador em torno de cada fase.
_modelo_fase_atual: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "_modelo_fase_atual", default=None
)


def _base_reversa() -> str:
    """MODELO_REVERSA atual, lido em runtime (monkeypatch-friendly)."""
    import backend.config as cfg
    return cfg.MODELO_REVERSA


def _tier(env_name: str) -> str:
    """Resolve um tier: o env, se não-vazio; senão cai para MODELO_REVERSA.

    Chama `_base_reversa()` PRIMEIRO (que importa `backend.config` e, com ele,
    dispara o `load_dotenv`): assim o `.env` está garantidamente carregado ANTES
    de lermos `os.getenv(env_name)`. Sem essa ordem, num processo onde
    `backend.config` ainda não foi importado, a 1ª leitura do tier devolveria
    `None` (o `.env` não teria sido carregado) e o agente cairia em SYNTHESIS por
    engano — dependência de ORDEM de import. No servidor real o config já está
    carregado, mas esta ordem deixa o router robusto isolado (scripts/cold import).
    """
    base = _base_reversa()  # garante .env carregado (load_dotenv via import config)
    val = os.getenv(env_name, "").strip()
    return val if val else base


def modelo_fast() -> str:
    return _tier("MODELO_REVERSA_FAST")


def modelo_synthesis() -> str:
    # SYNTHESIS É a própria MODELO_REVERSA (sem env extra) — é o default/baseline.
    return _base_reversa()


def modelo_review() -> str:
    return _tier("MODELO_REVERSA_REVIEW")


def modelo_verify() -> str:
    """Sprint 57: tier do Verifier (checador adversarial claim×código).

    O Verifier deve ser um olhar INDEPENDENTE sobre o que o gerador (qwen-coder)
    produziu — modelo de FAMÍLIA DIFERENTE quebra o ponto cego (erros correlatos).
    Sem `MODELO_REVERSA_VERIFY` setado, cai para o tier REVIEW (e este, p/
    MODELO_REVERSA) → regressão zero. `modelo_review()` é chamado primeiro para
    garantir o `.env` carregado antes de ler o env do VERIFY (mesma robustez de
    ordem-de-import de `_tier`)."""
    review = modelo_review()
    val = os.getenv("MODELO_REVERSA_VERIFY", "").strip()
    return val if val else review


def modelo_extract() -> str:
    """Sprint 56: tier de EXTRAÇÃO de contexto pesado (Archaeologist Call A).

    O Archaeologist envia o MAIOR prompt da reversa (~20k tokens de código). Em
    hosts lentos (ex.: host remoto sem VRAM para o 32B → eval a ~11 tok/s), esse
    prompt estoura o timeout por-stall e a extração de domínio falha por completo.
    Roteá-lo a um modelo MENOR/mais rápido (ex.: qwen2.5-coder:7b, ~80s no mesmo
    prompt) faz a extração COMPLETAR — entidades/regras/ADRs de fato saem — enquanto
    os demais agentes seguem no MODELO_REVERSA (qualidade). Sem o env setado, cai
    para MODELO_REVERSA (regressão zero: idêntico ao pré-Sprint 56)."""
    return _tier("MODELO_REVERSA_EXTRACT")


def modelo_vision() -> str:
    return _tier("MODELO_REVERSA_VISION")


# Mapa NOME-DA-FASE -> resolvedor de tier. Os nomes são exatamente os que o
# orquestrador passa em `_executar_fase`/`_executar_fases_paralelas`. Fase ausente
# cai em SYNTHESIS (conservador: nunca rebaixa um agente desconhecido ao tier
# rápido). A intenção do mapa só MUDA o resultado quando o tier correspondente é
# setado no .env; caso contrário tudo resolve para MODELO_REVERSA.
_AGENTE_TIER = {
    # FAST — extração/mapeamento mecânico
    "scout": modelo_fast,
    "explorer": modelo_fast,
    "tracer": modelo_fast,
    "chronicler": modelo_fast,
    "design_system": modelo_fast,
    "clarify": modelo_fast,
    # EXTRACT — extração de contexto PESADO (maior prompt da reversa). Tier próprio
    # (Sprint 56) p/ poder usar um modelo rápido em hosts lentos, sem rebaixar os
    # demais. Sem MODELO_REVERSA_EXTRACT setado, == SYNTHESIS (= MODELO_REVERSA).
    "archaeologist": modelo_extract,
    # SYNTHESIS — inferência/síntese (workhorse)
    "detective": modelo_synthesis,
    "extract_soul": modelo_synthesis,
    "architect": modelo_synthesis,
    "writer": modelo_synthesis,
    "privacy_audit": modelo_synthesis,
    "data_master": modelo_synthesis,
    # REVIEW — crítica/raciocínio profundo
    "reviewer": modelo_review,
    "reconstructor": modelo_review,
    "security_audit": modelo_review,
    "verifier": modelo_verify,  # Sprint 57: tier próprio — olhar independente (família diferente)
    # VISION — telas/multimodal
    "visor": modelo_vision,
}


def modelo_para_agente(nome: str) -> str:
    """Cadeia de modelo (CSV `primário,fallbacks`) para a fase `nome`.

    Fase desconhecida -> SYNTHESIS (= MODELO_REVERSA).
    """
    resolvedor = _AGENTE_TIER.get(nome, modelo_synthesis)
    return resolvedor()


def aplicar_override_modelo(kwargs: dict) -> dict:
    """Se a fase atual definiu um override (contextvar), ele VENCE o `model=` que o
    agente passou. Sem override (None) -> kwargs intactos.

    Usada pelos shims `_call_ollama`/`_call_ollama_text` de `_helpers`. Não muta o
    dict recebido (cópia rasa) para não surpreender o chamador.
    """
    override = _modelo_fase_atual.get()
    if override:
        return {**kwargs, "model": override}
    return kwargs
