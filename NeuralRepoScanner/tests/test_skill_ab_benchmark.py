"""Sprint 58 — skill-ab-benchmark portado (backend, agnóstico ao modelo).

Cobre o parser robusto (header-based, sem END, remove cercas), a medição
determinística (LOC/arquivos/deps), o gate de publicação (>=3 tarefas) e a
orquestração agnóstica (braços via `config.modelo_benchmark()` → Ollama, não um provedor de nuvem).
"""
from __future__ import annotations

import backend.reversa_agents as ra
import backend.services.skill_ab_benchmark as bench


def test_extract_files_header_based_sem_end_marker():
    text = "=== FILE: a.js ===\nconst a=1;\n=== FILE: b.py ===\nx=2\n"
    assert dict(bench.extract_files(text)) == {"a.js": "const a=1;", "b.py": "x=2"}


def test_extract_files_remove_cercas():
    text = "=== FILE: a.ts ===\n```ts\nconst a=1;\n```\n=== END FILE ==="
    assert bench.extract_files(text)[0] == ("a.ts", "const a=1;")


def test_measure_arm_loc_arquivos_deps():
    files = [("app.js", "import x from 'react';\nconst a=1;\n\nconst b=2;\n"),
             ("README.md", "# doc\nsome text\n")]
    m = bench.measure_arm(files)
    assert m["arquivos"] == 2
    assert m["loc"] == 3                  # só app.js (.js) conta; README.md não é code ext
    assert "react" in m["deps_lista"]


def test_measure_arm_deps_de_package_json():
    files = [("package.json", '{"dependencies":{"express":"^4","lodash":"^4"}}')]
    assert bench.measure_arm(files)["deps"] == 2


def test_gate_publicacao():
    assert bench.gate_publicacao(1) == "piloto"
    assert bench.gate_publicacao(2) == "piloto"
    assert bench.gate_publicacao(3) == "publicavel"


def test_prompt_treatment_injeta_ruleset_baseline_nao():
    base = bench.prompt_baseline("frontend", "faça X")
    treat = bench.prompt_treatment("frontend", "faça X", "REGRA: seja conciso")
    assert "REGRA: seja conciso" in treat
    assert "REGRA: seja conciso" not in base
    assert "faça X" in base and "faça X" in treat


def test_run_benchmark_usa_modelo_agnostico_e_agrega(monkeypatch):
    capturado = {}

    def _fake(prompt, *a, **k):
        capturado["model"] = k.get("model")
        if "RULESET" in prompt:                       # braço treatment corta LOC
            return "=== FILE: a.js ===\nconst a=1;\n"
        return "=== FILE: a.js ===\nconst a=1;\nconst b=2;\nconst c=3;\n"

    monkeypatch.setattr(ra, "_call_ollama_text", _fake)
    monkeypatch.setenv("MODELO_BENCHMARK", "qwen3-coder:30b")

    out = bench.run_benchmark(
        "seja conciso",
        [{"nome": "t1", "spec": "X"}, {"nome": "t2", "spec": "Y"}, {"nome": "t3", "spec": "Z"}],
        n=1, com_seguranca=False,  # este teste cobre agregação/gate, não o checklist (hermético)
    )
    assert out["status"] == "ok"
    assert out["gate"] == "publicavel"             # 3 tarefas
    assert out["modelo"] == "qwen3-coder:30b"      # agnóstico (Ollama), não um modelo de nuvem
    assert capturado["model"] == "qwen3-coder:30b"
    assert out["tasks"][0]["delta_loc"] < 0        # treatment cortou LOC


def test_run_benchmark_1_tarefa_e_piloto(monkeypatch):
    monkeypatch.setattr(ra, "_call_ollama_text", lambda *a, **k: "=== FILE: a.js ===\nx\n")
    out = bench.run_benchmark("R", [{"nome": "t1", "spec": "X"}], n=1, com_seguranca=False)
    assert out["gate"] == "piloto"
    assert out["status"] == "ok"


def test_run_benchmark_sem_tarefas_nao_quebra(monkeypatch):
    monkeypatch.setattr(ra, "_call_ollama_text", lambda *a, **k: "")
    out = bench.run_benchmark("R", [], n=1)
    assert out["status"] == "sem_tarefas"
    assert out["tasks"] == []
