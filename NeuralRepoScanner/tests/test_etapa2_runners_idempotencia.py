"""Etapa 2 (runners) — a proteção contra execução dupla vale durante TODO o runner.

Achado: data-routers#0.

BUG: `@require_idempotent(runner_kind=...)` acha a task ativa por
`active_tasks[tid]["kind"]`. Os endpoints /api/check_updates e /api/update_all gravam
o `kind`, mas a 1ª linha de cada runner fazia `active_tasks[task_id] = {...}` (dict
novo, SEM `kind`). A partir daí toda nova requisição disparava OUTRA varredura
completa (~540 repos: API do GitHub, LLM, CHANGELOG em dobro) — e o frontend chama
checkUpdates() a cada carga de página. O teste antigo (test_sprint41_robustness)
trocava o runner por um no-op que preservava o dict, por isso não pegava o bug.

Aqui o runner é o REAL; a 2ª requisição é feita pelo mesmo TestClient DE DENTRO do
1º runner (a 1ª task está comprovadamente em execução quando ela chega).

Efeito colateral tratado junto: com o dedup funcionando, "Reavaliar todos" durante
uma reavaliação passa a receber a resposta de dedup — que precisa trazer `urls`
(o frontend faz `renderFileTable(urls)` e lê `urls.length`).
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


@pytest.fixture
def banco_isolado(tmp_path, monkeypatch):
    """SQLite só deste teste (runners, get_db e persistência de tasks usam SessionLocal)."""
    import backend.database as db_mod
    engine = create_engine(f"sqlite:///{tmp_path / 'idem.db'}",
                           connect_args={"check_same_thread": False})
    db_mod.Base.metadata.create_all(bind=engine)
    sessao = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(db_mod, "SessionLocal", sessao)
    db = sessao()
    try:
        for i in (1, 2):
            db.add(db_mod.RepositorioAnalisado(
                url=f"https://github.com/acme/idem-{i}", nome=f"idem-{i}",
                descricao="d", hash_ultimo_commit="sha-antigo",
            ))
        db.commit()
    finally:
        db.close()
    return sessao


@pytest.fixture
def sem_tasks_do_kind():
    """Remove tasks de check_updates/update_all deixadas por outros testes (e as nossas)."""
    from backend.state import active_tasks

    def _limpar():
        for tid in list(active_tasks.keys()):
            info = active_tasks.get(tid)
            if isinstance(info, dict) and info.get("kind") in ("check_updates", "update_all"):
                active_tasks.pop(tid, None)

    _limpar()
    yield
    _limpar()


@pytest.fixture
def client():
    from backend.app import app
    return TestClient(app)


def test_check_updates_segunda_chamada_durante_o_runner_e_dedupada(
        client, banco_isolado, sem_tasks_do_kind, monkeypatch):
    import backend.app as app_mod

    respostas_internas = []
    execucoes = []
    estado = {"aninhou": False}

    def _latest_commit(url):
        execucoes.append(url)
        if not estado["aninhou"]:
            # Marca ANTES de aninhar: sem o dedup, a 2ª requisição dispara outro
            # runner que chamaria este mesmo stub (recursão).
            estado["aninhou"] = True
            # 2ª requisição com o 1º runner EM EXECUÇÃO (dentro dele).
            respostas_internas.append(client.get("/api/check_updates").json())
        return "sha-antigo"  # sem novidades: nada de LLM/CHANGELOG

    monkeypatch.setattr(app_mod, "get_latest_commit", _latest_commit)
    monkeypatch.setattr(app_mod, "read_local_context", lambda base_path=None: "ctx")

    r1 = client.get("/api/check_updates")
    assert r1.status_code == 200
    tid1 = r1.json()["task_id"]

    assert respostas_internas, "o runner real não chegou a consultar o GitHub"
    segunda = respostas_internas[0]
    assert segunda["dedup"] is True, segunda
    assert segunda["task_id"] == tid1
    # Uma única varredura: 2 repos, cada um consultado uma vez.
    assert len(execucoes) == 2, execucoes


def test_update_all_segunda_chamada_durante_o_runner_e_dedupada_com_urls(
        client, banco_isolado, sem_tasks_do_kind, monkeypatch):
    import backend.app as app_mod

    respostas_internas = []
    analises = []
    estado = {"aninhou": False}

    def _repo_details(url):
        if not estado["aninhou"]:
            estado["aninhou"] = True  # antes de aninhar (ver teste acima)
            respostas_internas.append(client.post("/api/update_all").json())
        return {"error": "sem rede no teste"}  # item vira erro; o lote segue

    def _analyze(*a, **k):
        analises.append(a)
        return {"error": "não deveria ser chamado"}

    monkeypatch.setattr(app_mod, "get_repo_details", _repo_details)
    monkeypatch.setattr(app_mod, "analyze_repository", _analyze)
    monkeypatch.setattr(app_mod, "read_local_context", lambda base_path=None: "ctx")

    r1 = client.post("/api/update_all")
    assert r1.status_code == 200, r1.text
    d1 = r1.json()
    tid1 = d1["task_id"]

    assert respostas_internas, "o runner real não chegou a buscar os detalhes"
    segunda = respostas_internas[0]
    assert segunda["dedup"] is True, segunda
    assert segunda["task_id"] == tid1
    # Contrato do frontend (renderFileTable(urls)): a resposta de dedup traz as URLs
    # da reavaliação EM ANDAMENTO, para a UI reanexar à task sem TypeError.
    assert sorted(segunda["urls"]) == sorted(d1["urls"])
    assert segunda["total_items"] == len(d1["urls"])


def test_extra_on_dedup_que_falha_nao_derruba_o_dedup(banco_isolado):
    from backend.services.idempotent import require_idempotent
    from backend.state import active_tasks

    tid = "t-etapa2-idem-hook"
    active_tasks[tid] = {"status": "running", "progress": 1, "kind": "etapa2_hook"}
    try:
        def _hook(_task_id):
            raise RuntimeError("falha no hook")

        @require_idempotent(runner_kind="etapa2_hook", extra_on_dedup=_hook)
        def _endpoint():
            return {"task_id": "nova", "dedup": False}

        r = _endpoint()
        assert r["dedup"] is True
        assert r["task_id"] == tid
    finally:
        active_tasks.pop(tid, None)
