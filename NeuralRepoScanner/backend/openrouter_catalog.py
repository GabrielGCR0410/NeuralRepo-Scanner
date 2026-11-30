"""Catálogo dinâmico de modelos do OpenRouter + câmbio ao vivo.

Motivação (pedido do usuário): o OpenRouter existe justamente para usar VÁRIOS
modelos com UMA chave. Travar num modelo fixo (ex.: google/gemini-2.5-pro)
contraria isso. Aqui, quando o sistema recomenda a nuvem, ele:

  1. Busca os modelos disponíveis AO VIVO em https://openrouter.ai/api/v1/models
     (endpoint público — preços reais por token vêm na resposta).
  2. Calcula o custo de CADA modelo para AQUELA tarefa específica (tokens
     estimados do repositório em questão), filtrando os que não comportam o
     contexto necessário.
  3. Rankeia por QUALIDADE (tabela curada de famílias — o OpenRouter não expõe
     score de qualidade) e devolve o TOP-N do melhor para o "pior", com preço.
  4. Converte para BRL com câmbio buscado AO VIVO (AwesomeAPI), caindo no
     COTACAO_USD_BRL do .env se a rede falhar.

Tudo é cacheado com TTL curto e degrada graciosamente offline. As funções de
busca aceitam dados injetados (`models=`, `usd_brl=`) para os testes não baterem
na rede.

NOTA sobre qualidade: ranquear "maior qualidade" exige julgamento de capacidade
que o catálogo do OpenRouter não fornece numericamente. Por isso usamos um sistema
de DUAS CAMADAS em `quality_score`:

  - CAMADA 1 (primária): `_ARENA_SCORES` — snapshot do ranking POR USO do
    LMArena/Arena (Elo normalizado 0-100), casado por regex no id do modelo.
    Reflete a preferência real medida por votação humana. Opcionalmente pode ser
    atualizado AO VIVO via `fetch_arena_scores` quando `ARENA_RANKING_URL` está
    setado no .env (espelho JSON do leaderboard); em falha de rede, usa o snapshot.
  - CAMADA 2 (fallback): `_QUALITY_TIERS` — curadoria manual por FAMÍLIA de
    modelo (ajustável). Cobre modelos que não aparecem no Arena.

`quality_score(model_id)` tenta a Camada 1 primeiro; se nenhum padrão do Arena
casar, cai na Camada 2; se nada casar, devolve `_QUALITY_DEFAULT` (neutro). Isso
NÃO trava modelos — todos os disponíveis entram no ranking; as camadas só os
ordenam. Preço e disponibilidade continuam sempre ao vivo.
"""
from __future__ import annotations

import logging
import re
import time
from typing import Any, Optional

import requests

logger = logging.getLogger(__name__)

_OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"
# AwesomeAPI: câmbio comercial USD->BRL, gratuito e sem chave (contexto BR).
_FX_URL = "https://economia.awesomeapi.com.br/last/USD-BRL"

# Cache simples com TTL (segundos). Modelos mudam pouco; câmbio nem precisa ser
# ao minuto. TTLs conservadores evitam martelar as APIs.
_MODELS_TTL = 3600.0   # 1h
_FX_TTL = 1800.0       # 30min
_ARENA_TTL = 21600.0   # 6h — leaderboard oscila poucos pontos/dia; TTL longo basta
# Falha no fetch ao vivo: o snapshot de fallback fica cacheado só por este tempo,
# para tentar o espelho de novo (Etapa 4, llm-providers#11 — antes eram as 6 h).
_ARENA_RETRY_S = 300.0
_models_cache: dict[str, Any] = {"data": None, "at": 0.0}
_fx_cache: dict[str, Any] = {"value": None, "source": None, "at": 0.0}
# Camada 1: cache do ranking Arena (lista de pares (regex_compilado, score)).
# "data" guarda o resultado MESCLADO (ao vivo por cima do snapshot) já compilado;
# "ttl" (opcional) sobrepõe _ARENA_TTL para a entrada atual (fallback = curto).
_arena_cache: dict[str, Any] = {"data": None, "at": 0.0, "source": None, "ttl": None}


