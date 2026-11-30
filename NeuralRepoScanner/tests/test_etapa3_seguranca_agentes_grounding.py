"""Etapa 3 — grounding de entidades e rastreabilidade (Sprint 49/51).

agents-a#5: `entity_grounding._tokens` não removia acentos — 'Usuário',
'Endereço', 'Configuração', 'Sessão' (nomes que o prompt em PT induz) nunca
ancoravam em `Usuario`/`Endereco`/... e viravam "fantasmas": o Architect pulava
o ERD, o DataMaster perdia o hint e o Writer §5 dizia que a IA inventou.

Grafos sintéticos no formato do code_graph; sem LLM.
"""
from __future__ import annotations

import pytest

from backend.agents.entity_grounding import ground_entidades


def _node(nome, tipo="class", arquivo="app/models.py", linha=1):
    return {"id": f"{tipo}:{arquivo}:{nome}", "tipo": tipo, "nome": nome, "arquivo": arquivo, "linha": linha}


GRAFO_PTBR = {"nodes": [
    _node("Usuario", linha=3), _node("Endereco", linha=9), _node("Configuracao", linha=15),
    _node("Sessao", linha=21), _node("Pedido", linha=27),
    _node("usuario", tipo="module", arquivo="app/models/usuario.py"),
]}


# ---------------------------------------------------------------------------
# agents-a#5
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("nome, simbolo", [
    ("Usuário", "Usuario"), ("Endereço", "Endereco"), ("Configuração", "Configuracao"),
    ("Sessão", "Sessao"), ("Configurações", "Configuracao"), ("Sessões", "Sessao"),
    ("ConfiguraçãoDoSistema", "Configuracao"),
])
def test_nome_acentuado_ancora_no_simbolo_sem_acento(nome, simbolo):
    out = ground_entidades([{"nome": nome}], GRAFO_PTBR)
    assert out["orfas"] == []
    # (classe Usuario e módulo usuario.py são ambos âncoras reais)
    assert out["ancoradas"][0]["_ancora"]["nome"].lower() == simbolo.lower()


@pytest.mark.parametrize("nome", ["Users", "Shoes", "Heroes", "Pedidos"])
def test_plurais_continuam_ancorando(nome):
    grafo = {"nodes": [_node("User"), _node("Shoe"), _node("Hero"), _node("Pedido")]}
    assert ground_entidades([{"nome": nome}], grafo)["orfas"] == []


@pytest.mark.parametrize("nome", ["Fornecedor", "NotaFiscal", "Categoria", "Produto"])
def test_fantasma_continua_orfa(nome):
    """O caso perigoso original: entidade sem símbolo no código segue descartada."""
    assert ground_entidades([{"nome": nome}], GRAFO_PTBR)["orfas"] == [nome]


def test_architect_gera_erd_para_entidade_acentuada(monkeypatch):
    from backend.agents import architect_agent as architect_mod

    chamadas = []

    def _json(prompt, *a, **k):
        chamadas.append(prompt)
        return {"success": True, "data": {"c4_context": "graph TD\n A-->B",
                                          "erd_mermaid": "erDiagram\n USUARIO {int id}"}}

    monkeypatch.setattr(architect_mod, "_call_ollama", _json)
    monkeypatch.setattr(architect_mod, "_call_ollama_text", lambda *a, **k: "## Topologia\n")
    out = architect_mod.ArchitectAgent(
        {"modules": [], "entidades": [{"nome": "Usuário", "atributos": ["id"]}]},
        {"sistema_resumo": "x", "tech_stack": [], "_graph": GRAFO_PTBR},
    ).run()
    assert "SEM_ENTIDADES_ANCORADAS" not in out["erd_mermaid"]
    assert len(chamadas) == 2  # C4 + ERD (o gate anti-alucinação deixou passar)


# ---------------------------------------------------------------------------
# agents-b#8 — §21 (PrivacyAuditor), sinal 'db' (SecurityAuditor) e score do
# Reviewer usavam as entidades CRUAS, inclusive as órfãs que o Writer descarta
# ---------------------------------------------------------------------------

from backend.agents import reviewer_agent as reviewer_mod  # noqa: E402
from backend.agents.privacy_auditor_agent import PrivacyAuditorAgent  # noqa: E402
from backend.agents.security_auditor_agent import SecurityAuditorAgent  # noqa: E402

GRAFO_CLIENTE = {"nodes": [_node("Cliente", linha=5)]}
CLIENTE = {"nome": "Cliente", "atributos": ["email"]}
FORNECEDOR_FANTASMA = {"nome": "Fornecedor", "atributos": ["cnpj", "telefone"]}


def test_inventario_de_pii_ignora_entidade_orfa():
    arch = {"entidades": [CLIENTE, FORNECEDOR_FANTASMA]}
    out = PrivacyAuditorAgent(arch, {"_graph": GRAFO_CLIENTE}).run()
    assert out["categorias"] == ["E-mail"]
    assert "CNPJ" not in out["privacy_md"] and "Telefone" not in out["privacy_md"]


def test_inventario_de_pii_sem_grafo_segue_como_antes():
    """Sem grafo não há como ancorar: pass-through (regressão zero)."""
    arch = {"entidades": [CLIENTE, FORNECEDOR_FANTASMA]}
    out = PrivacyAuditorAgent(arch, {}).run()
    assert set(out["categorias"]) == {"E-mail", "CNPJ", "Telefone"}


def test_sinal_de_banco_so_conta_entidade_ancorada():
    so_fantasma = {"entidades": [FORNECEDOR_FANTASMA], "modules": []}
    assert SecurityAuditorAgent({"_graph": GRAFO_CLIENTE}, so_fantasma, {}).run()["sinais"]["db"] is False
    com_real = {"entidades": [CLIENTE, FORNECEDOR_FANTASMA], "modules": []}
    assert SecurityAuditorAgent({"_graph": GRAFO_CLIENTE}, com_real, {}).run()["sinais"]["db"] is True


def test_score_do_reviewer_nao_sobe_com_entidade_orfa(monkeypatch):
    monkeypatch.setattr(reviewer_mod, "_call_ollama_text", lambda *a, **k: "## Relatório\n")
    scout = {"sistema_resumo": "x", "_graph": GRAFO_CLIENTE}

    def _score(entidades):
        arch = {"modules": [], "regras_negocio": [], "adrs": [], "entidades": entidades}
        return reviewer_mod.ReviewerAgent(scout, arch, {}, {"sdd_md": ""}).run()["score_geral"]

    assert _score([CLIENTE, FORNECEDOR_FANTASMA]) == _score([CLIENTE]) == 6
