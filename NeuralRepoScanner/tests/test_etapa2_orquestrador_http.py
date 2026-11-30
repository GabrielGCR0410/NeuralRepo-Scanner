"""Etapa 2 (agente orquestrador) — ponta a ponta pelos endpoints REAIS.

Mesmo cenário do probe `accept_update_e2e.py` (xcut-contracts#0/#1), agora como
regressão: TestClient + banco SQLite isolado + orquestrador em `tmp_path`; o "clone"
é um `git clone` de upstreams LOCAIS e o LLM é o eco determinístico. Todo o resto é
código real (router → `_reversa_single_runner` → `execute_full_pipeline` →
`aplicar_rev_data`).

A) `accept_update` depois de um commit novo re-executa a RE ("RE completa") e o
   banco/Blueprint passam a descrever o commit novo.
B) `analyze_by_id` de um homônimo de OUTRO owner grava no banco a documentação do
   PRÓPRIO repo, numa pasta de artefatos própria.
"""
from __future__ import annotations

from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import backend.reversa_orchestrator as ro
from tests.test_etapa2_orquestrador import (
    LOJA,
    MUSICA,
    EcoLLM,
    clone_local,  # noqa: F401 — fixture reexportada para este módulo
    novo_orquestrador,
    precisa_git,
    repo_git,
)

URL_ACME = "https://github.com/acme/widgets"
URL_OTHER = "https://github.com/other/widgets"


def _db_isolado(tmp_path, monkeypatch):
    import backend.database as db_module
    engine = create_engine(f"sqlite:///{tmp_path / 'e2e.db'}",
                           connect_args={"check_same_thread": False})
    db_module.Base.metadata.create_all(bind=engine)
    sessao = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(db_module, "SessionLocal", sessao)
    return db_module, sessao


def _add_repo(sessao, db_module, **campos) -> int:
    db = sessao()
    try:
        r = db_module.RepositorioAnalisado(**campos)
        db.add(r)
        db.commit()
        return r.id
    finally:
        db.close()


def _linha(sessao, db_module, repo_id):
    db = sessao()
    try:
        return db.query(db_module.RepositorioAnalisado).filter_by(id=repo_id).first()
    finally:
        db.close()


@precisa_git
def test_accept_update_e_homonimo_pelos_endpoints_reais(tmp_path, monkeypatch, clone_local):  # noqa: F811
    from fastapi.testclient import TestClient
    from backend.app import app

    db_module, sessao = _db_isolado(tmp_path, monkeypatch)
    orch = novo_orquestrador(tmp_path / "orch")
    monkeypatch.setattr(ro, "_DEFAULT_ORCHESTRATOR", orch)
    acme = tmp_path / "up" / "acme" / "widgets"
    other = tmp_path / "up" / "other" / "widgets"
    repo_git(acme, LOJA)
    repo_git(other, MUSICA)
    clone_local[URL_ACME] = acme
    clone_local[URL_OTHER] = other
    id_acme = _add_repo(sessao, db_module, url=URL_ACME, nome="widgets", fonte="github")
    id_other = _add_repo(sessao, db_module, url=URL_OTHER, nome="widgets", fonte="github")
    cliente = TestClient(app)
    eco = EcoLLM("V1")

    with eco.ativo():
        # RE inicial de acme/widgets ("Gerar Reversa")
        r = cliente.post(f"/api/reversa/analyze_by_id/{id_acme}")
        assert r.status_code == 200, r.text
        assert eco.chamadas > 0

        # upstream ganha um commit novo; o usuário aceita a atualização
        repo_git(acme, {"app/pagamento.py": "class PagamentoLoja:\n    def estornar(self):\n        return True\n"})
        eco.marca, eco.chamadas = "V2", 0
        r = cliente.post(f"/api/reversa/accept_update/{id_acme}", json={"accept": True})
        assert r.status_code == 200, r.text
        assert r.json()["accepted"] is True
        chamadas_accept = eco.chamadas

        # homônimo de outro owner: "Gerar Reversa" no card dele
        eco.marca, eco.chamadas = "V3", 0
        r = cliente.post(f"/api/reversa/analyze_by_id/{id_other}")
        assert r.status_code == 200, r.text
        chamadas_other = eco.chamadas

    # A) accept_update re-executou a RE sobre o commit novo
    assert chamadas_accept > 0, "accept_update ('RE completa') não re-executou nenhum agente"
    linha_acme = _linha(sessao, db_module, id_acme)
    pasta_acme = Path(linha_acme.reversa_artifacts_dir)
    assert pasta_acme.name == "widgets"
    bp_acme = (pasta_acme / "Blueprint_Reversa_widgets.md").read_text(encoding="utf-8")
    assert "PagamentoLoja" in bp_acme and "Secao V2" in bp_acme
    assert "PagamentoLoja" in (linha_acme.reversa_state_json or "")

    # B) o homônimo tem análise e pasta próprias
    assert chamadas_other > 0, "o homônimo herdou o checkpoint de acme (0 chamadas LLM)"
    linha_other = _linha(sessao, db_module, id_other)
    pasta_other = Path(linha_other.reversa_artifacts_dir)
    assert pasta_other.name == "widgets__other"
    estado_other = linha_other.reversa_state_json or ""
    assert "PartituraMusical" in estado_other
    assert "UsuarioLoja" not in estado_other and "PedidoLoja" not in estado_other
    assert "UsuarioLoja" not in (linha_other.sdd_spec_md or "")
    # e a pasta de acme segue descrevendo acme
    assert "PagamentoLoja" in (pasta_acme / "Blueprint_Reversa_widgets.md").read_text(encoding="utf-8")
