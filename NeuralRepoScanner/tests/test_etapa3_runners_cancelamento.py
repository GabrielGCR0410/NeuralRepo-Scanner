"""Etapa 3 (runners) — cancelar (DELETE /api/status/{id}) para o trabalho e termina 'cancelled'.

Achados:
- app-core#7 (parte): task cancelada ainda 'pending' rodava até o fim ('completed');
- data-routers#6: /api/analyze cancelado durante a chamada LLM ainda gravava o repo,
  injetava nos Radars e voltava o status para 'completed';
- xcut-contracts#5 / reversa-orch#5: o orquestrador devolve {'status': 'cancelled'}
  (cancelamento cooperativo), mas os runners da Reversa só aceitavam Sucesso/Parcial
  e gravavam status 'error' / 'Falha nao especificada' por cima do 'cancelled'
  (e 'Falha' — Blueprint ausente — também saía com essa mensagem opaca);
- app-core#9 / xcut-contracts#6: lote, fila, update_all e check_updates não checavam
  o cancelamento — todos os itens restantes rodavam (15-30 min cada na Reversa) e o
  status final virava 'completed';
- app-core#8 (+ llm-analyzer#17): no analyze_file, um cancel durante o ÚLTIMO repo (ou
  no laço de skills) era sobrescrito por 'completed' e a Reversa em background ainda
  era disparada. (A propagação de current_task_id à thread-worker já veio na etapa 2;
  aqui fica o teste ponta a ponta com a camada LLM real.)

Regra: o cancelamento é checado ENTRE itens (lotes/filas) e depois do passo longo (a
análise única); o que terminou antes fica salvo; nada novo é gravado depois; o status
final é 'cancelled' — nunca 'completed' nem 'error'.
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


@pytest.fixture
def banco(tmp_path, monkeypatch):
    import backend.database as db_mod
    engine = create_engine(f"sqlite:///{tmp_path / 'cancel.db'}",
                           connect_args={"check_same_thread": False})
    db_mod.Base.metadata.create_all(bind=engine)
    sessao = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(db_mod, "SessionLocal", sessao)
    return sessao


@pytest.fixture
def tid():
    from backend.state import active_tasks
    t = f"t-etapa3-cancel-{uuid.uuid4().hex[:8]}"
    active_tasks[t] = {"status": "pending", "progress": 0, "message": "Aguardando fila...",
                       "result": None, "error": None}
    yield t
    active_tasks.pop(t, None)


def _cancelar(task_id: str) -> None:
    """O que o botão 'Cancelar análise' faz: DELETE /api/status/{id} (handler real)."""
    from backend.routers.analyze import cancel_task
    assert cancel_task(task_id)["cancelled"] is True


def _task(task_id: str) -> dict:
    from backend.state import active_tasks
    return active_tasks[task_id]


def _add_repos(sessao, n: int, **extra) -> list[str]:
    import backend.database as db_mod
    db = sessao()
    urls = []
    try:
        for i in range(n):
            url = f"https://github.com/acme/item-{i}-{uuid.uuid4().hex[:6]}"
            db.add(db_mod.RepositorioAnalisado(url=url, nome=f"item-{i}", descricao="antes",
                                               hash_ultimo_commit="sha-antigo", **extra))
            urls.append(url)
        db.commit()
    finally:
        db.close()
    return urls


def _linha(sessao, url: str):
    import backend.database as db_mod
    db = sessao()
    try:
        return db.query(db_mod.RepositorioAnalisado).filter_by(url=url).first()
    finally:
        db.close()


class _OrqCooperativo:
    """Orquestrador falso com o contrato REAL de cancelamento: sem `should_cancel`
    explícito cai no `default_should_cancel` (ContextVar da task); na fronteira da
    fase, se cancelado, devolve {'status': 'cancelled'} (sem chave 'error')."""

    def __init__(self, cancelar_no_item: int | None = None, task_id: str | None = None,
                 status_normal: str = "Sucesso"):
        self.chamadas: list = []
        self._cancelar_no_item = cancelar_no_item
        self._tid = task_id
        self._status_normal = status_normal

    def execute_full_pipeline(self, *a, **k):
        import backend.reversa_orchestrator as ro
        self.chamadas.append(k.get("repo_url") or (a[0] if a else None))
        if self._cancelar_no_item is not None and len(self.chamadas) == self._cancelar_no_item + 1:
            _cancelar(self._tid)  # o usuário cancela com a fase 1 em andamento
        should_cancel = k.get("should_cancel") or ro.default_should_cancel
        if should_cancel():
            return {"status": "cancelled", "blueprint_ok": False, "doc_level": k.get("doc_level"),
                    "repo_name": "x", "artifacts_dir": "", "completed_phases": ["scout"],
                    "phase_errors": {}}
        return {"status": self._status_normal, "blueprint_ok": self._status_normal != "Falha",
                "doc_level": k.get("doc_level", "completo"),
                "reconstruction_plan_md": "PLANO NOVO", "artifacts_dir": ""}


@pytest.fixture
def orq(monkeypatch):
    import backend.reversa_orchestrator as orch_mod

    def _instalar(**kw):
        fake = _OrqCooperativo(**kw)
        monkeypatch.setattr(orch_mod, "get_default_orchestrator", lambda: fake)
        return fake
    return _instalar


# ---------------------------------------------------------------------------
# Estado: o cancelamento é terminal
# ---------------------------------------------------------------------------

def test_status_cancelled_nao_e_sobrescrito_por_quem_termina_depois(tid):
    import backend.app as app_mod
    from backend.state import atualizar_task

    _cancelar(tid)
    # O runner que "acorda" depois (chamada LLM em curso) não desfaz o cancelamento...
    app_mod._iniciar_task(tid, {"status": "running", "progress": 5, "message": "Iniciando..."})
    assert _task(tid)["status"] == "cancelled"
    atualizar_task(tid, {"status": "completed", "progress": 100, "result": {"parcial": 1}})
    assert _task(tid)["status"] == "cancelled"
    assert _task(tid)["result"] == {"parcial": 1}  # ...mas o resultado parcial é mantido
    atualizar_task(tid, status="error", error="Task cancelada pelo usuário")
    assert _task(tid)["status"] == "cancelled"


# ---------------------------------------------------------------------------
# app-core#7: cancelada ainda 'pending' não roda
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("runner", ["analyze", "reversa_url", "reversa_single"])
def test_task_cancelada_ainda_pendente_nao_roda(banco, tid, orq, monkeypatch, runner):
    import backend.app as app_mod

    detalhes = []
    monkeypatch.setattr(app_mod, "get_repo_details", lambda u: detalhes.append(u) or {"error": "x"})
    fake = orq()
    _cancelar(tid)  # DELETE /api/status antes de o BackgroundTask começar

    url = "https://github.com/acme/pendente"
    if runner == "analyze":
        app_mod.analyze_task_runner(tid, url)
    elif runner == "reversa_url":
        app_mod._reversa_url_runner(tid, url, "completo")
    else:
        app_mod._reversa_single_runner(tid, url, "completo")

    assert detalhes == [] and fake.chamadas == [], "o runner trabalhou numa task já cancelada"
    assert _task(tid)["status"] == "cancelled"


# ---------------------------------------------------------------------------
# data-routers#6: /api/analyze cancelado durante a chamada LLM
# ---------------------------------------------------------------------------

def test_analyze_cancelado_durante_a_llm_nao_grava_nem_injeta_radar(banco, monkeypatch):
    from fastapi.testclient import TestClient
    import backend.app as app_mod
    from backend.state import active_tasks, current_task_id

    client = TestClient(app_mod.app)
    radar: list = []
    monkeypatch.setattr(app_mod, "get_repo_details",
                        lambda u: {"name": "cancelme", "readme": "", "file_tree": [], "stars": 1})
    monkeypatch.setattr(app_mod, "read_local_context", lambda base_path=None: "ctx")
    monkeypatch.setattr(app_mod, "extract_projects_from_text", lambda texto: ["Projeto_Alpha"])
    monkeypatch.setattr(app_mod, "update_project_radar", lambda **k: radar.append(k))

    def _analise_longa(details, ctx, progress_callback=None):
        # O usuário clica 'Cancelar análise' com a chamada LLM em curso.
        r = client.delete(f"/api/status/{current_task_id.get()}")
        assert r.json()["cancelled"] is True
        return {"success": True, "data": {
            "repositorio": "cancelme", "descricao_simplificada": "d", "seguro": "Sim",
            "nivel_risco": "Baixo", "observacoes_seguranca": "", "aplicabilidade": "Projeto_Alpha",
            "cuidados_implementacao": ""}}

    monkeypatch.setattr(app_mod, "analyze_repository", _analise_longa)
    url = f"https://github.com/x/cancelme-{uuid.uuid4().hex[:6]}"
    r = client.post("/api/analyze", json={"url": url})
    task_id = r.json()["task_id"]
    try:
        assert active_tasks[task_id]["status"] == "cancelled", active_tasks[task_id]
        assert radar == [], "Radar escrito depois do cancelamento"
        assert _linha(banco, url) is None, "repo gravado depois do cancelamento"
    finally:
        active_tasks.pop(task_id, None)


# ---------------------------------------------------------------------------
# xcut-contracts#5 / reversa-orch#5: Reversa cancelada termina 'cancelled'
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("runner", ["url", "local", "single", "local_scan"])
def test_reversa_cancelada_termina_cancelled_e_nao_error(banco, tid, orq, tmp_path, runner):
    import backend.app as app_mod

    fake = orq(cancelar_no_item=0, task_id=tid)
    pasta = tmp_path / "proj_local"
    pasta.mkdir()
    (pasta / "main.py").write_text("print('oi')\n", encoding="utf-8")

    if runner == "url":
        app_mod._reversa_url_runner(tid, "https://github.com/acme/rev", "completo")
    elif runner == "local":
        app_mod._reversa_local_runner(tid, str(pasta), "completo")
    elif runner == "single":
        app_mod._reversa_single_runner(tid, "https://github.com/acme/rev", "completo")
    else:
        app_mod._local_scan_runner(tid, str(pasta), True, "completo", False, 500)

    assert len(fake.chamadas) == 1
    task = _task(tid)
    assert task["status"] == "cancelled", task
    assert task.get("error") in (None, ""), task.get("error")
    # O resultado parcial (fases concluídas, pasta de artefatos) é mantido.
    assert (task.get("result") or {}).get("status") == "cancelled"


def test_reversa_falha_sem_blueprint_tem_mensagem_real(banco, tid, orq):
    """'Falha' (Blueprint principal ausente) não tem chave 'error': antes virava a
    mensagem opaca 'Falha nao especificada'."""
    import backend.app as app_mod
    orq(status_normal="Falha")
    app_mod._reversa_url_runner(tid, "https://github.com/acme/semblueprint", "completo")
    task = _task(tid)
    assert task["status"] == "error"
    assert task["error"] != "Falha nao especificada"
    assert "Blueprint" in task["error"]


# ---------------------------------------------------------------------------
# app-core#9 / xcut-contracts#6: lote e fila da Reversa param entre itens
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("runner", ["batch", "queue"])
def test_reversa_lote_e_fila_param_no_cancelamento(banco, tid, orq, runner):
    import backend.app as app_mod
    import backend.database as db_mod

    urls = _add_repos(banco, 3, fonte="github", reversa_status="Sucesso",
                      reconstruction_plan_md="PLANO ANTIGO COMPLETO")
    fake = orq(cancelar_no_item=0, task_id=tid)

    if runner == "batch":
        app_mod._reversa_batch_runner(tid, "completo", 0, False)
    else:
        db = banco()
        try:
            ids = [db.query(db_mod.RepositorioAnalisado).filter_by(url=u).first().id for u in urls]
        finally:
            db.close()
        app_mod._reversa_queue_runner(tid, ids, "completo")

    assert fake.chamadas == [urls[0]], "itens seguintes processados depois do cancelamento"
    assert _task(tid)["status"] == "cancelled", _task(tid)
    # O item interrompido não vira "Erro" no card (a Reversa anterior segue valendo).
    linha = _linha(banco, urls[0])
    assert linha.reversa_status == "Sucesso"
    assert linha.reconstruction_plan_md == "PLANO ANTIGO COMPLETO"


# ---------------------------------------------------------------------------
# app-core#9: update_all e check_updates param entre itens
# ---------------------------------------------------------------------------

def test_update_all_para_no_cancelamento(banco, tid, monkeypatch):
    import backend.app as app_mod

    urls = _add_repos(banco, 3)
    buscados: list = []

    def _details(url):
        buscados.append(url)
        if len(buscados) == 1:
            _cancelar(tid)
        return {"name": url.rsplit("/", 1)[-1], "readme": "", "file_tree": []}

    monkeypatch.setattr(app_mod, "get_repo_details", _details)
    monkeypatch.setattr(app_mod, "read_local_context", lambda base_path=None: "ctx")
    monkeypatch.setattr(app_mod, "analyze_repository", lambda d, c, *a, **k: {"success": True, "data": {
        "repositorio": d["name"], "descricao_simplificada": "depois", "seguro": "Sim", "nivel_risco": "Baixo"}})

    app_mod.update_all_runner(tid, urls)

    assert buscados == urls[:1]
    assert _task(tid)["status"] == "cancelled", _task(tid)


def test_check_updates_para_no_cancelamento(banco, tid, monkeypatch):
    import backend.app as app_mod

    _add_repos(banco, 3)
    verificados: list = []

    def _latest(url):
        verificados.append(url)
        if len(verificados) == 1:
            _cancelar(tid)
        return "sha-antigo"  # sem novidades

    monkeypatch.setattr(app_mod, "get_latest_commit", _latest)
    monkeypatch.setattr(app_mod, "read_local_context", lambda base_path=None: "ctx")

    app_mod.check_updates_runner(tid)

    assert len(verificados) == 1
    task = _task(tid)
    assert task["status"] == "cancelled", task
    assert len(task["result"]["sem_novidades"]) == 1  # o que já foi verificado é reportado


# ---------------------------------------------------------------------------
# app-core#8 / llm-analyzer#17: analyze_file
# ---------------------------------------------------------------------------

@pytest.fixture
def lote_isolado(monkeypatch):
    import backend.app as app_mod
    import backend.config as cfg
    disparos: list = []
    monkeypatch.setattr(cfg, "AUTO_REVERSA", True)  # sem o cancel, o lote dispararia a Reversa
    monkeypatch.setattr(app_mod, "_reversa_lista_runner", lambda *a, **k: disparos.append(a))
    monkeypatch.setattr(app_mod, "read_local_context", lambda base_path=None: "ctx")
    monkeypatch.setattr(app_mod, "get_repo_details",
                        lambda url: {"name": url.rstrip("/").split("/")[-1], "readme": "", "file_tree": []})
    monkeypatch.setattr(app_mod, "extract_projects_from_text", lambda texto: [])
    monkeypatch.setattr(app_mod, "update_project_radar", lambda **k: None)
    return disparos


def test_analyze_file_cancel_no_ultimo_repo_termina_cancelled_sem_reversa(banco, tid, lote_isolado, monkeypatch):
    import backend.app as app_mod

    def _analise(details, ctx, *a, **k):
        _cancelar(tid)  # cancel durante o ÚLTIMO (único) repo do lote
        return {"success": True, "data": {"repositorio": details["name"], "descricao_simplificada": "d",
                                          "seguro": "Sim", "nivel_risco": "Baixo"}}

    monkeypatch.setattr(app_mod, "analyze_repository", _analise)
    app_mod.analyze_file_runner(tid, "lista.txt", ["https://github.com/o/ultimo"], [])

    assert _task(tid)["status"] == "cancelled", _task(tid)
    assert lote_isolado == [], "Reversa em background disparada depois do cancelamento"


def test_analyze_file_cancel_para_o_laco_de_skills(banco, tid, lote_isolado, monkeypatch):
    import backend.app as app_mod
    analisadas: list = []

    def _skill(skill_data, ctx, *a, **k):
        analisadas.append(skill_data["nome"])
        if len(analisadas) == 1:
            _cancelar(tid)
        return {"success": True, "data": {"skill": skill_data["nome"], "descricao_simplificada": "d"}}

    monkeypatch.setattr(app_mod, "analyze_skill", _skill)
    blocos = [{"nome": f"S{i}", "conteudo": "conteudo da skill " * 10} for i in range(3)]
    app_mod.analyze_file_runner(tid, "skills.md", [], blocos)

    assert analisadas == ["S0"]
    assert _task(tid)["status"] == "cancelled", _task(tid)


def test_analyze_file_cancel_chega_a_camada_llm_real(banco, tid, lote_isolado, monkeypatch):
    """llm-analyzer#17 / app-core#8, ponta a ponta: a análise roda na thread-worker do
    teto R2 e chama a camada LLM REAL (_call_ollama_with_escalation →
    _call_llm_with_fallback) com um provider falso. O cancel chega antes da chamada:
    o provider NÃO é chamado, o repo não é gravado e a task termina 'cancelled'."""
    import backend.app as app_mod
    from backend import llm_analyzer, llm_providers

    chamadas: list = []

    class _Provider:
        name = "ollama"

        def is_configured(self):
            return True

        def call_json(self, prompt, model=None, num_predict=1536):
            chamadas.append(model)
            return {"success": True, "provider": "ollama", "model": model,
                    "data": {"repositorio": "llm", "descricao_simplificada": "d"}}

    prov = _Provider()
    monkeypatch.setattr(llm_providers, "get_provider", lambda n: prov if (n or "").strip() == "ollama" else None)
    monkeypatch.setattr(llm_providers, "all_providers", lambda: {"ollama": prov})
    monkeypatch.setattr(llm_analyzer, "LLM_PROVIDER_ORDER", "ollama")
    monkeypatch.setattr(llm_analyzer, "LLM_PROVIDER_PIN", "")
    monkeypatch.setattr(llm_analyzer, "check_context_size",
                        lambda *a, **k: {"limit": 1_000_000, "estimated_input_tokens": 10,
                                         "reserved_output_tokens": 10})
    monkeypatch.setattr(llm_analyzer, "warn_if_model_on_cpu", lambda *a, **k: [])
    monkeypatch.setattr(app_mod, "analyze_repository", llm_analyzer.analyze_repository)

    def _details(url):
        _cancelar(tid)  # cancel depois do topo do laço, antes da chamada LLM
        return {"name": "ctx-real", "readme": "", "file_tree": []}

    monkeypatch.setattr(app_mod, "get_repo_details", _details)
    url = "https://github.com/o/ctx-real"
    app_mod.analyze_file_runner(tid, "lista.txt", [url], [])

    assert chamadas == [], "a camada LLM chamou o provider depois do cancelamento"
    assert _task(tid)["status"] == "cancelled", _task(tid)
    assert _linha(banco, url) is None
    assert lote_isolado == []
