"""Etapa 3 (runners) — Reversa em background disparada pelos lotes.

Achados:
- app-core#10: o upload de arquivo (/api/analyze_file) disparava o pipeline Reversa
  completo (15-30 min cada) para TODA URL tratada — hits de cache, repos já analisados
  e recursos do Hugging Face — ignorando AUTO_REVERSA (opt-in da Sprint 23.1; o próprio
  runner grava 'Pendente — use /api/reversa/batch'). Agora: só com AUTO_REVERSA=true e
  só para repos NOVOS fora do Hugging Face.
- app-core#6: a Reversa em background do scan de projetos (`_bg`) só contava status —
  nunca gravava o resultado das URLs no RepositorioAnalisado (cards sem docs e o
  /api/reversa/batch only_pending refazia tudo). Agora usa o mesmo runner de lista
  (`_reversa_lista_runner`, keep-most-complete) — projetos locais continuam rodando
  (documentado no Blueprint: 'cada projeto local escaneado gera automaticamente sua
  documentação Reversa').
"""
from __future__ import annotations

import threading
import time
import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


@pytest.fixture
def banco(tmp_path, monkeypatch):
    import backend.database as db_mod
    engine = create_engine(f"sqlite:///{tmp_path / 'bg.db'}", connect_args={"check_same_thread": False})
    db_mod.Base.metadata.create_all(bind=engine)
    sessao = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(db_mod, "SessionLocal", sessao)
    return sessao


@pytest.fixture
def tid():
    from backend.state import active_tasks
    t = f"t-etapa3-bg-{uuid.uuid4().hex[:8]}"
    yield t
    info = active_tasks.pop(t, None) or {}
    rtid = (info.get("result") or {}).get("reversa_task_id") if isinstance(info.get("result"), dict) else None
    if rtid:  # espera a Reversa em background (orquestrador falso) terminar
        fim = time.monotonic() + 10
        while time.monotonic() < fim and (active_tasks.get(rtid) or {}).get("status") == "running":
            time.sleep(0.05)
        active_tasks.pop(rtid, None)


def _dados(nome: str) -> dict:
    return {"repositorio": nome, "descricao_simplificada": f"desc {nome}", "seguro": "Sim",
            "nivel_risco": "Baixo", "aplicabilidade": "", "cuidados_implementacao": ""}


# ---------------------------------------------------------------------------
# app-core#10 — analyze_file
# ---------------------------------------------------------------------------

@pytest.fixture
def lote(banco, monkeypatch):
    import backend.app as app_mod
    import backend.database as db_mod

    db = banco()
    try:  # hit de cache: repo já analisado (com descrição)
        db.add(db_mod.RepositorioAnalisado(url="https://github.com/o/cached", nome="cached", descricao="ok"))
        db.commit()
    finally:
        db.close()

    disparos: list = []
    disparou = threading.Event()

    def _gravar(*a, **k):
        disparos.append(a)
        disparou.set()

    monkeypatch.setattr(app_mod, "_reversa_lista_runner", _gravar)
    monkeypatch.setattr(app_mod, "read_local_context", lambda base_path=None: "ctx")
    monkeypatch.setattr(app_mod, "extract_projects_from_text", lambda texto: [])
    monkeypatch.setattr(app_mod, "update_project_radar", lambda **k: None)
    monkeypatch.setattr(app_mod, "get_repo_details", lambda url: {"name": url.rsplit("/", 1)[-1]})
    monkeypatch.setattr(app_mod, "analyze_repository", lambda d, c, *a, **k: {"data": _dados(d["name"])})
    monkeypatch.setattr(app_mod, "get_hf_metadata", lambda url: {"name": "org/model"})
    monkeypatch.setattr(app_mod, "analyze_hf_resource", lambda d, c, *a, **k: {"data": _dados("model")})
    return app_mod, disparos, disparou


_URLS = ["https://github.com/o/cached", "https://github.com/o/novo", "https://huggingface.co/org/model"]


