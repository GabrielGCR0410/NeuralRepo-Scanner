"""Robustez de persistência (Sprint 43) — bug de bind 'list' + Reversa keep-best.

BUG DE PRODUÇÃO (relatado pelo usuário): a análise de 75 repos falhou em TODOS
com `(sqlite3.ProgrammingError) Error binding parameter 7: type 'list' is not
supported`. Causa: o modelo (3B no failover) devolveu `aplicabilidade` como
LISTA de objetos e `cuidados` como lista de strings; sem coerção, o bind no
SQLite quebra e a sessão suja derruba o lote inteiro.

Cobertura:
  - coerção na ORIGEM (_aplicar_seguranca_deterministica) transforma lista->str;
  - _apply_repo_fields nunca deixa lista/dict chegar ao bind;
  - "manter a documentação mais completa" (pedido do usuário): regeneração da
    Reversa não rebaixa um artefato-documento existente mais completo, mas
    metadados curtos (default_branch...) refletem o valor novo.
"""
from __future__ import annotations

from backend import llm_analyzer as A
from backend.services import repo_persistence as P


class _Alvo:
    """Stand-in mínimo do modelo SQLAlchemy (aceita setattr de qualquer campo)."""
    pass


# =========================================================
# Coerção na ORIGEM (corrige o bind 'list' para todos os runners)
# =========================================================
def test_origem_coage_aplicabilidade_e_cuidados_lista():
    res = {
        "success": True,
        "data": {
            "aplicabilidade": [{"projeto": "X", "razao": "Y"}],
            "cuidados_implementacao": ["cuidado A", "cuidado B"],
            "seguro": "Sim", "nivel_risco": "Baixo",
        },
    }
    out = A._aplicar_seguranca_deterministica(res, [], "repo-x")
    assert isinstance(out["data"]["aplicabilidade"], str)
    assert isinstance(out["data"]["cuidados_implementacao"], str)
    assert "X" in out["data"]["aplicabilidade"]


# =========================================================
# _apply_repo_fields nunca deixa lista/dict chegar ao bind SQLite
# =========================================================
def test_apply_repo_fields_coage_lista_para_texto():
    t = _Alvo()
    data = {
        "aplicabilidade": [{"projeto": "Buscador", "razao": "usa LLM"}],
        "cuidados_implementacao": ["Nenhuma ação", "Verificar portas"],
        "seguro": "Sim", "nivel_risco": "Baixo",
    }
    P._apply_repo_fields(t, data, fonte="github")
    assert isinstance(t.aplicabilidade, str) and t.aplicabilidade
    assert isinstance(t.cuidados, str) and t.cuidados


# =========================================================
# Reversa: manter a documentação MAIS COMPLETA
# =========================================================
def test_reversa_nao_rebaixa_doc_existente_mais_completo():
    t = _Alvo()
    t.sdd_spec_md = "DOC COMPLETO\n" * 500   # artefato existente, rico
    antes = t.sdd_spec_md
    P._apply_repo_fields(t, {"sdd_spec_md": "resumo curto"})
    assert t.sdd_spec_md == antes   # manteve o mais completo


def test_reversa_aceita_doc_novo_mais_completo():
    t = _Alvo()
    t.sdd_spec_md = "curto"
    novo = "DOC MUITO MAIOR E MAIS DETALHADO\n" * 500
    P._apply_repo_fields(t, {"sdd_spec_md": novo})
    assert t.sdd_spec_md == novo   # novo é mais completo -> substitui


def test_reversa_preenche_quando_nao_havia_doc():
    t = _Alvo()
    P._apply_repo_fields(t, {"domain_md": "# Domínio\nconteúdo"})
    assert t.domain_md == "# Domínio\nconteúdo"


def test_metadado_curto_reflete_valor_novo_nao_o_mais_longo():
    """default_branch é preserve=True mas NÃO é doc: deve refletir o novo valor,
    mesmo que mais curto que o anterior (não aplica keep-most-complete)."""
    t = _Alvo()
    t.default_branch = "master"          # 6 chars
    P._apply_repo_fields(t, {"default_branch": "main"})  # 4 chars
    assert t.default_branch == "main"


# =========================================================
# Reversa (filesystem): Blueprint mais completo é preservado
# =========================================================
def test_blueprint_preserva_o_mais_completo():
    from backend.reversa_orchestrator import _blueprint_preserva_existente as keep
    assert keep("DOC LONGO " * 200, "curto") is True     # antigo mais completo -> preserva
    assert keep("curto", "DOC LONGO " * 200) is False    # novo é maior -> sobrescreve
    assert keep("", "qualquer coisa") is False           # sem antigo -> sobrescreve
    assert keep("   ", "novo gerado") is False           # antigo só espaços -> sobrescreve


def test_candidate_obsoleto_quando_principal_iguala_ou_supera():
    """O `.candidate.md` é removido quando o Blueprint principal (recém-escrito, mais
    novo) o iguala/supera em detalhe; preservado só enquanto ainda for mais completo."""
    from backend.reversa_orchestrator import _candidate_obsoleto as obs
    assert obs("candidate curto", "PRINCIPAL LONGO " * 50) is True   # principal maior -> remove
    assert obs("CANDIDATE LONGO " * 50, "principal curto") is False  # candidate ainda maior -> mantém
    assert obs("mesmo tamanho X", "mesmo tamanho Y") is True         # empate -> principal é mais novo -> remove
    assert obs("", "principal qualquer") is True                     # candidate vazio -> nada a preservar
    assert obs("   ", "principal qualquer") is True                  # só espaços -> remove
