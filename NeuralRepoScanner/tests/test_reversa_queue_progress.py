"""Sprint 59 — sinal de vida da fila de Reversa.

Bug: `_reversa_queue_runner` chamava `execute_full_pipeline` SEM `on_progress`, então o
`message` da task ficava estático os 15-30 min de um repo (a UI não tinha como mostrar
fase/heartbeat → o usuário não sabia se estava vivo ou morto). Fix: o runner repassa o
progresso interno (fase + heartbeat) para o message, com a posição na fila.
"""
from __future__ import annotations

import backend.app as app
import backend.database as db_mod
import backend.reversa_orchestrator as orch_mod


def test_reversa_queue_runner_repassa_progresso_interno(monkeypatch):
    class _Repo:
        id = 1
        url = "http://x/r"
        nome = "repoX"
        reversa_status = None

    class _Query:
        def filter(self, *a, **k):
            return self

        def first(self):
            return _Repo()

    class _DB:
        def query(self, *a, **k):
            return _Query()

        def commit(self):
            pass

        def rollback(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr(db_mod, "SessionLocal", lambda: _DB())

    class _Orch:
        def execute_full_pipeline(self, url, on_progress=None, doc_level=None, should_cancel=None):
            # simula o heartbeat interno do pipeline
            if on_progress:
                on_progress("Fase 2/7: Archaeologist em andamento — 140s")
            return {"status": "Erro", "error": "stub"}  # evita o ramo de persistência

    monkeypatch.setattr(orch_mod, "get_default_orchestrator", lambda: _Orch())
    monkeypatch.setattr(app, "_run_pipeline_with_walltime", lambda fn: fn())
    monkeypatch.setattr(app, "active_tasks", {})

    msgs = []

    def _rec(tid, campos=None, **k):
        if campos and campos.get("message"):
            msgs.append(campos["message"])
        return True

    monkeypatch.setattr(app, "atualizar_task", _rec)

    app._reversa_queue_runner("tq", [1], "completo")

    # o heartbeat interno chegou ao message da task, com a posição na fila
    assert any("Archaeologist em andamento — 140s" in m for m in msgs), msgs
    assert any(m.startswith("Fila 1/1 · repoX —") for m in msgs), msgs
