"""Sprint 58.2 — skill-ab-benchmark: caminho de PROSA + braço terse (B4) + persistência (B3)."""
from __future__ import annotations

import backend.reversa_agents as ra
import backend.services.skill_ab_benchmark as bench


def test_contar_palavras():
    assert bench._contar_palavras("um dois tres") == 3
    assert bench._contar_palavras("") == 0


def test_run_benchmark_prosa_usa_terse_e_metrica_palavras(monkeypatch):
    def _fake(prompt, *a, **k):
        if "RULESET" in prompt:                 # treatment
            return "resposta curta"             # 2 palavras
        if "concisely" in prompt:               # terse
            return "resposta um pouco maior aqui"  # 5 palavras
        return "resposta bem maior ainda com varias palavras extras"  # baseline

    monkeypatch.setattr(ra, "_call_ollama_text", _fake)
    out = bench.run_benchmark("seja conciso", [{"nome": "q1", "spec": "explique X"}], n=1, tipo="prosa")

    assert out["tipo"] == "prosa" and out["metric"] == "palavras"
    t = out["tasks"][0]
    assert "baseline" in t and "terse" in t and "treatment" in t
    assert "palavras" in t["treatment"]
    # delta honesto = skill vs terse (não vs baseline verboso)
    assert t["delta"] == round(t["treatment"]["palavras"] - t["terse"]["palavras"], 1)


def test_registrar_e_ler_benchmark_historico(tmp_path, monkeypatch):
    monkeypatch.setenv("BENCHMARK_CACHE_DIR", str(tmp_path / "bcache"))
    bench.registrar_benchmark({"ruleset": "x", "media_delta": -5})
    bench.registrar_benchmark({"ruleset": "y", "media_delta": -2})
    hist = bench.ler_historico()
    assert len(hist) == 2 and hist[0]["ruleset"] == "x"
