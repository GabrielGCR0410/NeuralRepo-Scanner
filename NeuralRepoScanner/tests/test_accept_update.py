"""Sprint 50 Bloco B — decisão do usuário sobre a RE (TDD, escrito ANTES do código).

POST /api/reversa/accept_update/{repo_id}:
  accept=true  → limpa pendência, renomeia se pedido (Bloco A) e dispara a RE.
  accept=false → limpa pendência, carimba verificação e NÃO repergunta.
"""
import json

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


def _iso_db(tmp_path, monkeypatch):
    import backend.database as db_module
    engine = create_engine(
        f"sqlite:///{tmp_path / 'au.db'}", connect_args={"check_same_thread": False}
    )
    db_module.Base.metadata.create_all(bind=engine)
    TestSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(db_module, "SessionLocal", TestSession)
    return db_module, TestSession


def _add_repo(TestSession, db_module, **kw):
    db = TestSession()
    try:
        r = db_module.RepositorioAnalisado(**kw)
        db.add(r)
        db.commit()
        return r.id
    finally:
        db.close()


def _client():
    from fastapi.testclient import TestClient
    import backend.app as app_module
    return TestClient(app_module.app)


def _spy_single_runner(monkeypatch):
    """Substitui o disparo real da RE por um spy (não roda pipeline pesado).

    Etapa 4 (reversa-router#16): o spy encerra a task como o runner real faria (o
    TestClient roda a background task até o fim). Sem isso ela ficava 'pending'
    para sempre e o dedup por URL do accept_update recusava (409) o próximo teste
    do mesmo repo.
    """
    import backend.app as app
    from backend.state import active_tasks
    chamadas = []

    def _spy(*a, **k):
        chamadas.append((a, k))
        active_tasks.pop(a[0], None)

    monkeypatch.setattr(app, "_reversa_single_runner", _spy)
    return chamadas


def test_accept_update_aceitar_dispara_pipeline(tmp_path, monkeypatch):
    db_module, TS = _iso_db(tmp_path, monkeypatch)
    rid = _add_repo(TS, db_module, url="https://github.com/a/b", nome="b", update_pendente=True)
    chamadas = _spy_single_runner(monkeypatch)

    resp = _client().post(f"/api/reversa/accept_update/{rid}", json={"accept": True})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["accepted"] is True and body.get("task_id")
    assert len(chamadas) == 1  # RE disparada

    db = TS()
    try:
        r = db.query(db_module.RepositorioAnalisado).filter_by(id=rid).first()
        assert bool(r.update_pendente) is False
    finally:
        db.close()


def test_accept_update_recusar_atualiza_hash_e_nao_repergunta(tmp_path, monkeypatch):
    db_module, TS = _iso_db(tmp_path, monkeypatch)
    rid = _add_repo(TS, db_module, url="https://github.com/a/b", nome="b", update_pendente=True)
    chamadas = _spy_single_runner(monkeypatch)

    resp = _client().post(f"/api/reversa/accept_update/{rid}", json={"accept": False})
    assert resp.status_code == 200, resp.text
    assert resp.json()["accepted"] is False
    assert chamadas == []  # RE NÃO disparada ao recusar

    db = TS()
    try:
        r = db.query(db_module.RepositorioAnalisado).filter_by(id=rid).first()
        assert bool(r.update_pendente) is False
        assert r.ultima_verificacao is not None  # carimbada → não repergunta
    finally:
        db.close()


def test_accept_update_com_rename_chama_rename_identity(tmp_path, monkeypatch):
    db_module, TS = _iso_db(tmp_path, monkeypatch)
    import backend.reversa_orchestrator as ro
    rid = _add_repo(TS, db_module, url="https://github.com/a/b", nome="oldname",
                    update_pendente=True, reversa_artifacts_dir="/x/oldname")
    _spy_single_runner(monkeypatch)

    # Spy no rename atômico (Bloco A): prova a dependência A↔B.
    renames = []
    orch = ro.get_default_orchestrator()
    monkeypatch.setattr(orch, "rename_reversa_identity",
                        lambda old, new: renames.append((old, new)) or {"changed": True})
    monkeypatch.setattr(ro, "get_default_orchestrator", lambda: orch)

    resp = _client().post(
        f"/api/reversa/accept_update/{rid}",
        json={"accept": True, "do_rename": True, "new_name": "NovoNome"},
    )
    assert resp.status_code == 200, resp.text
    assert renames == [("oldname", "NovoNome")]

    db = TS()
    try:
        r = db.query(db_module.RepositorioAnalisado).filter_by(id=rid).first()
        assert r.nome == "NovoNome"
        assert "NovoNome" in r.reversa_artifacts_dir
    finally:
        db.close()


def test_accept_update_rejeita_new_name_invalido(tmp_path, monkeypatch):
    db_module, TS = _iso_db(tmp_path, monkeypatch)
    rid = _add_repo(TS, db_module, url="https://github.com/a/b", nome="oldname", update_pendente=True)
    _spy_single_runner(monkeypatch)

    resp = _client().post(
        f"/api/reversa/accept_update/{rid}",
        json={"accept": True, "do_rename": True, "new_name": "../escape"},
    )
    assert resp.status_code == 400


def test_accept_update_repo_inexistente_404(tmp_path, monkeypatch):
    _iso_db(tmp_path, monkeypatch)
    _spy_single_runner(monkeypatch)
    resp = _client().post("/api/reversa/accept_update/99999", json={"accept": True})
    assert resp.status_code == 404
