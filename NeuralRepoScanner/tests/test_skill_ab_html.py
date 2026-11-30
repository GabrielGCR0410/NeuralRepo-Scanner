"""Sprint 58.2 — skill-ab-benchmark: relatório HTML (B1)."""
from __future__ import annotations

from pathlib import Path

import backend.services.skill_ab_benchmark as bench

_TEMPLATE = (Path(__file__).resolve().parents[1] / "skills" / "skill-ab-benchmark"
             / "report-template.html").read_text(encoding="utf-8")


def _resultado_codigo():
    return {"tipo": "codigo", "metric": "loc", "n": 1, "gate": "publicavel", "modelo": "qwen-coder",
            "media_delta": -6.0,
            "tasks": [
                {"nome": "t1", "armadilha": "date picker", "baseline": {"loc": 50}, "treatment": {"loc": 40}, "delta": -10},
                {"nome": "t2", "armadilha": "", "baseline": {"loc": 30}, "treatment": {"loc": 28}, "delta": -2},
            ]}


def test_render_html_sem_termos_tecnicos_na_ui():
    out = bench.render_html(_resultado_codigo(), _TEMPLATE, ruleset_nome="ponytail",
                            repo="o/r", data="2026-06-26")
    assert "ponytail" in out
    assert "Agente solto" in out and "Com a skill" in out
    # regra DURA: termos técnicos não aparecem na UI (comentários do template foram removidos)
    for termo in ("baseline", "treatment", "terse"):
        assert termo not in out
    assert "t1" in out and "t2" in out
    assert "{{" not in out          # nenhum placeholder cru vazou


def test_render_html_escapa_entrada_anti_xss():
    res = _resultado_codigo()
    res["tasks"][0]["nome"] = "<script>alert(1)</script>"
    out = bench.render_html(res, _TEMPLATE, ruleset_nome="x")
    assert "<script>alert(1)</script>" not in out
    assert "&lt;script&gt;" in out   # escapado


def test_render_report_md_tem_tabela_e_ganho():
    md = bench.render_report_md(_resultado_codigo())
    assert "Ganho médio: -6.0" in md
    assert "t1" in md and "Com a skill" in md
