"""Etapa 2 (runners) — robustez do lote: rollback da sessão após falha num item.

Achado:
- app-core#5: sem db.rollback() nos except por item de analyze_file_runner (repos e
  skills) e update_all_runner. Uma falha de persistência (NOT NULL, 'database is
  locked'...) deixava a sessão em estado de rollback pendente: TODOS os itens seguintes
  falhavam (analyze_file) ou a task inteira abortava (update_all).
"""
from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

_CONTEUDO_SKILL = "# Skill: Revisor\n" + ("Revisa textos juridicos com cuidado. " * 5)


@pytest.fixture
def banco(tmp_path, monkeypatch):
    """SQLite só deste teste (runners e persistência de tasks usam SessionLocal)."""
    import backend.database as db_mod
    engine = create_engine(f"sqlite:///{tmp_path / 'lote.db'}",
                           connect_args={"check_same_thread": False})
    db_mod.Base.metadata.create_all(bind=engine)
    sessao = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(db_mod, "SessionLocal", sessao)
    return sessao


@pytest.fixture
def runner_isolado(monkeypatch):
    """Sem rede, sem radar e sem a Reversa em background disparada no fim do lote."""
    import backend.app as app_mod
    monkeypatch.setattr(app_mod, "read_local_context", lambda base_path=None: "ctx")
    monkeypatch.setattr(app_mod, "get_repo_details",
                        lambda url: {"name": url.rstrip("/").split("/")[-1]})
    monkeypatch.setattr(app_mod, "extract_projects_from_text", lambda texto: [])
    monkeypatch.setattr(app_mod, "update_project_radar", lambda **k: None)
    monkeypatch.setattr(app_mod, "_reversa_lista_runner", lambda *a, **k: None)
    return app_mod


def _dados(nome: str) -> dict:
    return {"repositorio": nome, "descricao_simplificada": f"desc {nome}",
            "seguro": "Sim", "nivel_risco": "Baixo", "aplicabilidade": "", "cuidados_implementacao": ""}


def _nomes_no_banco(sessao) -> set:
    import backend.database as db_mod
    db = sessao()
    try:
        return {r.nome for r in db.query(db_mod.RepositorioAnalisado).all()}
    finally:
        db.close()


def _task(tid):
    from backend.state import active_tasks
    return active_tasks[tid]


@pytest.fixture
def tid():
    import uuid
    from backend.state import active_tasks
    t = f"t-etapa2-lote-{uuid.uuid4().hex[:8]}"
    yield t
    active_tasks.pop(t, None)


# ---------------------------------------------------------------------------
# app-core#5 — rollback por item
# ---------------------------------------------------------------------------

def test_analyze_file_falha_de_persistencia_num_repo_nao_contamina_os_seguintes(
        banco, runner_isolado, tid, monkeypatch):
    def _analise(details, ctx, *a, **k):
        return {"data": _dados(details["name"])}

    monkeypatch.setattr(runner_isolado, "analyze_repository", _analise)
    # Falha de flush no commit do 1º repo (NOT NULL). Etapa 3 (data-routers#10): a
    # resposta sem 'repositorio', usada antes como gatilho, deixou de falhar (o nome
    # cai para o da URL) — a falha agora é provocada direto na persistência.
    aplicar_original = runner_isolado._apply_repo_fields

    def _aplicar(target, data, fonte=None):
        aplicar_original(target, data, fonte=fonte)
        if target.url == "https://github.com/o/r1":
            target.nome = None

    monkeypatch.setattr(runner_isolado, "_apply_repo_fields", _aplicar)
    monkeypatch.setattr(runner_isolado, "analyze_skill", lambda skill, ctx, **k: {"data": {
        "skill": skill["nome"], "descricao_simplificada": "d", "aplicabilidade": "", "cuidados_implementacao": ""}})

    urls = [f"https://github.com/o/r{i}" for i in (1, 2, 3)]
    runner_isolado.analyze_file_runner(tid, "lista.txt", urls, [{"nome": "Revisor", "conteudo": _CONTEUDO_SKILL}])

    task = _task(tid)
    assert task["status"] == "completed"
    assert task["repos"][urls[0]]["status"] == "error"
    assert task["repos"][urls[1]]["status"] == "done", task["repos"][urls[1]]
    assert task["repos"][urls[2]]["status"] == "done", task["repos"][urls[2]]
    assert _nomes_no_banco(banco) == {"r2", "r3"}
    assert [s["nome"] for s in task["result"]["skills_analisadas"]] == ["Revisor"]
    import backend.database as db_mod
    db = banco()
    try:
        assert db.query(db_mod.SkillAnalisada).count() == 1
    finally:
        db.close()


def test_update_all_falha_de_persistencia_num_repo_nao_aborta_o_lote(banco, runner_isolado, tid, monkeypatch):
    import backend.database as db_mod
    urls = [f"https://github.com/o/u{i}" for i in (1, 2, 3)]
    db = banco()
    try:
        for u in urls:
            db.add(db_mod.RepositorioAnalisado(url=u, nome=u.rsplit("/", 1)[-1], descricao="antiga"))
        db.commit()
    finally:
        db.close()

    monkeypatch.setattr(runner_isolado, "analyze_repository",
                        lambda details, ctx, *a, **k: {"data": _dados(details["name"])})
    aplicar_original = runner_isolado._apply_repo_fields

    def _aplicar(target, data, fonte=None):
        aplicar_original(target, data, fonte=fonte)
        if target.url == urls[0]:
            target.nome = None  # falha de flush no commit do 1º item (NOT NULL)

    monkeypatch.setattr(runner_isolado, "_apply_repo_fields", _aplicar)

    runner_isolado.update_all_runner(tid, urls)

    task = _task(tid)
    assert task["status"] == "completed", task.get("error")
    assert task["repos"][urls[0]]["status"] == "error"
    assert task["repos"][urls[1]]["status"] == "completed"
    assert task["repos"][urls[2]]["status"] == "completed"
    assert task["result"]["updated"] == 2
    db = banco()
    try:
        desc = {r.url: r.descricao for r in db.query(db_mod.RepositorioAnalisado).all()}
    finally:
        db.close()
    assert desc == {urls[0]: "antiga", urls[1]: "desc u2", urls[2]: "desc u3"}
