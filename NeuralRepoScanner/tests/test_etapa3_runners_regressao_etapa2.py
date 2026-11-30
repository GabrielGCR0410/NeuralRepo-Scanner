"""Etapa 3 (runners) — regressões de achados médios já corrigidos pela etapa 2.

- xcut-contracts#8: check_updates_runner, update_all_runner e scan_projects_runner
  trocavam o dict da task e perdiam o `kind` gravado pelo router — o dedup de
  @require_idempotent(runner_kind=...) (e o marcador de scan_projects) sumia assim que
  o runner começava. Corrigido na etapa 2 (merge em app._iniciar_task).
- app-core#4: o teto wall-clock por repo (R2) do analyze_file_runner não liberava o
  lote: o `with ThreadPoolExecutor` esperava a análise lenta no __exit__. Corrigido na
  etapa 2 (executor fora do `with`, shutdown(wait=False, cancel_futures=True)).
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
    engine = create_engine(f"sqlite:///{tmp_path / 'reg.db'}", connect_args={"check_same_thread": False})
    db_mod.Base.metadata.create_all(bind=engine)
    sessao = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(db_mod, "SessionLocal", sessao)
    db = sessao()
    try:
        db.add(db_mod.RepositorioAnalisado(url="https://github.com/acme/kind", nome="kind",
                                           descricao="d", hash_ultimo_commit="sha"))
        db.commit()
    finally:
        db.close()
    return sessao


@pytest.fixture
def tid():
    from backend.state import active_tasks
    t = f"t-etapa3-reg-{uuid.uuid4().hex[:8]}"
    yield t
    info = active_tasks.pop(t, None) or {}
    rtid = (info.get("result") or {}).get("reversa_task_id") if isinstance(info.get("result"), dict) else None
    if rtid:
        fim = time.monotonic() + 10
        while time.monotonic() < fim and (active_tasks.get(rtid) or {}).get("status") == "running":
            time.sleep(0.05)
        active_tasks.pop(rtid, None)


# ---------------------------------------------------------------------------
# xcut-contracts#8 — o `kind` do router sobrevive durante o runner
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("runner, kind", [
    ("check_updates", "check_updates"),
    ("update_all", "update_all"),
    ("scan_projects", "scan_projects:ProjKind"),
])
def test_kind_gravado_pelo_router_sobrevive_durante_o_runner(banco, tid, tmp_path, monkeypatch, runner, kind):
    import backend.app as app_mod
    import backend.reversa_orchestrator as orch_mod
    from backend.state import active_tasks, find_active_task_by_kind

    # Entrada 'pending' exatamente como o router a cria.
    active_tasks[tid] = {"status": "pending", "progress": 0, "message": "agendado",
                         "result": None, "error": None, "kind": kind}
    vistos: list = []

    def _durante_o_runner(*a, **k):
        vistos.append((active_tasks[tid].get("kind"), find_active_task_by_kind(kind)))

    class _Orq:
        def execute_full_pipeline(self, *a, **k):
            return {"status": "Erro", "error": "stub"}

    monkeypatch.setattr(orch_mod, "get_default_orchestrator", lambda: _Orq())
    monkeypatch.setattr(app_mod, "read_local_context", lambda base_path=None: "ctx")
    monkeypatch.setattr(app_mod, "analyze_repository", lambda *a, **k: {"error": "sem LLM no teste"})

    if runner == "check_updates":
        monkeypatch.setattr(app_mod, "get_latest_commit", lambda url: _durante_o_runner() or "sha")
        app_mod.check_updates_runner(tid)
    elif runner == "update_all":
        monkeypatch.setattr(app_mod, "get_repo_details", lambda url: _durante_o_runner() or {"error": "x"})
        app_mod.update_all_runner(tid, ["https://github.com/acme/kind"])
    else:
        proj = tmp_path / "portfolio" / "ProjKind"
        proj.mkdir(parents=True)
        (proj / "README.md").write_text("Ver https://github.com/acme/scan-kind\n", encoding="utf-8")
        monkeypatch.setattr(app_mod, "PROJECTS_PATH", str(tmp_path / "portfolio"))
        monkeypatch.setattr(app_mod, "get_repo_details", lambda url: _durante_o_runner() or {"error": "x"})
        app_mod.scan_projects_runner(tid, "ProjKind")

    assert vistos, "o stub não foi chamado de dentro do runner"
    assert vistos[0] == (kind, tid), f"marcador de idempotência perdido durante o runner: {vistos[0]}"


# ---------------------------------------------------------------------------
# app-core#4 — o teto R2 por repo devolve o controle sem esperar a análise lenta
# ---------------------------------------------------------------------------

def test_r2_repo_lento_nao_prende_o_lote(banco, tid, monkeypatch):
    import backend.app as app_mod
    import backend.config as cfg
    liberar = threading.Event()
    analisados: list = []

    def _analise(details, ctx, *a, **k):
        if details["name"] == "lento":
            liberar.wait(6)  # geração lenta que "continua transmitindo"
        analisados.append(details["name"])
        return {"data": {"repositorio": details["name"], "descricao_simplificada": "d"}}

    monkeypatch.setattr(cfg, "REPO_ANALYSIS_TIMEOUT_S", 0.5)
    monkeypatch.setattr(app_mod, "read_local_context", lambda base_path=None: "ctx")
    monkeypatch.setattr(app_mod, "get_repo_details", lambda url: {"name": url.rsplit("/", 1)[-1]})
    monkeypatch.setattr(app_mod, "analyze_repository", _analise)
    monkeypatch.setattr(app_mod, "extract_projects_from_text", lambda texto: [])
    monkeypatch.setattr(app_mod, "update_project_radar", lambda **k: None)
    monkeypatch.setattr(app_mod, "_reversa_lista_runner", lambda *a, **k: None)

    urls = ["https://github.com/o/lento", "https://github.com/o/rapido"]
    t0 = time.monotonic()
    try:
        app_mod.analyze_file_runner(tid, "lista.txt", urls, [])
        duracao = time.monotonic() - t0
    finally:
        liberar.set()

    from backend.state import active_tasks
    repos = active_tasks[tid]["repos"]
    assert duracao < 4.0, f"o lote esperou a análise lenta ({duracao:.1f}s; teto 0.5s)"
    assert repos[urls[0]]["status"] == "error" and "Timeout" in repos[urls[0]]["error"]
    assert repos[urls[1]]["status"] == "done"
    assert "rapido" in analisados
