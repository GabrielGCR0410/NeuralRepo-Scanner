"""Sprint 58 — repo-validator portado (backend, agnóstico + gateado).

Cobre detecção determinística de stack, containment do sandbox, veredito por
critérios, os gates opt-in (exec/rede default OFF), o gate humano (run só com
aprovação) e a execução sandboxed (com `run_external_tool` mockado — sem rede real).
"""
from __future__ import annotations

import backend.reversa_agents as ra
import backend.services.repo_validator as rv
from backend.unpackers.decompilers.external_tool import ToolResult


def _py_repo(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    return tmp_path


def test_detectar_stack_python(tmp_path):
    s = rv.detectar_stack(_py_repo(tmp_path))
    assert s["linguagem"] == "python"
    assert s["package_manager"] == "pip"
    assert s["test_framework"] == "pytest"


def test_detectar_stack_node_pnpm_vitest(tmp_path):
    (tmp_path / "package.json").write_text('{"devDependencies":{"vitest":"^1"}}', encoding="utf-8")
    (tmp_path / "pnpm-lock.yaml").write_text("", encoding="utf-8")
    s = rv.detectar_stack(tmp_path)
    assert s["linguagem"].startswith("javascript")
    assert s["package_manager"] == "pnpm"
    assert s["test_framework"] == "vitest"


def test_detectar_stack_container_e_ci(tmp_path):
    (tmp_path / "go.mod").write_text("module x", encoding="utf-8")
    (tmp_path / "Dockerfile").write_text("FROM x", encoding="utf-8")
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    s = rv.detectar_stack(tmp_path)
    assert s["linguagem"] == "go"
    assert s["container"] is True
    assert s["ci"] is True


def test_caminho_contido(tmp_path):
    sub = tmp_path / "a" / "b"
    sub.mkdir(parents=True)
    assert rv.caminho_contido(sub, tmp_path) is True
    assert rv.caminho_contido(tmp_path.parent, tmp_path) is False


def test_veredito_criterios():
    assert rv.veredito({"installed": False}) == "UNABLE TO VALIDATE"
    assert rv.veredito({"installed": True, "tests_pass": 95, "tests_total": 100,
                        "coverage": 80, "vulns_high": 0, "build_success": True}) == "RECOMMENDED"
    assert rv.veredito({"installed": True, "tests_pass": 80, "tests_total": 100,
                        "coverage": 50, "build_success": True}) == "CONDITIONAL"
    assert rv.veredito({"installed": True, "tests_pass": 50, "tests_total": 100,
                        "build_success": True}) == "NOT RECOMMENDED"
    assert rv.veredito({"installed": True, "tests_pass": 95, "tests_total": 100, "coverage": 80,
                        "vulns_critical": 1, "build_success": True}) == "NOT RECOMMENDED"
    assert rv.veredito({"installed": True, "tests_pass": 95, "tests_total": 100,
                        "coverage": 80, "build_success": False}) == "NOT RECOMMENDED"


def test_executar_bloqueado_sem_aprovacao(tmp_path, monkeypatch):
    monkeypatch.setenv("VALIDATOR_ALLOW_EXEC", "true")
    out = rv.executar(_py_repo(tmp_path), aprovado=False)
    assert out["status"] == "bloqueado"
    assert "gate" in out["motivo"].lower()


def test_executar_bloqueado_sem_flag(tmp_path, monkeypatch):
    monkeypatch.delenv("VALIDATOR_ALLOW_EXEC", raising=False)
    out = rv.executar(_py_repo(tmp_path), aprovado=True)
    assert out["status"] == "bloqueado"
    assert "VALIDATOR_ALLOW_EXEC" in out["motivo"]


def test_executar_sandbox_com_flag_e_aprovacao(tmp_path, monkeypatch):
    repo = _py_repo(tmp_path)
    monkeypatch.setenv("VALIDATOR_ALLOW_EXEC", "true")
    monkeypatch.setenv("VALIDATOR_ALLOW_NETWORK", "true")   # o install precisa de rede (services-misc#8)
    chamadas = []

    def _fake(cmd, *, cwd=None, timeout=120, **k):
        chamadas.append((cmd, str(cwd)))
        if "pip" in cmd:
            return ToolResult(ok=True, stdout="installed")
        return ToolResult(ok=True, stdout="5 passed\nTOTAL 80%")

    monkeypatch.setattr(rv, "run_external_tool", _fake)
    out = rv.executar(repo, aprovado=True)

    assert out["status"] == "ok"
    assert out["metrics"]["installed"] is True
    assert out["metrics"]["tests_pass"] == 5
    # toda execução roda com cwd CONTIDO no repo (sandbox)
    assert chamadas and all(rv.caminho_contido(cwd, repo) for _cmd, cwd in chamadas)


def test_planejar_nao_executa_e_gera_plano(tmp_path, monkeypatch):
    monkeypatch.setattr(ra, "_call_ollama_text", lambda *a, **k: "## Plano\n1. testes")
    out = rv.planejar(_py_repo(tmp_path))
    assert out["status"] == "plano_pronto"
    assert "Plano" in out["plano_md"]
    assert out["stack"]["linguagem"] == "python"


def test_parse_metricas_pytest():
    m = rv._parse_metricas("=== 42 passed, 3 failed ===\nTOTAL 87%")
    assert m["tests_pass"] == 42
    assert m["tests_total"] == 45
    assert m["coverage"] == 87


def test_parse_metricas_coverage_linha_total():
    """Achado do E2E (C3): coverage vem da linha TOTAL do pytest-cov, não da última
    linha (que é o '199 passed in Xs'). Antes parseava 0 e travava o veredito."""
    saida = ("test_x.py .....\n"
             "Name      Stmts   Miss  Cover\n"
             "TOTAL       120     18    85%\n"
             "199 passed in 0.42s\n")
    m = rv._parse_metricas(saida)
    assert m["tests_pass"] == 199
    assert m["coverage"] == 85
