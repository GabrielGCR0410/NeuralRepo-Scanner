"""Sprint 41.C-H — robustez do pipeline de tasks.

Cobre:
- 41.C idempotência por kind (`require_idempotent(runner_kind=...)`)
- 41.D endpoint `/api/tasks/active` + visibilidade da fila
- 41.E validação de modelos no startup contra hosts Ollama
- 41.F lock por provider (Ollama=1, NVIDIA=8 paralelo)
- 41.G cancel responsivo entre providers no fallback chain
- 41.H preview "verificando 20 de 406" em update_broker
"""
from __future__ import annotations

import threading
import time
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def client():
    from backend.app import app
    return TestClient(app)


# ===========================================================
# 41.C — Idempotência por kind
# ===========================================================

def test_find_active_task_by_kind_retorna_none_quando_nao_ha_task():
    """Quando não há task ativa do `kind`, retorna None."""
    from backend.state import find_active_task_by_kind, active_tasks
    # Garante que não tem task com kind "test_kind"
    for tid in list(active_tasks.keys()):
        if isinstance(active_tasks.get(tid), dict) and active_tasks[tid].get("kind") == "test_kind":
            del active_tasks[tid]
    assert find_active_task_by_kind("test_kind") is None


def _clean_db_task(tid: str) -> None:
    """Helper: remove uma task do SQLite (Sprint 41.I — evita resíduo entre testes)."""
    try:
        from backend.database import SessionLocal, BackgroundTask
        db = SessionLocal()
        db.query(BackgroundTask).filter(BackgroundTask.task_id == tid).delete()
        db.commit()
        db.close()
    except Exception:
        pass


def test_find_active_task_by_kind_encontra_running():
    """Quando há task running do `kind`, retorna seu task_id."""
    from backend.state import find_active_task_by_kind, active_tasks
    active_tasks["tid-test-1"] = {
        "status": "running", "progress": 50, "kind": "my_kind",
        "message": "x", "result": None, "error": None,
    }
    try:
        found = find_active_task_by_kind("my_kind")
        assert found == "tid-test-1"
    finally:
        del active_tasks["tid-test-1"]
        _clean_db_task("tid-test-1")


def test_find_active_task_by_kind_ignora_completed():
    """Tasks completed/cancelled NÃO devem bloquear novo disparo."""
    from backend.state import find_active_task_by_kind, active_tasks
    active_tasks["tid-test-2"] = {
        "status": "completed", "progress": 100, "kind": "kind_done",
        "message": "x", "result": None, "error": None,
    }
    try:
        assert find_active_task_by_kind("kind_done") is None
    finally:
        del active_tasks["tid-test-2"]
        _clean_db_task("tid-test-2")


def test_require_idempotent_por_kind_bloqueia_duplicata():
    """Decorator com `runner_kind` retorna task existente em vez de criar nova."""
    from backend.services.idempotent import require_idempotent
    from backend.state import active_tasks

    # Simula 1 task já rodando
    active_tasks["tid-test-3"] = {
        "status": "running", "progress": 10, "kind": "dup_kind",
        "message": "x", "result": None, "error": None,
    }

    @require_idempotent(runner_kind="dup_kind")
    def fake_endpoint():
        return {"task_id": "novo-id", "dedup": False}

    try:
        result = fake_endpoint()
        assert result["dedup"] is True
        assert result["task_id"] == "tid-test-3"
        assert "andamento" in result["message"]
    finally:
        del active_tasks["tid-test-3"]
        _clean_db_task("tid-test-3")


def test_require_idempotent_por_kind_permite_quando_livre():
    """Quando não há task ativa do kind, decorator deixa passar."""
    from backend.services.idempotent import require_idempotent

    @require_idempotent(runner_kind="kind_livre")
    def fake_endpoint():
        return {"task_id": "novo-id", "dedup": False}

    result = fake_endpoint()
    assert result["dedup"] is False
    assert result["task_id"] == "novo-id"


def test_endpoint_check_updates_aplica_idempotencia(client):
    """Dois POSTs sequenciais em /api/check_updates → segundo é dedupado.

    Sprint 41.C: o runner real bate em GitHub API + LLM e demora minutos.
    Aqui mockamos o runner para no-op + forçamos status "running" antes do
    2º POST para garantir que a verificação de idempotência veja a 1ª task
    ainda ativa.
    """
    from backend.state import active_tasks

    # Limpa estado anterior — qualquer kind=check_updates pendente de outro teste
    for tid in list(active_tasks.keys()):
        info = active_tasks.get(tid)
        if isinstance(info, dict) and info.get("kind") == "check_updates":
            del active_tasks[tid]

    # Mocka o runner real para evitar chamadas a GitHub/LLM
    with patch("backend.app.check_updates_runner") as mock_runner:
        # Quando chamado, só registra a task como running e termina rápido
        def noop_runner(task_id):
            if task_id in active_tasks:
                active_tasks[task_id]["status"] = "running"
                active_tasks[task_id]["progress"] = 50
        mock_runner.side_effect = noop_runner

        # Primeira chamada: cria task
        r1 = client.get("/api/check_updates")
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["dedup"] is False
        tid1 = d1["task_id"]

        # Força status "running" caso BackgroundTask ainda não tenha iniciado
        if tid1 in active_tasks and isinstance(active_tasks[tid1], dict):
            active_tasks[tid1]["status"] = "running"

        # Segunda chamada: deve detectar dup
        r2 = client.get("/api/check_updates")
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["dedup"] is True
        assert d2["task_id"] == tid1, "Deve retornar o mesmo task_id da primeira"

        # Cleanup
        if tid1 in active_tasks:
            active_tasks[tid1]["status"] = "cancelled"


