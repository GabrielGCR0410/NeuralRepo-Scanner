"""Blueprint Reversa v2.1 (Sprint 46) — Writer com 22 seções + Clarify costurado.

O Writer passou da estrutura antiga (20 seções, numeração deslocada) para a
estrutura do `Roteiro_Blueprint_Reversa.md` v2.1 / `Blueprint_Reversa_TEMPLATE.md`
(22 seções, 0–21). As respostas do ClarifyAgent são costuradas na seção
correspondente — mas responder é SEMPRE opcional: lacuna sem resposta permanece
🔴 LACUNA, na primeira análise e nas reanálises.

Tudo mockado (sem LLM nem rede).
"""
from __future__ import annotations

from backend.agents.writer_agent import WriterAgent


def _scout():
    return {
        "_repo_name": "meu-repo",
        "_repo_url": "https://github.com/x/meu-repo",
        "tech_stack": ["Python", "FastAPI"],
        "sistema_resumo": "Sistema de teste para o Blueprint v2.1",
        "inventory_md": "- app.py\n- models.py",
        "total_arquivos": 10,
        "_graph": {"nodes": [], "totais": {"modulos": 2, "classes": 3}},
        "_graph_resumo_md": "resumo do grafo",
    }


def _excavation():
    return {
        "modules": [{"nome": "Core", "arquivo": "app.py", "responsabilidade": "núcleo"}],
        "regras_negocio": ["Regra A"],
        "entidades": [{"nome": "Usuario", "atributos": ["email", "nome"]}],
        "adrs": [],
    }


def _mock_llm(monkeypatch, retorno=""):
    monkeypatch.setattr("backend.agents.writer_agent._call_ollama_text",
                        lambda *a, **k: retorno)


_SECOES = [f"## {i}." for i in range(0, 22)]


def test_blueprint_tem_as_22_secoes_em_ordem(monkeypatch):
    _mock_llm(monkeypatch, "conteúdo gerado")
    bp = WriterAgent(_scout(), _excavation(), {}).run()["blueprint_md"]
    for marcador in _SECOES:
        assert marcador in bp, f"faltou a seção {marcador}"
    posicoes = [bp.index(m) for m in _SECOES]
    assert posicoes == sorted(posicoes), "seções fora da ordem v2.1 (0–21)"


def test_secoes_novas_da_v21_presentes(monkeypatch):
    _mock_llm(monkeypatch, "x")
    bp = WriterAgent(_scout(), _excavation(), {}).run()["blueprint_md"]
    assert "## 0. Resumo de Referência" in bp
    assert "Tier do Projeto" in bp
    assert "11.2 Tipos Request/Response Canônicos" in bp
    assert "11.3 Tabela statusCode" in bp
    assert "12.1 Constantes Cross-Sprint" in bp
    assert "## 20. Modelo de Ameaças" in bp
    assert "## 21. Inventário de Dados Pessoais" in bp


def test_versao_21_no_cabecalho(monkeypatch):
    _mock_llm(monkeypatch, "x")
    bp = WriterAgent(_scout(), _excavation(), {}).run()["blueprint_md"]
    assert "**Versão:** 2.1" in bp


def test_clarify_respondido_injeta_bloco_na_secao_certa(monkeypatch):
    _mock_llm(monkeypatch, "regras geradas pelo LLM")
    clarify = {"clarifications": [
        {"id": "regras_ausentes", "category": "regras", "question": "quais regras?",
         "answer": "Regra crucial confirmada pelo dono", "priority": "alta"},
    ]}
    bp = WriterAgent(_scout(), _excavation(), {}, clarify=clarify).run()["blueprint_md"]
    assert "🟢 **Confirmado pelo usuário (Clarify):** Regra crucial confirmada pelo dono" in bp
    # a resposta deve aparecer DENTRO da §7 (entre o header da 7 e o da 8)
    s7 = bp.index("## 7. Regras")
    s8 = bp.index("## 8.")
    assert s7 < bp.index("Regra crucial confirmada pelo dono") < s8


def test_clarify_vazio_e_opcional_nao_injeta_e_lista_pendente(monkeypatch):
    _mock_llm(monkeypatch, "")  # LLM não retorna nada
    clarify = {"clarifications": [
        {"id": "rbac_ausente", "category": "rbac", "question": "quais papéis?",
         "answer": "", "priority": "media"},
    ]}
    bp = WriterAgent(_scout(), _excavation(), {}, clarify=clarify).run()["blueprint_md"]
    # sem resposta → NÃO injeta bloco do usuário (opcional)
    assert "🟢 **Confirmado pelo usuário" not in bp
    # mas a pergunta pendente é listada em §16 como item opcional
    assert "Clarify (media)" in bp


def test_pii_detectado_aparece_na_secao_21(monkeypatch):
    _mock_llm(monkeypatch, "")
    bp = WriterAgent(_scout(), _excavation(), {}).run()["blueprint_md"]
    s21 = bp.index("## 21.")
    trecho21 = bp[s21:]
    assert "email" in trecho21 and "nome" in trecho21


def test_secao_20_consome_security_audit_quando_presente(monkeypatch):
    _mock_llm(monkeypatch, "")
    sa = {"threat_model_md": "Checklist OWASP — A01 Broken Access Control: mitigado"}
    bp = WriterAgent(_scout(), _excavation(), {}, security_audit=sa).run()["blueprint_md"]
    s20 = bp.index("## 20.")
    s21 = bp.index("## 21.")
    assert "A01 Broken Access Control: mitigado" in bp[s20:s21]


def test_secao_20_lacuna_quando_sem_audit(monkeypatch):
    _mock_llm(monkeypatch, "")
    bp = WriterAgent(_scout(), _excavation(), {}).run()["blueprint_md"]
    s20 = bp.index("## 20.")
    s21 = bp.index("## 21.")
    assert "🔴 LACUNA" in bp[s20:s21]


def test_retorno_mantem_chaves_compativeis(monkeypatch):
    _mock_llm(monkeypatch, "x")
    out = WriterAgent(_scout(), _excavation(), {}).run()
    for chave in ("blueprint_md", "sdd_md", "openapi_md", "user_stories_md", "code_spec_matrix_md"):
        assert chave in out
    assert out["blueprint_md"] == out["sdd_md"]
