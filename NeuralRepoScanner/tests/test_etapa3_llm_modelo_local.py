"""Etapa 3 (llm-analyzer#13) — nomes Ollama sem ':tag' ou com '/' iam primeiro ao OpenRouter.

ACHADO: `_is_local_model` só reconhecia nomes das CSVs MODELO_ANALISE/BUSCA/REVERSA
ou no formato ':<tag>' sem '/'. Nomes Ollama válidos falhavam as duas regras:
  * sem tag (implícito ':latest'), ex.: 'llm4decompile-6.7b' — o exemplo documentado
    de MODELO_NATIVE_REFINE ("modelo LOCAL ... Air-gapped: nunca usa API externa");
  * puxados do Hugging Face: 'hf.co/LLM4Binary/llm4decompile-6.7b-v2-GGUF:Q4_K_M';
  * com namespace de usuário: 'usuario/modelo:tag'.
Com a ordem real (openrouter,ollama) e chave do OpenRouter, o prompt INTEIRO — no
refino nativo, o pseudo-C descompilado — era enviado a openrouter.ai antes de
cair no Ollama. O mesmo valia para MODELO_VALIDATOR / MODELO_BENCHMARK ("nunca um
provedor de nuvem") e os tiers MODELO_REVERSA_* do model_router.

Air-gapped: nenhuma rede — o requests.post dos providers é dublado e registra
para onde cada prompt iria.
"""
from __future__ import annotations

import json

import pytest

from backend import llm_analyzer as A
from backend import llm_providers as P


@pytest.fixture(autouse=True)
def _sem_modelos_listados(monkeypatch):
    """Por padrão nenhum host Ollama lista modelos (hosts de teste são portas mortas)."""
    monkeypatch.setattr(A, "_ollama_tags_detailed", lambda h: [])
    for env in ("MODELO_NATIVE_REFINE", "MODELO_VALIDATOR", "MODELO_BENCHMARK",
                "MODELO_REVERSA_FAST", "MODELO_REVERSA_EXTRACT", "MODELO_REVERSA_REVIEW",
                "MODELO_REVERSA_VERIFY", "MODELO_REVERSA_VISION"):
        monkeypatch.delenv(env, raising=False)


@pytest.mark.parametrize("env", ["MODELO_NATIVE_REFINE", "MODELO_VALIDATOR", "MODELO_BENCHMARK",
                                 "MODELO_REVERSA_FAST", "MODELO_REVERSA_EXTRACT",
                                 "MODELO_REVERSA_REVIEW", "MODELO_REVERSA_VERIFY",
                                 "MODELO_REVERSA_VISION"])
def test_modelos_locais_configurados_sao_locais_mesmo_sem_tag(monkeypatch, env):
    monkeypatch.setenv(env, "llm4decompile-6.7b")
    assert A._is_local_model("llm4decompile-6.7b") is True


def test_nome_puxado_do_hugging_face_e_local():
    assert A._is_local_model("hf.co/LLM4Binary/llm4decompile-6.7b-v2-GGUF:Q4_K_M") is True
    assert A._is_local_model("huggingface.co/bartowski/Qwen2.5-7B-GGUF") is True


def test_nome_listado_pelo_ollama_e_local(monkeypatch):
    tags = {A.OLLAMA_LOCAL_URL: [{"name": "llm4decompile-6.7b:latest", "size": 1},
                                    {"name": "usuario/modelo:q4", "size": 1}]}
    monkeypatch.setattr(A, "_ollama_tags_detailed", lambda h: tags.get(h, []))
    assert A._is_local_model("llm4decompile-6.7b") is True      # ':latest' implícito
    assert A._is_local_model("usuario/modelo:q4") is True       # namespace de usuário
    assert A._is_local_model("usuario/outro") is False          # não listado


def test_ids_remotos_continuam_remotos():
    for remoto in ("google/gemini-2.5-flash", "meta/llama-3.1-405b-instruct",
                   "gpt-4.1", "anthropic/claude-3.5-sonnet"):
        assert A._is_local_model(remoto) is False, remoto


