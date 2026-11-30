"""Etapa 2 (runners) — varredura 'Todos': cada URL vai para o Radar do projeto de ORIGEM.

Achados: app-core#1 e brokers#3 (mesmo bug).

BUG: em scan_projects_runner a injeção "obrigatória" no Radar usava
`project_name=proj`, mas `proj` era a variável que SOBRAVA do laço de extração
(`for idx, proj in enumerate(projects_to_scan)`) — sempre o ÚLTIMO projeto da lista.
As URLs iam para um set sem registro de origem. Com project='Todos', todo repositório
achado em qualquer projeto era escrito no Radar (markdown do portfólio real do
usuário) do último projeto, e o projeto de onde a URL veio não recebia nada. O
filtro `m_proj != proj` dos projetos mencionados tinha a mesma falha.
"""
from __future__ import annotations

import time
import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

_URL_A = "https://github.com/aaa/repoA"
_URL_B = "https://github.com/bbb/repoB"
_URL_COMUM = "https://github.com/ccc/compartilhado"


@pytest.fixture
def banco(tmp_path, monkeypatch):
    import backend.database as db_mod
    engine = create_engine(f"sqlite:///{tmp_path / 'scan.db'}",
                           connect_args={"check_same_thread": False})
    db_mod.Base.metadata.create_all(bind=engine)
    sessao = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(db_mod, "SessionLocal", sessao)
    return sessao


@pytest.fixture
def portfolio(tmp_path, monkeypatch):
    """Proj_A (repoA + compartilhado), Proj_B (repoB), Proj_D (compartilhado), Proj_Z (nada)."""
    import backend.app as app_mod
    raiz = tmp_path / "portfolio"
    arquivos = {
        "Proj_A/README.md": f"# A\nUsa {_URL_A} e {_URL_COMUM}.\n",
        "Proj_B/README.md": f"# B\nUsa {_URL_B}.\n",
        "Proj_D/docs/notas.md": f"# D\nVer {_URL_COMUM}.\n",
        "Proj_Z/README.md": "# Z\nSem links.\n",
    }
    for rel, texto in arquivos.items():
        p = raiz / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(texto, encoding="utf-8")
    monkeypatch.setattr(app_mod, "PROJECTS_PATH", str(raiz))
    return raiz


class _OrqFalso:
    def execute_full_pipeline(self, *a, **k):
        return {"status": "Sucesso"}


@pytest.fixture
def injecoes(monkeypatch):
    """Stubs de rede/LLM/Reversa e registro das injeções no Radar (projeto, url)."""
    import backend.app as app_mod
    import backend.reversa_orchestrator as orch_mod
    registro = []
    monkeypatch.setattr(app_mod, "read_local_context", lambda base_path=None: "ctx")
    monkeypatch.setattr(app_mod, "get_repo_details", lambda url: {"name": url.rsplit("/", 1)[-1]})
    monkeypatch.setattr(app_mod, "analyze_repository", lambda details, ctx, **k: {"data": {
        "repositorio": details["name"], "descricao_simplificada": "d", "aplicabilidade": "a"}})
    monkeypatch.setattr(app_mod, "update_project_radar",
                        lambda **k: registro.append((k["project_name"], k["item_url"])))
    monkeypatch.setattr(orch_mod, "get_default_orchestrator", lambda: _OrqFalso())
    return registro


@pytest.fixture
def tid():
    from backend.state import active_tasks
    t = f"t-etapa2-scan-{uuid.uuid4().hex[:8]}"
    yield t
    info = active_tasks.get(t) or {}
    rtid = ((info.get("result") or {}).get("reversa_task_id"))
    if rtid:  # espera a Reversa em background (orquestrador falso) terminar
        fim = time.monotonic() + 10
        while time.monotonic() < fim and (active_tasks.get(rtid) or {}).get("status") == "running":
            time.sleep(0.05)
        active_tasks.pop(rtid, None)
    active_tasks.pop(t, None)


def test_scan_todos_injeta_cada_url_no_radar_do_projeto_de_origem(banco, portfolio, injecoes, tid, monkeypatch):
    import backend.app as app_mod
    from backend.state import active_tasks
    monkeypatch.setattr(app_mod, "extract_projects_from_text", lambda texto: [])

    app_mod.scan_projects_runner(tid, "Todos")

    assert active_tasks[tid]["status"] == "completed", active_tasks[tid].get("error")
    assert sorted(injecoes) == sorted([
        ("Proj_A", _URL_A),
        ("Proj_A", _URL_COMUM),
        ("Proj_B", _URL_B),
        ("Proj_D", _URL_COMUM),
    ])


def test_scan_todos_mencionados_nao_duplicam_o_projeto_de_origem(banco, portfolio, injecoes, tid, monkeypatch):
    """Projetos citados na aplicabilidade também recebem a URL — exceto os de origem,
    que já receberam a injeção obrigatória (antes o filtro comparava com o ÚLTIMO projeto)."""
    import backend.app as app_mod
    monkeypatch.setattr(app_mod, "extract_projects_from_text", lambda texto: ["Proj_A", "Proj_Z"])

    app_mod.scan_projects_runner(tid, "Todos")

    por_url = {}
    for proj, url in injecoes:
        por_url.setdefault(url, []).append(proj)
    assert sorted(por_url[_URL_A]) == ["Proj_A", "Proj_Z"]
    assert sorted(por_url[_URL_B]) == ["Proj_A", "Proj_B", "Proj_Z"]
    assert sorted(por_url[_URL_COMUM]) == ["Proj_A", "Proj_D", "Proj_Z"]


def test_scan_de_um_projeto_continua_injetando_nele(banco, portfolio, injecoes, tid, monkeypatch):
    """Controle: o scan de UM projeto (caminho que já funcionava) segue igual."""
    import backend.app as app_mod
    monkeypatch.setattr(app_mod, "extract_projects_from_text", lambda texto: [])

    app_mod.scan_projects_runner(tid, "Proj_B")

    assert injecoes == [("Proj_B", _URL_B)]