# ---------------------------------------------------------------------------
# CAMADA 1 — Ranking POR USO (LMArena/Arena). Snapshot embutido.
# ---------------------------------------------------------------------------
# Cada par (regex, score) vem de um SNAPSHOT do LMArena/Arena (categoria texto,
# ~maio/2026), com o Elo bruto normalizado de forma NÃO-linear para 0-100. Ver
# nota de pesquisa: a banda ~1455-1505 Elo foi espalhada (frontier de ponta
# ~97-100; frontier ~88-96; forte ~78-88; workhorses 67-76).
#
# ORDEM IMPORTA: as regras vão da MAIS ESPECÍFICA para a MAIS GENÉRICA e o
# casamento PARA no primeiro match. Sem isso, o catch-all `claude.*opus` (94)
# capturaria antes das versões específicas. Os lookaheads negativos evitam
# vazamento (ex.: `gpt-5` base não casa mini/nano; opus 4 genérico não casa
# 4.5/4.6/4.7). Padrões são tolerantes a versão (ex.: `4[.-]?6` pega 4.6 e 4-6).
# Vários slugs (4.7, 5.5, gemini-3.x, grok-4.20) ainda podem não existir no
# catálogo OpenRouter atual; incluídos para compatibilidade futura.
#
# Etapa 3 (llm-providers#8): as regras de FLAGSHIP versionadas também excluem
# variantes pequenas (`_SEM_VARIANTE_PEQUENA`) — antes gpt-5.4-nano valia 95,
# gpt-4.1-nano = gpt-4.1 e o destilado de 1.5B do R1 valia o R1; e o Claude 3
# Opus (2024) tem regra própria antes do catch-all de Opus (valia 94 > Opus 4).
_SEM_VARIANTE_PEQUENA = r"(?!.*(?:mini|nano|lite|distill))"

_ARENA_SCORES_SNAPSHOT: list[tuple[str, float]] = [
    # --- Anthropic Claude (Opus: específico -> genérico -> catch-all) ---
    (r"claude-3[.-]?opus", 78),              # Claude 3 Opus (2024), não o catch-all
    (r"claude.*opus.*4[.-]?7", 100),
    (r"claude.*opus.*4[.-]?6", 99),
    (r"claude.*opus.*4[.-]?5", 95),
    (r"claude.*opus.*4(?![.-]?[567])", 92),  # Opus 4 base (não 4.5/4.6/4.7)
    (r"claude.*opus", 94),                    # catch-all p/ Opus mais novo
    # --- Google Gemini ---
    (r"gemini-3[.-]?1.*pro", 98),
    (r"gemini-3.*pro", 97),
    (r"gemini-3[.-]?5.*flash", 93),
    (r"gemini-3.*flash", 89),
    (r"gemini-2[.-]?5-pro", 86),
    (r"gemini-2[.-]?5-flash", 78),
    # --- OpenAI GPT ---
    (r"gpt-5[.-]?5" + _SEM_VARIANTE_PEQUENA, 97),
    (r"gpt-5[.-]?4" + _SEM_VARIANTE_PEQUENA, 95),
    (r"gpt-5[.-]?2" + _SEM_VARIANTE_PEQUENA, 92),
    (r"gpt-5[.-]?1" + _SEM_VARIANTE_PEQUENA, 91),
    (r"gpt-5(?!.*(mini|nano|chat-mini))", 90),  # GPT-5 base (não mini/nano)
    (r"gpt-5.*mini", 76),
    (r"gpt-4[.-]?1" + _SEM_VARIANTE_PEQUENA, 72),
    (r"gpt-4o(?!.*mini)", 68),
    # --- xAI Grok ---
    (r"grok-4[.-]?2", 95),
    (r"grok-4[.-]?1", 91),
    (r"grok-4(?![.-]?[12])", 88),  # Grok 4 base (não 4.1/4.2)
    (r"grok-3", 75),
    # --- Qwen ---
    (r"qwen3[.-]?7.*max", 91),
    (r"qwen.*max", 89),
    (r"qwen3.*(coder|235b|next)", 80),
    # --- DeepSeek ---
    (r"deepseek.*v4", 89),
    (r"deepseek.*r1" + _SEM_VARIANTE_PEQUENA, 82),  # destilados (qwen-1.5b...) caem na família
    (r"deepseek.*v3", 79),
    # --- Zhipu GLM ---
    (r"glm-5[.-]?1", 88),
    (r"glm-5(?![.-]?1)", 85),  # GLM-5 base (não 5.1)
    (r"glm-4", 74),
    # --- Moonshot Kimi ---
    (r"kimi-k2[.-]?6", 85),
    (r"kimi-k2", 80),
    # --- Outros frontier ---
    (r"ernie-5", 84),
    (r"mimo.*v2", 83),
    # --- Anthropic Claude (Sonnet / Haiku) ---
    (r"claude.*sonnet.*4[.-]?6", 87),
    (r"claude.*sonnet.*4[.-]?5", 83),
    (r"claude.*sonnet", 81),  # catch-all Sonnet
    (r"claude.*haiku.*4[.-]?5", 74),
    # --- Workhorses amplamente usados ---
    (r"llama.*(4.*maverick|405b)", 70),
    (r"mistral.*large", 67),
]


