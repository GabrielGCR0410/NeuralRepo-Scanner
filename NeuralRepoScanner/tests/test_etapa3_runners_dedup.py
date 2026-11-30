"""Etapa 3 (runners) — dedup por ALVO guardado na task, não pelo texto de `message`.

Achados (o mesmo bug relatado por quatro grupos): app-core#7, xcut-contracts#7,
data-routers#4, reversa-router#6 — e xcut-contracts#8 (o `kind` que sumia; já
resolvido na etapa 2, aqui fica o teste do dedup de /api/scan_projects).

BUG: `state.find_active_task_for` procurava a URL/nome como SUBSTRING do `message`
de qualquer task ativa. Dois defeitos:
  (a) falso negativo — os runners reescrevem o `message` em milissegundos com texto
      sem a URL ('Analisando estrutura GitHub...', 'Reversa: Fase 1/7...'); um 2º
      POST da mesma URL durante a execução criava OUTRA task (dois pipelines no
      mesmo diretório de clone, dois runners disputando o lock do LLM);
  (b) falso positivo — 'https://github.com/acme/tool' casava com a task de
      '.../acme/tool-extra'; o projeto 'IA' casava com 'Iniciando...' e 'Reversa'
      com toda mensagem da Reversa: o trabalho pedido nunca começava e a UI
      acompanhava a task de outra pessoa.
Variantes da mesma URL ('/' final, '.git', caixa) também não eram reconhecidas.

FIX: o alvo normalizado fica num campo PRÓPRIO da entrada da task (`target`, com o
tipo de trabalho em `target_kinds`), gravado junto com a task (router/decorator) e
mantido pelos runners (merge em `app._iniciar_task`); o dedup compara esse campo.
"""
from __future__ import annotations

import time
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


@pytest.fixture
def banco(tmp_path, monkeypatch):
    """SQLite só deste teste (runners, get_db e persistência de tasks usam SessionLocal)."""
    import backend.database as db_mod
    engine = create_engine(f"sqlite:///{tmp_path / 'dedup.db'}",
                           connect_args={"check_same_thread": False})
    db_mod.Base.metadata.create_all(bind=engine)
    sessao = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(db_mod, "SessionLocal", sessao)
    return sessao


@pytest.fixture
def client():
    from backend.app import app
    return TestClient(app)


@pytest.fixture
def tasks_criadas():
    """Ids de task criados pelo teste — removidos de active_tasks no fim (o dedup
    agora é em memória: uma task 'pending' esquecida afetaria outros testes)."""
    from backend.state import active_tasks
    ids: list = []
    yield ids
    for tid in ids:
        active_tasks.pop(tid, None)


def _uid() -> str:
    return uuid.uuid4().hex[:8]


# ---------------------------------------------------------------------------
# (a) falso negativo: a mesma URL durante a execução do runner REAL
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("variante", [
    lambda u: u,                       # a mesma URL
    lambda u: u + "/",                 # barra final
    lambda u: u + ".git",              # sufixo .git
    lambda u: u.replace("acme", "ACME"),  # caixa diferente no owner
])
def test_analyze_mesma_url_durante_o_runner_e_dedupada(client, banco, tasks_criadas, monkeypatch, variante):
    import backend.app as app_mod

    url = f"https://github.com/acme/dedup-{_uid()}"
    internas: list = []
    execucoes: list = []
    estado = {"aninhou": False}

    def _details(u):
        execucoes.append(u)
        if not estado["aninhou"]:
            estado["aninhou"] = True  # antes de aninhar: sem dedup, o 2º runner chamaria isto de novo
            # 2º POST com o 1º runner EM EXECUÇÃO (message já reescrito sem a URL).
            resp = client.post("/api/analyze", json={"url": variante(url)}).json()
            internas.append(resp)
            tasks_criadas.append(resp.get("task_id"))
        return {"error": "sem rede no teste"}  # encerra o runner cedo

    monkeypatch.setattr(app_mod, "get_repo_details", _details)

    r1 = client.post("/api/analyze", json={"url": url})
    assert r1.status_code == 200, r1.text
    tid1 = r1.json()["task_id"]
    tasks_criadas.append(tid1)

    assert internas, "o runner real não chegou a buscar os detalhes"
    assert internas[0]["dedup"] is True, internas[0]
    assert internas[0]["task_id"] == tid1
    assert execucoes == [url], "um 2º runner foi disparado para a mesma URL"


