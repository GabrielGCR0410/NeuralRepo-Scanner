"""Testes TDD para TracerAgent (Sprint 27, Bloco 1).

Cobre: matching token-based entre requisitos e nodes do knowledge graph,
geração de links clicáveis via url_patterns (Sprint 18), formato Markdown
da matriz, e tratamento de lacunas (requisitos órfãos sem evidência).
"""
from __future__ import annotations

import pytest


# ---------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------

@pytest.fixture
def scout_with_graph():
    return {
        "_graph": {
            "nodes": [
                {"id": "1", "tipo": "class", "nome": "AuctionService", "arquivo": "backend/auctions.py", "linha": 42},
                {"id": "2", "tipo": "class", "nome": "BiddingEngine", "arquivo": "backend/bidding.py", "linha": 10},
                {"id": "3", "tipo": "class", "nome": "UserRepository", "arquivo": "backend/users.py", "linha": 5},
                {"id": "4", "tipo": "function", "nome": "place_bid", "arquivo": "backend/bidding.py", "linha": 80},
                {"id": "5", "tipo": "module", "nome": "auctions", "arquivo": "backend/auctions.py", "linha": 1},
            ],
            "edges": [],
        },
    }


@pytest.fixture
def archeo_with_regras():
    return {
        "regras_negocio": [
            "Lance só aceito se valor maior que o atual no Auction",
            "Usuário precisa estar autenticado para fazer bidding",
        ],
        "entidades": [{"nome": "Auction"}, {"nome": "User"}],
        "adrs": [],
    }


# ---------------------------------------------------------------------
# Matching token-based
# ---------------------------------------------------------------------

def test_tracer_encontra_evidencias_para_regras(scout_with_graph, archeo_with_regras):
    """Regra com palavra "Auction" deve casar com AuctionService em auctions.py."""
    from backend.reversa_agents import TracerAgent

    agent = TracerAgent(scout_with_graph, archeo_with_regras, {})
    result = agent.run()

    # 2 regras + 2 entidades = 4 rows mínimo
    assert result["total_requisitos"] >= 4
    assert result["requisitos_cobertos"] >= 2

    # Regra "Auction" tem que apontar para AuctionService
    regra_row = next(r for r in result["rows"] if "Lance só aceito" in r["requisito"])
    assert regra_row["evidencias"]
    arquivos = [ev["arquivo"] for ev in regra_row["evidencias"]]
    assert any("auctions.py" in a for a in arquivos)


def test_tracer_entidade_busca_proprio_nome(scout_with_graph, archeo_with_regras):
    """Entidade `Auction` deve achar AuctionService no grafo."""
    from backend.reversa_agents import TracerAgent

    agent = TracerAgent(scout_with_graph, archeo_with_regras, {})
    result = agent.run()

    auction_row = next(r for r in result["rows"] if r["requisito"] == "Entidade: Auction")
    assert auction_row["evidencias"]
    assert any("AuctionService" in ev["nome"] for ev in auction_row["evidencias"])


def test_tracer_requisito_orfao_quando_grafo_nao_tem_match():
    """Quando o requisito não casa com nada, fica marcado como órfão."""
    from backend.reversa_agents import TracerAgent

    scout = {"_graph": {"nodes": [
        {"id": "1", "tipo": "module", "nome": "config", "arquivo": "backend/config.py", "linha": 1}
    ], "edges": []}}
    archeo = {"regras_negocio": ["Pagamento via PIX exige confirmação assíncrona"], "entidades": []}

    agent = TracerAgent(scout, archeo, {})
    result = agent.run()

    row = result["rows"][0]
    assert row["evidencias"] == []
    assert result["requisitos_orfaos"] == 1
    assert "LACUNA" in result["traceability_matrix_md"]


def test_tracer_ancora_entidade_por_caminho_quando_simbolo_minificado():
    """Bundle minificado: símbolos são `kKA`/`$Hn` (não casam domínio), mas o nome
    do diretório/arquivo sim. `MCP` ancora em `mcp-runtime/` via CAMINHO (fallback),
    enquanto uma entidade sem match nem por nome nem por caminho continua órfã."""
    from backend.reversa_agents import TracerAgent

    scout = {"_graph": {"nodes": [
        {"id": "1", "tipo": "function", "nome": "kKA",
         "arquivo": ".vite/build/mcp-runtime/directMcpHost/entry.js", "linha": 17},
        {"id": "2", "tipo": "class", "nome": "$Hn",
         "arquivo": ".vite/build/index/$Hn.js", "linha": 10},
    ], "edges": []}}
    archeo = {"regras_negocio": [], "entidades": [{"nome": "MCP"}, {"nome": "Zztop"}]}

    agent = TracerAgent(scout, archeo, {})
    result = agent.run()

    mcp_row = next(r for r in result["rows"] if r["requisito"] == "Entidade: MCP")
    assert mcp_row["evidencias"]                                   # deixou de ser órfã
    assert mcp_row["evidencias"][0]["via"] == "caminho"            # ancorada por caminho (fallback)
    assert "mcp-runtime" in mcp_row["evidencias"][0]["arquivo"]
    assert "_(por caminho)_" in result["traceability_matrix_md"]   # marcada com transparência

    zz_row = next(r for r in result["rows"] if r["requisito"] == "Entidade: Zztop")
    assert zz_row["evidencias"] == []                              # sem caminho casável → órfã (anti-fantasma)


