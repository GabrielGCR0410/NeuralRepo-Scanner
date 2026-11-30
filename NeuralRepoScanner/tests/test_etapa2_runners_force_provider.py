"""Etapa 2 (runners) — a escolha de provider/modelo do advisor chega à chamada LLM REAL.

Achados: app-core#3, llm-analyzer#11, xcut-contracts#2, data-routers#1, reversa-router#7
(o mesmo bug relatado por grupos diferentes).

BUG: os routers gravavam `force_provider`/`force_model` em `active_tasks[task_id]`, mas
os runners começavam com `active_tasks[task_id] = {...}` — `_PersistentTaskDict`
TROCAVA o dict inteiro e as duas chaves sumiam antes da 1ª chamada LLM. Nos runners
Reversa havia um segundo defeito: `current_task_id` nunca era setado e o pipeline
rodava na thread-worker do teto wall-clock (ThreadPoolExecutor sem copy_context), então
a camada LLM não achava a task. Resultado: o usuário confirmava "OpenRouter
(Recomendado)" no modal e o job longo rodava no Ollama local, em silêncio.

Os testes antigos (test_force_model.py, test_sprint30_size_advisor.py) setavam as chaves
e o ContextVar à mão — nunca passavam por router + runner. Estes vão de ponta a ponta:
TestClient → router → runner real → `_call_llm_with_fallback` REAL → provider falso
(sem rede), que registra (provider, modelo, task) de cada chamada.
"""
from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

# Ordem default com o Ollama PRIMEIRO: só o force_provider pode pôr o OpenRouter na frente.
_ORDEM_DEFAULT = "ollama,openrouter"
_DADOS_ANALISE = {
    "repositorio": "widget",
    "descricao_simplificada": "Faz widgets.",
    "seguro": "Sim",
    "nivel_risco": "Baixo",
    "observacoes_seguranca": "ok",
    "aplicabilidade": "Nenhuma aplicabilidade direta.",
    "cuidados_implementacao": "nenhum",
}


class _ProviderFalso:
    """Provider sem rede: registra cada chamada com o modelo EFETIVO e a task corrente."""

    def __init__(self, nome: str, chamadas: list):
        self.name = nome
        self._chamadas = chamadas

    def is_configured(self):
        return True

    def _registrar(self, modo, model):
        from backend.state import current_task_id
        self._chamadas.append({
            "provider": self.name, "model": model, "mode": modo,
            "task": current_task_id.get(),
        })

    def call_json(self, prompt, model=None, num_predict=1536):
        self._registrar("json", model)
        return {"success": True, "provider": self.name, "model": model, "data": dict(_DADOS_ANALISE)}

    def call_text(self, prompt, model=None, num_predict=3000):
        self._registrar("text", model)
        return {"success": True, "provider": self.name, "model": model, "text": "ok"}


@pytest.fixture
def chamadas_llm(monkeypatch):
    """Providers falsos atrás da camada LLM REAL (chain, PIN, force_* e locks reais)."""
    from backend import llm_analyzer, llm_providers

    chamadas: list = []
    provs = {n: _ProviderFalso(n, chamadas) for n in ("ollama", "openrouter")}
    monkeypatch.setattr(llm_providers, "get_provider", lambda n: provs.get((n or "").strip().lower()))
    monkeypatch.setattr(llm_providers, "all_providers", lambda: provs)
    monkeypatch.setattr(llm_analyzer, "LLM_PROVIDER_ORDER", _ORDEM_DEFAULT)
    monkeypatch.setattr(llm_analyzer, "LLM_PROVIDER_PIN", "")
    monkeypatch.setattr(
        llm_analyzer, "check_context_size",
        lambda *a, **k: {"limit": 1_000_000, "estimated_input_tokens": 10, "reserved_output_tokens": 10},
    )
    monkeypatch.setattr(llm_analyzer, "warn_if_model_on_cpu", lambda *a, **k: [])
    return chamadas


