"""Sprint 50 Bloco A — renomeação atômica de identidade (TDD, escrito ANTES do código).

`rename_reversa_identity(old, new)` move a pasta de artefatos + o Blueprint + o
state, reescreve o token dentro do Blueprint/manifest, e é fail-secure
(aborta se o destino já existe; rejeita nomes que escapam do sandbox).
"""
import json

import pytest

from backend.reversa_orchestrator import ReversaOrchestrator


def _mk_orch(tmp_path):
    return ReversaOrchestrator(
        workspace_dir=tmp_path / "ws",
        sdd_base=tmp_path / "sdd",
        state_base=tmp_path / "state",
    )


def _seed_repo(orch, name, original_path="C:/Apps/x"):
    d = orch.sdd_base / name
    d.mkdir(parents=True, exist_ok=True)
    (d / f"Blueprint_Reversa_{name}.md").write_text(
        f"# Blueprint {name}\n\n> repo: {name}\n", encoding="utf-8"
    )
    (d / "manifest.json").write_text(
        json.dumps({
            "files": {f"Blueprint_Reversa_{name}.md": {"sha256": "x", "bytes": 1}},
            "source": {"original_path": original_path},
        }),
        encoding="utf-8",
    )
    (orch.state_base / f"{name}.json").write_text(
        json.dumps({"repo_name": name, "completed_phases": []}), encoding="utf-8"
    )
    return d


def test_rename_identity_move_pasta_e_blueprint_e_state(tmp_path):
    orch = _mk_orch(tmp_path)
    _seed_repo(orch, "oldname")

    orch.rename_reversa_identity("oldname", "Claude")

    assert not (orch.sdd_base / "oldname").exists()
    assert (orch.sdd_base / "Claude").exists()
    assert (orch.sdd_base / "Claude" / "Blueprint_Reversa_Claude.md").exists()
    assert not (orch.sdd_base / "Claude" / "Blueprint_Reversa_oldname.md").exists()
    assert (orch.state_base / "Claude.json").exists()
    assert not (orch.state_base / "oldname.json").exists()


def test_rename_identity_reescreve_token_no_blueprint_e_manifest(tmp_path):
    orch = _mk_orch(tmp_path)
    _seed_repo(orch, "oldname")

    orch.rename_reversa_identity("oldname", "Claude")

    bp = (orch.sdd_base / "Claude" / "Blueprint_Reversa_Claude.md").read_text(encoding="utf-8")
    assert "oldname" not in bp
    assert "Claude" in bp
    mf = json.loads((orch.sdd_base / "Claude" / "manifest.json").read_text(encoding="utf-8"))
    assert "Blueprint_Reversa_Claude.md" in mf["files"]
    assert "Blueprint_Reversa_oldname.md" not in mf["files"]


def test_rename_identity_aborta_se_destino_existe(tmp_path):
    orch = _mk_orch(tmp_path)
    _seed_repo(orch, "oldname")
    _seed_repo(orch, "Claude")  # destino JÁ existe

    with pytest.raises(Exception):
        orch.rename_reversa_identity("oldname", "Claude")

    # Fail-secure: nada foi tocado.
    assert (orch.sdd_base / "oldname").exists()
    assert (orch.sdd_base / "Claude" / "Blueprint_Reversa_Claude.md").exists()


def test_rename_identity_rejeita_new_name_com_dotdot(tmp_path):
    orch = _mk_orch(tmp_path)
    _seed_repo(orch, "oldname")

    with pytest.raises(Exception):
        orch.rename_reversa_identity("oldname", "../escape")

    assert (orch.sdd_base / "oldname").exists()  # intacto


def test_chat_e_uninstall_funcionam_apos_rename(tmp_path):
    """A identidade move por inteiro: uninstall pelo NOVO nome acha os artefatos;
    o nome ANTIGO já não existe (sem órfãos)."""
    orch = _mk_orch(tmp_path)
    _seed_repo(orch, "oldname")

    orch.rename_reversa_identity("oldname", "Claude")

    res = orch.uninstall("Claude")
    assert any("Blueprint_Reversa_Claude.md" in f for f in res["files_removed"])
    assert not (orch.sdd_base / "Claude").exists()
    # uninstall do nome ANTIGO é idempotente e não acha nada.
    res_old = orch.uninstall("oldname")
    assert res_old["files_removed"] == []


# --------------------------------------------------------------------------
# Endpoint POST /api/reversa/rename — DB isolado (NUNCA toca o repos.db real)
# --------------------------------------------------------------------------

def test_rename_endpoint_move_db_e_reindexa(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    import backend.app as app_module
    import backend.database as db_module
    import backend.reversa_orchestrator as ro
    import backend.trigram_index as ti

    # DB isolado em arquivo temporário.
    test_engine = create_engine(
        f"sqlite:///{tmp_path / 'rename.db'}", connect_args={"check_same_thread": False}
    )
    db_module.Base.metadata.create_all(bind=test_engine)
    TestSession = sessionmaker(bind=test_engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(db_module, "SessionLocal", TestSession)

    # Orquestrador default (conftest redireciona sdd/state/ws p/ tmp).
    orch = ro.get_default_orchestrator()
    _seed_repo(orch, "oldslug")

    db = TestSession()
    try:
        db.add(db_module.RepositorioAnalisado(
            url="local://oldslug", nome="oldslug",
            reversa_artifacts_dir=str(orch.sdd_base / "oldslug"),
        ))
        db.commit()
    finally:
        db.close()

    chamado = {}
    monkeypatch.setattr(ti, "update_index_for_repo", lambda name, **kw: chamado.update(name=name) or 0)

    client = TestClient(app_module.app)
    resp = client.post("/api/reversa/rename/oldslug", json={"new_name": "MeuApp"})
    assert resp.status_code == 200, resp.text

    assert (orch.sdd_base / "MeuApp").exists()
    assert not (orch.sdd_base / "oldslug").exists()

    db = TestSession()
    try:
        row = db.query(db_module.RepositorioAnalisado).filter_by(nome="MeuApp").first()
        assert row is not None
        assert "MeuApp" in row.reversa_artifacts_dir
    finally:
        db.close()

    assert chamado.get("name") == "MeuApp"


def test_rename_endpoint_rejeita_new_name_invalido(tmp_path):
    from fastapi.testclient import TestClient
    import backend.app as app_module
    import backend.reversa_orchestrator as ro

    orch = ro.get_default_orchestrator()
    _seed_repo(orch, "oldslug")

    client = TestClient(app_module.app)
    resp = client.post("/api/reversa/rename/oldslug", json={"new_name": "../escape"})
    assert resp.status_code == 400
