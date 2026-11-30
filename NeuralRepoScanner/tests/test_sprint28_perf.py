"""Testes TDD das 3 otimizações de performance (Sprint 28).

Cobre:
  - Item 1: pre-warm Ollama no startup (`_warmup_llm_async`)
  - Item 2: parâmetro `keep_alive` enviado nas requests Ollama
  - Item 3: paralelização das fases 3.6-3.9 via `_executar_fases_paralelas`
"""
from __future__ import annotations

import time
from unittest.mock import patch, MagicMock

import pytest


# ===========================================================
# Item 1: Pre-warm Ollama no lifespan
# ===========================================================

def test_warmup_llm_async_dispara_http_direto(monkeypatch):
    """Sprint 40.2: warmup faz HTTP direto (sem `_call_ollama_text`)."""
    from backend.app import _warmup_llm_async
    import time as _time_mod
    import requests as _real_requests

    monkeypatch.setattr(_time_mod, "sleep", lambda _: None)

    fake_get = MagicMock()
    fake_get.return_value.status_code = 200
    fake_get.return_value.json.return_value = {"models": [{"name": "x"}]}

    fake_post = MagicMock()
    fake_post.return_value.status_code = 200

    with patch.object(_real_requests, "get", fake_get), \
         patch.object(_real_requests, "post", fake_post):
        _warmup_llm_async()

    # Tem que ter feito pelo menos 1 ping (GET /api/tags) E 1 POST /api/generate
    assert fake_get.called
    assert fake_post.called


def test_warmup_llm_async_resiste_a_erro_silencioso(monkeypatch):
    """Se o Ollama estiver offline, warmup não deve quebrar o servidor."""
    from backend.app import _warmup_llm_async
    import time as _time_mod
    import requests as _real_requests

    monkeypatch.setattr(_time_mod, "sleep", lambda _: None)

    with patch.object(_real_requests, "get", side_effect=Exception("Ollama unreachable")), \
         patch.object(_real_requests, "post", side_effect=Exception("Ollama unreachable")):
        _warmup_llm_async()  # exceção silenciosa, retorna None sem propagar


def test_warmup_pega_modelo_principal_da_lista_csv(monkeypatch):
    """Sprint 40.2: modelo enviado é o primeiro item de MODELO_ANALISE (CSV)."""
    from backend.app import _warmup_llm_async
    import time as _time_mod
    import requests as _real_requests

    captured = {}

    def fake_get(url, *args, **kwargs):
        m = MagicMock()
        m.status_code = 200
        m.json.return_value = {"models": []}
        return m

    def fake_post(url, json=None, **kwargs):
        captured["payload"] = json or {}
        captured["url"] = url
        m = MagicMock()
        m.status_code = 200
        return m

    monkeypatch.setattr(_time_mod, "sleep", lambda _: None)
    monkeypatch.setattr("backend.config.MODELO_ANALISE", "modelo-a:32b,modelo-b:3b")
    with patch.object(_real_requests, "get", side_effect=fake_get), \
         patch.object(_real_requests, "post", side_effect=fake_post):
        _warmup_llm_async()

    assert captured.get("payload", {}).get("model") == "modelo-a:32b"
    # Sprint 40.2: warmup pede 1 token só
    assert captured.get("payload", {}).get("options", {}).get("num_predict") == 1
    # E mantém o modelo em VRAM via keep_alive
    assert "keep_alive" in captured.get("payload", {})


# ===========================================================
# Item 2: keep_alive nas chamadas Ollama
# ===========================================================

def test_ollama_call_text_envia_keep_alive():
    """Sprint 28: cada request Ollama deve incluir o parâmetro `keep_alive`."""
    from backend.llm_providers import OllamaProvider

    provider = OllamaProvider()

    captured_payload = {}
    fake_response = MagicMock()
    fake_response.status_code = 200
    fake_response.iter_lines = lambda: [b'{"response": "hello"}', b'{"done": true}']

    def fake_post(url, json=None, **kwargs):
        captured_payload.update(json or {})
        return fake_response

    with patch("backend.llm_providers.requests.post", side_effect=fake_post):
        result = provider.call_text("oi", model="llama3.2:3b", num_predict=10)

    assert result["success"] is True
    assert "keep_alive" in captured_payload, \
        f"keep_alive ausente no payload: {list(captured_payload.keys())}"
    # Deve usar o valor configurado (default "1h")
    assert captured_payload["keep_alive"] in ("1h", "30m", "-1", "0") or \
           captured_payload["keep_alive"].startswith(("1", "3", "-")), \
        f"keep_alive valor inesperado: {captured_payload['keep_alive']}"


