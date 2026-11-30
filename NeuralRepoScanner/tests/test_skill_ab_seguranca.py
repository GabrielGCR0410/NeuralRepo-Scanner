"""Sprint 58.2 — skill-ab-benchmark: checklist de segurança por braço (B2)."""
from __future__ import annotations

import backend.reversa_agents as ra
import backend.services.skill_ab_benchmark as bench


def test_checklist_seguranca_ok(monkeypatch):
    def _fake(prompt, *a, **k):
        return {"success": True, "data": {
            "checks": {"validacao_input": True, "error_handling": False},
            "cortes": ["removeu try/except do parser"]}}
    monkeypatch.setattr(ra, "_call_ollama", _fake)
    out = bench.checklist_seguranca([("a.js", "const a=1;")])
    assert out["status"] == "ok"
    assert out["cortes"] == ["removeu try/except do parser"]


def test_checklist_sem_codigo():
    assert bench.checklist_seguranca([])["status"] == "sem_codigo"


def test_checklist_llm_falha_indisponivel(monkeypatch):
    def _boom(*a, **k):
        raise RuntimeError("llm off")
    monkeypatch.setattr(ra, "_call_ollama", _boom)
    out = bench.checklist_seguranca([("a.js", "x")])
    assert out["status"] == "indisponivel"   # fail-safe: não acusa sem base


def test_run_benchmark_codigo_anexa_seguranca(monkeypatch):
    monkeypatch.setattr(ra, "_call_ollama_text", lambda *a, **k: "=== FILE: a.js ===\nconst a=1;\n")
    monkeypatch.setattr(ra, "_call_ollama", lambda *a, **k: {"success": True, "data": {"checks": {}, "cortes": []}})
    out = bench.run_benchmark("R", [{"nome": "t1", "spec": "X"}], n=1)
    assert "seguranca" in out["tasks"][0]
    assert out["tasks"][0]["seguranca"]["status"] == "ok"


def test_run_benchmark_sem_seguranca_quando_desligado(monkeypatch):
    monkeypatch.setattr(ra, "_call_ollama_text", lambda *a, **k: "=== FILE: a.js ===\nx\n")
    out = bench.run_benchmark("R", [{"nome": "t1", "spec": "X"}], n=1, com_seguranca=False)
    assert "seguranca" not in out["tasks"][0]