def test_analyze_file_sem_auto_reversa_nao_dispara_reversa(lote, tid, monkeypatch):
    import backend.config as cfg
    from backend.state import active_tasks
    app_mod, disparos, disparou = lote
    monkeypatch.setattr(cfg, "AUTO_REVERSA", False)

    app_mod.analyze_file_runner(tid, "lista.txt", list(_URLS), [])

    task = active_tasks[tid]
    assert task["status"] == "completed"
    assert "reversa_task_id" not in task["result"], task["result"]
    assert not disparou.wait(0.5), f"Reversa disparada com AUTO_REVERSA=false: {disparos}"
    assert "Reversa em background" not in task["message"]


def test_analyze_file_com_auto_reversa_dispara_so_repos_novos_fora_do_hf(lote, tid, monkeypatch):
    import backend.config as cfg
    from backend.state import active_tasks
    app_mod, disparos, disparou = lote
    monkeypatch.setattr(cfg, "AUTO_REVERSA", True)

    app_mod.analyze_file_runner(tid, "lista.txt", list(_URLS), [])

    assert disparou.wait(5), "Reversa não disparada com AUTO_REVERSA=true"
    assert [a[1] for a in disparos] == [["https://github.com/o/novo"]]
    assert active_tasks[tid]["result"]["reversa_url_count"] == 1


# ---------------------------------------------------------------------------
# app-core#6 — scan_projects: o resultado da Reversa das URLs vai para o banco
# ---------------------------------------------------------------------------

def test_scan_projects_grava_no_banco_a_reversa_das_urls(banco, tid, tmp_path, monkeypatch):
    import backend.app as app_mod
    import backend.database as db_mod
    import backend.reversa_orchestrator as orch_mod
    from backend.state import active_tasks

    url = "https://github.com/aaa/repoA"
    proj = tmp_path / "portfolio" / "Proj_A"
    proj.mkdir(parents=True)
    (proj / "README.md").write_text(f"Usamos {url} aqui.\n", encoding="utf-8")
    monkeypatch.setattr(app_mod, "PROJECTS_PATH", str(tmp_path / "portfolio"))
    monkeypatch.setattr(app_mod, "read_local_context", lambda base_path=None: "ctx")
    monkeypatch.setattr(app_mod, "extract_projects_from_text", lambda texto: [])
    monkeypatch.setattr(app_mod, "update_project_radar", lambda **k: None)
    monkeypatch.setattr(app_mod, "get_repo_details", lambda u: {"name": "repoA"})
    monkeypatch.setattr(app_mod, "analyze_repository", lambda d, c, *a, **k: {"data": _dados("repoA")})

    chamadas: list = []

    class _Orq:
        def execute_full_pipeline(self, alvo, *a, **k):
            chamadas.append((alvo, k.get("local_path")))
            return {"status": "Sucesso", "doc_level": k.get("doc_level", "completo"),
                    "reconstruction_plan_md": "PLANO DE RECONSTRUCAO", "c4_context": "graph TD; A-->B",
                    "artifacts_dir": str(tmp_path / "sdd" / "repoA")}

    monkeypatch.setattr(orch_mod, "get_default_orchestrator", lambda: _Orq())

    app_mod.scan_projects_runner(tid, "Proj_A")

    rtid = active_tasks[tid]["result"]["reversa_task_id"]
    fim = time.monotonic() + 10
    while time.monotonic() < fim and (active_tasks.get(rtid) or {}).get("status") != "completed":
        time.sleep(0.05)
    assert (active_tasks.get(rtid) or {}).get("status") == "completed", active_tasks.get(rtid)

    # O projeto local também passou pelo pipeline (comportamento documentado).
    assert any(lp for _, lp in chamadas), chamadas
    db = banco()
    try:
        repo = db.query(db_mod.RepositorioAnalisado).filter_by(url=url).first()
        assert repo.reconstruction_plan_md == "PLANO DE RECONSTRUCAO"
        assert repo.reversa_status == "Sucesso"
        assert repo.reversa_artifacts_dir.endswith("repoA")
    finally:
        db.close()
