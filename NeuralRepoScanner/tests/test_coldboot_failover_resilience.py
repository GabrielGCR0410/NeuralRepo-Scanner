"""Regressão — resiliência do failover no COLD BOOT (host remoto desligado).

Problema (b): com o host primário (o remoto) offline e o openrouter sem
créditos, TODA análise falhava com "Todos os 1 providers falharam.", mesmo com
modelos capazes presentes localmente (servidos pelo host local).

Três defeitos compostos:
  1) chain de 1 provider (ollama) -> erro de topo é o genérico
     "Todos os N providers falharam.", que NÃO carrega sinal escalável;
  2) fallback geral escolhia o menor não-embed = um 'coder' (JSON ruim p/ análise);
  3) o escalonamento só inspecionava o erro de TOPO; o motivo real ("não
     encontrado"/"JSON invalido") ficava enterrado em res["providers_tried"],
     então o for quebrava no 1º candidato e nunca chegava ao instruct bom.

Testes DETERMINÍSTICOS (monkeypatch, SEM rede/Ollama real) cobrindo o código que
resolve cada defeito:
  - _call_ollama_with_escalation escala quando o sinal real está só em
    providers_tried e o topo é o genérico;
  - _pick_general_fallback prefere instruct a coder quando ambos existem;
  - coder ainda vence embed quando é o único não-embed.
"""
from __future__ import annotations

from unittest.mock import patch

from backend import llm_analyzer


# ===========================================================
# Defeito 3: escalada a partir de erro ENTERRADO em providers_tried
# ===========================================================

def test_escala_quando_sinal_real_so_em_providers_tried_modelo_nao_encontrado():
    """Topo genérico ("Todos os 1 providers falharam.") + motivo real ("não
    encontrado") enterrado em providers_tried -> deve escalar para o 2º candidato.

    Reproduz o cold boot: 1º candidato (modelo ausente local) falha com o erro de
    topo genérico do _call_llm_with_fallback; o sinal escalável "não encontrado"
    só aparece dentro de providers_tried.
    """
    chamados = []

    def fake_chain(prompt, mode="json", model=None, num_predict=1536, progress_callback=None):
        chamados.append(model)
        if model == "llama3.1:8b":
            # Erro de TOPO genérico; motivo real ENTERRADO em providers_tried.
            return {
                "success": False,
                "error": "Todos os 1 providers falharam.",
                "providers_tried": [
                    {"provider": "ollama", "error": "modelo 'llama3.1:8b' não encontrado"},
                ],
            }
        return {"success": True, "data": {"ok": "instruct"}, "provider": "ollama"}

    with patch.object(llm_analyzer, "_call_llm_with_fallback", side_effect=fake_chain), \
         patch.object(llm_analyzer, "check_context_size",
                      return_value={"limit": 128000, "estimated_input_tokens": 100,
                                    "reserved_output_tokens": 1536}):
        res = llm_analyzer._call_ollama_with_escalation(
            "prompt", models_csv="llama3.1:8b,llama3.2:latest")

    assert chamados == ["llama3.1:8b", "llama3.2:latest"]
    assert res["data"] == {"ok": "instruct"}
    assert res["_model_used"] == "llama3.2:latest"
    assert res["_escalated"] is True


def test_escala_quando_json_invalido_enterrado_no_segundo_candidato():
    """Topo genérico + 'JSON invalido (bruto: ...)' enterrado -> escala para o 3º.

    Reproduz o defeito 2+3 combinados: o fallback geral cai num coder que devolve
    JSON pobre; o sinal "json invalido" só aparece em providers_tried, mas a
    varredura deve achá-lo e escalar até o instruct que produz JSON válido.
    """
    chamados = []

    def fake_chain(prompt, mode="json", model=None, num_predict=1536, progress_callback=None):
        chamados.append(model)
        if model in ("llama3.1:8b", "qwen2.5-coder:3b"):
            return {
                "success": False,
                "error": "Todos os 1 providers falharam.",
                "providers_tried": [
                    {"provider": "ollama",
                     "error": f"JSON invalido (bruto: ... do {model})"},
                ],
            }
        return {"success": True, "data": {"ok": "final"}, "provider": "ollama"}

    with patch.object(llm_analyzer, "_call_llm_with_fallback", side_effect=fake_chain), \
         patch.object(llm_analyzer, "check_context_size",
                      return_value={"limit": 128000, "estimated_input_tokens": 100,
                                    "reserved_output_tokens": 1536}):
        res = llm_analyzer._call_ollama_with_escalation(
            "prompt", models_csv="llama3.1:8b,qwen2.5-coder:3b,llama3.2:latest")

    assert chamados == ["llama3.1:8b", "qwen2.5-coder:3b", "llama3.2:latest"]
    assert res["data"] == {"ok": "final"}
    assert res["_model_used"] == "llama3.2:latest"


def test_pior_caso_chamadas_limitadas_ao_numero_de_candidatos():
    """Teto (blocker b-3): no pior caso (todos falham com sinal escalável), o nº
    de _call_llm_with_fallback é EXATAMENTE len(candidates) — sem loop infinito.
    """
    chamados = []

    def fake_chain(prompt, mode="json", model=None, num_predict=1536, progress_callback=None):
        chamados.append(model)
        return {
            "success": False,
            "error": "Todos os 1 providers falharam.",
            "providers_tried": [
                {"provider": "ollama", "error": "modelo não encontrado"},
            ],
        }

    candidatos = "a:8b,b:3b,c:latest"
    with patch.object(llm_analyzer, "_call_llm_with_fallback", side_effect=fake_chain), \
         patch.object(llm_analyzer, "check_context_size",
                      return_value={"limit": 128000, "estimated_input_tokens": 100,
                                    "reserved_output_tokens": 1536}):
        res = llm_analyzer._call_ollama_with_escalation("prompt", models_csv=candidatos)

    assert chamados == ["a:8b", "b:3b", "c:latest"]
    assert len(chamados) == len(candidatos.split(","))
    assert "error" in res
    assert res["_models_tried"] == ["a:8b", "b:3b", "c:latest"]


# ===========================================================
# Defeito 2: fallback geral prefere instruct a coder
# ===========================================================

def test_pick_general_fallback_prefere_instruct_a_coder():
    """Com instruct e coder presentes, o instruct generalista (mesmo um pouco
    maior) vence o coder no fallback geral — coder gera JSON pobre na análise."""
    models = [
        {"name": "qwen2.5-coder:3b", "size": 1_930_000_000},
        {"name": "llama3.2:latest", "size": 2_020_000_000},
        {"name": "bge-m3:latest", "size": 1_150_000_000},   # embed, descartado
    ]
    assert llm_analyzer._pick_general_fallback(models) == "llama3.2:latest"


def test_pick_general_fallback_coder_vence_embed():
    """Coder ainda é escolhido quando é o ÚNICO não-embed (melhor que embedding)."""
    models = [
        {"name": "nomic-embed-text:latest", "size": 270_000_000},  # menor, mas embed
        {"name": "qwen2.5-coder:3b", "size": 1_930_000_000},
    ]
    assert llm_analyzer._pick_general_fallback(models) == "qwen2.5-coder:3b"


def test_pick_general_fallback_menor_instruct_entre_instructs():
    """Entre dois instruct (mesmo tier), o MENOR vence (mais rápido a completar)."""
    models = [
        {"name": "llama3-instruct-8b:latest", "size": 4_700_000_000},
        {"name": "llama3.2:latest", "size": 2_020_000_000},
    ]
    assert llm_analyzer._pick_general_fallback(models) == "llama3.2:latest"
