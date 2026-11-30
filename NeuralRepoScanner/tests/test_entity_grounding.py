"""Testes TDD — Sprint 51, Bloco 1: helper de grounding de entidades.

`backend/agents/entity_grounding.py` ancora entidades de domínio contra o
knowledge graph (AST). Determinístico, sem LLM. Combate as entidades-fantasma
(Usuario/Produto/Categoria/Pedido) que o LLM alucina quando recebe lista vazia.

Filosofia: estende o Verifier/Tracer (Sprint 49) da auditoria-depois para a
prevenção-antes.
"""
from __future__ import annotations

import pytest


def _grafo(*nodes):
    return {"nodes": list(nodes)}


def _node(nome, tipo="class", arquivo="models.py", linha=10):
    return {"tipo": tipo, "nome": nome, "arquivo": arquivo, "linha": linha}


# ---------------------------------------------------------------------
# ground_entidades — caminho feliz e descarte de órfãs
# ---------------------------------------------------------------------

def test_entidade_com_ancora_no_grafo_passa():
    from backend.agents.entity_grounding import ground_entidades

    grafo = _grafo(_node("Auction", arquivo="auctions.py", linha=12))
    out = ground_entidades([{"nome": "Auction", "atributos": ["id"]}], grafo)

    assert len(out["ancoradas"]) == 1
    assert out["ancoradas"][0]["nome"] == "Auction"
    assert out["orfas"] == []


def test_entidade_ancorada_carrega_arquivo_linha():
    """A âncora deve trazer arquivo:linha do símbolo real (rastreabilidade S49)."""
    from backend.agents.entity_grounding import ground_entidades

    grafo = _grafo(_node("Bid", arquivo="bidding.py", linha=42))
    out = ground_entidades([{"nome": "Bid"}], grafo)

    ancora = out["ancoradas"][0]["_ancora"]
    assert ancora["arquivo"] == "bidding.py"
    assert ancora["linha"] == 42


def test_entidades_sem_ancora_no_grafo_sao_descartadas():
    """Entidades sem símbolo real no grafo → órfãs (possível alucinação)."""
    from backend.agents.entity_grounding import ground_entidades

    grafo = _grafo(_node("Auction", arquivo="auctions.py"))
    entidades = [{"nome": "Auction"}, {"nome": "Produto"}, {"nome": "Pedido"}]
    out = ground_entidades(entidades, grafo)

    nomes_ancorados = [e["nome"] for e in out["ancoradas"]]
    assert nomes_ancorados == ["Auction"]
    assert set(out["orfas"]) == {"Produto", "Pedido"}


def test_ancora_por_caminho_quando_simbolo_minificado():
    """Bundle minificado: `MCP` não casa nenhum símbolo (`kKA`/`$Hn`), mas casa o
    diretório `mcp-runtime/` → ancorada via caminho (fallback). `Produto` (fantasma)
    não casa nem símbolo nem caminho → continua órfã (defesa anti-fantasma intacta)."""
    from backend.agents.entity_grounding import ground_entidades

    grafo = _grafo(
        _node("kKA", tipo="function", arquivo=".vite/build/mcp-runtime/directMcpHost/entry.js", linha=17),
        _node("$Hn", tipo="class", arquivo=".vite/build/index/$Hn.js", linha=10),
    )
    out = ground_entidades([{"nome": "MCP"}, {"nome": "Produto"}], grafo)

    nomes = [e["nome"] for e in out["ancoradas"]]
    assert "MCP" in nomes
    mcp = next(e for e in out["ancoradas"] if e["nome"] == "MCP")
    assert mcp["_ancora"]["via"] == "caminho"
    assert "mcp-runtime" in mcp["_ancora"]["arquivo"]
    assert out["orfas"] == ["Produto"]


def test_match_por_simbolo_tem_prioridade_sobre_caminho():
    """Símbolo casado por NOME marca via=simbolo (não cai no fallback de caminho)."""
    from backend.agents.entity_grounding import ground_entidades

    grafo = _grafo(_node("Auction", tipo="class", arquivo="src/qualquer/svc.js", linha=5))
    out = ground_entidades([{"nome": "Auction"}], grafo)
    assert out["ancoradas"][0]["_ancora"]["via"] == "simbolo"


