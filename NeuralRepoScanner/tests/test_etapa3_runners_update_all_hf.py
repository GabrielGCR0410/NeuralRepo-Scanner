"""Etapa 3 (runners) — 'Reavaliar todos' também reavalia recursos do Hugging Face.

Achado: app-core#14.

BUG: update_all_runner chamava sempre get_repo_details + analyze_repository. Para URLs
huggingface.co (gravadas com fonte='huggingface' pelos runners de análise e de scan),
get_repo_details devolve {'error': 'Provedor de repositório não suportado.'}: itens HF
NUNCA eram reavaliados. Os demais runners já desviam HF para get_hf_metadata +
analyze_hf_resource (e não disparam a Reversa para HF).
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


@pytest.fixture
def banco(tmp_path, monkeypatch):
    import backend.database as db_mod
    engine = create_engine(f"sqlite:///{tmp_path / 'hf.db'}", connect_args={"check_same_thread": False})
    db_mod.Base.metadata.create_all(bind=engine)
    sessao = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(db_mod, "SessionLocal", sessao)
    return sessao


@pytest.fixture
def tid():
    from backend.state import active_tasks
    t = f"t-etapa3-hf-{uuid.uuid4().hex[:8]}"
    yield t
    active_tasks.pop(t, None)


def test_update_all_reavalia_recurso_hugging_face(banco, tid, monkeypatch):
    import backend.app as app_mod
    import backend.config as cfg
    import backend.database as db_mod
    import backend.reversa_orchestrator as orch_mod

    url_hf = "https://huggingface.co/org/modelo"
    url_gh = "https://github.com/org/lib"
    db = banco()
    try:
        db.add(db_mod.RepositorioAnalisado(url=url_hf, nome="modelo", fonte="huggingface", descricao="antiga"))
        db.add(db_mod.RepositorioAnalisado(url=url_gh, nome="lib", fonte="github", descricao="antiga"))
        db.commit()
    finally:
        db.close()

    pipelines: list = []

    class _Orq:
        def execute_full_pipeline(self, url, *a, **k):
            pipelines.append(url)
            return {"status": "Erro", "error": "stub"}

    monkeypatch.setattr(cfg, "AUTO_REVERSA", True)  # HF não passa pela Reversa (como nos outros runners)
    monkeypatch.setattr(orch_mod, "get_default_orchestrator", lambda: _Orq())
    monkeypatch.setattr(app_mod, "read_local_context", lambda base_path=None: "ctx")
    # get_repo_details REAL para o GitHub seria rede: dublado só para a URL do GitHub.
    detalhes_github: list = []

    def _details(url):
        detalhes_github.append(url)
        return {"name": "lib", "readme": "", "file_tree": []}

    monkeypatch.setattr(app_mod, "get_repo_details", _details)
    monkeypatch.setattr(app_mod, "analyze_repository", lambda d, c, *a, **k: {"success": True, "data": {
        "repositorio": "lib", "descricao_simplificada": "nova lib", "seguro": "Sim", "nivel_risco": "Baixo"}})
    monkeypatch.setattr(app_mod, "get_hf_metadata", lambda url: {"name": "org/modelo", "tipo": "model",
                                                                 "readme": "cartão do modelo"})
    monkeypatch.setattr(app_mod, "analyze_hf_resource", lambda d, c, *a, **k: {"success": True, "data": {
        "recurso": "modelo", "descricao_simplificada": "novo modelo", "seguro": "Sim", "nivel_risco": "Baixo",
        "vram_estimada": "8 GB"}})

    app_mod.update_all_runner(tid, [url_hf, url_gh])

    from backend.state import active_tasks
    task = active_tasks[tid]
    assert task["repos"][url_hf]["status"] == "completed", task["repos"][url_hf]
    assert task["result"]["updated"] == 2
    assert detalhes_github == [url_gh], "URL HF passou pelo scanner do GitHub"
    assert pipelines == [url_gh], "Reversa disparada para recurso HF"

    db = banco()
    try:
        hf = db.query(db_mod.RepositorioAnalisado).filter_by(url=url_hf).first()
        assert (hf.descricao, hf.fonte, hf.vram_estimada) == ("novo modelo", "huggingface", "8 GB")
    finally:
        db.close()
