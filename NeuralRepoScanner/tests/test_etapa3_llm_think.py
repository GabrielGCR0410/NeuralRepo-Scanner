"""Etapa 3 (llm-analyzer#2) — a extração de JSON lia o texto do <think>.

ACHADO: em `extract_json` o recorte por chaves (passo 4) rodava no texto CRU, não
no texto sem <think>, e um <think> que nunca fecha (geração truncada no meio do
raciocínio) não era tratado:
  A. <think> com chaves + prosa + JSON válido  -> None (todos os modelos falham);
  B. <think> truncado com um RASCUNHO {"seguro": "Sim"...} -> o rascunho virava o
     veredito, sem escalonamento;
  C. prosa com '[demo]' antes do objeto -> ramo de array escolhido -> None.
O caminho de texto (OllamaProvider.call_text e _translate_text_to_ptbr) devolvia o
próprio raciocínio '<think>...' como resposta/tradução.

Air-gapped: HTTP do Ollama dublado.
"""
from __future__ import annotations

import json

import pytest

from backend import llm_analyzer as A
from backend import llm_providers as P

VALIDO = {"repositorio": "demo", "descricao_simplificada": "Faz X.", "seguro": "Não",
          "nivel_risco": "Alto", "riscos": ["a", "b"]}
RASCUNHO_TRUNCADO = ('<think>Rascunho: {"repositorio":"demo","seguro":"Sim","nivel_risco":"Baixo"}. '
                     'Mas espera, preciso rever a segurança porque')


# ---------------------------------------------------------------------------
# extract_json
# ---------------------------------------------------------------------------

def test_a_think_com_chaves_seguido_de_prosa_e_json():
    texto = ('<think>O formato pedido é {"repositorio": ..., "seguro": ...}</think>\n'
             "Segue a análise:\n" + json.dumps(VALIDO))
    assert P.extract_json(texto) == VALIDO


def test_b_think_truncado_com_rascunho_nao_vira_resposta():
    assert P.extract_json(RASCUNHO_TRUNCADO) is None


def test_b_think_truncado_depois_de_um_bloco_fechado():
    assert P.extract_json("<think>a</think>\n" + RASCUNHO_TRUNCADO) is None


def test_c_colchetes_na_prosa_antes_do_objeto():
    texto = "Análise do repositório [demo]:\n" + json.dumps(VALIDO)
    assert P.extract_json(texto) == VALIDO


@pytest.mark.parametrize("prosa", ["[todo]", "[nota]", "[fix]", "[ ok ]"])
def test_c_colchetes_com_palavra_que_parece_literal_json(prosa):
    # 't'/'n'/'f' só abrem array JSON se forem true/null/false de verdade.
    texto = f"Veja {prosa} antes:\n" + json.dumps(VALIDO)
    assert P.extract_json(texto) == VALIDO


def test_chaves_de_placeholder_na_prosa_antes_do_objeto():
    texto = "Formato {chave: valor}. Resposta:\n" + json.dumps(VALIDO)
    assert P.extract_json(texto) == VALIDO


def test_array_com_prosa_continua_funcionando():
    assert P.extract_json('Aqui: [{"i": 0, "relevancia": 8}, {"i": 1, "relevancia": 3}]') == [
        {"i": 0, "relevancia": 8}, {"i": 1, "relevancia": 3}]
    assert P.extract_json('Aqui: [{"i": 0, "relevancia": 8}]') == [{"i": 0, "relevancia": 8}]


def test_objeto_truncado_continua_invalido_mesmo_com_array_interno():
    # Sem '}' de fechamento: truncado. NÃO pode devolver o array interno.
    assert P.extract_json('Segue: {"repositorio": "x", "riscos": [{"a": 1}], "seguro": "Si') is None


def test_think_citado_dentro_de_um_valor_nao_e_removido():
    puro = {"descricao": "remove a tag <think> do texto"}
    assert P.extract_json(json.dumps(puro)) == puro
    assert P.extract_json("Segue:\n" + json.dumps(puro)) == puro


