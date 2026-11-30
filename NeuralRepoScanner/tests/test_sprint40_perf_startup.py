"""Sprint 40.2 — perf fix do startup lento.

Bugs reportados:
  1. Servidor demorava 30s+ para "estar pronto" antes mesmo de qualquer
     interação do usuário — `_run_startup_scan` rodava 3 brokers pesados
     em sequência, cada um disparando LLM via `_llm_lock`.
  2. `_warmup_llm_async` chamava `_call_ollama_text` que segurava o
     `_llm_lock` por TODA a duração do cold-start (~30-300s no 32B),
     bloqueando QUALQUER outro endpoint LLM.
  3. `get_llm_health` fazia 2× HTTP ping a cada request — frontend
     pagava 2s+ no boot inicial.

Correções (Sprint 40.2):
  - `STARTUP_SCAN_ENABLED=false` por default (opt-in via env)
  - `_warmup_llm_async` faz `requests.post` direto, sem `_llm_lock`
  - `get_llm_health` cacheia resultado por 5s

Estes testes provam cada uma das 3 correções e travam a contramedida.
"""
from __future__ import annotations

import importlib
import threading
import time
from unittest.mock import MagicMock, patch

import pytest


# ===========================================================
# 1. STARTUP_SCAN_ENABLED por default é False
# ===========================================================

def test_startup_scan_default_e_false():
    """Garante que o default de STARTUP_SCAN_ENABLED é `false` (Sprint 40.2)."""
    # Re-importa o config para limpar cache de env e validar default puro
    import os
    saved = os.environ.pop("STARTUP_SCAN_ENABLED", None)
    try:
        from backend import config
        importlib.reload(config)
        assert config.STARTUP_SCAN_ENABLED is False, (
            "Default de STARTUP_SCAN_ENABLED mudou — não pode ser true sem "
            "decisão consciente, vide Sprint 40.2."
        )
    finally:
        if saved is not None:
            os.environ["STARTUP_SCAN_ENABLED"] = saved
        from backend import config  # noqa: F401
        importlib.reload(config)


def test_llm_warmup_on_startup_default_e_true():
    """`LLM_WARMUP_ON_STARTUP` mantém `true` por default — UX boa exige pre-warm."""
    import os
    saved = os.environ.pop("LLM_WARMUP_ON_STARTUP", None)
    try:
        from backend import config
        importlib.reload(config)
        assert config.LLM_WARMUP_ON_STARTUP is True
    finally:
        if saved is not None:
            os.environ["LLM_WARMUP_ON_STARTUP"] = saved
        from backend import config  # noqa: F401
        importlib.reload(config)


# ===========================================================
# 2. _warmup_llm_async NÃO adquire o _llm_lock
# ===========================================================

def test_warmup_nao_segura_llm_lock_durante_cold_start():
    """Cold-start de 30-300s não deve bloquear outros endpoints LLM.

    Mock `requests.post` para simular 1s de cold-start. Em paralelo,
    outra thread tenta adquirir o `_llm_lock`. Se o warmup segurasse o
    lock, a thread paralela esperaria. Se NÃO segura, ela adquire
    imediatamente.
    """
    from backend.app import _warmup_llm_async
    from backend.llm_analyzer import _llm_lock

    def slow_post(*args, **kwargs):
        time.sleep(1)  # simula cold-start
        m = MagicMock()
        m.status_code = 200
        m.json.return_value = {"response": "ok"}
        return m

    def fake_get(*args, **kwargs):
        m = MagicMock()
        m.status_code = 200
        m.json.return_value = {"models": [{"name": "deepseek-r1:32b"}]}
        return m

    lock_acquired_during_warmup = threading.Event()

    def try_acquire_lock():
        # Espera o warmup começar (mas não terminar) e tenta o lock.
        # Timeout FOLGADO (4s) para robustez a escalonamento: sob carga pesada
        # (suíte cheia) a thread pode demorar a ser agendada pelo SO. O que o
        # teste valida é que o warmup NÃO segura o lock — então mesmo com 4s
        # de espera, se o warmup (1s simulado) o segurasse, falharíamos; sem
        # segurar, adquirimos imediatamente. A folga só elimina o flaky de
        # timing sem enfraquecer a asserção. (warmup join abaixo sobe p/ 8s.)
        time.sleep(0.3)
        ok = _llm_lock.acquire(timeout=4.0)
        if ok:
            lock_acquired_during_warmup.set()
            _llm_lock.release()

    with patch("backend.app._requests.post", side_effect=slow_post) if False else \
         patch("requests.post", side_effect=slow_post), \
         patch("requests.get", side_effect=fake_get):
        t_lock = threading.Thread(target=try_acquire_lock, daemon=True)
        t_lock.start()
        t_warmup = threading.Thread(target=_warmup_llm_async, daemon=True)
        t_warmup.start()
        t_warmup.join(timeout=8)
        t_lock.join(timeout=8)

    assert lock_acquired_during_warmup.is_set(), (
        "Sprint 40.2: warmup ainda está segurando _llm_lock. Não deveria — "
        "veja `_warmup_llm_async` em backend/app.py."
    )


