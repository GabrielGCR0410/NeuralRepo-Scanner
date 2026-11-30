"""Testes TDD — Sprint 51, Bloco 2: gate anti-alucinação nos agentes de saída.

Garante que Architect (ERD/fase 4B), Writer (§5.1) e DataMaster NÃO peçam
ERD/entidades ao LLM quando NÃO há entidade ancorada no knowledge graph —
emitindo uma LACUNA honesta em vez do ERD genérico de e-commerce.

Convenção de mock da suíte: os agentes chamam `_call_ollama`/`_call_ollama_text`
via wrapper de lookup tardio (`agents/_helpers.py`), então patcheamos
`backend.reversa_agents._call_ollama[_text]` e o efeito propaga.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest


# Marcadores de prompt para distinguir as chamadas LLM por fase.
_ERD_MARK = "Arquiteto de Dados"          # prompt_erd (Architect fase 4B)
_ENTIDADES_MARK = "entidade de dominio"   # prompt_entidades (Writer §5.1)


# =====================================================================
# Architect — fase 4B (ERD)
# =====================================================================

def test_architect_nao_chama_llm_de_erd_sem_entidades_ancoradas():
    from backend.reversa_agents import ArchitectAgent

    scout = {
        "sistema_resumo": "App Electron de chat.",
        "tech_stack": ["JavaScript", "Electron"],
        "_graph": {"nodes": [
            {"id": "app/renderer", "tipo": "module", "nome": "renderer", "arquivo": "app/renderer.js"},
        ], "edges": []},
    }
    excavation = {"entidades": [], "modules": [{"nome": "renderer", "arquivo": "app/renderer.js"}],
                  "regras_negocio": [], "adrs": []}

    prompts_json = []

    def fake_json(prompt, **kw):
        prompts_json.append(prompt)
        if _ERD_MARK in prompt or "erd_mermaid" in prompt:
            # Se o gate falhar e a ERD for chamada, o LLM devolveria o fantasma.
            return {"success": True, "data": {
                "erd_mermaid": "erDiagram\n    USUARIO ||--o{ PEDIDO : faz",
                "spec_impact_matrix_md": "fantasma"}}
        return {"success": True, "data": {
            "c4_context": "graph TD\n    A-->B", "c4_containers": "x", "c4_components": "y"}}

    with patch("backend.reversa_agents._call_ollama_text", return_value=""), \
         patch("backend.reversa_agents._call_ollama", side_effect=fake_json):
        result = ArchitectAgent(excavation, scout).run()

    # O gate impede a chamada do LLM de ERD.
    assert not any(_ERD_MARK in p for p in prompts_json), "ERD não deveria ter sido pedida ao LLM"
    # A saída é uma LACUNA honesta, sem o fantasma de e-commerce.
    assert "PEDIDO" not in result["erd_mermaid"]
    assert "USUARIO" not in result["erd_mermaid"]
    assert "SEM_ENTIDADES_ANCORADAS" in result["erd_mermaid"]


def test_architect_gera_erd_quando_entidades_ancoradas():
    """Caminho normal: entidades reais no grafo → ERD é gerado normalmente."""
    from backend.reversa_agents import ArchitectAgent

    scout = {
        "sistema_resumo": "Sistema de leilões.",
        "tech_stack": ["Python", "FastAPI"],
        "_graph": {"nodes": [
            {"id": "auctions", "tipo": "class", "nome": "Auction", "arquivo": "auctions.py", "linha": 10},
            {"id": "bids", "tipo": "class", "nome": "Bid", "arquivo": "bidding.py", "linha": 5},
        ], "edges": []},
    }
    excavation = {"entidades": [{"nome": "Auction"}, {"nome": "Bid"}],
                  "modules": [{"nome": "auctions", "arquivo": "auctions.py"}],
                  "regras_negocio": [], "adrs": []}

    prompts_json = []

    def fake_json(prompt, **kw):
        prompts_json.append(prompt)
        if _ERD_MARK in prompt or "erd_mermaid" in prompt:
            return {"success": True, "data": {
                "erd_mermaid": "erDiagram\n    Auction ||--o{ Bid : has",
                "spec_impact_matrix_md": "| Mod | Ent |"}}
        return {"success": True, "data": {
            "c4_context": "graph TD\n    A-->B", "c4_containers": "x", "c4_components": "y"}}

    with patch("backend.reversa_agents._call_ollama_text", return_value=""), \
         patch("backend.reversa_agents._call_ollama", side_effect=fake_json):
        result = ArchitectAgent(excavation, scout).run()

    assert any(_ERD_MARK in p for p in prompts_json), "ERD deveria ter sido gerada"
    assert "Auction" in result["erd_mermaid"]
    assert "Bid" in result["erd_mermaid"]


# =====================================================================
# Writer — §5.1 Entidades
# =====================================================================

def _scout_sem_dominio():
    return {
        "sistema_resumo": "App Electron de chat (renderer minificado).",
        "tech_stack": ["JavaScript", "Electron"],
        "_repo_name": "ChatApp",
        "_graph": {"nodes": [
            {"id": "app/renderer", "tipo": "module", "nome": "renderer", "arquivo": "app/renderer.js"},
            {"id": "win", "tipo": "class", "nome": "WindowManager", "arquivo": "app/window.js", "linha": 3},
        ], "edges": [], "totais": {}},
    }


def test_writer_secao5_emite_lacuna_sem_entidades_ancoradas():
    from backend.reversa_agents import WriterAgent

    excavation = {"entidades": [], "modules": [{"nome": "renderer", "arquivo": "app/renderer.js"}],
                  "regras_negocio": [], "adrs": [], "data_dictionary_md": "", "flowchart_mermaid": ""}
    architecture = {"erd_mermaid": "", "c4_context": "", "c4_containers": "", "c4_components": "",
                    "spec_impact_matrix_md": ""}

    prompts = []

    def fake_text(prompt, **kw):
        prompts.append(prompt)
        if _ENTIDADES_MARK in prompt:
            # O gate deve impedir esta chamada; se chegar aqui, devolve fantasma.
            return "#### Entidade Usuario\n#### Entidade Produto\n#### Entidade Pedido\n"
        return "conteudo neutro"

    with patch("backend.reversa_agents._call_ollama_text", side_effect=fake_text), \
         patch("backend.reversa_agents._call_ollama",
               return_value={"success": False, "data": {}}):
        result = WriterAgent(_scout_sem_dominio(), excavation, architecture).run()

    bp = result["blueprint_md"]
    # Gate funcionou: a chamada de entidades nunca foi feita.
    assert not any(_ENTIDADES_MARK in p for p in prompts)
    # §5.1 traz LACUNA honesta.
    assert "LACUNA" in bp
    # Nenhum fantasma de e-commerce no Blueprint.
    for fantasma in ("Produto", "Categoria", "Pedido"):
        assert fantasma not in bp, f"fantasma '{fantasma}' vazou no Blueprint"


def test_writer_nao_credita_score_de_entidades_fantasma():
    """Score §19 não deve contar entidades que não existem no código."""
    from backend.reversa_agents import WriterAgent

    excavation = {"entidades": [], "modules": [], "regras_negocio": [], "adrs": [],
                  "data_dictionary_md": "", "flowchart_mermaid": ""}
    architecture = {"erd_mermaid": "", "c4_context": "", "c4_containers": "",
                    "c4_components": "", "spec_impact_matrix_md": ""}

    with patch("backend.reversa_agents._call_ollama_text", return_value="x"), \
         patch("backend.reversa_agents._call_ollama", return_value={"success": False, "data": {}}):
        result = WriterAgent(_scout_sem_dominio(), excavation, architecture).run()

    bp = result["blueprint_md"]
    assert "| Entidades de dominio | 0 |" in bp


def test_writer_gera_entidades_quando_ancoradas():
    """Caminho normal: entidades reais no grafo → §5.1 gerada pelo LLM."""
    from backend.reversa_agents import WriterAgent

    scout = {
        "sistema_resumo": "Sistema de leilões.",
        "tech_stack": ["Python"],
        "_repo_name": "Leiloes",
        "_graph": {"nodes": [
            {"id": "auctions", "tipo": "class", "nome": "Auction", "arquivo": "auctions.py", "linha": 10},
        ], "edges": [], "totais": {}},
    }
    excavation = {"entidades": [{"nome": "Auction", "atributos": ["id", "valor"]}],
                  "modules": [{"nome": "auctions", "arquivo": "auctions.py"}],
                  "regras_negocio": [], "adrs": [], "data_dictionary_md": "", "flowchart_mermaid": ""}
    architecture = {"erd_mermaid": "erDiagram\n    Auction { string id }", "c4_context": "",
                    "c4_containers": "", "c4_components": "", "spec_impact_matrix_md": ""}

    prompts = []

    def fake_text(prompt, **kw):
        prompts.append(prompt)
        if _ENTIDADES_MARK in prompt:
            return "#### Entidade Auction\n| id | int | PK |"
        return "neutro"

    with patch("backend.reversa_agents._call_ollama_text", side_effect=fake_text), \
         patch("backend.reversa_agents._call_ollama", return_value={"success": False, "data": {}}):
        result = WriterAgent(scout, excavation, architecture).run()

    assert any(_ENTIDADES_MARK in p for p in prompts), "§5.1 deveria ter chamado o LLM"
    assert "Auction" in result["blueprint_md"]


# =====================================================================
# DataMaster — filtra hints de entidade para as ancoradas
# =====================================================================

def test_data_master_filtra_hints_de_entidade_para_ancoradas():
    from backend.reversa_agents import DataMasterAgent

    scout = {"sistema_resumo": "Sistema X",
             "_graph": {"nodes": [
                 {"id": "u", "tipo": "class", "nome": "User", "arquivo": "models.py", "linha": 1},
             ]}}
    excavation = {"entidades": [
        {"nome": "User", "atributos": ["id", "email"]},
        {"nome": "Produto", "atributos": ["preco"]},  # órfã — não existe no grafo
    ]}

    capturado = {}

    def fake_text(prompt, **kw):
        capturado["prompt"] = prompt
        return "## Data Master\n(ok)"

    agent = DataMasterAgent(repo_dir=Path("."), scout=scout, excavation=excavation)
    with patch.object(DataMasterAgent, "_coletar_artefatos_de_dados",
                      return_value="--- models.py ---\nclass User: pass\n"), \
         patch("backend.reversa_agents._call_ollama_text", side_effect=fake_text):
        agent.run()

    prompt = capturado["prompt"]
    assert "User" in prompt
    assert "Produto" not in prompt, "hint de entidade órfã (Produto) não deveria ir ao LLM"