def test_reversa_analyze_mesma_url_durante_o_pipeline_e_dedupada(client, banco, tasks_criadas, monkeypatch):
    """/api/reversa/analyze (router de outro dono): o runner registra o alvo ao
    começar, então o dedup vale durante TODO o pipeline — antes a 1ª mensagem de
    progresso ('Reversa: Fase 1/7...') apagava a URL e um 2º pipeline apagava o
    diretório de clone do 1º (GitProvider.clone → force_remove_dir)."""
    import backend.reversa_orchestrator as orch_mod

    url = f"https://github.com/acme/rev-{_uid()}"
    internas: list = []
    pipelines: list = []

    class _Orq:
        def execute_full_pipeline(self, *a, **k):
            pipelines.append(k.get("repo_url") or (a[0] if a else None))
            cb = k.get("on_progress")
            if cb:
                cb("Fase 1/7: Scout — mapeando estrutura, dependências")
            if len(pipelines) == 1:
                resp = client.post("/api/reversa/analyze", json={
                    "url": url + "/", "acknowledged_size_warning": True}).json()
                internas.append(resp)
                tasks_criadas.append(resp.get("task_id"))
            return {"status": "Sucesso", "doc_level": k.get("doc_level", "completo")}

    monkeypatch.setattr(orch_mod, "get_default_orchestrator", lambda: _Orq())

    r1 = client.post("/api/reversa/analyze", json={"url": url, "acknowledged_size_warning": True})
    assert r1.status_code == 200, r1.text
    tid1 = r1.json()["task_id"]
    tasks_criadas.append(tid1)

    assert internas, "o pipeline falso não rodou"
    assert internas[0]["dedup"] is True, internas[0]
    assert internas[0]["task_id"] == tid1
    assert len(pipelines) == 1, pipelines


# ---------------------------------------------------------------------------
# (b) falso positivo: alvos diferentes não podem ser confundidos
# ---------------------------------------------------------------------------

def test_analyze_url_que_e_prefixo_de_outra_nao_e_dedupada(client, banco, tasks_criadas, monkeypatch):
    from unittest.mock import MagicMock
    import backend.app as app_mod

    base = f"https://github.com/acme/tool{_uid()}"
    runner = MagicMock()  # a 1ª task fica 'pending' (runner não roda)
    monkeypatch.setattr(app_mod, "analyze_task_runner", runner)

    r1 = client.post("/api/analyze", json={"url": base + "-extra"})
    tid1 = r1.json()["task_id"]
    tasks_criadas.append(tid1)

    r2 = client.post("/api/analyze", json={"url": base})
    d2 = r2.json()
    tasks_criadas.append(d2.get("task_id"))
    assert d2["dedup"] is False, d2
    assert d2["task_id"] != tid1
    assert [c.args[1] for c in runner.call_args_list] == [base + "-extra", base]


@pytest.mark.parametrize("projeto, mensagem_de_outra_task", [
    ("IA", "Iniciando a captura de dados do repositório..."),       # 'ia' em 'Iniciando'
    ("Reversa", "Reversa: Fase 2/7: Archaeologist — regras de negócio"),  # toda msg da Reversa
])
def test_scan_projects_nao_casa_com_texto_de_outra_task(client, banco, tasks_criadas, tmp_path,
                                                        monkeypatch, projeto, mensagem_de_outra_task):
    from unittest.mock import MagicMock
    import backend.app as app_mod
    import backend.routers.projects as proj_mod
    from backend.state import active_tasks

    portfolio = tmp_path / "portfolio"
    (portfolio / projeto).mkdir(parents=True)
    monkeypatch.setattr(proj_mod, "PROJECTS_PATH", str(portfolio))
    runner = MagicMock()
    monkeypatch.setattr(app_mod, "scan_projects_runner", runner)

    outra = f"t-etapa3-outra-{_uid()}"
    tasks_criadas.append(outra)
    active_tasks[outra] = {"status": "running", "progress": 30,
                           "message": mensagem_de_outra_task, "result": None, "error": None}

    r = client.post("/api/scan_projects", json={"project": projeto})
    assert r.status_code == 200, r.text
    d = r.json()
    tasks_criadas.append(d.get("task_id"))
    assert d["dedup"] is False, d
    assert d["task_id"] != outra
    assert runner.call_count == 1