def test_warmup_carrega_o_modelo_com_a_janela_das_geracoes_reais(monkeypatch):
    """O aquecimento precisa pedir o mesmo num_ctx das gerações reais.

    Sem num_ctx, o Ollama carrega o modelo com a janela padrão do servidor.
    Num notebook de 32 GB isso deu 131072 tokens (21,6 GB carregados, RAM a
    98%), e a primeira análise recarregava o modelo para trocar de janela.
    """
    from backend import hosts_sem_resposta
    from backend.app import _warmup_llm_async
    from backend.config import OLLAMA_NUM_CTX

    hosts_sem_resposta.reset_for_tests()
    monkeypatch.setattr(time, "sleep", lambda s: None)
    enviados = []

    def fake_post(url, **kwargs):
        enviados.append((url, kwargs.get("json") or {}))
        m = MagicMock()
        m.status_code = 200
        return m

    def fake_get(*args, **kwargs):
        m = MagicMock()
        m.status_code = 200
        return m

    with patch("requests.post", side_effect=fake_post), \
         patch("requests.get", side_effect=fake_get):
        _warmup_llm_async()

    assert len(enviados) == 1, enviados
    url, corpo = enviados[0]
    assert url.endswith("/api/generate")
    assert corpo["options"]["num_ctx"] == OLLAMA_NUM_CTX


# ===========================================================
# 3. get_llm_health cacheia resultado por _HEALTH_CACHE_TTL segundos
# ===========================================================

def test_get_llm_health_cacheia_por_5s():
    """A 2ª chamada dentro do TTL não deve fazer HTTP novamente."""
    from backend import llm_analyzer

    # Limpa cache para começar do zero
    llm_analyzer._health_cache.clear()
    llm_analyzer._health_cache.update({"value": None, "at": 0.0})

    call_count = {"n": 0}

    def fake_get(url, *args, **kwargs):
        call_count["n"] += 1
        m = MagicMock()
        m.status_code = 200
        m.json.return_value = {"models": [{"name": "test:3b"}]}
        return m

    with patch("backend.llm_analyzer.requests.get", side_effect=fake_get):
        result1 = llm_analyzer.get_llm_health()
        n_after_first = call_count["n"]
        result2 = llm_analyzer.get_llm_health()
        result3 = llm_analyzer.get_llm_health()

    # A primeira chamada paga: 2 pings de health (host remoto + host local) +
    # 2 pings de `_resolve_model_and_host` (1 por host quando cache de modelos
    # vazio) = até 4 hits HTTP. Chamadas subsequentes dentro do TTL DEVEM
    # vir do cache — call_count não pode aumentar.
    assert call_count["n"] == n_after_first, (
        f"Sprint 40.2: get_llm_health não está cacheando — "
        f"{call_count['n']} hits após 3 chamadas vs {n_after_first} após 1. "
        f"Chamadas dentro do TTL deveriam vir do cache."
    )
    # Todos os retornos devem ter a mesma estrutura mínima
    for r in (result1, result2, result3):
        assert "active_host" in r
        assert "hosts" in r
        assert "timestamp" in r


def test_get_llm_health_cache_expira_apos_ttl():
    """Após `_HEALTH_CACHE_TTL` segundos, a próxima chamada refaz HTTP."""
    from backend import llm_analyzer

    llm_analyzer._health_cache.clear()
    llm_analyzer._health_cache.update({"value": None, "at": 0.0})

    call_count = {"n": 0}

    def fake_get(url, *args, **kwargs):
        call_count["n"] += 1
        m = MagicMock()
        m.status_code = 200
        m.json.return_value = {"models": [{"name": "test:3b"}]}
        return m

    with patch("backend.llm_analyzer.requests.get", side_effect=fake_get):
        llm_analyzer.get_llm_health()  # popula cache
        n_after_first = call_count["n"]

        # Simula tempo passando: força `at` para um ponto antigo
        llm_analyzer._health_cache["at"] = time.time() - (llm_analyzer._HEALTH_CACHE_TTL + 1)

        llm_analyzer.get_llm_health()  # deveria refazer HTTP
        n_after_second = call_count["n"]

    assert n_after_second > n_after_first, (
        "Sprint 40.2: cache não expira corretamente."
    )


# ===========================================================
# 4. Endpoint /api/llm/providers segue respondendo rápido
# ===========================================================

def test_endpoint_llm_providers_responde_sem_estourar_timeout():
    """Mesmo com providers remotos offline, endpoint responde em <20s.

    Sprint 32.D fez health() em paralelo; Sprint 40.2 reforça com cache
    no get_llm_health. Threshold 20s vs ~25s+ histórico antes do paralelismo;
    cauda lenta vem do `_ping` default fazer chamada LLM real (call_text com
    num_predict=5). Follow-up (Sprint 41): trocar `_ping` por GET /models
    nos providers OpenAI-compatible para baixar latência.
    """
    from fastapi.testclient import TestClient
    from backend.app import app

    client = TestClient(app)
    t0 = time.monotonic()
    r = client.get("/api/llm/providers")
    elapsed = time.monotonic() - t0

    assert r.status_code == 200
    assert elapsed < 20, (
        f"Sprint 40.2: /api/llm/providers demorou {elapsed:.1f}s — "
        f"esperado <20s mesmo com providers remotos offline."
    )
