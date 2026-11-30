"""Etapa 4 — plano de tentativas do Ollama (build_ollama_attempt_plan).

llm-analyzer#19: o fallback geral "sempre funciona" (_pick_general_fallback) só
reconhecia embedding por 'embed'/'bge'. all-minilm (46 MB) e paraphrase-
multilingual — modelos SÓ de embedding, que respondem HTTP 400 no /api/generate —
viravam o fallback do host por serem os menores.

llm-analyzer#10: o plano consultava /api/ps em TODO host a cada chamada LLM,
inclusive no host que acabara de falhar no /api/tags (desligado) — pagando mais um
connect-timeout por chamada no host morto.

Air-gapped: /api/tags e /api/ps dublados; hosts fictícios.
"""
from __future__ import annotations

import pytest

from backend import llm_analyzer as A

REMOTO, LOCAL = "http://remoto:11434", "http://local:11434"


# ---------------------------------------------------------------------------
# llm-analyzer#19 — embedding sem 'embed'/'bge' no nome
# ---------------------------------------------------------------------------

def test_fallback_geral_nao_escolhe_embedding_sem_embed_no_nome():
    """Cenário do achado: o menor modelo do host é o all-minilm (embedding)."""
    modelos = [
        {"name": "llama3.1:8b", "size": 4_920_000_000},
        {"name": "bge-m3:latest", "size": 1_200_000_000},
        {"name": "all-minilm:latest", "size": 45_960_996},
        {"name": "paraphrase-multilingual:latest", "size": 562_000_000},
        {"name": "nomic-embed-text:latest", "size": 274_000_000},
    ]
    assert A._pick_general_fallback(modelos) == "llama3.1:8b"
    # Sem o all-minilm, o paraphrase-multilingual era o próximo escolhido.
    sem_minilm = [m for m in modelos if not m["name"].startswith("all-minilm")]
    assert A._pick_general_fallback(sem_minilm) == "llama3.1:8b"


@pytest.mark.parametrize("embedding", [
    "all-minilm:latest", "all-minilm:l6-v2", "paraphrase-multilingual:latest",
    "jeffh/intfloat-multilingual-e5-large:f16", "gte-large:latest",
    "snowflake-arctic-embed:latest", "granite-embedding:30m", "mxbai-embed-large:latest",
])
def test_embedding_perde_para_modelo_gerativo_maior(embedding):
    modelos = [{"name": embedding, "size": 10}, {"name": "llama3.2:latest", "size": 2_000_000_000}]
    assert A._pick_general_fallback(modelos) == "llama3.2:latest"


@pytest.mark.parametrize("gerativo", [
    "qwen2.5:0.5b", "deepseek-v2.5:latest", "gemma3:1b", "smollm2:135m",
    "granite3.1-moe:1b", "phi3.5:latest", "deepseek-r1:1.5b",
])
def test_gerativo_pequeno_nao_e_confundido_com_embedding(gerativo):
    """As dicas novas não podem penalizar modelos gerativos comuns (ex.: 'e5' só
    vale como token inteiro, não como pedaço de 'qwen2.5'/'deepseek-v2.5')."""
    modelos = [{"name": gerativo, "size": 10}, {"name": "llama3.1:8b", "size": 4_900_000_000}]
    assert A._pick_general_fallback(modelos) == gerativo


def test_plano_nao_usa_embedding_como_fallback_do_host(monkeypatch):
    monkeypatch.setattr(A, "OLLAMA_REMOTO_URL", REMOTO)
    monkeypatch.setattr(A, "OLLAMA_LOCAL_URL", "")
    tags = {REMOTO: [{"name": "llama3.1:8b", "size": 4_920_000_000},
                 {"name": "all-minilm:latest", "size": 45_960_996}]}
    monkeypatch.setattr(A, "_ollama_tags_detailed", lambda h: tags.get(h, []))
    monkeypatch.setattr(A, "_detect_cpu_models", lambda h: [])
    plano = A.build_ollama_attempt_plan("modelo-que-nao-existe:70b")
    assert plano == [(REMOTO, "llama3.1:8b")]


# ---------------------------------------------------------------------------
# llm-analyzer#10 — /api/ps no host que nem respondeu ao /api/tags
# ---------------------------------------------------------------------------

def test_plano_nao_consulta_api_ps_de_host_sem_modelos(monkeypatch):
    monkeypatch.setattr(A, "OLLAMA_REMOTO_URL", REMOTO)
    monkeypatch.setattr(A, "OLLAMA_LOCAL_URL", LOCAL)
    tags = {REMOTO: [], LOCAL: [{"name": "llama3.2:latest", "size": 2_000_000_000}]}
    consultas_ps = []
    monkeypatch.setattr(A, "_ollama_tags_detailed", lambda h: tags.get(h, []))
    monkeypatch.setattr(A, "_detect_cpu_models", lambda h: consultas_ps.append(h) or [])
    assert A.build_ollama_attempt_plan("llama3.2:latest") == [(LOCAL, "llama3.2:latest")]
    assert consultas_ps == [LOCAL]


def test_host_morto_custa_uma_requisicao_por_plano_nao_duas(monkeypatch):
    """Ponta a ponta com o HTTP dublado: com o host remoto fora, cada plano fazia
    3 GETs (tags e ps do remoto, ps do local) — 2 deles no host morto
    (connect-timeout cada)."""
    monkeypatch.setattr(A, "OLLAMA_REMOTO_URL", REMOTO)
    monkeypatch.setattr(A, "OLLAMA_LOCAL_URL", LOCAL)
    monkeypatch.setattr(A, "_tags_detail_cache", {"by_host": {}, "at": 0.0})
    gets = []

    class _R:
        status_code = 200

        def __init__(self, corpo):
            self._corpo = corpo

        def json(self):
            return self._corpo

    def fake_get(url, **kw):
        gets.append(url)
        if url.startswith(REMOTO):
            raise A.requests.exceptions.ConnectTimeout(f"host fora: {url}")
        if url.endswith("/api/tags"):
            return _R({"models": [{"name": "llama3.2:latest", "size": 2_000_000_000}]})
        return _R({"models": []})

    monkeypatch.setattr(A.requests, "get", fake_get)
    A.build_ollama_attempt_plan("llama3.2:latest")          # 1ª: cacheia as tags do local
    gets.clear()
    plano = A.build_ollama_attempt_plan("llama3.2:latest")
    assert plano == [(LOCAL, "llama3.2:latest")]
    assert [u for u in gets if u.startswith(REMOTO)] == [f"{REMOTO}/api/tags"], gets