def test_override_remoto_nao_consulta_o_ollama(monkeypatch):
    """Com modelo remoto escolhido no advisor não há por que olhar /api/tags."""
    from backend.state import active_tasks, current_task_id
    consultas = []
    monkeypatch.setattr(A, "_ollama_tags_detailed", lambda h: consultas.append(h) or [])
    fake = {"success": True, "provider": "openrouter", "text": "ok", "model": "x/y"}
    monkeypatch.setattr(A, "_resolve_provider_chain", lambda local_model_hint=False: ["openrouter"])

    class _Prov:
        def is_configured(self):
            return True

        def call_text(self, prompt, model=None, num_predict=3000):
            return dict(fake)

    monkeypatch.setattr(P, "get_provider", lambda n: _Prov())
    tid = "t-etapa3-llm-override"
    active_tasks[tid] = {"force_model": "x/y", "force_provider": "openrouter"}
    token = current_task_id.set(tid)
    try:
        assert A._call_llm_with_fallback("p", model="algum-nome", mode="text")["success"] is True
    finally:
        current_task_id.reset(token)
        active_tasks.pop(tid, None)
    assert consultas == []


# ---------------------------------------------------------------------------
# Ponta a ponta: refino nativo "air-gapped" não pode tocar openrouter.ai
# ---------------------------------------------------------------------------

class _Stream:
    status_code = 200

    def __init__(self, texto):
        self._texto = texto

    def iter_lines(self):
        yield json.dumps({"response": self._texto, "done": False}).encode()
        yield json.dumps({"response": "", "done": True}).encode()

    def close(self):
        pass


class _Http400:
    status_code = 400
    text = '{"error": "llm4decompile-6.7b is not a valid model ID"}'


def _rede_dublada(monkeypatch):
    posts = []

    def fake_post(url, json=None, **kw):
        posts.append(url)
        if "openrouter.ai" in url:
            return _Http400()
        return _Stream("int soma(int a, int b) { return a + b; }")

    monkeypatch.setattr(P.requests, "post", fake_post)
    monkeypatch.setattr(type(P.get_provider("openrouter")), "api_key", "sk-or-falsa")
    monkeypatch.setattr(A, "LLM_PROVIDER_ORDER", "openrouter,ollama")
    monkeypatch.setattr(A, "build_ollama_attempt_plan",
                        lambda m: [(A.OLLAMA_LOCAL_URL, (m or "").split(",")[0])])
    monkeypatch.setattr(A, "warn_if_model_on_cpu", lambda *a, **k: [])
    return posts


def test_refino_nativo_nao_envia_pseudo_c_ao_openrouter(monkeypatch, tmp_path):
    from backend.unpackers.decompilers import llm_refiner
    posts = _rede_dublada(monkeypatch)
    assert "openrouter" in A._resolve_provider_chain()  # pré-condição: OpenRouter na chain

    monkeypatch.setenv("ENABLE_NATIVE_REFINE", "true")
    monkeypatch.setenv("MODELO_NATIVE_REFINE", "llm4decompile-6.7b")
    (tmp_path / "sub_401000.c").write_text(
        "int sub_401000(int a1, int a2) { return a1 + a2; } /* SEGREDO */", encoding="utf-8")

    rr = llm_refiner.refine_dir(tmp_path)

    assert not [u for u in posts if "openrouter.ai" in u], posts
    assert rr.files_refined == 1
    assert "soma" in (tmp_path / "sub_401000.c").read_text(encoding="utf-8")


def test_call_ollama_text_aceita_local_model_hint(monkeypatch):
    """Chamador air-gapped pode FORÇAR a chain local, qualquer que seja o nome."""
    posts = _rede_dublada(monkeypatch)
    texto = A._call_ollama_text("pseudo-C", model="vendor/modelo-qualquer", local_model_hint=True)
    assert texto
    assert not [u for u in posts if "openrouter.ai" in u], posts
