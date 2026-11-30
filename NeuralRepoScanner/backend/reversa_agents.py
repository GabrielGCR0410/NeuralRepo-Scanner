"""Sprint 40.3.A — shim de retrocompatibilidade.

Os 15 agentes foram movidos para o pacote `backend.agents/`. Este arquivo
continua exportando todos os símbolos públicos para não quebrar consumers
antigos (`from backend.reversa_agents import ScoutAgent` ainda funciona).

Novos módulos devem importar diretamente de `backend.agents`.

Nota: os símbolos privados `_call_ollama` e `_call_ollama_text` são
re-exportados eagerly aqui para que testes legados possam patchear
`backend.reversa_agents._call_ollama_text` e ver o efeito propagado nos
agentes (que fazem lookup tardio via este shim — ver `agents/_helpers.py`).

Etapa 3 (reversa-orch#12): como TODA chamada de LLM dos agentes passa por aqui,
os dois símbolos viraram wrappers finos (mesmo contrato de `llm_analyzer`) que
registram o desfecho de cada chamada na contagem da FASE corrente
(`_chamadas_llm_fase`, ativada pelo orquestrador). Uma fase cujas chamadas
falharam TODAS só produziu fallback — o orquestrador não a dá por concluída.
"""
import contextvars

# Re-export eager dos símbolos LLM para que `patch("backend.reversa_agents._call_ollama_text")`
# funcione: os agentes em `backend.agents.*` chamam `_call_ollama_text` via wrapper que
# resolve dinamicamente contra este módulo. As funções de `llm_analyzer` continuam
# capturadas no import (mesma semântica eager de antes).
from backend.llm_analyzer import (  # noqa: F401
    _call_ollama as _call_ollama_llm,
    _call_ollama_text as _call_ollama_text_llm,
    MODELO_ANALISE,
)

# Contagem da fase corrente: {"chamadas": n, "falhas": n}, ou None fora de uma fase
# (no-op). Um dict MUTÁVEL de propósito: o worker do teto por fase (`_run_com_timeout`)
# roda numa CÓPIA do contexto, e as chamadas feitas lá precisam chegar ao orquestrador.
_chamadas_llm_fase: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "reversa_chamadas_llm_fase", default=None
)


def _registrar_chamada_llm(ok: bool) -> None:
    contagem = _chamadas_llm_fase.get()
    if contagem is not None:
        contagem["chamadas"] = contagem.get("chamadas", 0) + 1
        if not ok:
            contagem["falhas"] = contagem.get("falhas", 0) + 1


def _call_ollama(*args, **kwargs):
    """`llm_analyzer._call_ollama` (sucesso: `{"success": True, "data": ...}`; falha
    total: `{"error": ...}`) + registro do desfecho na contagem da fase."""
    res = _call_ollama_llm(*args, **kwargs)
    _registrar_chamada_llm(isinstance(res, dict) and bool(res.get("success")))
    return res


def _call_ollama_text(*args, **kwargs):
    """`llm_analyzer._call_ollama_text` ('' na falha total) + registro do desfecho na
    contagem da fase (resposta vazia não serve ao agente: conta como falha)."""
    res = _call_ollama_text_llm(*args, **kwargs)
    _registrar_chamada_llm(isinstance(res, str) and bool(res.strip()))
    return res


from backend.agents import *  # noqa: F401, F403, E402
from backend.agents import (  # noqa: F401, E402 — re-export explícito para IDEs
    _ler_arquivo_seguro, _coletar_arquivos, _montar_contexto,
    _get_readme, _fmt_json,
    _EXTS_CODIGO, _MAX_FILE_SIZE, _MAX_CHARS_POR_ARQUIVO, _MAX_CHARS_CONTEXTO,
)
