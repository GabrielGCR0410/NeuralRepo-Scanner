"""Etapa 2 (validator_sistema) — regressões do repo-validator (`backend/services/repo_validator.py`).

- services-misc#0: o relatório REAL do `pip-audit -f json` nunca era interpretado. O
  pip-audit escreve o JSON no stdout e SEMPRE um resumo no stderr ("Found N known
  vulnerabilities in M packages" / "No known vulnerabilities found"); o `executar()`
  concatenava stdout+stderr, o `json.loads` quebrava ("Extra data") e a auditoria dava
  sempre 0/0 — um repo vulnerável podia sair RECOMMENDED. Além disso o pip-audit NÃO
  informa severidade: as vulns dele passam a ser contadas em `vulns_sem_severidade`
  (bloqueiam RECOMMENDED sem fingir que são "high"), e `audit_ok` só é True quando a
  saída é um relatório reconhecido (audit que falhou não vira "0 vulns").
- services-misc#4: no Windows, npm/npx/pnpm/yarn são shims `.cmd`; com `shell=False` o
  CreateProcess só procura `<nome>.exe`, então TODA etapa JS/TS falhava com
  FileNotFoundError ("UNABLE TO VALIDATE" com log vazio). O plano agora resolve o
  executável real pelo PATH/PATHEXT (`shutil.which`) e o `res.error` vai para o log.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

import backend.services.repo_validator as rv
from backend.unpackers.decompilers.external_tool import ToolResult


# ----------------------------- services-misc#0 -----------------------------

# Saída REAL do `pip-audit -f json` 2.x (pip_audit/_format/json.py): objeto com
# "dependencies" (dep resolvida traz "vulns"; dep pulada traz "skip_reason") e "fixes".
# NÃO existe campo de severidade/CVSS. IDs fictícios.
_PIP_AUDIT_STDOUT = json.dumps({
    "dependencies": [
        {"name": "pacote-vulneravel", "version": "1.0.0", "vulns": [
            {"id": "PYSEC-0000-0001", "fix_versions": ["1.0.1"], "aliases": ["CVE-0000-0001"],
             "description": "vuln fictícia 1"},
            {"id": "GHSA-0000-0000-0002", "fix_versions": [], "aliases": [],
             "description": "vuln fictícia 2"},
        ]},
        {"name": "pacote-ok", "version": "2.0.0", "vulns": []},
        {"name": "meu-projeto",
         "skip_reason": "Dependency not found on PyPI and could not be audited: meu-projeto (0.1.0)"},
    ],
    "fixes": [],
}) + "\n"
# Resumo que o pip-audit imprime SEMPRE no stderr (pip_audit/_cli.py), mais o aviso do
# pip que costuma aparecer junto; com vuln encontrada o processo sai com código 1.
_PIP_AUDIT_STDERR = ("WARNING: Ignoring invalid distribution ~ip (C:\\venv\\Lib\\site-packages)\n"
                     "Found 2 known vulnerabilities in 1 package\n")


def _py_repo(base: Path) -> Path:
    base.mkdir(parents=True, exist_ok=True)
    (base / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    return base


def _modulo(cmd) -> str:
    """Módulo de `<python> -m <mod> ...` — o fake despacha pelo MÓDULO, nunca por
    substring do comando (o tmp_path do pytest contém 'pytest'; services-misc#18)."""
    return cmd[2] if len(cmd) > 2 and cmd[1] == "-m" else ""


def _fake_runner(audit: ToolResult):
    """`run_external_tool` falso p/ um repo Python: tudo ok, 20/20 testes e 90% de
    coverage (sem vulns o veredito seria RECOMMENDED); a etapa de audit devolve `audit`."""
    def _fake(cmd, *, cwd=None, timeout=120, **k):
        mod = _modulo(cmd)
        if mod == "pytest":
            return ToolResult(ok=True, returncode=0,
                              stdout="TOTAL      100     10    90%\n20 passed in 0.50s\n")
        if mod == "pip_audit":
            return audit
        return ToolResult(ok=True, returncode=0)   # venv, pip install, ruff
    return _fake


def test_parse_vulns_formato_real_do_pip_audit_conta_sem_inventar_severidade():
    v = rv._parse_vulns(_PIP_AUDIT_STDOUT)
    assert v["vulns_sem_severidade"] == 2          # 2 vulns reais (a dep pulada não conta)
    assert v["vulns_high"] == 0 and v["vulns_critical"] == 0   # pip-audit não informa severidade
    assert v["audit_ok"] is True


def test_parse_vulns_contrato_com_o_formatador_do_pip_audit_instalado():
    """Contrato com o formatador JSON REAL do pip-audit instalado (dev-dep): se o formato
    mudar numa versão futura, este teste acusa. Sem rede — só formata objetos locais."""
    fmt = pytest.importorskip("pip_audit._format.json")
    iface = pytest.importorskip("pip_audit._service.interface")
    from packaging.version import Version

    def vuln(i):
        return iface.VulnerabilityResult(id=f"PYSEC-0000-000{i}", description="fictícia",
                                         fix_versions=[Version("9.9")], aliases={f"CVE-0000-000{i}"})

    resultado = {
        iface.ResolvedDependency(name="a", version=Version("1.0")): [vuln(1), vuln(2)],
        iface.ResolvedDependency(name="b", version=Version("2.0")): [vuln(3)],
        iface.ResolvedDependency(name="c", version=Version("3.0")): [],
        iface.SkippedDependency(name="d", skip_reason="não está no PyPI"): [],
    }
    saida = fmt.JsonFormat(output_desc=True, output_aliases=True).format(resultado, [])
    v = rv._parse_vulns(saida + "\n")
    assert (v["vulns_sem_severidade"], v["vulns_high"], v["vulns_critical"]) == (3, 0, 0)
    assert v["audit_ok"] is True


def test_executar_le_o_json_do_stdout_e_vuln_impede_recommended(tmp_path, monkeypatch):
    """Gatilho do achado: pip-audit sai 1 com JSON no stdout e o resumo no stderr."""
    repo = _py_repo(tmp_path / "repo")
    monkeypatch.setenv("VALIDATOR_ALLOW_EXEC", "true")
    monkeypatch.setenv("VALIDATOR_ALLOW_NETWORK", "true")   # o install precisa de rede (services-misc#8)
    audit = ToolResult(ok=False, returncode=1, stdout=_PIP_AUDIT_STDOUT, stderr=_PIP_AUDIT_STDERR)
    monkeypatch.setattr(rv, "run_external_tool", _fake_runner(audit))

    out = rv.executar(repo, aprovado=True)

    m = out["metrics"]
    assert m["vulns_sem_severidade"] == 2
    assert m["vulns_high"] == 0 and m["vulns_critical"] == 0
    assert m["audit_ok"] is True
    assert out["veredito"] == "CONDITIONAL"        # sem as vulns seria RECOMMENDED (20/20, 90%)
    assert "Found 2 known vulnerabilities" in out["logs"]["audit"]   # stderr segue no log
    assert "2 sem severidade" in rv.render_report_md(out)


def test_executar_sem_vulns_continua_recommended(tmp_path, monkeypatch):
    """Caminho feliz real: "No known vulnerabilities found" no stderr, exit 0."""
    repo = _py_repo(tmp_path / "repo")
    monkeypatch.setenv("VALIDATOR_ALLOW_EXEC", "true")
    monkeypatch.setenv("VALIDATOR_ALLOW_NETWORK", "true")   # o install precisa de rede (services-misc#8)
    limpo = json.dumps({"dependencies": [{"name": "pacote-ok", "version": "2.0.0", "vulns": []}],
                        "fixes": []}) + "\n"
    audit = ToolResult(ok=True, returncode=0, stdout=limpo, stderr="No known vulnerabilities found\n")
    monkeypatch.setattr(rv, "run_external_tool", _fake_runner(audit))

    out = rv.executar(repo, aprovado=True)

    assert out["metrics"]["audit_ok"] is True
    assert out["metrics"]["vulns_sem_severidade"] == 0
    assert out["veredito"] == "RECOMMENDED"
    assert "audit indisponível" not in rv.render_report_md(out)


@pytest.mark.parametrize("audit", [
    ToolResult(ok=False, returncode=1, stdout="",
               stderr="ERROR:pip_audit._cli:Tip: your network may be blocking this service.\n"),
    ToolResult(ok=False, returncode=1, stdout="", stderr="No module named pip_audit\n"),
    ToolResult(ok=False, timed_out=True, error="timeout"),
    ToolResult(ok=False, error="OSError: falha ao iniciar o processo"),
], ids=["sem_rede", "pip_audit_ausente", "timeout", "oserror"])
def test_executar_audit_que_falhou_nao_vira_zero_vulns(tmp_path, monkeypatch, audit):
    """Audit que não produziu relatório (sem rede, pip-audit ausente, timeout, erro ao
    iniciar): os zeros NÃO significam "sem vulns" — `audit_ok` fica False e o relatório
    diz "(audit indisponível)". Não dá para usar `res.ok`: pip-audit e npm audit saem
    != 0 justamente quando ACHAM vulns; o critério é o JSON ter sido reconhecido."""
    repo = _py_repo(tmp_path / "repo")
    monkeypatch.setenv("VALIDATOR_ALLOW_EXEC", "true")
    monkeypatch.setenv("VALIDATOR_ALLOW_NETWORK", "true")   # o install precisa de rede (services-misc#8)
    monkeypatch.setattr(rv, "run_external_tool", _fake_runner(audit))

    out = rv.executar(repo, aprovado=True)

    assert out["metrics"]["audit_ok"] is False
    assert "audit indisponível" in rv.render_report_md(out)


def test_parse_vulns_npm_continua_com_severidade_e_erro_nao_e_relatorio():
    # npm audit --json (npm 7+): severidades em metadata.vulnerabilities
    npm = json.dumps({"auditReportVersion": 2, "vulnerabilities": {},
                      "metadata": {"vulnerabilities": {"info": 0, "low": 1, "moderate": 0, "high": 2,
                                                       "critical": 1, "total": 4}}})
    v = rv._parse_vulns(npm)
    assert (v["vulns_critical"], v["vulns_high"], v["vulns_sem_severidade"]) == (1, 2, 0)
    assert v["audit_ok"] is True
    # npm sem lockfile: o JSON é um ERRO, não um relatório → audit indisponível
    enolock = json.dumps({"error": {"code": "ENOLOCK", "summary": "This command requires an existing lockfile."}})
    assert rv._parse_vulns(enolock)["audit_ok"] is False
    assert rv._parse_vulns("")["audit_ok"] is False


def test_veredito_vuln_sem_severidade_bloqueia_recommended_sem_forcar_not_recommended():
    base = {"installed": True, "tests_pass": 95, "tests_total": 100, "coverage": 80,
            "vulns_critical": 0, "vulns_high": 0, "build_success": True}
    assert rv.veredito(base) == "RECOMMENDED"
    # não dá para afirmar "sem high/critical" → não é RECOMMENDED; também não prova critical
    assert rv.veredito({**base, "vulns_sem_severidade": 1}) == "CONDITIONAL"


def test_comparacao_mostra_vulns_sem_severidade():
    hist = [{"repo": "o/r", "verdict": "CONDITIONAL",
             "metrics": {"tests_pass": 20, "tests_total": 20, "coverage": 90,
                         "vulns_critical": 0, "vulns_high": 0, "vulns_sem_severidade": 2}}]
    assert "2 sem severidade" in rv.comparar_md(hist)


# ----------------------------- services-misc#4 -----------------------------

def _shim(pasta: Path, nome: str, corpo: list[str]) -> Path:
    """Cria um shim de package manager do jeito que o Node instala: `<nome>.cmd` (batch,
    CRLF) no Windows; script executável `<nome>` no POSIX."""
    pasta.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        p = pasta / f"{nome}.cmd"
        p.write_bytes(("\r\n".join(["@echo off", *corpo]) + "\r\n").encode("ascii"))
    else:
        p = pasta / nome
        p.write_text("#!/bin/sh\n" + "\n".join(corpo) + "\n", encoding="ascii")
        p.chmod(0o755)
    return p


def _mesmo_arquivo(a, b) -> bool:
    return os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(os.path.abspath(str(b)))


@pytest.mark.parametrize("pm", ["npm", "pnpm", "yarn"])
def test_plano_js_resolve_o_executavel_real_pelo_path(tmp_path, monkeypatch, pm):
    """O plano JS usa o caminho completo do shim achado no PATH (no Windows, o `.cmd`),
    nunca o nome nu que o CreateProcess não resolve."""
    bin_dir = tmp_path / "bin"
    shims = {n: _shim(bin_dir, n, ["exit 0"]) for n in {pm, "npx", "npm"}}
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ.get("PATH", ""))

    steps = dict(rv._plano_execucao({"linguagem": "javascript/typescript", "package_manager": pm},
                                    tmp_path / "repo"))

    assert _mesmo_arquivo(steps["install"][0], shims[pm]) and steps["install"][1:] == ["install"]
    assert _mesmo_arquivo(steps["test"][0], shims[pm]) and steps["test"][1:] == ["test"]
    assert _mesmo_arquivo(steps["lint"][0], shims["npx"]) and steps["lint"][1:] == ["eslint", "."]
    assert _mesmo_arquivo(steps["audit"][0], shims["npm"]) and steps["audit"][1:] == ["audit", "--json"]