class _OrquestradorFalso:
    """Pipeline Reversa falso que faz UMA chamada pela via REAL dos agentes
    (`agents._helpers._call_ollama_text` → shim → `_call_llm_with_fallback`)."""

    def __init__(self):
        self.kwargs = []

    def execute_full_pipeline(self, *args, **kwargs):
        from backend.agents import _helpers
        self.kwargs.append(kwargs)
        _helpers._call_ollama_text("fase do pipeline", model="deepseek-r1:32b")
        return {"status": "Sucesso", "doc_level": kwargs.get("doc_level", "completo")}


@pytest.fixture
def orquestrador(monkeypatch):
    import backend.reversa_orchestrator as orch_mod
    fake = _OrquestradorFalso()
    monkeypatch.setattr(orch_mod, "get_default_orchestrator", lambda: fake)
    return fake


@pytest.fixture
def client():
    from backend.app import app
    return TestClient(app)


def _limpar(task_id: str | None, url: str | None = None) -> None:
    from backend.database import BackgroundTask, RepositorioAnalisado, SessionLocal
    from backend.state import active_tasks
    if task_id:
        active_tasks.pop(task_id, None)
    db = SessionLocal()
    try:
        if task_id:
            db.query(BackgroundTask).filter(BackgroundTask.task_id == task_id).delete()
        if url:
            db.query(RepositorioAnalisado).filter(RepositorioAnalisado.url == url).delete()
        db.commit()
    finally:
        db.close()


def _stub_analise_rapida(monkeypatch):
    import backend.app as app_mod
    monkeypatch.setattr(app_mod, "get_repo_details", lambda u: {
        "name": "widget", "stars": 1, "description": "d", "file_tree": ["main.py"], "readme": "r",
    })
    monkeypatch.setattr(app_mod, "read_local_context", lambda base_path=None: "ctx")
    monkeypatch.setattr(app_mod, "extract_projects_from_text", lambda texto: [])
    monkeypatch.setattr(app_mod, "update_project_radar", lambda **k: None)


# ---------------------------------------------------------------------------
# POST /api/analyze (fluxo exato do modal: with_reversa + ack + force_*)
# ---------------------------------------------------------------------------

def test_analyze_escolha_do_advisor_chega_a_chamada_llm(client, chamadas_llm, orquestrador, monkeypatch):
    _stub_analise_rapida(monkeypatch)
    url = f"https://github.com/acme/widget-{uuid.uuid4().hex[:8]}"
    tid = None
    try:
        r = client.post("/api/analyze", json={
            "url": url, "with_reversa": True, "acknowledged_size_warning": True,
            "force_provider": "openrouter", "force_model": "anthropic/claude-opus-4",
        })
        assert r.status_code == 200, r.text
        tid = r.json()["task_id"]
        assert tid

        from backend.state import active_tasks
        task = active_tasks[tid]
        assert task["status"] == "completed", task
        # As chaves do router sobrevivem ao início do runner.
        assert task.get("force_provider") == "openrouter"
        assert task.get("force_model") == "anthropic/claude-opus-4"

        # Análise rápida (json) E fase Reversa (text) foram para a escolha do usuário.
        assert {c["mode"] for c in chamadas_llm} == {"json", "text"}, chamadas_llm
        assert all(
            (c["provider"], c["model"]) == ("openrouter", "anthropic/claude-opus-4")
            for c in chamadas_llm
        ), chamadas_llm
        assert all(c["task"] == tid for c in chamadas_llm), chamadas_llm
        assert task["llm_info"]["provider"] == "openrouter"

        # Telemetria persistida no card do histórico.
        from backend.database import RepositorioAnalisado, SessionLocal
        db = SessionLocal()
        try:
            repo = db.query(RepositorioAnalisado).filter(RepositorioAnalisado.url == url).first()
            assert repo is not None
            assert repo.provider_usado == "openrouter"
            assert repo.modelo_usado == "anthropic/claude-opus-4"
        finally:
            db.close()
    finally:
        _limpar(tid, url)


def test_analyze_sem_escolha_continua_na_chain_default(client, chamadas_llm, monkeypatch):
    """Controle: sem force_* a análise segue a chain default (modelo local → Ollama).
    Garante que o teste acima discrimina o bug (não passaria por acaso)."""
    _stub_analise_rapida(monkeypatch)
    url = f"https://github.com/acme/widget-{uuid.uuid4().hex[:8]}"
    tid = None
    try:
        r = client.post("/api/analyze", json={"url": url})
        assert r.status_code == 200, r.text
        tid = r.json()["task_id"]
        assert chamadas_llm and all(c["provider"] == "ollama" for c in chamadas_llm), chamadas_llm
    finally:
        _limpar(tid, url)


