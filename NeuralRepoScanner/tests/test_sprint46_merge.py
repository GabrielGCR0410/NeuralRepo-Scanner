"""Keep-most-complete na persistência do Reversa (Sprint 46, Bloco C).

Antes: os runners batch/single escreviam os campos do banco com `novo or antigo`,
preservando o antigo só quando o novo era VAZIO. Se a regeneração (ex.: modelo 3B
no failover) produzisse um documento não-vazio porém mais POBRE, ele REBAIXAVA o
que já existia. Agora `aplicar_rev_data` usa keep-most-complete: nunca rebaixa um
documento mais completo. Pedido do usuário: a documentação mais completa permanece.
"""
from __future__ import annotations

from backend.services.repo_persistence import aplicar_doc_reversa, aplicar_rev_data


class _Repo:
    """Stub leve no lugar do modelo SQLAlchemy (getattr/setattr simples)."""
    pass


# ===================== aplicar_doc_reversa =====================
def test_preserva_documento_atual_mais_completo():
    r = _Repo()
    r.sdd_spec_md = "documento longo, completo e detalhado, com muito conteudo util"
    aplicar_doc_reversa(r, "sdd_spec_md", "curto")
    assert r.sdd_spec_md.startswith("documento longo")  # preservado


def test_atualiza_quando_novo_mais_completo():
    r = _Repo()
    r.sdd_spec_md = "curto"
    aplicar_doc_reversa(r, "sdd_spec_md", "agora um documento bem mais longo e detalhado")
    assert "mais longo" in r.sdd_spec_md


def test_mantem_quando_novo_vazio():
    r = _Repo()
    r.domain_md = "conteudo existente"
    aplicar_doc_reversa(r, "domain_md", "")
    assert r.domain_md == "conteudo existente"


def test_seta_quando_atual_vazio_ou_ausente():
    r = _Repo()
    r.permissions_md = ""
    aplicar_doc_reversa(r, "permissions_md", "novo conteudo de permissoes")
    assert r.permissions_md == "novo conteudo de permissoes"
    # atributo ausente (getattr None) também recebe
    aplicar_doc_reversa(r, "openapi_md", "spec nova")
    assert r.openapi_md == "spec nova"


# ===================== aplicar_rev_data =====================
def test_mapeia_chaves_do_pipeline_para_colunas():
    r = _Repo()
    rev = {
        "status": "Sucesso",
        "c4_context": "graph TD\n  A-->B",     # -> c4_mermaid_diagram
        "erd": "erDiagram\n  X ||--o{ Y : tem",  # -> erd_mermaid_diagram
        "sdd_md": "SDD completo do sistema",      # -> sdd_spec_md
        "soul_md": "Alma do projeto",
        "doc_level": "completo",
        "artifacts_dir": "/x/_reversa_sdd/repo",
    }
    aplicar_rev_data(r, rev, "blueprint_only")
    assert r.c4_mermaid_diagram == "graph TD\n  A-->B"
    assert r.erd_mermaid_diagram.startswith("erDiagram")
    assert r.sdd_spec_md == "SDD completo do sistema"
    assert r.soul_md == "Alma do projeto"
    assert r.reversa_doc_level == "completo"
    assert r.reversa_status == "Sucesso"
    assert r.reversa_artifacts_dir.endswith("repo")


def test_rev_data_nao_rebaixa_documento_existente():
    r = _Repo()
    r.sdd_spec_md = "SDD ANTIGO muito completo, detalhado, com muitas secoes e conteudo"
    rev = {"status": "Parcial", "sdd_md": "pobre"}  # regeneração pobre
    aplicar_rev_data(r, rev, "completo")
    assert "ANTIGO muito completo" in r.sdd_spec_md  # preservado, não rebaixado


def test_rev_data_atualiza_metadados_mesmo_sem_rebaixar_doc():
    r = _Repo()
    r.sdd_spec_md = "SDD antigo extenso e completo, nao deve ser rebaixado pelo novo pobre"
    rev = {"status": "Sucesso", "sdd_md": "x", "doc_level": "completo", "artifacts_dir": "/novo"}
    aplicar_rev_data(r, rev, "completo")
    # doc preservado…
    assert "antigo extenso" in r.sdd_spec_md
    # …mas metadados curtos refletem o run novo
    assert r.reversa_status == "Sucesso"
    assert r.reversa_artifacts_dir == "/novo"