def _compile_arena(pairs: list[tuple[str, float]]) -> list[tuple[Any, float]]:
    """Compila os regex do Arena uma vez (perf no hot-path do ranking)."""
    compiled: list[tuple[Any, float]] = []
    for pattern, score in pairs:
        try:
            compiled.append((re.compile(pattern), float(score)))
        except (re.error, TypeError, ValueError):
            continue  # padrão inválido (ex.: vindo do live) — ignora, não derruba
    return compiled


# Snapshot já compilado: usado como base e fallback eterno (sempre disponível,
# 100% offline). O cache ao vivo (`_arena_cache`) mescla por cima deste.
_ARENA_SCORES: list[tuple[Any, float]] = _compile_arena(_ARENA_SCORES_SNAPSHOT)


# ---------------------------------------------------------------------------
# CAMADA 2 — Curadoria manual por FAMÍLIA (fallback).
# Ajustável: adicione/edite padrões conforme novos modelos surgem. Casamento por
# regex no id "provider/model". O primeiro padrão que casar define o score.
# Só é consultada quando NENHUM padrão da Camada 1 (Arena) casa.
# ---------------------------------------------------------------------------
_QUALITY_TIERS: list[tuple[str, float]] = [
    # Topo de linha (raciocínio/capacidade máxima). Variantes pequenas (mini/nano/
    # lite/destiladas) NÃO herdam a nota do flagship (Etapa 3, llm-providers#8).
    (r"claude.*opus", 100),
    (r"gpt-5" + _SEM_VARIANTE_PEQUENA, 98),
    (r"o[34](?:-|$|\b)" + _SEM_VARIANTE_PEQUENA, 97),
    (r"gemini-2\.5-pro", 96),
    (r"claude.*(sonnet|4\.5)", 95),
    (r"grok-4", 94),
    (r"deepseek.*r1" + _SEM_VARIANTE_PEQUENA, 92),
    (r"llama.*405b", 90),
    # Alta qualidade / bom custo
    (r"gpt-5-mini", 85),
    (r"(?<![a-z0-9])o[34]-mini", 85),  # o3-mini / o4-mini(-high): nível do gpt-5-mini
    (r"gemini-2\.5-flash", 84),
    (r"qwen.*(max|3.*(coder|235b|72b))", 83),
    (r"claude.*haiku", 82),
    (r"deepseek.*(v3|chat)", 80),
    (r"llama.*70b", 78),
    (r"qwen.*coder.*32b", 77),
    (r"mistral.*large", 76),
    (r"gpt-4o-mini", 75),
    # Intermediários
    (r"qwen.*(32b|14b)", 65),
    (r"gemma.*27b", 64),
    (r"mixtral", 62),
    (r"llama.*(13b|8b)", 55),
    # Pequenos
    (r"(3b|1b|mini|nano|tiny|small)", 40),
]
_QUALITY_DEFAULT = 50.0  # modelo não reconhecido: score neutro (não some, não domina)