# ---------------------------------------------------------------------------
# POST /api/reversa/analyze e /api/reversa/analyze_local
# ---------------------------------------------------------------------------

def test_reversa_analyze_escolha_do_advisor_chega_a_chamada_llm(client, chamadas_llm, orquestrador):
    url = f"https://github.com/acme/widget-{uuid.uuid4().hex[:8]}"
    tid = None
    try:
        r = client.post("/api/reversa/analyze", json={
            "url": url, "doc_level": "blueprint_only", "acknowledged_size_warning": True,
            "force_provider": "openrouter", "force_model": "google/gemini-2.5-flash",
        })
        assert r.status_code == 200, r.text
        tid = r.json()["task_id"]
        assert orquestrador.kwargs, "o runner não chamou o pipeline"

        from backend.state import active_tasks
        task = active_tasks[tid]
        assert task["status"] == "completed", task
        assert task.get("force_provider") == "openrouter"
        assert task.get("force_model") == "google/gemini-2.5-flash"

        # O pipeline roda na thread-worker do teto wall-clock: a task corrente
        # (ContextVar) tem de chegar lá, senão a camada LLM ignora a escolha.
        assert chamadas_llm, "nenhuma chamada LLM registrada"
        assert all(c["task"] == tid for c in chamadas_llm), chamadas_llm
        assert all(
            (c["provider"], c["model"]) == ("openrouter", "google/gemini-2.5-flash")
            for c in chamadas_llm
        ), chamadas_llm
        # Telemetria llm_info agora é registrada também para tasks Reversa.
        assert task["llm_info"]["provider"] == "openrouter"
    finally:
        _limpar(tid)


def test_reversa_analyze_local_escolha_do_advisor_chega_a_chamada_llm(client, chamadas_llm, orquestrador):
    from backend import config
    pasta = Path(config.PROJECTS_PATH) / f"proj_force_{uuid.uuid4().hex[:8]}"
    pasta.mkdir(parents=True)
    (pasta / "main.py").write_text("print('oi')\n", encoding="utf-8")
    tid = None
    try:
        r = client.post("/api/reversa/analyze_local", json={
            "path": str(pasta), "doc_level": "blueprint_only", "acknowledged_size_warning": True,
            "force_provider": "openrouter", "force_model": "x-ai/grok-4-fast",
        })
        assert r.status_code == 200, r.text
        tid = r.json()["task_id"]

        from backend.state import active_tasks
        task = active_tasks[tid]
        assert task["status"] == "completed", task
        assert chamadas_llm, "nenhuma chamada LLM registrada"
        assert all(
            (c["provider"], c["model"], c["task"]) == ("openrouter", "x-ai/grok-4-fast", tid)
            for c in chamadas_llm
        ), chamadas_llm
    finally:
        _limpar(tid)
        import shutil
        shutil.rmtree(pasta, ignore_errors=True)


def test_runner_reversa_nao_vaza_task_corrente_para_a_thread_chamadora(chamadas_llm, orquestrador):
    """O runner seta `current_task_id` só durante a execução (reset no fim): chamado
    direto (ex.: por um teste), não pode deixar a task 'grudada' no contexto do chamador."""
    import backend.app as app_mod
    from backend.state import active_tasks, current_task_id

    tid = f"t-etapa2-ctx-{uuid.uuid4().hex[:8]}"
    antes = current_task_id.get()
    try:
        active_tasks[tid] = {"status": "pending", "progress": 0, "message": "x",
                             "result": None, "error": None, "force_provider": "openrouter"}
        app_mod._reversa_url_runner(tid, "https://github.com/acme/ctx", "blueprint_only")
        assert current_task_id.get() == antes
        assert chamadas_llm and chamadas_llm[0]["task"] == tid
        assert chamadas_llm[0]["provider"] == "openrouter"
    finally:
        _limpar(tid)
