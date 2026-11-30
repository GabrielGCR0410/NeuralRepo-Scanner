"""Sprint 56 (it6, b.1) — guarda de orçamento de contexto da Reversa.

Bug provado empiricamente: o prompt da Call A do Archaeologist tem ~18.931 tokens
(60k chars de código + grafo + schema), mas `OLLAMA_NUM_CTX=16384`. O Ollama
enche a janela com o prompt TRUNCADO e não sobra espaço para gerar → 1 token →
saída vazia → JSON inválido → "todos os providers falharam".

Medição (qwen3-coder:30b, prompt de ~18.9k tokens):
  num_ctx=16384 -> prompt_eval=16383 (truncado), gen=1 tok,  JSON inválido
  num_ctx=32768 -> prompt_eval=18931 (completo), gen=243 tok, JSON VÁLIDO (4 chaves)

Este invariante impede a regressão silenciosa: o pior caso de prompt da reversa
(contexto de código + overhead do grafo + reserva de geração) PRECISA caber na
janela `OLLAMA_NUM_CTX` com a margem de segurança usada por `check_context_size`.
"""
import inspect

from backend.config import OLLAMA_NUM_CTX, OLLAMA_READ_TIMEOUT_S
from backend.agents._helpers import _MAX_CHARS_CONTEXTO
from backend.agents.archaeologist_agent import ARCHAEOLOGIST_CALL_A_NUM_PREDICT

# Margem de segurança espelha check_context_size (safety_margin=0.85).
_SAFETY = 0.85
# ~4 chars/token (mesma aproximação de llm_analyzer._approximate_tokens).
_CHARS_POR_TOKEN = 4
# Overhead do prompt além do código: grafo (resumo + módulos + classes), schema,
# defesa anti-injeção e resumo do sistema. Medido ~3-4k tokens; usamos teto folgado.
_OVERHEAD_TOKENS = 4000


def _orcamento_pior_caso_tokens() -> int:
    """Estimativa do pior caso do prompt da Call A + reserva de geração."""
    code_tokens = _MAX_CHARS_CONTEXTO // _CHARS_POR_TOKEN
    return code_tokens + _OVERHEAD_TOKENS + ARCHAEOLOGIST_CALL_A_NUM_PREDICT


def test_orcamento_reversa_cabe_no_num_ctx():
    """O prompt de pior caso da reversa cabe na janela Ollama com margem.

    RED com num_ctx=16384 (orçamento ~22k > seguro 13.9k); GREEN com 32768.
    """
    needed = _orcamento_pior_caso_tokens()
    safe_window = int(OLLAMA_NUM_CTX * _SAFETY)
    assert needed <= safe_window, (
        f"Orçamento de prompt da reversa (~{needed} tokens) não cabe na janela "
        f"Ollama (OLLAMA_NUM_CTX={OLLAMA_NUM_CTX}, seguro={safe_window}). "
        f"O Ollama truncaria a entrada e a geração colapsaria. Aumente OLLAMA_NUM_CTX."
    )


def test_archaeologist_call_a_reserva_geracao_suficiente():
    """A Call A reserva tokens suficientes para o JSON de domínio não truncar.

    O JSON (módulos + regras + ADRs + entidades) precisa de folga; 2500 era
    apertado para apps com muitos módulos. Mínimo defensivo: 3000.
    """
    assert ARCHAEOLOGIST_CALL_A_NUM_PREDICT >= 3000


def test_num_ctx_acomoda_prompt_real_medido():
    """Sanidade contra a medição real: 18.931 tokens de prompt + reserva cabem."""
    PROMPT_REAL_MEDIDO = 18931
    needed = PROMPT_REAL_MEDIDO + ARCHAEOLOGIST_CALL_A_NUM_PREDICT
    assert needed <= int(OLLAMA_NUM_CTX * _SAFETY)


# Sprint 56 (it7, b.1): o read-timeout do stream Ollama (`timeout=(10, READ)` em
# llm_providers) é o teto de SILÊNCIO entre bytes — e inclui o tempo até o 1º
# token. Durante o prompt-eval o Ollama NÃO emite nada. Com num_ctx=32768 o
# prompt do Archaeologist (~18.9k tokens) leva ~156s de prompt-eval SILENCIOSO
# (medido). A 90s o stream "estola" → failover para um modelo fraco (7b/llama3.1)
# → domínio fraco (a it6 caiu nisso). O read-timeout TEM que cobrir esse silêncio.
_PROMPT_EVAL_RATE_FLOOR = 100  # tok/s — piso conservador p/ MoE no host (real ~121-172)


def _silent_prompt_eval_seconds() -> float:
    worst_prompt_tokens = _MAX_CHARS_CONTEXTO // _CHARS_POR_TOKEN + _OVERHEAD_TOKENS
    return worst_prompt_tokens / _PROMPT_EVAL_RATE_FLOOR


def test_read_timeout_cobre_prompt_eval_silencioso():
    """O read-timeout deve exceder o prompt-eval silencioso, senão há failover falso.

    RED com 90s (< ~190s de prompt-eval); GREEN com 240s.
    """
    needed = _silent_prompt_eval_seconds()
    assert OLLAMA_READ_TIMEOUT_S >= needed, (
        f"OLLAMA_READ_TIMEOUT_S={OLLAMA_READ_TIMEOUT_S}s não cobre o prompt-eval "
        f"silencioso (~{needed:.0f}s) do Archaeologist a num_ctx={OLLAMA_NUM_CTX}. "
        f"O stream estola antes do 1º token e faz failover para um modelo fraco."
    )


def test_prompt_archaeologist_sem_exemplos_copiaveis():
    """O prompt não pode conter exemplos concretos de ADR/regra — o modelo os
    copia verbatim (parroting). A it6 cuspiu o ADR 'Cada handler valida JWT no
    middleware', que é o exemplo literal do prompt, não algo do código do Claude.
    """
    import backend.agents.archaeologist_agent as m
    src = inspect.getsource(m)
    assert "valida JWT no middleware" not in src
    assert "Express + Mongoose" not in src