# ===========================================================
# 41.D — Endpoint /api/tasks/active
# ===========================================================

def test_endpoint_tasks_active_retorna_estrutura_basica(client):
    """`/api/tasks/active` sempre responde com schema esperado."""
    r = client.get("/api/tasks/active")
    assert r.status_code == 200
    data = r.json()
    assert "running" in data and isinstance(data["running"], list)
    assert "pending" in data and isinstance(data["pending"], list)
    assert "running_count" in data and isinstance(data["running_count"], int)
    assert "pending_count" in data and isinstance(data["pending_count"], int)
    assert "llm_lock_busy" in data
    assert "timestamp" in data


def test_endpoint_tasks_active_lista_running(client):
    """Tasks com status=running aparecem na lista (lendo do SQLite — Sprint 41.I).

    Sprint 41.D+I: o endpoint agora lê do banco em vez do dict in-memory para
    evitar `_state_lock`. Setamos a task em active_tasks (que persiste no
    SQLite automaticamente via _PersistentTaskDict), depois GET deve listá-la.
    """
    from backend.state import active_tasks
    from backend.database import SessionLocal, BackgroundTask

    active_tasks["tid-listing-1"] = {
        "status": "running", "progress": 42, "kind": "test_listing",
        "message": "Verificando repo (1/5)", "result": None, "error": None,
    }
    try:
        r = client.get("/api/tasks/active")
        data = r.json()
        ids = [t["task_id"] for t in data["running"]]
        assert "tid-listing-1" in ids
        match = next(t for t in data["running"] if t["task_id"] == "tid-listing-1")
        assert match["progress"] == 42
        # `kind` agora vem da heurística — "Verificando ... (n/n)" → check_updates
        assert match["kind"] == "check_updates"
    finally:
        # Limpa do banco também (Sprint 41.I: persistência síncrona pode deixar resíduo)
        del active_tasks["tid-listing-1"]
        try:
            db = SessionLocal()
            db.query(BackgroundTask).filter(BackgroundTask.task_id == "tid-listing-1").delete()
            db.commit()
            db.close()
        except Exception:
            pass


# ===========================================================
# 41.E — Validação de modelos
# ===========================================================

def test_validate_models_detecta_modelo_inexistente():
    """Modelo pedido que não está em nenhum host → vai para `missing`."""
    from backend.services.model_validator import validate_models

    with patch("backend.services.model_validator._list_remote_models",
               return_value=["deepseek-r1:32b", "llama3.1:8b"]):
        report = validate_models(
            modelo_analise="modelo-que-nao-existe:99b",
            modelo_busca="qwen2.5-coder:32b",
            hosts=["http://fake-host"],
        )

    assert report["all_ok"] is False
    assert "modelo-que-nao-existe:99b" in report["analise"]["missing"]


def test_validate_models_detecta_fallback_parcial():
    """Quando `llama3.2:3b` não existe mas `llama3.2:latest` sim → fallback parcial detectado."""
    from backend.services.model_validator import validate_models

    with patch("backend.services.model_validator._list_remote_models",
               return_value=["llama3.2:latest", "deepseek-r1:32b"]):
        report = validate_models(
            modelo_analise="llama3.2:3b",
            modelo_busca="deepseek-r1:32b",
            hosts=["http://fake-host"],
        )

    # llama3.2:3b não bate exato, mas llama3.2:* sim → fallback parcial
    assert report["all_ok"] is False  # tem partial fallback
    assert report["analise"]["partial_fallback"].get("llama3.2:3b") == "llama3.2:latest"
    # MODELO_BUSCA está OK exato
    assert report["busca"]["ok"] is True


def test_validate_models_all_ok_quando_tudo_bate():
    """Quando todos os modelos pedidos existem exato → all_ok=True."""
    from backend.services.model_validator import validate_models

    with patch("backend.services.model_validator._list_remote_models",
               return_value=["deepseek-r1:32b", "qwen2.5-coder:32b"]):
        report = validate_models(
            modelo_analise="deepseek-r1:32b",
            modelo_busca="qwen2.5-coder:32b",
            hosts=["http://fake-host"],
        )

    assert report["all_ok"] is True


def test_endpoint_llm_providers_expoe_models_validation(client):
    """`/api/llm/providers` deve incluir campo `models_validation`."""
    r = client.get("/api/llm/providers")
    assert r.status_code == 200
    data = r.json()
    assert "models_validation" in data  # Pode ser None se ainda não rodou


