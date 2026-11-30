"""M-18 (grupo TRANSLATE) — `_translate_text_to_ptbr` delega a `_call_ollama_text`.

Contexto da correção: antes da M-18, `_translate_text_to_ptbr` fazia `requests.post`
manual contra `_resolve_model_and_host(MODELO_BUSCA)` e segurava o lock GLOBAL do
Ollama (`_acquire_llm_lock_or_fail()` sem argumento -> provider "ollama") durante
toda a chamada (timeout de leitura de até 300s). Isso:
  - serializava qualquer outra inferência Ollama por até 5 min; e
  - não tinha failover multi-host (se o host resolvido travasse, desistia).

A M-18 reescreve a função para delegar a `_call_ollama_text(prompt,
model=MODELO_BUSCA, num_predict=512)` — o MESMO caminho de `traduzir_solucoes_para_ptbr`
—, que passa por `_call_llm_with_fallback` (lock por-provider só em flight +
failover de hosts via `build_ollama_attempt_plan`).

Estes testes são determinísticos e air-gapped: monkeypatcham `_call_ollama_text`
e jamais tocam a rede. Garantem o caminho com failover, a ausência do lock global,
e o contrato preservado (strip de <think> + retorno do texto original em
falha/vazio).
"""
from __future__ import annotations

import backend.llm_analyzer as la
from backend.config import MODELO_BUSCA


def test_delega_para_call_ollama_text_com_modelo_busca_e_num_predict(monkeypatch):
    """Caminho feliz: usa `_call_ollama_text` com model=MODELO_BUSCA e num_predict=512."""
    chamadas: list[dict] = []

    def _fake_text(prompt, model=None, num_predict=3000):
        chamadas.append({"prompt": prompt, "model": model, "num_predict": num_predict})
        return "texto traduzido"

    monkeypatch.setattr(la, "_call_ollama_text", _fake_text)

    out = la._translate_text_to_ptbr("source text")

    assert out == "texto traduzido"
    assert len(chamadas) == 1, "deve fazer exatamente uma chamada ao LLM"
    assert chamadas[0]["model"] == MODELO_BUSCA, "deve usar MODELO_BUSCA (espelha traduzir_solucoes_para_ptbr)"
    assert chamadas[0]["num_predict"] == 512, "deve reservar 512 tokens de saída"
    # O conteúdo não-confiável vai embrulhado no prompt (defesa anti-injection preservada).
    assert "source text" in chamadas[0]["prompt"]


def test_nao_segura_lock_global_nem_usa_requests(monkeypatch):
    """A função NÃO pode mais adquirir o lock global do Ollama nem chamar requests.post.

    O lock por-provider passou a ser responsabilidade do OllamaProvider (só
    enquanto a request está em flight). Se `_translate_text_to_ptbr` ainda
    segurasse `_acquire_llm_lock_or_fail()` aqui, voltaríamos ao bug de
    serialização global.
    """
    lock_adquirido = {"flag": False}

    def _spy_lock(*args, **kwargs):
        lock_adquirido["flag"] = True
        # Reproduz a assinatura de context manager para falhar de forma óbvia
        # caso ainda seja usada (em vez de silenciosamente passar).
        raise AssertionError("_acquire_llm_lock_or_fail não deve ser chamado por _translate_text_to_ptbr (M-18)")

    def _boom_post(*args, **kwargs):
        raise AssertionError("requests.post não deve ser chamado por _translate_text_to_ptbr (M-18)")

    monkeypatch.setattr(la, "_acquire_llm_lock_or_fail", _spy_lock)
    monkeypatch.setattr(la.requests, "post", _boom_post)
    monkeypatch.setattr(la, "_call_ollama_text", lambda *a, **k: "ok")

    out = la._translate_text_to_ptbr("hello world")

    assert out == "ok"
    assert lock_adquirido["flag"] is False


def test_retorna_original_quando_llm_retorna_vazio(monkeypatch):
    """Contrato preservado: LLM devolvendo string vazia -> texto original."""
    monkeypatch.setattr(la, "_call_ollama_text", lambda *a, **k: "")
    original = "untranslated text"
    assert la._translate_text_to_ptbr(original) == original


def test_retorna_original_quando_llm_so_whitespace(monkeypatch):
    """LLM devolvendo só espaços/quebras -> texto original (cleaned vazio)."""
    monkeypatch.setattr(la, "_call_ollama_text", lambda *a, **k: "   \n\t  ")
    original = "untranslated text"
    assert la._translate_text_to_ptbr(original) == original


def test_retorna_original_em_falha_total_do_llm(monkeypatch):
    """`_call_ollama_text` devolve "" quando todos os providers falham
    (contrato dele). Aqui simulamos isso e exigimos o texto original de volta —
    ou seja, falha de LLM NÃO propaga exceção nem string vazia para o caller."""
    monkeypatch.setattr(la, "_call_ollama_text", lambda *a, **k: "")
    original = "Repo do GitHub [LOCAL] importante"
    assert la._translate_text_to_ptbr(original) == original


def test_strip_de_think_preservado(monkeypatch):
    """DeepSeek-R1 envolve raciocínio em <think>...</think>; deve ser removido."""
    monkeypatch.setattr(
        la,
        "_call_ollama_text",
        lambda *a, **k: "<think>raciocínio interno do modelo</think>\nTexto final traduzido",
    )
    assert la._translate_text_to_ptbr("x") == "Texto final traduzido"


def test_strip_de_think_multilinha(monkeypatch):
    """Bloco <think> com várias linhas (DOTALL) também é removido por completo."""
    raw = "<think>linha 1\nlinha 2\nlinha 3</think>Resultado"
    monkeypatch.setattr(la, "_call_ollama_text", lambda *a, **k: raw)
    assert la._translate_text_to_ptbr("x") == "Resultado"


def test_texto_vazio_curto_circuita_sem_chamar_llm(monkeypatch):
    """Entrada vazia/whitespace retorna sem invocar o LLM (guarda de entrada)."""
    def _boom(*args, **kwargs):
        raise AssertionError("não deve chamar o LLM para texto vazio")

    monkeypatch.setattr(la, "_call_ollama_text", _boom)
    assert la._translate_text_to_ptbr("") == ""
    assert la._translate_text_to_ptbr("   ") == "   "
    assert la._translate_text_to_ptbr(None) is None