# ---------------------------------------------------------------------------
# CAMADA 1 — fetch ao vivo (best-effort) + merge sobre o snapshot
# ---------------------------------------------------------------------------
def _normalize_live_arena(payload: Any) -> list[tuple[str, float]]:
    """Converte o JSON do espelho do leaderboard em pares (regex, score 0-100).

    Espera o shape do espelho api.wulong.dev: {"models": [{"model": str,
    "score": int(Elo), ...}, ...]}. O campo `model` é um slug do Arena (ex.:
    'gemini-3.1-pro-preview'), NÃO o formato provider/model do OpenRouter, então
    geramos um regex tolerante a partir do slug (mesma heurística do snapshot).
    O `score` (Elo bruto) é normalizado para 0-100 com o MAIOR Elo do array ~100.
    Retorna [] se o payload não tiver o shape esperado (chamador usa snapshot).
    """
    if not isinstance(payload, dict):
        return []
    models = payload.get("models")
    if not isinstance(models, list) or not models:
        return []

    # Coleta (slug, elo) válidos
    raw: list[tuple[str, float]] = []
    for item in models:
        if not isinstance(item, dict):
            continue
        slug = str(item.get("model", "")).strip().lower()
        try:
            elo = float(item.get("score", 0) or 0)
        except (TypeError, ValueError):
            continue
        if slug and elo > 0:
            raw.append((slug, elo))
    if not raw:
        return []

    max_elo = max(elo for _, elo in raw)
    if max_elo <= 0:
        return []

    pairs: list[tuple[str, float]] = []
    # Mais específico (slug mais longo) primeiro — o casamento é first-match.
    for slug, elo in sorted(raw, key=lambda par: len(par[0]), reverse=True):
        # Regex tolerante: escapa o slug e torna separadores [.-_ ] flexíveis,
        # casando '3.1', '3-1', '3_1' etc. no id do OpenRouter.
        pattern = re.escape(slug)
        pattern = re.sub(r"\\?[.\-_ ]", r"[.\\-_ ]?", pattern)
        # Etapa 4 (llm-providers#11): o slug casa o id INTEIRO do modelo, não um
        # pedaço dele — sem as âncoras, o 'gpt-5' ao vivo dava a nota do flagship a
        # gpt-5-mini/nano e o 'claude-opus-4' ao opus 4.5/4.7, passando por cima das
        # regras do snapshot. Sufixos ':free'/':thinking' do OpenRouter continuam ok.
        pattern = rf"(?<![a-z0-9]){pattern}(?![\w.-])"
        score = round(elo / max_elo * 100.0, 1)
        pairs.append((pattern, score))
    return pairs


def fetch_arena_scores(
    *,
    force: bool = False,
    url: Optional[str] = None,
    scores: Optional[list] = None,
    timeout: tuple = (3, 8),
) -> list[tuple[Any, float]]:
    """Retorna a tabela da Camada 1 (Arena), MESCLADA: snapshot + ao vivo por cima.

    Comportamento:
      - `scores=` injetado (lista de pares (pattern_str, score) OU dicts no shape
        do espelho): mescla SEM bater na rede. Usado nos testes.
      - `url=` (ou config.ARENA_RANKING_URL): GET best-effort; em sucesso, mescla
        os scores ao vivo POR CIMA do snapshot. Em falha de rede, usa só o snapshot.
      - sem url nem scores: devolve só o snapshot (`_ARENA_SCORES`).

    O resultado é cacheado por `_ARENA_TTL` (~6h; o fallback de uma falha de rede,
    só por `_ARENA_RETRY_S`) e devolvido JÁ COMPILADO. As
    regras ao vivo entram ANTES do snapshot na lista (vencem no first-match), mas
    o snapshot permanece como cauda (cobre o que o live não trouxer).
    """
    now = time.time()

    # Injeção direta (teste): nunca usa rede. POPULA o cache para que a chamada
    # subsequente de quality_score() (que lê via cache) enxergue os scores
    # injetados sem precisar de novo argumento.
    if scores is not None:
        live_pairs = _coerce_scores_arg(scores)
        merged = _compile_arena(live_pairs) + _ARENA_SCORES
        _arena_cache.update({"data": merged, "at": now, "source": "injected", "ttl": None})
        return merged

    ttl = _arena_cache.get("ttl") or _ARENA_TTL
    if not force and _arena_cache["data"] is not None and (now - _arena_cache["at"]) < ttl:
        return _arena_cache["data"]

    # Resolve a URL: argumento explícito > config > vazio.
    if url is None:
        try:
            from backend.config import ARENA_RANKING_URL
            url = ARENA_RANKING_URL
        except Exception:
            url = ""

    # Sem URL: snapshot puro (air-gapped). Cacheia para evitar reprocesso.
    if not url:
        _arena_cache.update({"data": _ARENA_SCORES, "at": now, "source": "snapshot", "ttl": None})
        return _ARENA_SCORES

    # Com URL: tenta ao vivo, best-effort.
    try:
        resp = requests.get(url, timeout=timeout)
        if resp.status_code == 200:
            live_pairs = _normalize_live_arena(resp.json())
            if live_pairs:
                merged = _compile_arena(live_pairs) + _ARENA_SCORES
                _arena_cache.update({"data": merged, "at": now, "source": "live+snapshot",
                                     "ttl": None})
                return merged
            logger.warning("[openrouter_catalog] arena live sem dados úteis; usando snapshot")
        else:
            logger.warning(f"[openrouter_catalog] arena HTTP {resp.status_code}; usando snapshot")
    except Exception as e:
        logger.warning(f"[openrouter_catalog] fetch_arena_scores falhou ({e}); usando snapshot")

    # Falha de rede / payload ruim: snapshot como fallback (cacheado curto p/ retry).
    _arena_cache.update({"data": _ARENA_SCORES, "at": now, "source": "snapshot(fallback)",
                         "ttl": _ARENA_RETRY_S})
    return _ARENA_SCORES