@pytest.mark.skipif(os.name != "nt", reason="shims .cmd + CreateProcess: comportamento do Windows")
def test_executar_js_no_windows_roda_os_shims_cmd_de_verdade(tmp_path, monkeypatch):
    """Gatilho do achado, com o `run_external_tool` REAL (sem mock): um repo com
    package.json e shims `npm.cmd`/`npx.cmd` falsos no PATH (nada de rede)."""
    bin_dir = tmp_path / "bin"
    _shim(bin_dir, "npm", [
        'if "%~1"=="install" goto install',
        'if "%~1"=="test" goto test',
        'if "%~1"=="audit" goto audit',
        "echo shim npm: comando inesperado %* 1>&2",
        "exit /b 2",
        ":install",
        "echo added 0 packages in 0.1s",
        "exit /b 0",
        ":test",
        "echo Tests:       5 passed, 5 total",
        "echo Statements coverage: 85%%",
        "exit /b 0",
        ":audit",
        "echo npm warn aviso qualquer no stderr 1>&2",
        'echo {"metadata":{"vulnerabilities":{"info":0,"low":0,"moderate":0,"high":1,"critical":0,"total":1}}}',
        "exit /b 1",
    ])
    _shim(bin_dir, "npx", ["echo shim npx %*", "exit /b 0"])
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.setenv("VALIDATOR_ALLOW_EXEC", "true")
    monkeypatch.setenv("VALIDATOR_ALLOW_NETWORK", "true")   # o install precisa de rede (services-misc#8)
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "package.json").write_text('{"name": "x", "scripts": {"test": "jest"}}', encoding="utf-8")

    out = rv.executar(repo, aprovado=True, timeout=60)

    m = out["metrics"]
    assert m["installed"] is True, out["logs"]           # antes: FileNotFoundError no install
    assert "added 0 packages" in out["logs"]["install"]
    assert m["lint_ok"] is True
    assert (m["tests_pass"], m["tests_total"], m["coverage"]) == (5, 5, 85)
    assert (m["vulns_critical"], m["vulns_high"], m["audit_ok"]) == (0, 1, True)
    assert out["veredito"] == "CONDITIONAL"              # antes: "UNABLE TO VALIDATE"


def test_executar_registra_o_erro_da_ferramenta_no_log(tmp_path, monkeypatch):
    """Falha sem stdout/stderr (executável ausente, timeout...): o motivo (`res.error`)
    tem de aparecer no log da etapa — antes o log ficava vazio e nada explicava o
    "UNABLE TO VALIDATE"."""
    (tmp_path / "package.json").write_text('{"name": "x"}', encoding="utf-8")
    monkeypatch.setenv("VALIDATOR_ALLOW_EXEC", "true")
    monkeypatch.setenv("VALIDATOR_ALLOW_NETWORK", "true")   # o install precisa de rede (services-misc#8)
    erro = "FileNotFoundError: [WinError 2] O sistema não pode encontrar o arquivo especificado"
    monkeypatch.setattr(rv, "run_external_tool", lambda cmd, **k: ToolResult(ok=False, error=erro))

    out = rv.executar(tmp_path, aprovado=True)

    assert out["veredito"] == "UNABLE TO VALIDATE"
    assert erro in out["logs"]["install"]
