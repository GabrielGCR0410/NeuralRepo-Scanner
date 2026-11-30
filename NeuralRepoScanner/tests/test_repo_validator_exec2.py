"""Sprint 58.2 — repo-validator: venv isolado (A2) + lint/coverage/audit (A3)."""
from __future__ import annotations

import backend.services.repo_validator as rv
from backend.unpackers.decompilers.external_tool import ToolResult


def test_venv_python_path(tmp_path):
    vp = rv._venv_python(tmp_path)
    assert ".validator-venv" in vp
    assert vp.endswith("python.exe") or vp.endswith("python")


def test_plano_execucao_python_usa_venv(tmp_path):
    steps = dict(rv._plano_execucao({"linguagem": "python"}, tmp_path))
    assert "venv" in steps and "install" in steps and "test" in steps and "audit" in steps
    assert ".validator-venv" in " ".join(steps["install"])   # install usa o python do venv
    assert "--cov=." in " ".join(steps["test"])               # coverage ligado


def test_plano_execucao_python_instala_ferramentaria_no_venv(tmp_path):
    """Achado do E2E (C3): sem pytest/ruff/pip-audit no venv, os passos não rodam
    (falso 0/0). O plano deve instalar a ferramentaria no venv após o install."""
    steps = dict(rv._plano_execucao({"linguagem": "python"}, tmp_path))
    assert "tooling" in steps
    tj = " ".join(steps["tooling"])
    assert "pytest" in tj and "ruff" in tj and "pip-audit" in tj
    assert ".validator-venv" in tj   # instala no venv, não global


def test_parse_vulns_npm_json():
    saida = '{"metadata":{"vulnerabilities":{"critical":2,"high":3,"low":5}}}'
    v = rv._parse_vulns(saida)
    assert v["vulns_critical"] == 2 and v["vulns_high"] == 3


def test_parse_vulns_sem_dados():
    v = rv._parse_vulns("[]")
    assert v["vulns_critical"] == 0 and v["vulns_high"] == 0


def test_veredito_com_high_vuln_nao_e_recommended():
    m = {"installed": True, "tests_pass": 95, "tests_total": 100, "coverage": 80,
         "vulns_high": 2, "vulns_critical": 0, "build_success": True}
    assert rv.veredito(m) != "RECOMMENDED"   # high vuln rebaixa


def test_executar_roda_etapas_e_coleta_metricas(tmp_path, monkeypatch):
    # O fake despacha pelo MÓDULO (`<python> -m <mod>`), nunca por substring do comando:
    # o tmp_path padrão do pytest (pytest-of-<user>/pytest-N) já contém "pytest" e o
    # despacho antigo entregava a saída do pytest à etapa de audit (services-misc#18).
    # O repo fica num dir com essas palavras no nome para o teste não depender de onde
    # o pytest cria o tmp.
    repo = tmp_path / "pytest-ruff-pip_audit"
    repo.mkdir()
    (repo / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    monkeypatch.setenv("VALIDATOR_ALLOW_EXEC", "true")
    monkeypatch.setenv("VALIDATOR_ALLOW_NETWORK", "true")   # o install precisa de rede (services-misc#8)
    modulos = []

    def _fake(cmd, *, cwd=None, timeout=120, **k):
        mod = cmd[2] if len(cmd) > 2 and cmd[1] == "-m" else ""
        modulos.append(mod)
        if mod == "venv":                       # passo de CRIAÇÃO do venv
            return ToolResult(ok=True)
        if mod == "pip":                        # install + ferramentaria
            return ToolResult(ok=True, stdout="installed")
        if mod == "ruff":
            return ToolResult(ok=True, stdout="All checks passed")
        if mod == "pytest":
            return ToolResult(ok=True, stdout="5 passed\nTOTAL 80%")
        if mod == "pip_audit":
            # Formato REAL do `pip-audit -f json`: JSON no stdout (sem campo de severidade),
            # resumo SEMPRE no stderr e exit 1 quando acha vuln (services-misc#0).
            return ToolResult(ok=False, returncode=1,
                              stdout='{"dependencies": [{"name": "pip", "version": "23.0", "vulns": '
                                     '[{"id": "PYSEC-0000-0001", "fix_versions": ["23.3"]}]}], "fixes": []}\n',
                              stderr="Found 1 known vulnerability in 1 package\n")
        return ToolResult(ok=True)

    monkeypatch.setattr(rv, "run_external_tool", _fake)
    out = rv.executar(repo, aprovado=True)

    assert out["status"] == "ok"
    assert out["metrics"]["installed"] is True
    assert out["metrics"]["tests_pass"] == 5
    assert out["metrics"]["vulns_sem_severidade"] == 1   # audit coletado de verdade
    assert out["metrics"]["audit_ok"] is True
    # rodou as etapas em sandbox, em ordem: venv, install, ferramentaria, lint, test, audit
    assert modulos == ["venv", "pip", "pip", "ruff", "pytest", "pip_audit"]


def test_executar_pula_testes_se_install_falha(tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    monkeypatch.setenv("VALIDATOR_ALLOW_EXEC", "true")
    monkeypatch.setenv("VALIDATOR_ALLOW_NETWORK", "true")   # o install precisa de rede (services-misc#8)

    def _fake(cmd, *, cwd=None, timeout=120, **k):
        j = " ".join(cmd)
        if "-m venv" in j:                      # passo de CRIAÇÃO do venv
            return ToolResult(ok=True)
        if "-m pip install" in j:
            return ToolResult(ok=False, stderr="erro de install")  # install FALHA
        raise AssertionError(f"não devia rodar etapa pós-install: {j}")

    monkeypatch.setattr(rv, "run_external_tool", _fake)
    out = rv.executar(tmp_path, aprovado=True)
    assert out["status"] == "ok"
    assert out["metrics"]["installed"] is False
    assert out["veredito"] == "UNABLE TO VALIDATE"