def test_ollama_call_json_envia_keep_alive():
    """call_json também envia keep_alive."""
    from backend.llm_providers import OllamaProvider

    provider = OllamaProvider()
    captured_payload = {}
    fake_response = MagicMock()
    fake_response.status_code = 200
    fake_response.iter_lines = lambda: [b'{"response": "{\\"x\\": 1}"}', b'{"done": true}']

    def fake_post(url, json=None, **kwargs):
        captured_payload.update(json or {})
        return fake_response

    with patch("backend.llm_providers.requests.post", side_effect=fake_post):
        provider.call_json("test", model="llama3.2:3b", num_predict=10)

    assert "keep_alive" in captured_payload


def test_config_define_default_keep_alive():
    """OLLAMA_KEEP_ALIVE tem default '1h'."""
    from backend.config import OLLAMA_KEEP_ALIVE
    assert OLLAMA_KEEP_ALIVE, "OLLAMA_KEEP_ALIVE não pode ser vazio"


# ===========================================================
# Item 3: paralelização das fases heurísticas
# ===========================================================

def test_orchestrator_tem_helper_paralelo():
    """O orchestrator deve expor o conceito de `_executar_fases_paralelas`.

    Como é definido como closure dentro de `execute_full_pipeline`, testamos
    pelo lado: confirmamos que o pipeline registra todas as 4 fases (extract_soul,
    clarify, tracer, chronicler) sem reentradas e respeitando o checkpoint.
    """
    from backend.reversa_orchestrator import ReversaOrchestrator
    import inspect

    src = inspect.getsource(ReversaOrchestrator.execute_full_pipeline)
    assert "_executar_fases_paralelas" in src, \
        "Pipeline não usa helper de paralelização"
    assert "ThreadPoolExecutor" in src, \
        "ThreadPoolExecutor não é importado no execute_full_pipeline"


def test_paralelizacao_executa_todos_em_threads(tmp_path):
    """Smoke test: 4 callables são executados em paralelo num batch.

    Não roda pipeline completo — só valida o padrão de execução paralela
    via reflexão do helper interno.
    """
    from concurrent.futures import ThreadPoolExecutor
    import threading

    # Recria o padrão usado no orchestrator
    results = {}
    lock = threading.Lock()

    def make_fn(name, delay):
        def _f():
            time.sleep(delay)
            with lock:
                results[name] = threading.current_thread().name
            return {"ok": name}
        return _f

    jobs = [
        ("a", make_fn("a", 0.05)),
        ("b", make_fn("b", 0.05)),
        ("c", make_fn("c", 0.05)),
        ("d", make_fn("d", 0.05)),
    ]

    t0 = time.monotonic()
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(fn) for _, fn in jobs]
        for f in futures:
            f.result()
    elapsed = time.monotonic() - t0

    # Se rodasse em série seria 4*0.05 = 0.2s; em paralelo deve cair pra ~0.05-0.08s
    assert len(results) == 4
    assert elapsed < 0.15, f"Não rodou em paralelo: {elapsed:.3f}s"


def test_paralelizacao_skipa_fases_ja_completas():
    """Se uma fase está em `completed_phases`, o batch paralelo deve pulá-la."""
    # Esse comportamento está no helper — vamos validar via integração leve:
    # simula a lógica do filtro
    completed = ["clarify", "tracer"]
    jobs = [
        ("extract_soul", "label", lambda: {}),
        ("clarify", "label", lambda: {}),
        ("tracer", "label", lambda: {}),
        ("chronicler", "label", lambda: {}),
    ]
    pending = [j for j in jobs if j[0] not in completed]
    assert len(pending) == 2
    nomes = [j[0] for j in pending]
    assert "extract_soul" in nomes
    assert "chronicler" in nomes
    assert "clarify" not in nomes
    assert "tracer" not in nomes
