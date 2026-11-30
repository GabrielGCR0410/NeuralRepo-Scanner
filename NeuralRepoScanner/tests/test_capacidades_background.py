"""Sprint 58.2 — C1: execução das capacidades em tarefa de fundo (background=true)."""
from __future__ import annotations

import backend.reversa_agents as ra
import backend.routers.benchmark as br
import backend.routers.validate as vr


class _ImmediateBG:
    """BackgroundTasks fake: roda o runner na hora (sem event loop), p/ testar o plumbing."""
    def add_task(self, fn, *a, **k):
        fn(*a, **k)


def test_validate_run_background_cria_task_e_resultado(monkeypatch):
    store: dict = {}
    monkeypatch.setattr(vr, "active_tasks", store)
    # aprovado=False → executar devolve "bloqueado" (sem flags), mas o plumbing roda inteiro
    out = vr.validate_run({"repo_dir": "x", "background": True}, _ImmediateBG(), _admin=None)
    assert "task_id" in out and out["background"] is True
    tid = out["task_id"]
    assert store[tid]["status"] == "completed"
    assert store[tid]["result"]["status"] == "bloqueado"
    assert store[tid]["kind"] == "validate"


def test_validate_run_sync_sem_background(monkeypatch):
    out = vr.validate_run({"repo_dir": "x"}, None, _admin=None)
    assert out["status"] == "bloqueado"   # caminho síncrono preservado


def test_benchmark_run_background_cria_task(monkeypatch, tmp_path):
    monkeypatch.setenv("BENCHMARK_CACHE_DIR", str(tmp_path / "bcache"))  # isola persistência
    store: dict = {}
    monkeypatch.setattr(br, "active_tasks", store)
    monkeypatch.setattr(ra, "_call_ollama_text", lambda *a, **k: "=== FILE: a.js ===\nx\n")
    out = br.benchmark_run(
        {"ruleset": "R", "tasks": [{"nome": "t1", "spec": "X"}], "background": True, "com_seguranca": False},
        _ImmediateBG(),
    )
    assert "task_id" in out
    tid = out["task_id"]
    assert store[tid]["status"] == "completed"
    assert store[tid]["result"]["status"] == "ok"
    assert store[tid]["kind"] == "benchmark"