def _coerce_scores_arg(scores: list) -> list[tuple[str, float]]:
    """Normaliza o argumento `scores=` de fetch_arena_scores em pares (regex, score).

    Aceita duas formas, para conforto nos testes:
      - lista de pares/tuplas: [("claude.*opus.*9", 100), ...]
      - lista de dicts no shape do espelho: [{"model": "...", "score": 1500}, ...]
    """
    if not scores:
        return []
    # Heurística: se o primeiro item é dict, trata como payload do espelho.
    if isinstance(scores[0], dict):
        return _normalize_live_arena({"models": scores})
    pairs: list[tuple[str, float]] = []
    for item in scores:
        try:
            pattern, score = item[0], float(item[1])
            pairs.append((str(pattern), score))
        except (TypeError, ValueError, IndexError):
            continue
    return pairs


def quality_score(model_id: str) -> float:
    """Score de qualidade (0-100) em DUAS CAMADAS.

    1) Camada 1 (Arena, ranking por uso): tenta casar o id na tabela do Arena
       (snapshot embutido, opcionalmente atualizado ao vivo via fetch_arena_scores).
    2) Camada 2 (curadoria por família): se nada casou na Camada 1, tenta a tabela
       manual `_QUALITY_TIERS`.
    3) Default: `_QUALITY_DEFAULT` (neutro) se nenhuma camada reconhecer o modelo.

    Assinatura inalterada: o estado do Arena vem do módulo (cache), não de um arg.
    """
    mid = (model_id or "").lower()

    # CAMADA 1 — Arena (já compilado). fetch_arena_scores devolve o snapshot
    # quando ARENA_RANKING_URL está vazio (default air-gapped).
    for rx, score in fetch_arena_scores():
        if rx.search(mid):
            return float(score)

    # CAMADA 2 — curadoria manual por família.
    for pattern, score in _QUALITY_TIERS:
        if re.search(pattern, mid):
            return float(score)

    return _QUALITY_DEFAULT


# ---------------------------------------------------------------------------
# Busca ao vivo: modelos do OpenRouter
# ---------------------------------------------------------------------------
def fetch_models(*, force: bool = False, timeout: tuple = (3, 8)) -> list[dict]:
    """Busca a lista de modelos do OpenRouter (preços reais por token).

    Retorna lista normalizada de dicts:
        {id, name, context_length, price_in (USD/token), price_out (USD/token)}
    Cacheada por _MODELS_TTL. Em falha de rede, devolve o cache antigo (se houver)
    ou lista vazia — o chamador decide o fallback.
    """
    now = time.time()
    if not force and _models_cache["data"] is not None and (now - _models_cache["at"]) < _MODELS_TTL:
        return _models_cache["data"]

    try:
        # /models é público (não exige Authorization), mas mandamos a chave se houver.
        headers = {}
        try:
            from backend.config import OPENROUTER_API_KEY
            if OPENROUTER_API_KEY:
                headers["Authorization"] = f"Bearer {OPENROUTER_API_KEY}"
        except Exception:
            pass  # nosec B110 - chave é opcional para listar /models

        resp = requests.get(_OPENROUTER_MODELS_URL, headers=headers, timeout=timeout)
        if resp.status_code != 200:
            logger.warning(f"[openrouter_catalog] /models HTTP {resp.status_code}")
            return _models_cache["data"] or []

        raw = resp.json().get("data", [])
        models: list[dict] = []
        for m in raw:
            try:
                pricing = m.get("pricing", {}) or {}
                price_in = float(pricing.get("prompt", 0) or 0)
                price_out = float(pricing.get("completion", 0) or 0)
                models.append({
                    "id": m.get("id", ""),
                    "name": m.get("name", m.get("id", "")),
                    "context_length": int(m.get("context_length", 0) or 0),
                    "price_in": price_in,    # USD por token de entrada
                    "price_out": price_out,  # USD por token de saída
                })
            except (TypeError, ValueError):
                continue
        if models:
            _models_cache["data"] = models
            _models_cache["at"] = now
        return models or (_models_cache["data"] or [])
    except Exception as e:
        logger.warning(f"[openrouter_catalog] fetch_models falhou: {e}")
        return _models_cache["data"] or []