# ===========================================================
# 41.F — Lock por provider
# ===========================================================

def test_provider_locks_existem_para_todos_os_providers():
    """Cada provider conhecido tem seu próprio Semaphore."""
    from backend.llm_analyzer import _provider_locks
    expected_providers = {"ollama", "lmstudio", "nvidia", "openrouter", "xai", "openai", "google"}
    assert expected_providers.issubset(set(_provider_locks.keys()))


def test_lock_ollama_e_serial():
    """`_provider_locks['ollama']` é Semaphore(1) — serializa por VRAM local."""
    from backend.llm_analyzer import _provider_locks
    lock = _provider_locks["ollama"]
    # Verifica via tentativa: depois de adquirir uma vez, segunda tentativa falha rápido
    assert lock.acquire(timeout=0.5)
    try:
        # Outro thread tentando deve falhar
        second = lock.acquire(timeout=0.2)
        assert second is False
    finally:
        lock.release()


def test_lock_nvidia_permite_paralelismo():
    """`_provider_locks['nvidia']` permite múltiplas chamadas concorrentes."""
    from backend.llm_analyzer import _provider_locks
    lock = _provider_locks["nvidia"]
    # Pega 4 simultaneamente (Semaphore(8) — sobra)
    acquired = []
    try:
        for _ in range(4):
            ok = lock.acquire(timeout=0.5)
            assert ok, "NVIDIA deveria permitir 4+ paralelas"
            acquired.append(True)
    finally:
        for _ in acquired:
            lock.release()


def test_acquire_llm_lock_or_fail_com_provider_especifico():
    """`_acquire_llm_lock_or_fail('nvidia')` adquire o lock CORRETO."""
    from backend.llm_analyzer import _acquire_llm_lock_or_fail, _provider_locks
    # NVIDIA tem 8 — deveria entrar fácil
    with _acquire_llm_lock_or_fail("nvidia"):
        # Enquanto está dentro, OUTROS providers (Ollama) NÃO bloqueiam
        ollama_lock = _provider_locks["ollama"]
        ok = ollama_lock.acquire(timeout=0.1)
        assert ok, "Lock Ollama independe do lock NVIDIA"
        ollama_lock.release()


def test_acquire_llm_lock_or_fail_default_e_ollama():
    """Sem argumento, `_acquire_llm_lock_or_fail()` usa Ollama (retrocompat)."""
    from backend.llm_analyzer import _acquire_llm_lock_or_fail, _provider_locks
    with _acquire_llm_lock_or_fail():  # default = ollama
        # Não pode adquirir Ollama em paralelo
        ok = _provider_locks["ollama"].acquire(timeout=0.1)
        assert ok is False


# ===========================================================
# 41.G — Cancel responsivo
# ===========================================================

def test_call_llm_with_fallback_aborta_se_cancelado():
    """Quando current_task_id está cancelada, _call_llm_with_fallback retorna cancelled=True."""
    from backend.llm_analyzer import _call_llm_with_fallback
    from backend.state import active_tasks, current_task_id

    tid = "tid-cancel-test"
    active_tasks[tid] = {
        "status": "cancelled", "progress": 0, "kind": "x",
        "message": "x", "result": None, "error": None, "cancelled": True,
    }
    token = current_task_id.set(tid)
    try:
        with patch("backend.llm_analyzer._resolve_provider_chain", return_value=["openrouter", "ollama"]):
            result = _call_llm_with_fallback("test prompt", mode="text")
        assert result["success"] is False
        assert result.get("cancelled") is True
        assert "cancelada" in result.get("error", "").lower()
    finally:
        current_task_id.reset(token)
        del active_tasks[tid]


# ===========================================================
# 41.H — Preview em update_repos_and_skills
# ===========================================================

def test_update_repos_preview_inclui_total_e_max_per_run():
    """update_repos_and_skills publica preview com nesta_rodada/total/max no progress_callback."""
    from backend.update_broker import update_repos_and_skills

    captured = []

    def cb(pct, msg):
        captured.append((pct, msg))

    # Mocka SessionLocal pra retornar contagens conhecidas
    fake_db = MagicMock()
    fake_db.query.return_value.filter.return_value.filter.return_value.count.return_value = 50  # elegiveis
    fake_db.query.return_value.filter.return_value.count.return_value = 406  # total github
    # _update_repos vai fazer mais queries — mocka pra não fazer nada
    fake_db.query.return_value.filter.return_value.filter.return_value.limit.return_value.all.return_value = []
    # _index_new_skills idem
    with patch("backend.update_broker.SessionLocal", return_value=fake_db), \
         patch("backend.update_broker.scan_all_skills", return_value=[]):
        result = update_repos_and_skills(progress_callback=cb)

    # Primeira mensagem deve mencionar números
    assert captured, "Esperava chamadas ao progress_callback"
    first_msg = captured[0][1]
    assert "20" in first_msg or "Atualização" in first_msg  # nesta_rodada=20 ou fallback
    # preview no result
    assert "preview" in result
    assert result["preview"]["max_per_run"] == 20