def test_lista_vazia_resulta_em_ancoradas_vazias():
    from backend.agents.entity_grounding import ground_entidades

    out = ground_entidades([], _grafo(_node("User")))
    assert out["ancoradas"] == []
    assert out["orfas"] == []


def test_ecommerce_fantasma_e_totalmente_descartado():
    """Regressão do bug do Gemini: app sem domínio (Electron) — nenhum dos
    nós de e-commerce existe no grafo, então todos viram órfãos."""
    from backend.agents.entity_grounding import ground_entidades

    # Grafo de um app Electron: só renderer/ui, nenhuma entidade de domínio.
    grafo = _grafo(
        _node("renderer", tipo="module", arquivo="app/renderer.js"),
        _node("WindowManager", tipo="class", arquivo="app/window.js"),
    )
    fantasmas = [{"nome": "Usuario"}, {"nome": "Produto"},
                 {"nome": "Categoria"}, {"nome": "Pedido"}]
    out = ground_entidades(fantasmas, grafo)

    assert out["ancoradas"] == []
    assert set(out["orfas"]) == {"Usuario", "Produto", "Categoria", "Pedido"}


# ---------------------------------------------------------------------
# Plural/singular within-language e nomes simples
# ---------------------------------------------------------------------

def test_plural_da_entidade_casa_classe_singular():
    from backend.agents.entity_grounding import ground_entidades

    grafo = _grafo(_node("User", arquivo="user.py"))
    out = ground_entidades([{"nome": "Users"}], grafo)
    assert [e["nome"] for e in out["ancoradas"]] == ["Users"]


def test_entidade_string_simples_e_aceita():
    """Aceita entidade como string (não só dict)."""
    from backend.agents.entity_grounding import ground_entidades

    grafo = _grafo(_node("Order", arquivo="order.py"))
    out = ground_entidades(["Order", "Inexistente"], grafo)
    assert [e["nome"] for e in out["ancoradas"]] == ["Order"]
    assert out["orfas"] == ["Inexistente"]


# ---------------------------------------------------------------------
# Grafo indisponível → pass-through (regressão zero)
# ---------------------------------------------------------------------

def test_grafo_indisponivel_faz_passthrough():
    """Sem grafo não dá para validar — devolve entidades como vieram e sinaliza."""
    from backend.agents.entity_grounding import ground_entidades

    entidades = [{"nome": "Qualquer"}]
    out = ground_entidades(entidades, {})
    assert out["graph_indisponivel"] is True
    assert out["ancoradas"] == entidades
    assert out["orfas"] == []


def test_grafo_sem_nodes_faz_passthrough():
    from backend.agents.entity_grounding import ground_entidades

    out = ground_entidades([{"nome": "X"}], {"nodes": []})
    assert out["graph_indisponivel"] is True
    assert len(out["ancoradas"]) == 1


# ---------------------------------------------------------------------
# Helpers de saída honesta
# ---------------------------------------------------------------------

def test_lacuna_entidades_md_lista_orfas_descartadas():
    from backend.agents.entity_grounding import lacuna_entidades_md

    md = lacuna_entidades_md(["Produto", "Pedido"])
    assert "LACUNA" in md
    assert "Produto" in md and "Pedido" in md


def test_lacuna_entidades_md_sem_orfas_ainda_e_honesta():
    from backend.agents.entity_grounding import lacuna_entidades_md

    md = lacuna_entidades_md([])
    assert "LACUNA" in md


def test_erd_lacuna_mermaid_e_erdiagram_valido():
    from backend.agents.entity_grounding import erd_lacuna_mermaid

    erd = erd_lacuna_mermaid()
    assert erd.strip().startswith("erDiagram")
    # Não deve conter nenhuma entidade de e-commerce fantasma.
    for fantasma in ("Usuario", "Produto", "Categoria", "Pedido"):
        assert fantasma not in erd