# ---------------------------------------------------------------------------
# Busca ao vivo: câmbio USD->BRL
# ---------------------------------------------------------------------------
def fetch_usd_brl(*, force: bool = False, timeout: tuple = (3, 5)) -> tuple[float, str]:
    """Câmbio USD->BRL ao vivo (AwesomeAPI). Retorna (cotacao, fonte).

    fonte: "awesomeapi" quando ao vivo; "fallback(.env)" quando usa COTACAO_USD_BRL.
    Cacheado por _FX_TTL.
    """
    now = time.time()
    if not force and _fx_cache["value"] is not None and (now - _fx_cache["at"]) < _FX_TTL:
        return _fx_cache["value"], _fx_cache["source"]

    try:
        resp = requests.get(_FX_URL, timeout=timeout)
        if resp.status_code == 200:
            bid = resp.json().get("USDBRL", {}).get("bid")
            if bid:
                val = round(float(bid), 4)
                _fx_cache.update({"value": val, "source": "awesomeapi", "at": now})
                return val, "awesomeapi"
    except Exception as e:
        logger.debug(f"[openrouter_catalog] fetch_usd_brl falhou: {e}")

    # Fallback: valor estático do .env
    try:
        from backend.config import COTACAO_USD_BRL
        val = float(COTACAO_USD_BRL)
        _fx_cache.update({"value": val, "source": "fallback(.env)", "at": now})
        return val, "fallback(.env)"
    except Exception:
        _fx_cache.update({"value": 5.40, "source": "fallback(default)", "at": now})
        return 5.40, "fallback(default)"


# ---------------------------------------------------------------------------
# Ranking por tarefa
# ---------------------------------------------------------------------------
def rank_models_for_task(
    tokens_in: int,
    tokens_out: int,
    *,
    min_context: int = 0,
    prefer_code: bool = False,
    top_n: int = 5,
    models: Optional[list[dict]] = None,
    usd_brl: Optional[float] = None,
) -> dict:
    """Rankeia modelos do OpenRouter para UMA tarefa específica.

    Args:
        tokens_in / tokens_out: tokens estimados DAQUELA tarefa (repo específico).
        min_context: janela mínima exigida (filtra modelos que não comportam).
        prefer_code: dá um bônus a modelos de código (repos de código pesado).
        top_n: quantos devolver (do melhor para o pior).
        models / usd_brl: injetáveis para teste (senão busca ao vivo).

    Returns dict:
        {
          "usd_brl": float, "fx_source": str,
          "models": [ {id, name, context_length, quality,
                       price_in_mtok_usd, price_out_mtok_usd,
                       cost_usd, cost_brl}, ... ]  # melhor -> pior
        }
    Lista vazia se não houver catálogo (offline e sem cache).
    """
    if models is None:
        models = fetch_models()
    if usd_brl is None:
        usd_brl, fx_source = fetch_usd_brl()
    else:
        fx_source = "injected"

    candidatos = []
    for m in models:
        ctx = m.get("context_length", 0)
        if min_context and ctx and ctx < min_context:
            continue  # não comporta o contexto desta tarefa
        q = quality_score(m["id"])
        if prefer_code and re.search(r"coder|code|deepseek", m["id"].lower()):
            q += 5  # leve bônus para repos de código
        cost_usd = tokens_in * m["price_in"] + tokens_out * m["price_out"]
        candidatos.append({
            "id": m["id"],
            "name": m.get("name", m["id"]),
            "context_length": ctx,
            "quality": round(q, 1),
            "price_in_mtok_usd": round(m["price_in"] * 1_000_000, 4),
            "price_out_mtok_usd": round(m["price_out"] * 1_000_000, 4),
            "cost_usd": round(cost_usd, 4),
            "cost_brl": round(cost_usd * usd_brl, 2),
        })

    # Maior qualidade primeiro (criterio escolhido pelo usuario); empate -> mais barato.
    candidatos.sort(key=lambda c: (-c["quality"], c["cost_usd"]))
    return {
        "usd_brl": usd_brl,
        "fx_source": fx_source,
        "models": candidatos[:top_n],
    }


def reset_cache_for_tests() -> None:
    """Limpa caches in-memory (uso em testes)."""
    _models_cache.update({"data": None, "at": 0.0})
    _fx_cache.update({"value": None, "source": None, "at": 0.0})
    _arena_cache.update({"data": None, "at": 0.0, "source": None, "ttl": None})
