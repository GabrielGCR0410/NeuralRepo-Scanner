"""Etapa 2 (runners) — a persistência Reversa legada não rebaixa documentos completos.

Achado: app-core#0.

BUG: três runners gravavam o `rev_data` do pipeline direto no modelo, sem a regra
keep-most-complete (`services.repo_persistence.aplicar_rev_data`, Sprint 46 Bloco C)
que os runners batch/fila/single já usam:
- `_reversa_lista_runner` (disparado por padrão após todo /api/analyze_file) só evitava
  valores vazios: trocava um plano longo por um curto e zerava SEMPRE
  regras_negocio_json ('{}'), reversa_state_json e reversa_artifacts_dir;
- `update_all_runner` e `check_updates_runner` (sob AUTO_REVERSA=true) atribuíam
  campo a campo — um c4_context vazio apagava o diagrama C4 guardado — e ainda
  gravavam reversa_status='Sucesso' para um resultado 'Parcial'.
Cenário: repo com docs completos re-rodado num modelo 3B de failover → 'Parcial' pobre.
"""
from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

_URL = "https://github.com/acme/completo"
_COMPLETO = {
    "c4_mermaid_diagram": "C4Context\n" + ("  Person(u, \"Usuario\")\n" * 20),
    "erd_mermaid_diagram": "erDiagram\n" + ("  A ||--o{ B : tem\n" * 20),
    "reconstruction_plan_md": "# Plano\n" + ("- passo detalhado de reconstrução\n" * 40),
    "regras_negocio_json": json.dumps({"regras": [f"regra {i} bem descrita" for i in range(20)]}),
    "sdd_spec_md": "# SDD\n" + ("especificação completa\n" * 30),
    "reversa_state_json": json.dumps({"completed_phases": [1, 2, 3, 4, 5, 6, 7]}),
    "reversa_artifacts_dir": "/sdd/completo",
    "reversa_status": "Sucesso",
}
# Re-execução 'Parcial' pobre (failover 3B): C4 vazio, plano curto, regras vazias,
# sem estado/pasta de artefatos.
_PARCIAL_POBRE = {
    "status": "Parcial", "doc_level": "completo",
    "c4_context": "", "erd": "", "reconstruction_plan_md": "plano curto",
    "sdd_md": "", "regras_negocio": {}, "reversa_state_json": "", "artifacts_dir": "",
}


@pytest.fixture
def banco(tmp_path, monkeypatch):
    import backend.database as db_mod
    engine = create_engine(f"sqlite:///{tmp_path / 'rev.db'}",
                           connect_args={"check_same_thread": False})
    db_mod.Base.metadata.create_all(bind=engine)
    sessao = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(db_mod, "SessionLocal", sessao)
    db = sessao()
    try:
        db.add(db_mod.RepositorioAnalisado(
            url=_URL, nome="completo", descricao="d", hash_ultimo_commit="sha-antigo", **_COMPLETO))
        db.commit()
    finally:
        db.close()
    return sessao


class _OrqPobre:
    def __init__(self, sdd_base):
        self.sdd_base = sdd_base

    def execute_full_pipeline(self, *a, **k):
        return dict(_PARCIAL_POBRE)


@pytest.fixture
def orquestrador(tmp_path, monkeypatch):
    import backend.reversa_orchestrator as orch_mod
    fake = _OrqPobre(tmp_path / "sdd")
    monkeypatch.setattr(orch_mod, "get_default_orchestrator", lambda: fake)
    return fake


@pytest.fixture
def auto_reversa(monkeypatch):
    import backend.config as cfg
    monkeypatch.setattr(cfg, "AUTO_REVERSA", True, raising=False)


@pytest.fixture
def tid():
    from backend.state import active_tasks
    t = f"t-etapa2-rev-{uuid.uuid4().hex[:8]}"
    yield t
    active_tasks.pop(t, None)


def _estado(sessao) -> dict:
    import backend.database as db_mod
    db = sessao()
    try:
        r = db.query(db_mod.RepositorioAnalisado).filter_by(url=_URL).first()
        return {campo: getattr(r, campo) for campo in _COMPLETO}
    finally:
        db.close()


def _assert_nada_rebaixado(sessao):
    depois = _estado(sessao)
    for campo in ("c4_mermaid_diagram", "erd_mermaid_diagram", "reconstruction_plan_md",
                  "regras_negocio_json", "sdd_spec_md", "reversa_state_json",
                  "reversa_artifacts_dir"):
        assert depois[campo] == _COMPLETO[campo], f"{campo} foi rebaixado/apagado: {depois[campo]!r}"
    # O status reflete o resultado REAL da re-execução (não 'Sucesso' para um Parcial).
    assert depois["reversa_status"] == "Parcial"


def test_reversa_lista_runner_nao_rebaixa_docs(banco, orquestrador, tid):
    import backend.app as app_mod
    app_mod._reversa_lista_runner(tid, [_URL], "completo")
    _assert_nada_rebaixado(banco)


def test_update_all_com_auto_reversa_nao_rebaixa_docs(banco, orquestrador, auto_reversa, tid, monkeypatch):
    import backend.app as app_mod
    monkeypatch.setattr(app_mod, "read_local_context", lambda base_path=None: "ctx")
    monkeypatch.setattr(app_mod, "get_repo_details", lambda url: {"name": "completo"})
    monkeypatch.setattr(app_mod, "analyze_repository", lambda *a, **k: {"data": {
        "repositorio": "completo", "descricao_simplificada": "nova desc"}})
    app_mod.update_all_runner(tid, [_URL])
    _assert_nada_rebaixado(banco)


def test_check_updates_com_auto_reversa_nao_rebaixa_docs(banco, orquestrador, auto_reversa, tid, monkeypatch):
    import backend.app as app_mod
    monkeypatch.setattr(app_mod, "read_local_context", lambda base_path=None: "ctx")
    monkeypatch.setattr(app_mod, "get_latest_commit", lambda url: "sha-novo")
    monkeypatch.setattr(app_mod, "get_commits_since", lambda url, prev: ["c1: feat"])
    monkeypatch.setattr(app_mod, "analyze_updates", lambda nome, commits, ctx: {"data": {
        "resumo_mudancas": "x", "impacto_nos_projetos": "y", "acao_recomendada": "z"}})
    app_mod.check_updates_runner(tid)
    _assert_nada_rebaixado(banco)
