"""Etapa 3 (brokers_arquivos) — brokers#15: dedup de /api/directed_search e /api/scan_projects.

Bug: `@require_idempotent(target_field="projeto"/"project")` chamava
`state.find_active_task_for(projeto)`, uma busca por SUBSTRING (sem caixa) no
`message` de QUALQUER task ativa:

  * as mensagens da busca direcionada nunca contêm o nome do projeto, então
    duas buscas idênticas rodavam as duas (o dedup nunca achava a própria task);
  * qualquer OUTRA task cuja mensagem cite o projeto ('Extraindo links e textos
    de X', 'Reversa: Scout mapeando estrutura' — e o usuário tem um projeto
    chamado 'Reversa') era devolvida no lugar: a busca/varredura do usuário
    nunca começava e o frontend acompanhava a task alheia.

Correção: o dedup é pelo `kind` da PRÓPRIA operação, que os endpoints já
gravavam ('directed_search:<projeto>', 'scan_projects:<projeto>').
Runners trocados por no-op: as tasks ficam 'running' como o endpoint as criou.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def ambiente(tmp_path, monkeypatch):
    import backend.app as app_mod
    import backend.routers.projects as projects_mod
    import backend.routers.search_proactive as sp_mod
    from backend.state import active_tasks

    for nome in ("Reversa", "Projeto_Alpha"):
        (tmp_path / nome).mkdir()
    monkeypatch.setattr(projects_mod, "PROJECTS_PATH", str(tmp_path))
    monkeypatch.setattr(app_mod, "scan_projects_runner", lambda *a, **k: None)
    monkeypatch.setattr(sp_mod, "directed_search_runner", lambda *a, **k: None)

    antes = set(active_tasks.keys())
    yield TestClient(app_mod.app), active_tasks
    for tid in set(active_tasks.keys()) - antes:
        active_tasks.pop(tid, None)


def _task_alheia(active_tasks, tid, mensagem):
    active_tasks[tid] = {"status": "running", "progress": 30, "message": mensagem,
                         "result": None, "error": None, "kind": "reversa_pipeline"}


def test_directed_search_identica_e_dedupada_na_propria_task(ambiente):
    client, _tasks = ambiente
    corpo = {"descricao": "oauth2 com jwt", "projeto": "Projeto_Alpha"}

    r1 = client.post("/api/directed_search", json=corpo).json()
    r2 = client.post("/api/directed_search", json=corpo).json()

    assert r1["dedup"] is False
    assert r2["dedup"] is True and r2["task_id"] == r1["task_id"]


@pytest.mark.parametrize("mensagem", [
    "Extraindo links e textos de Projeto_Alpha...",
    "Reversa: Scout mapeando estrutura de projeto_alpha",
])
def test_directed_search_nao_e_sequestrada_por_task_alheia(ambiente, mensagem):
    client, tasks = ambiente
    _task_alheia(tasks, "task-alheia", mensagem)

    r = client.post("/api/directed_search", json={"descricao": "oauth2", "projeto": "Projeto_Alpha"}).json()

    assert r["dedup"] is False and r["task_id"] != "task-alheia"
    assert tasks[r["task_id"]]["kind"] == "directed_search:Projeto_Alpha"


def test_scan_projects_nao_e_sequestrado_pelo_pipeline_reversa(ambiente):
    client, tasks = ambiente
    _task_alheia(tasks, "reversa-pipeline", "Reversa: Scout mapeando estrutura")

    r1 = client.post("/api/scan_projects", json={"project": "Reversa"}).json()
    r2 = client.post("/api/scan_projects", json={"project": "Reversa"}).json()

    assert r1["dedup"] is False and r1["task_id"] != "reversa-pipeline"
    assert r2["dedup"] is True and r2["task_id"] == r1["task_id"]


def test_busca_e_varredura_do_mesmo_projeto_sao_operacoes_distintas(ambiente):
    client, _tasks = ambiente

    varredura = client.post("/api/scan_projects", json={"project": "Projeto_Alpha"}).json()
    busca = client.post("/api/directed_search", json={"descricao": "x", "projeto": "Projeto_Alpha"}).json()

    assert varredura["dedup"] is False and busca["dedup"] is False
    assert varredura["task_id"] != busca["task_id"]


def test_task_concluida_nao_dedupa(ambiente):
    client, tasks = ambiente
    corpo = {"descricao": "oauth2", "projeto": "Projeto_Alpha"}

    r1 = client.post("/api/directed_search", json=corpo).json()
    tasks[r1["task_id"]].update({"status": "completed", "progress": 100})
    r2 = client.post("/api/directed_search", json=corpo).json()

    assert r2["dedup"] is False and r2["task_id"] != r1["task_id"]
