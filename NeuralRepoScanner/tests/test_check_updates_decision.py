"""Sprint 50 Bloco B — re-checagem SEM RE silenciosa (TDD, escrito ANTES do código).

check_updates detecta atualização por SHA mas, por padrão (AUTO_REVERSA=false),
NÃO dispara a Engenharia Reversa: marca `update_pendente` e devolve `re_disponivel`
por item, deixando a decisão para o usuário (/accept_update). AUTO_REVERSA=true
preserva o disparo automático (retrocompat).
"""
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


def _iso_db(tmp_path, monkeypatch):
    import backend.database as db_module
    engine = create_engine(
        f"sqlite:///{tmp_path / 'cu.db'}", connect_args={"check_same_thread": False}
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


def _mock_externos(monkeypatch, sha="newsha", commits=("c1: feat", "c2: fix")):
    import backend.app as app
    monkeypatch.setattr(app, "get_latest_commit", lambda url: sha)
    monkeypatch.setattr(app, "get_commits_since", lambda url, prev: list(commits))
    monkeypatch.setattr(
        app, "analyze_updates",
        lambda nome, commits, ctx: {"data": {"resumo_mudancas": "x", "impacto_nos_projetos": "y", "acao_recomendada": "z"}},
    )
    monkeypatch.setattr(app, "read_local_context", lambda base_path=None: {})


class _FakeOrch:
    def __init__(self, sdd_base):
        self.sdd_base = sdd_base
        self.pipeline_calls = []

    def execute_full_pipeline(self, *a, **k):
        self.pipeline_calls.append((a, k))
        return {"status": "Sucesso"}


def _patch_orch(monkeypatch, tmp_path):
    import backend.reversa_orchestrator as ro
    sdd = tmp_path / "sdd"
    sdd.mkdir(exist_ok=True)
    fake = _FakeOrch(sdd)
    monkeypatch.setattr(ro, "get_default_orchestrator", lambda: fake)
    return fake


def _row(TestSession, db_module, rid):
    db = TestSession()
    try:
        return db.query(db_module.RepositorioAnalisado).filter_by(id=rid).first()
    finally:
        db.close()


# --------------------------------------------------------------------------

def test_check_updates_nao_dispara_re_silenciosa(tmp_path, monkeypatch):
    db_module, TS = _iso_db(tmp_path, monkeypatch)
    import backend.app as app
    import backend.config as cfg
    monkeypatch.setattr(cfg, "AUTO_REVERSA", False, raising=False)
    rid = _add_repo(TS, db_module, url="https://github.com/x/y", nome="y", hash_ultimo_commit="old")
    _mock_externos(monkeypatch)
    fake = _patch_orch(monkeypatch, tmp_path)

    app.check_updates_runner("t_cu_silent")

    assert fake.pipeline_calls == [], "RE NÃO pode disparar sob AUTO_REVERSA=false"
    r = _row(TS, db_module, rid)
    assert bool(r.update_pendente) is True


def test_check_updates_detecta_sha_diferente_marca_pendente(tmp_path, monkeypatch):
    db_module, TS = _iso_db(tmp_path, monkeypatch)
    import backend.app as app
    import backend.config as cfg
    monkeypatch.setattr(cfg, "AUTO_REVERSA", False, raising=False)
    rid = _add_repo(TS, db_module, url="https://github.com/a/b", nome="b", hash_ultimo_commit="old")
    _mock_externos(monkeypatch, sha="DIFERENTE")
    _patch_orch(monkeypatch, tmp_path)

    app.check_updates_runner("t_cu_sha")

    r = _row(TS, db_module, rid)
    assert bool(r.update_pendente) is True
    assert r.hash_ultimo_commit == "DIFERENTE"


def test_check_updates_retorna_re_disponivel_por_item(tmp_path, monkeypatch):
    db_module, TS = _iso_db(tmp_path, monkeypatch)
    import backend.app as app
    import backend.config as cfg
    from backend.state import active_tasks
    monkeypatch.setattr(cfg, "AUTO_REVERSA", False, raising=False)
    rid = _add_repo(TS, db_module, url="https://github.com/a/b", nome="b", hash_ultimo_commit="old")
    _mock_externos(monkeypatch)
    _patch_orch(monkeypatch, tmp_path)

    app.check_updates_runner("t_cu_item")

    res = active_tasks["t_cu_item"]["result"]
    assert len(res["atualizados"]) == 1
    item = res["atualizados"][0]
    assert item["re_disponivel"] is True
    assert item["repo_id"] == rid


def test_check_updates_grava_changelog_em_arquivo_separado(tmp_path, monkeypatch):
    db_module, TS = _iso_db(tmp_path, monkeypatch)
    import backend.app as app
    import backend.config as cfg
    monkeypatch.setattr(cfg, "AUTO_REVERSA", False, raising=False)
    _add_repo(TS, db_module, url="https://github.com/a/b", nome="b", hash_ultimo_commit="old")
    _mock_externos(monkeypatch, commits=("c1: alpha", "c2: beta", "c3: gamma"))
    fake = _patch_orch(monkeypatch, tmp_path)
    # A pasta de artefatos do repo precisa existir para o changelog ser gravado.
    (fake.sdd_base / "b").mkdir(parents=True, exist_ok=True)

    app.check_updates_runner("t_cu_cl")

    cl = fake.sdd_base / "b" / "CHANGELOG.md"
    assert cl.exists()
    txt = cl.read_text(encoding="utf-8")
    assert "c1: alpha" in txt and "c3: gamma" in txt


def test_check_updates_auto_aceita_quando_auto_reversa_true(tmp_path, monkeypatch):
    db_module, TS = _iso_db(tmp_path, monkeypatch)
    import backend.app as app
    import backend.config as cfg
    monkeypatch.setattr(cfg, "AUTO_REVERSA", True, raising=False)
    rid = _add_repo(TS, db_module, url="https://github.com/a/b", nome="b", hash_ultimo_commit="old")
    _mock_externos(monkeypatch)
    fake = _patch_orch(monkeypatch, tmp_path)

    app.check_updates_runner("t_cu_auto")

    assert len(fake.pipeline_calls) == 1, "AUTO_REVERSA=true deve auto-disparar a RE"
    r = _row(TS, db_module, rid)
    assert bool(r.update_pendente) is False  # auto-aceito → sem pendência


def test_update_pendente_persiste_no_db_apos_reload(tmp_path, monkeypatch):
    db_module, TS = _iso_db(tmp_path, monkeypatch)
    rid = _add_repo(TS, db_module, url="https://github.com/a/b", nome="b", update_pendente=True)
    # "reload": nova sessão, mesma engine.
    db = TS()
    try:
        r = db.query(db_module.RepositorioAnalisado).filter_by(id=rid).first()
        assert bool(r.update_pendente) is True
    finally:
        db.close()


def test_escrever_changelog_sem_pasta_nao_cria(tmp_path):
    from backend.app import _escrever_changelog
    # Pasta inexistente → não grava (não cria pasta vazia só p/ changelog).
    assert _escrever_changelog(tmp_path / "sdd", "naoexiste", ["c1"]) is False
    assert not (tmp_path / "sdd" / "naoexiste").exists()
