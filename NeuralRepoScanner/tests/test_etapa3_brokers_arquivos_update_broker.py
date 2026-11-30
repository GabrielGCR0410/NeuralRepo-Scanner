"""Etapa 3 (brokers_arquivos) — brokers#14: o update_broker de startup "consumia" a atualização.

Bug: com STARTUP_SCAN_ENABLED=true, `update_broker._update_repos` gravava o SHA
novo em `hash_ultimo_commit` (e trocava `ultimas_atualizacoes` por uma lista
crua de commits) sem marcar `update_pendente`, sem CHANGELOG e sem análise de
impacto. O `/api/check_updates` compara com esse SHA gravado: depois do broker
ele dizia "sem novidades" e o fluxo aceitar/recusar da Sprint 50 nunca
acontecia para aquela atualização.

Correção: o broker só DETECTA (conta e carimba `ultima_verificacao`); quem
registra a atualização continua sendo o check_updates. GitHub/LLM mockados.
"""
from __future__ import annotations

import types

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


@pytest.fixture
def banco(tmp_path, monkeypatch):
    import backend.database as db_mod
    import backend.update_broker as ub

    engine = create_engine(f"sqlite:///{tmp_path / 'upd.db'}", connect_args={"check_same_thread": False})
    db_mod.Base.metadata.create_all(bind=engine)
    Sessao = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(db_mod, "SessionLocal", Sessao)   # check_updates_runner + tasks
    monkeypatch.setattr(ub, "SessionLocal", Sessao)
    db = Sessao()
    db.add(db_mod.RepositorioAnalisado(
        url="https://github.com/o/r", nome="r", fonte="github", descricao="d",
        hash_ultimo_commit="OLD", ultimas_atualizacoes="resumo anterior do check_updates",
    ))
    db.commit()
    db.close()
    yield Sessao
    engine.dispose()


@pytest.fixture
def github_e_llm(monkeypatch):
    import backend.app as app_mod
    import backend.reversa_orchestrator as ro
    import backend.update_broker as ub

    chamadas = {"analyze_updates": [], "changelog": []}
    for mod in (ub, app_mod):
        monkeypatch.setattr(mod, "get_latest_commit", lambda url: "NEW")
        monkeypatch.setattr(mod, "get_commits_since", lambda url, sha: ["feat: breaking change"], raising=False)
    monkeypatch.setattr(ub, "scan_all_skills", lambda: [])
    monkeypatch.setattr(app_mod, "read_local_context", lambda *a, **k: "")
    monkeypatch.setattr(app_mod, "analyze_updates", lambda nome, commits, ctx: (
        chamadas["analyze_updates"].append((nome, list(commits))),
        {"success": True, "data": {"resumo_mudancas": "quebra de API", "impacto_nos_projetos": "x",
                                   "acao_recomendada": "revisar"}})[1])
    monkeypatch.setattr(app_mod, "_escrever_changelog", lambda *a: chamadas["changelog"].append(a) or True)
    monkeypatch.setattr(ro, "get_default_orchestrator", lambda: types.SimpleNamespace(sdd_base="sdd"))
    return chamadas


def _repo(Sessao):
    from backend.database import RepositorioAnalisado

    db = Sessao()
    try:
        r = db.query(RepositorioAnalisado).one()
        return types.SimpleNamespace(hash=r.hash_ultimo_commit, resumo=r.ultimas_atualizacoes,
                                     pendente=r.update_pendente, verificado=r.ultima_verificacao)
    finally:
        db.close()


def test_broker_de_startup_detecta_mas_nao_consome_a_atualizacao(banco, github_e_llm):
    from backend.update_broker import update_repos_and_skills

    res = update_repos_and_skills()

    assert res["repos_atualizados"] == 1 and res["erros"] == []
    depois = _repo(banco)
    assert depois.hash == "OLD"
    assert depois.resumo == "resumo anterior do check_updates"
    assert not depois.pendente
    assert depois.verificado is not None


def test_check_updates_depois_do_broker_ainda_registra_a_atualizacao(banco, github_e_llm):
    from backend.app import check_updates_runner
    from backend.state import active_tasks
    from backend.update_broker import update_repos_and_skills

    update_repos_and_skills()
    try:
        check_updates_runner("t-brokers14")
        resultado = active_tasks["t-brokers14"]["result"]
    finally:
        active_tasks.pop("t-brokers14", None)

    assert [a["url"] for a in resultado["atualizados"]] == ["https://github.com/o/r"]
    assert resultado["sem_novidades"] == []
    assert resultado["atualizados"][0]["re_pendente"] is True
    assert github_e_llm["analyze_updates"] == [("r", ["feat: breaking change"])]
    assert len(github_e_llm["changelog"]) == 1
    depois = _repo(banco)
    assert depois.hash == "NEW" and depois.pendente
    assert "quebra de API" in depois.resumo
