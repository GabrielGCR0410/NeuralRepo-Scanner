"""Etapa 3 (runners) — pedidos cruzados de outros agentes para backend/app.py.

- vcs-sources#10 (brokers_arquivos): os coletores (github_scanner/hf_scanner) passam a
  devolver `licenca_info_json` nos detalhes do repo; os runners copiam o campo para a
  análise gravada (a coluna já está no _REPO_FIELD_MAP) — antes 0 de 542 análises
  tinham o campo e o badge de licença do histórico nunca aparecia.
- brokers#22 (brokers_arquivos): update_project_radar devolve False quando não consegue
  gravar o Radar; a task não pode dizer 'injetada nos Radars' nesse caso.
- unpackers-core#9 (unpackers): `_local_scan_runner` mapeia result['status']=='cancelled'
  para a task 'cancelled' (e a task cancelada não vira 'completed' mesmo que a rota
  Electron tenha convertido o cancel em Inventário).
"""
from __future__ import annotations

import json
import time
import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

LICENCA = json.dumps({"identifier": "MIT", "tier": "permissive", "commercial_safe": True,
                      "alert": "", "source": "github_api"})


@pytest.fixture
def banco(tmp_path, monkeypatch):
    import backend.database as db_mod
    engine = create_engine(f"sqlite:///{tmp_path / 'pc.db'}", connect_args={"check_same_thread": False})
    db_mod.Base.metadata.create_all(bind=engine)
    sessao = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(db_mod, "SessionLocal", sessao)
    return sessao


@pytest.fixture
def tid():
    from backend.state import active_tasks
    t = f"t-etapa3-pc-{uuid.uuid4().hex[:8]}"
    yield t
    info = active_tasks.pop(t, None) or {}
    rtid = (info.get("result") or {}).get("reversa_task_id") if isinstance(info.get("result"), dict) else None
    if rtid:
        fim = time.monotonic() + 10
        while time.monotonic() < fim and (active_tasks.get(rtid) or {}).get("status") == "running":
            time.sleep(0.05)
        active_tasks.pop(rtid, None)


@pytest.fixture
def isolado(monkeypatch):
    import backend.app as app_mod
    import backend.reversa_orchestrator as orch_mod

    class _Orq:
        def execute_full_pipeline(self, *a, **k):
            return {"status": "Erro", "error": "stub"}

    monkeypatch.setattr(app_mod, "read_local_context", lambda base_path=None: "ctx")
    monkeypatch.setattr(app_mod, "extract_projects_from_text", lambda texto: [])
    monkeypatch.setattr(app_mod, "update_project_radar", lambda **k: True)
    monkeypatch.setattr(app_mod, "_reversa_lista_runner", lambda *a, **k: None)
    monkeypatch.setattr(orch_mod, "get_default_orchestrator", lambda: _Orq())
    return app_mod


def _dados(nome: str) -> dict:
    return {"repositorio": nome, "descricao_simplificada": "d", "seguro": "Sim", "nivel_risco": "Baixo",
            "aplicabilidade": "", "cuidados_implementacao": ""}


def _linha(sessao, url: str):
    import backend.database as db_mod
    db = sessao()
    try:
        return db.query(db_mod.RepositorioAnalisado).filter_by(url=url).first()
    finally:
        db.close()


# ---------------------------------------------------------------------------
# vcs-sources#10 — licença classificada pelo coletor chega ao banco
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("runner", ["analyze", "analyze_hf", "analyze_file", "scan_projects", "update_all"])
def test_runner_grava_a_licenca_classificada_pelo_coletor(banco, tid, isolado, tmp_path, monkeypatch, runner):
    import backend.database as db_mod
    app_mod = isolado
    hf = runner == "analyze_hf"
    url = ("https://huggingface.co/org/modelo" if hf else f"https://github.com/o/lic-{uuid.uuid4().hex[:6]}")
    detalhes = {"name": url.rsplit("/", 1)[-1], "readme": "", "file_tree": [], "licenca_info_json": LICENCA}
    monkeypatch.setattr(app_mod, "get_repo_details", lambda u: dict(detalhes))
    monkeypatch.setattr(app_mod, "get_hf_metadata", lambda u: dict(detalhes))
    monkeypatch.setattr(app_mod, "analyze_repository", lambda d, c, *a, **k: {"success": True, "data": _dados(d["name"])})
    monkeypatch.setattr(app_mod, "analyze_hf_resource", lambda d, c, *a, **k: {"success": True, "data": _dados(d["name"])})

    if runner in ("analyze", "analyze_hf"):
        app_mod.analyze_task_runner(tid, url)
    elif runner == "analyze_file":
        app_mod.analyze_file_runner(tid, "lista.txt", [url], [])
    elif runner == "scan_projects":
        proj = tmp_path / "portfolio" / "ProjLic"
        proj.mkdir(parents=True)
        (proj / "README.md").write_text(f"Dependência: {url}\n", encoding="utf-8")
        monkeypatch.setattr(app_mod, "PROJECTS_PATH", str(tmp_path / "portfolio"))
        app_mod.scan_projects_runner(tid, "ProjLic")
    else:
        db = banco()
        try:
            db.add(db_mod.RepositorioAnalisado(url=url, nome="antigo", descricao="antiga"))
            db.commit()
        finally:
            db.close()
        app_mod.update_all_runner(tid, [url])

    linha = _linha(banco, url)
    assert linha is not None
    assert linha.licenca_info_json == LICENCA


