"""Etapa 4 (brokers_arquivos) — routers/history e routers/search_proactive.

Achados cobertos:

  * data-routers#19 — PUT /api/history/{id}/tags com item de LISTA contendo
    ',' devolvia um tag ('prod,backend') mas gravava o CSV e o GET devolvia
    dois ('prod', 'backend'); a deduplicação também era driblada (['a,b', 'a']
    lia de volta ['a', 'b', 'a']).
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


@pytest.fixture
def cliente_com_banco(tmp_path):
    from backend.app import app
    from backend.database import Base, RepositorioAnalisado, get_db

    engine = create_engine(f"sqlite:///{tmp_path / 'hist.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    Sessao = sessionmaker(bind=engine)
    db = Sessao()
    repo = RepositorioAnalisado(url="https://github.com/o/tags", nome="tags")
    db.add(repo)
    db.commit()
    repo_id = repo.id
    db.close()

    def _get_db():
        s = Sessao()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _get_db
    try:
        yield TestClient(app), repo_id
    finally:
        app.dependency_overrides.pop(get_db, None)
        engine.dispose()


# ---------------------------------------------------------------------
# data-routers#19 — o que o PUT devolve é o que o GET lê
# ---------------------------------------------------------------------
@pytest.mark.parametrize("payload,esperado", [
    (["prod,backend", "ção"], ["prod", "backend", "ção"]),
    (["a,b", "a"], ["a", "b"]),
    ([" x , ,y ", "y"], ["x", "y"]),
    ("prod,backend,ção", ["prod", "backend", "ção"]),
])
def test_put_de_tags_devolve_o_que_fica_gravado(cliente_com_banco, payload, esperado):
    cliente, repo_id = cliente_com_banco
    r = cliente.put(f"/api/history/{repo_id}/tags", json={"tags": payload})
    assert r.status_code == 200
    assert r.json()["tags"] == esperado
    gravado = next(x for x in cliente.get("/api/history").json() if x["id"] == repo_id)
    assert gravado["tags"] == esperado


# ---------------------------------------------------------------------
# brokers#24 — broker que devolve {'error': ...} encerra a task em 'error'
# ---------------------------------------------------------------------
def _runners():
    from backend.routers import search_proactive as sp
    return [sp.roadmap_task_runner, sp.radar_task_runner, sp.translate_task_runner]


@pytest.fixture
def brokers_em(monkeypatch):
    from backend import radar_broker, roadmap_broker, translate_broker

    def _apontar(caminho):
        for mod in (radar_broker, roadmap_broker, translate_broker):
            monkeypatch.setattr(mod, "PROJECTS_PATH", str(caminho))
    return _apontar


@pytest.mark.parametrize("indice", [0, 1, 2], ids=["roadmap", "radar", "translate"])
def test_projects_path_inexistente_vira_task_com_erro(tmp_path, brokers_em, indice):
    from backend.state import active_tasks

    brokers_em(tmp_path / "nao_existe")
    task_id = f"t-e4-erro-{indice}"
    try:
        _runners()[indice](task_id)
        task = active_tasks[task_id]
        assert task["status"] == "error"
        assert "não encontrado" in task["error"]
    finally:
        active_tasks.pop(task_id, None)


@pytest.mark.parametrize("indice", [0, 1, 2], ids=["roadmap", "radar", "translate"])
def test_pasta_sem_arquivos_conclui_com_a_mensagem_do_broker(tmp_path, brokers_em, indice):
    from backend.state import active_tasks

    brokers_em(tmp_path)
    task_id = f"t-e4-vazio-{indice}"
    try:
        _runners()[indice](task_id)
        task = active_tasks[task_id]
        assert task["status"] == "completed" and task.get("error") is None
        assert task["message"] == task["result"]["message"]
        assert "Nenhum arquivo" in task["message"]
    finally:
        active_tasks.pop(task_id, None)