def test_tracer_match_por_nome_tem_prioridade_sobre_caminho():
    """Quando o símbolo casa por NOME, não cai para o fallback de caminho (via=simbolo)."""
    from backend.reversa_agents import TracerAgent

    scout = {"_graph": {"nodes": [
        {"id": "1", "tipo": "class", "nome": "AuctionService",
         "arquivo": "backend/random_dir/svc.py", "linha": 42},
    ], "edges": []}}
    archeo = {"regras_negocio": [], "entidades": [{"nome": "Auction"}]}

    result = TracerAgent(scout, archeo, {}).run()
    row = next(r for r in result["rows"] if r["requisito"] == "Entidade: Auction")
    assert row["evidencias"]
    assert row["evidencias"][0]["via"] == "simbolo"  # match por nome ganha; sem fallback


# ---------------------------------------------------------------------
# Links clicáveis (url_patterns Sprint 18)
# ---------------------------------------------------------------------

def test_tracer_gera_link_clicavel_quando_repo_url_e_github(scout_with_graph, archeo_with_regras):
    """Com repo_url do GitHub, evidências têm link `https://github.com/...`."""
    from backend.reversa_agents import TracerAgent

    agent = TracerAgent(
        scout_with_graph, archeo_with_regras, {},
        repo_url="https://github.com/sandeco/reversa",
        default_branch="main",
    )
    result = agent.run()

    # Pelo menos uma evidência tem link gerado
    todos_links = [ev.get("link", "") for row in result["rows"] for ev in row["evidencias"]]
    assert any("github.com/sandeco/reversa" in lnk for lnk in todos_links)
    # E o markdown contém o link
    assert "https://github.com/sandeco/reversa" in result["traceability_matrix_md"]


def test_tracer_sem_repo_url_nao_gera_link(scout_with_graph, archeo_with_regras):
    """Sem repo_url (análise local), links ficam vazios mas arquivo:linha permanece."""
    from backend.reversa_agents import TracerAgent

    agent = TracerAgent(scout_with_graph, archeo_with_regras, {})
    result = agent.run()

    # Markdown tem ao menos uma referência `arquivo.py:linha` mesmo sem link
    md = result["traceability_matrix_md"]
    assert "auctions.py" in md or "bidding.py" in md or "users.py" in md


# ---------------------------------------------------------------------
# Formato da matriz
# ---------------------------------------------------------------------

def test_tracer_matriz_tem_header_e_tabela(scout_with_graph, archeo_with_regras):
    """O markdown deve ter cabeçalho de tabela com 3 colunas."""
    from backend.reversa_agents import TracerAgent

    agent = TracerAgent(scout_with_graph, archeo_with_regras, {})
    md = agent.run()["traceability_matrix_md"]

    assert "## Matriz de Rastreabilidade" in md
    assert "| Requisito | Tipo | Evidências |" in md
    assert "|---|---|---|" in md


def test_tracer_grafo_vazio_devolve_matriz_com_lacuna():
    """Sem nodes no grafo, todos requisitos viram órfãos e o markdown marca LACUNA."""
    from backend.reversa_agents import TracerAgent

    agent = TracerAgent({"_graph": {"nodes": [], "edges": []}},
                        {"regras_negocio": ["X"], "entidades": []}, {})
    result = agent.run()

    assert result["requisitos_cobertos"] == 0
    assert "LACUNA" in result["traceability_matrix_md"]


def test_tracer_dicts_vazios_nao_quebra():
    """Sem requisitos nem grafo, devolve matriz com mensagem de lacuna global."""
    from backend.reversa_agents import TracerAgent

    agent = TracerAgent({}, {}, {})
    result = agent.run()

    assert result["total_requisitos"] == 0
    assert "LACUNA" in result["traceability_matrix_md"]