def test_scan_projects_mesmo_projeto_durante_o_runner_e_dedupado(client, banco, tasks_criadas,
                                                                 tmp_path, monkeypatch):
    """xcut-contracts#8 / data-routers#4: o 2º pedido do MESMO projeto, feito quando o
    runner real já reescreveu o message ('Analisando item 1/1: <url>'), é dedupado."""
    import backend.app as app_mod
    import backend.reversa_orchestrator as orch_mod
    import backend.routers.projects as proj_mod
    from backend.state import active_tasks

    projeto = f"ProjDedup{_uid()}"
    portfolio = tmp_path / "portfolio"
    (portfolio / projeto).mkdir(parents=True)
    (portfolio / projeto / "README.md").write_text(
        "Usa https://github.com/acme/lib-dedup para parsing.\n", encoding="utf-8")
    monkeypatch.setattr(proj_mod, "PROJECTS_PATH", str(portfolio))
    monkeypatch.setattr(app_mod, "PROJECTS_PATH", str(portfolio))

    internas: list = []
    execucoes: list = []
    estado = {"aninhou": False}

    def _details(u):
        execucoes.append(u)
        if not estado["aninhou"]:
            estado["aninhou"] = True
            resp = client.post("/api/scan_projects", json={"project": projeto}).json()
            internas.append(resp)
            tasks_criadas.append(resp.get("task_id"))
        return {"error": "sem rede no teste"}

    class _Orq:
        def execute_full_pipeline(self, *a, **k):
            return {"status": "Erro", "error": "stub"}

    monkeypatch.setattr(app_mod, "get_repo_details", _details)
    monkeypatch.setattr(app_mod, "analyze_repository", lambda *a, **k: {"error": "não usado"})
    monkeypatch.setattr(app_mod, "read_local_context", lambda base_path=None: "ctx")
    monkeypatch.setattr(orch_mod, "get_default_orchestrator", lambda: _Orq())

    r1 = client.post("/api/scan_projects", json={"project": projeto})
    assert r1.status_code == 200, r1.text
    tid1 = r1.json()["task_id"]
    tasks_criadas.append(tid1)

    # Espera a Reversa em background (orquestrador falso) do 1º scan terminar.
    rtid = ((active_tasks.get(tid1) or {}).get("result") or {}).get("reversa_task_id")
    if rtid:
        tasks_criadas.append(rtid)
        fim = time.monotonic() + 10
        while time.monotonic() < fim and (active_tasks.get(rtid) or {}).get("status") == "running":
            time.sleep(0.05)

    assert internas, "o runner real não chegou a analisar a URL"
    assert internas[0]["dedup"] is True, internas[0]
    assert internas[0]["task_id"] == tid1
    assert execucoes == ["https://github.com/acme/lib-dedup"], execucoes


# ---------------------------------------------------------------------------
# Contrato de state.find_active_task_for (usado também por routers/reversa.py)
# ---------------------------------------------------------------------------

def test_find_active_task_for_compara_o_campo_target_e_o_tipo(tasks_criadas):
    from backend.state import active_tasks, campos_de_alvo, find_active_task_for

    url = f"https://github.com/acme/tipo-{_uid()}"
    so_analise = f"t-etapa3-an-{_uid()}"
    com_reversa = f"t-etapa3-rev-{_uid()}"
    tasks_criadas.extend([so_analise, com_reversa])

    active_tasks[so_analise] = {"status": "running", "message": "Analisando estrutura GitHub...",
                                **campos_de_alvo(url, "analyze")}
    assert find_active_task_for(url + ".git") == so_analise           # sem tipo: qualquer um
    assert find_active_task_for(url, task_kind="analyze") == so_analise
    # Reversa pedida para a mesma URL NÃO é a análise rápida em andamento.
    assert find_active_task_for(url, task_kind="reversa") is None

    active_tasks[com_reversa] = {"status": "pending", "message": "x",
                                 **campos_de_alvo(url, "analyze", "reversa")}
    assert find_active_task_for(url, task_kind="reversa") == com_reversa

    # Terminada (ou cancelada), deixa de contar.
    active_tasks[com_reversa]["status"] = "cancelled"
    active_tasks[so_analise]["status"] = "completed"
    assert find_active_task_for(url) is None


def test_normalizar_alvo():
    from backend.state import normalizar_alvo
    n = normalizar_alvo
    assert n("https://github.com/Acme/Repo") == n("https://github.com/acme/repo/")
    assert n("https://github.com/acme/repo.git") == n("http://www.github.com/acme/repo")
    assert n("  https://github.com/acme/repo//  ") == n("https://github.com/acme/repo")
    assert n("https://github.com/acme/repo") != n("https://github.com/acme/repo-extra")
    assert n("C:\\Projetos\\App") == n("c:/projetos/app/")
    assert n("") == "" and n(None) == ""