def test_bloco_markdown_dentro_do_think_e_ignorado():
    texto = ('<think>Exemplo:\n```json\n{"seguro": "Sim"}\n```\n</think>\n'
             "```json\n" + json.dumps(VALIDO) + "\n```")
    assert P.extract_json(texto) == VALIDO


# ---------------------------------------------------------------------------
# OllamaProvider (json e texto) e ponta a ponta
# ---------------------------------------------------------------------------

class _Stream:
    status_code = 200

    def __init__(self, texto: str):
        self._texto = texto

    def iter_lines(self):
        yield json.dumps({"response": self._texto, "done": False}).encode()
        yield json.dumps({"response": "", "done": True}).encode()

    def close(self):
        pass


def _ollama(monkeypatch, respostas: dict):
    pedidos = []

    def fake_post(url, json=None, **kw):
        pedidos.append(json["model"])
        return _Stream(respostas[json["model"]])

    monkeypatch.setattr(P.requests, "post", fake_post)
    monkeypatch.setattr(A, "build_ollama_attempt_plan",
                        lambda m: [("http://remoto", "r1:32b"), ("http://local", "small:3b")])
    return pedidos


def test_call_json_think_truncado_faz_failover(monkeypatch):
    pedidos = _ollama(monkeypatch, {"r1:32b": RASCUNHO_TRUNCADO, "small:3b": json.dumps(VALIDO)})
    res = P.OllamaProvider().call_json("prompt", model="r1:32b")
    assert pedidos == ["r1:32b", "small:3b"]
    assert res["success"] is True and res["data"] == VALIDO


def test_call_text_think_truncado_faz_failover(monkeypatch):
    pedidos = _ollama(monkeypatch, {
        "r1:32b": "<think>The user wants a translation. Let me think about how to render",
        "small:3b": "# Blueprint\n\nTexto final."})
    res = P.OllamaProvider().call_text("prompt", model="r1:32b")
    assert pedidos == ["r1:32b", "small:3b"]
    assert res["success"] is True
    assert res["text"] == "# Blueprint\n\nTexto final."


def test_traducao_com_think_truncado_devolve_o_original(monkeypatch):
    monkeypatch.setattr(A, "_call_ollama_text",
                        lambda *a, **k: "<think>The user wants a translation. Let me think")
    assert A._translate_text_to_ptbr("Hello world") == "Hello world"


def test_traducao_remove_think_fechado(monkeypatch):
    monkeypatch.setattr(A, "_call_ollama_text", lambda *a, **k: "<think>pensando</think>\nOlá mundo")
    assert A._translate_text_to_ptbr("Hello world") == "Olá mundo"


def test_analyze_repository_rascunho_truncado_escala(monkeypatch):
    """Ponta a ponta: o rascunho 'Sim/Baixo' do <think> truncado não é o veredito."""
    chamados = []

    def fake_chain(prompt, mode="json", model=None, num_predict=1536, progress_callback=None):
        chamados.append(model)
        bruto = RASCUNHO_TRUNCADO if len(chamados) == 1 else json.dumps(VALIDO)
        data = P.extract_json(bruto)
        if data is None:
            return {"success": False, "error": "Todos os 1 providers falharam.",
                    "providers_tried": [{"provider": "ollama", "error": f"JSON invalido (bruto: {bruto[:50]})"}]}
        return {"success": True, "data": data, "provider": "ollama", "model": model}

    monkeypatch.setattr(A, "_call_llm_with_fallback", fake_chain)
    monkeypatch.setattr(A, "check_context_size", lambda *a, **k: {
        "limit": 128000, "estimated_input_tokens": 10, "reserved_output_tokens": 10})
    res = A.analyze_repository({"name": "demo", "readme": "Biblioteca.", "file_tree": []}, "ctx")
    assert len(chamados) == 2
    assert res["success"] is True
    assert res["data"]["seguro"] == "Não"


def test_extract_json_morto_do_llm_analyzer_foi_removido():
    """A cópia morta (e com os mesmos bugs, além de TypeError em None) saiu."""
    assert not hasattr(A, "_extract_json")
