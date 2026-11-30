"""Sprint 58.2 — repo-validator: relatório MD + histórico + compare (A4) + cleanup (A5)."""
from __future__ import annotations

import backend.services.repo_validator as rv


def test_render_report_md_tem_veredito_e_metricas():
    res = {"veredito": "CONDITIONAL", "stack": {"linguagem": "python"},
           "metrics": {"tests_pass": 8, "tests_total": 10, "coverage": 55,
                       "vulns_high": 1, "vulns_critical": 0, "installed": True, "build_success": True}}
    md = rv.render_report_md(res)
    assert "CONDITIONAL" in md
    assert "8/10" in md
    assert "55" in md


def test_registrar_e_ler_historico(tmp_path, monkeypatch):
    monkeypatch.setenv("VALIDATOR_CACHE_DIR", str(tmp_path / "cache"))
    rv.registrar_avaliacao({"repo": "o/r", "verdict": "RECOMMENDED"})
    rv.registrar_avaliacao({"repo": "o/r2", "verdict": "NOT RECOMMENDED"})
    hist = rv.ler_historico()
    assert len(hist) == 2
    assert hist[0]["repo"] == "o/r"


def test_ler_historico_vazio_sem_arquivo(tmp_path, monkeypatch):
    monkeypatch.setenv("VALIDATOR_CACHE_DIR", str(tmp_path / "cache"))
    assert rv.ler_historico() == []


def test_comparar_md_tabela(tmp_path, monkeypatch):
    monkeypatch.setenv("VALIDATOR_CACHE_DIR", str(tmp_path / "cache"))
    rv.registrar_avaliacao({"repo": "o/r", "verdict": "RECOMMENDED", "metrics": {"coverage": 80}})
    md = rv.comparar_md(rv.ler_historico())
    assert "o/r" in md and "RECOMMENDED" in md


def test_limpar_contido_no_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("VALIDATOR_CACHE_DIR", str(tmp_path / "cache"))
    base = rv.cache_base()
    alvo = base / "o-r"
    alvo.mkdir()
    (alvo / "x.txt").write_text("hi", encoding="utf-8")
    out = rv.limpar(alvo)
    assert out["status"] == "ok"
    assert not alvo.exists()


def test_limpar_fora_do_cache_bloqueado(tmp_path, monkeypatch):
    monkeypatch.setenv("VALIDATOR_CACHE_DIR", str(tmp_path / "cache"))
    rv.cache_base()
    fora = tmp_path / "outra_pasta"
    fora.mkdir()
    out = rv.limpar(fora)
    assert out["status"] == "erro"
    assert fora.exists()  # não removeu nada fora do cache (containment)
