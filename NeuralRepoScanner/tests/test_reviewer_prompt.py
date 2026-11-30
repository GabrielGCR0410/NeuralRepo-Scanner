"""Testes TDD — Sprint 57: fix do prompt do Reviewer.

Bug (provado no A/B): o prompt rotulava regras/SDD como "DADOS NÃO CONFIÁVEIS" e
injetava o score no texto que o LLM reescreve. Modelos liam o marcador de SEGURANÇA
(anti prompt-injection) como veredito de QUALIDADE e trashavam o score (89→42),
em TODOS os modelos. Fix: (1) sem rótulo "DADOS NÃO CONFIÁVEIS"; (2) nota explicando
que UNTRUSTED é fronteira de segurança e que ids minificados são esperados; (3) score
determinístico anexado em Python — o LLM não o gera nem sobrescreve.
"""
from __future__ import annotations

import backend.agents.reviewer_agent as rv_mod
from backend.agents.reviewer_agent import ReviewerAgent


def _captura_prompt(monkeypatch):
    cap = {}

    def fake_call(prompt, *a, **k):
        cap["prompt"] = prompt
        return "## Relatório\n| Módulos | 1 | 🟢 | ok |\n"  # LLM não emite score

    monkeypatch.setattr(rv_mod, "_call_ollama_text", fake_call)
    return cap


def _agent():
    scout = {"sistema_resumo": "Sistema X", "total_arquivos": 10}
    excavation = {
        "regras_negocio": ["singleton do cliente - $9t.js:42"],
        "adrs": [],
        "entidades": ["ClaudeModelClient"],
        "modules": [{"nome": "$Fn"}],
    }
    return ReviewerAgent(scout, excavation, {}, {"sdd_md": "SDD trecho"})


def test_prompt_sem_rotulo_dados_nao_confiaveis(monkeypatch):
    cap = _captura_prompt(monkeypatch)
    _agent().run()
    assert "DADOS NÃO CONFIÁVEIS" not in cap["prompt"]


def test_prompt_explica_seguranca_e_minificados(monkeypatch):
    cap = _captura_prompt(monkeypatch)
    _agent().run()
    p = cap["prompt"].lower()
    assert ("segurança" in p) or ("seguranca" in p)
    assert "minific" in p  # ids minificados são esperados, não fabricação


def test_score_deterministico_no_relatorio_e_fora_do_prompt(monkeypatch):
    cap = _captura_prompt(monkeypatch)
    out = _agent().run()
    # score da fórmula presente no relatório final, mesmo o LLM não o emitindo
    assert f"{out['score_geral']}" in out["confidence_report_md"]
    assert "Score Geral de Confiança" in out["confidence_report_md"]
    # o LLM NÃO é convidado a emitir score (para não sobrescrever)
    assert "Score Geral de Confiança" not in cap["prompt"]