def test_licenca_ausente_nos_detalhes_nao_apaga_a_existente(banco, tid, isolado, monkeypatch):
    """Coletor antigo (sem o campo) ou falha na classificação: a licença já gravada fica."""
    import backend.database as db_mod
    app_mod = isolado
    url = "https://github.com/o/lic-mantida"
    db = banco()
    try:
        db.add(db_mod.RepositorioAnalisado(url=url, nome="x", descricao="antiga", licenca_info_json=LICENCA))
        db.commit()
    finally:
        db.close()
    monkeypatch.setattr(app_mod, "get_repo_details", lambda u: {"name": "x", "readme": "", "file_tree": []})
    monkeypatch.setattr(app_mod, "analyze_repository", lambda d, c, *a, **k: {"success": True, "data": _dados("x")})

    app_mod.update_all_runner(tid, [url])

    assert _linha(banco, url).licenca_info_json == LICENCA


# ---------------------------------------------------------------------------
# brokers#22 — não dizer 'injetada nos Radars' quando a injeção falhou
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("retornos, injetou", [
    ([True], True),
    ([False], False),
    ([True, False], False),
])
def test_mensagem_final_reflete_o_resultado_da_injecao_no_radar(banco, tid, isolado, monkeypatch, retornos, injetou):
    from backend.state import active_tasks
    app_mod = isolado
    projetos = [f"Proj{i}" for i in range(len(retornos))]
    fila = list(retornos)
    monkeypatch.setattr(app_mod, "extract_projects_from_text", lambda texto: list(projetos))
    monkeypatch.setattr(app_mod, "update_project_radar", lambda **k: fila.pop(0))
    monkeypatch.setattr(app_mod, "get_repo_details", lambda u: {"name": "r", "readme": "", "file_tree": []})
    monkeypatch.setattr(app_mod, "analyze_repository", lambda d, c, *a, **k: {"success": True, "data": _dados("r")})

    app_mod.analyze_task_runner(tid, f"https://github.com/o/radar-{uuid.uuid4().hex[:6]}")

    task = active_tasks[tid]
    assert task["status"] == "completed"
    if injetou:
        assert "injetada nos Radars" in task["message"]
    else:
        assert "injetada nos Radars" not in task["message"], task["message"]
        assert "falhou" in task["message"]


# ---------------------------------------------------------------------------
# unpackers-core#9 — _local_scan_runner mapeia o cancelamento
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("resultado_da_rota", [
    {"status": "cancelled", "program_kind": "electron", "blueprint_ok": False},
    {"status": "Inventario", "program_kind": "electron"},  # rota que converteu o cancel
])
def test_local_scan_cancelado_termina_cancelled(tmp_path, tid, monkeypatch, resultado_da_rota):
    import backend.app as app_mod
    import backend.unpackers.router as rota
    from backend.routers.analyze import cancel_task
    from backend.state import active_tasks

    pasta = tmp_path / "app_electron"
    pasta.mkdir()
    (pasta / "main.js").write_text("console.log(1)\n", encoding="utf-8")
    active_tasks[tid] = {"status": "pending", "progress": 0, "message": "x", "result": None, "error": None}

    def _rota(path, survey, orch, doc_level, cb, should_cancel=None):
        cancel_task(tid)  # o usuário cancela durante o pipeline
        return dict(resultado_da_rota), "tok"

    monkeypatch.setattr(rota, "route_local_target", _rota)
    app_mod._local_scan_runner(tid, str(pasta), True, "completo", False, 50)

    assert active_tasks[tid]["status"] == "cancelled", active_tasks[tid]
