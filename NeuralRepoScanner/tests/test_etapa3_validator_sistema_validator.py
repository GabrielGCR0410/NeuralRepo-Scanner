"""Etapa 3 (validator_sistema) — regressões do repo-validator (`backend/services/repo_validator.py`).

- services-misc#8: `VALIDATOR_ALLOW_NETWORK` (o gate de "clone/instalação — precisam de
  rede", air-gapped por padrão) não era checado por `executar()`: com EXEC ligado e REDE
  desligada ele rodava `pip install -e .` e `pip install pytest ... pip-audit` (PyPI),
  `npm install`, `go mod download`, `cargo build` e o audit online (pip-audit/npm audit).
- services-misc#10: todo repo Go saía NOT RECOMMENDED. A receita rodava `go test ./...
  -cover` SEM `-v` (não imprime contagem nenhuma, só "ok <pacote>") e a cobertura do Go
  ("coverage: 85.7% of statements", sempre com 1 casa decimal) não casava com o regex
  `(\\d{1,3})%` → tests_total=0, taxa=0. E, sem contagem nenhuma, o veredito reprovava em
  vez de dizer que não conseguiu validar.
- services-misc#19: os erros de setup/teardown/coleta do pytest ("3 passed, 2 errors") não
  entravam no total: 3/3 = 100% → RECOMMENDED para um repo cujos testes quebram.
"""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

import backend.services.repo_validator as rv
from backend.unpackers.decompilers.external_tool import ToolResult


# Manifesto que faz `detectar_stack` escolher cada receita de execução.
_STACKS = {
    "python": ("pyproject.toml", "[project]\nname='x'\n"),
    "javascript": ("package.json", '{"name": "x", "scripts": {"test": "jest"}}'),
    "go": ("go.mod", "module example.com/x\n\ngo 1.22\n"),
    "rust": ("Cargo.toml", "[package]\nname = \"x\"\nversion = \"0.1.0\"\n"),
}


def _repo(base, stack: str):
    base.mkdir(parents=True, exist_ok=True)
    nome, conteudo = _STACKS[stack]
    (base / nome).write_text(conteudo, encoding="utf-8")
    return base


def _runner_gravador(chamadas: list):
    """`run_external_tool` falso que só GRAVA o comando (nada é executado)."""
    def _fake(cmd, *, cwd=None, timeout=120, **k):
        chamadas.append(list(cmd))
        return ToolResult(ok=True, returncode=0)
    return _fake


# ----------------------------- services-misc#8 -----------------------------

@pytest.mark.parametrize("rede", [None, "false", "0"], ids=["rede_ausente", "rede_false", "rede_0"])
@pytest.mark.parametrize("stack", list(_STACKS))
def test_rede_desligada_nao_instala_nem_audita(tmp_path, monkeypatch, stack, rede):
    """Gatilho do achado: EXEC ligado, NETWORK desligado. Nenhum comando pode rodar —
    toda receita começa pelo install de deps (PyPI/npm/proxy Go/crates.io) e o audit
    consulta serviços online; sem install as demais etapas nem rodariam."""
    repo = _repo(tmp_path / "repo", stack)
    monkeypatch.setenv("VALIDATOR_ALLOW_EXEC", "true")
    if rede is None:
        monkeypatch.delenv("VALIDATOR_ALLOW_NETWORK", raising=False)
    else:
        monkeypatch.setenv("VALIDATOR_ALLOW_NETWORK", rede)
    chamadas: list = []
    monkeypatch.setattr(rv, "run_external_tool", _runner_gravador(chamadas))

    out = rv.executar(repo, aprovado=True)

    assert chamadas == []                        # antes: venv, pip install -e ., ..., pip_audit
    assert out["status"] == "bloqueado"
    assert "VALIDATOR_ALLOW_NETWORK" in out["motivo"]


@pytest.mark.parametrize("stack", list(_STACKS))
def test_rede_e_exec_ligados_executam_a_receita(tmp_path, monkeypatch, stack):
    """Controle: com os DOIS gates ligados a receita roda (começando pelo install)."""
    repo = _repo(tmp_path / "repo", stack)
    monkeypatch.setenv("VALIDATOR_ALLOW_EXEC", "true")
    monkeypatch.setenv("VALIDATOR_ALLOW_NETWORK", "true")
    chamadas: list = []
    monkeypatch.setattr(rv, "run_external_tool", _runner_gravador(chamadas))

    out = rv.executar(repo, aprovado=True)

    assert out["status"] == "ok"
    assert out["metrics"]["installed"] is True
    assert chamadas                               # a receita rodou


def test_gate_de_exec_continua_valendo_com_a_rede_ligada(tmp_path, monkeypatch):
    repo = _repo(tmp_path / "repo", "python")
    monkeypatch.delenv("VALIDATOR_ALLOW_EXEC", raising=False)
    monkeypatch.setenv("VALIDATOR_ALLOW_NETWORK", "true")
    chamadas: list = []
    monkeypatch.setattr(rv, "run_external_tool", _runner_gravador(chamadas))

    out = rv.executar(repo, aprovado=True)

    assert chamadas == []
    assert out["status"] == "bloqueado"
    assert "VALIDATOR_ALLOW_EXEC" in out["motivo"]


def test_endpoint_run_com_rede_desligada_bloqueia_e_nao_grava_historico(tmp_path, monkeypatch):
    """Pelo caminho da UI (POST /api/validate/run): a resposta é "bloqueado" (a UI mostra
    'Bloqueado: <motivo>') e nada vai para o histórico evaluations.json."""
    repo = _repo(tmp_path / "repo", "python")
    monkeypatch.setenv("VALIDATOR_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("VALIDATOR_ALLOW_EXEC", "true")
    monkeypatch.delenv("VALIDATOR_ALLOW_NETWORK", raising=False)
    chamadas: list = []
    monkeypatch.setattr(rv, "run_external_tool", _runner_gravador(chamadas))
    from backend.app import app

    r = TestClient(app).post("/api/validate/run", json={"repo_dir": str(repo), "aprovado": True})

    assert r.status_code == 200
    assert r.json()["status"] == "bloqueado"
    assert "VALIDATOR_ALLOW_NETWORK" in r.json()["motivo"]
    assert chamadas == []
    assert rv.ler_historico() == []
    assert not (tmp_path / "cache" / "evaluations.json").exists() or \
        json.loads((tmp_path / "cache" / "evaluations.json").read_text(encoding="utf-8")) == []


# ----------------------------- services-misc#10 -----------------------------

# Saída do `go test ./... -v -coverprofile=...` nos formatos FIXOS do Go (o Go não está
# instalado nesta máquina; os formatos vêm do próprio Go): resultado por teste
# "--- PASS: <nome> (<dur>)" na coluna 0, subtestes indentados 4 espaços por nível,
# cobertura "coverage: %.1f%% of statements", resumo "ok  \t<pacote>\t<dur>\t..." e,
# no Go 1.22+, pacote sem teste com "coverage: 0.0% of statements".
_GO_TESTE_OK = (
    "=== RUN   TestSoma\n"
    "--- PASS: TestSoma (0.00s)\n"
    "=== RUN   TestTabela\n"
    "=== RUN   TestTabela/caso_1\n"
    "=== RUN   TestTabela/caso_2\n"
    "--- PASS: TestTabela (0.00s)\n"
    "    --- PASS: TestTabela/caso_1 (0.00s)\n"
    "    --- PASS: TestTabela/caso_2 (0.00s)\n"
    "PASS\n"
    "coverage: 85.7% of statements\n"
    "ok  \texample.com/m/pkg/a\t0.012s\tcoverage: 85.7% of statements\n"
    "=== RUN   TestB\n"
    "--- PASS: TestB (0.00s)\n"
    "PASS\n"
    "coverage: 92.0% of statements\n"
    "ok  \texample.com/m/pkg/b\t0.020s\tcoverage: 92.0% of statements\n"
    "\texample.com/m/cmd\t\tcoverage: 0.0% of statements\n"
)
# Um teste de nível superior falha (por causa de 1 subteste) e um pacote nem compila.
_GO_TESTE_FALHAS = (
    "=== RUN   TestSoma\n"
    "--- PASS: TestSoma (0.00s)\n"
    "=== RUN   TestTabela\n"
    "=== RUN   TestTabela/caso_1\n"
    "=== RUN   TestTabela/caso_2\n"
    "    a_test.go:21: esperado 4, obtido 5\n"
    "--- FAIL: TestTabela (0.00s)\n"
    "    --- PASS: TestTabela/caso_1 (0.00s)\n"
    "    --- FAIL: TestTabela/caso_2 (0.00s)\n"
    "=== RUN   TestB\n"
    "--- PASS: TestB (0.00s)\n"
    "FAIL\n"
    "coverage: 80.0% of statements\n"
    "FAIL\texample.com/m/pkg/a\t0.015s\n"
    "# example.com/m/pkg/c\n"
    "pkg/c/c.go:3:1: syntax error: non-declaration statement outside function body\n"
    "FAIL\texample.com/m/pkg/c [build failed]\n"
    "FAIL\n"
)
# `go tool cover -func=<perfil>`: uma linha por função e o TOTAL ponderado por statements
# (cmd/cover: "total:\t(statements)\t%.1f%%" passado por um tabwriter).
_GO_COVER_FUNC = (
    "example.com/m/pkg/a/a.go:3:\t\tSoma\t\t\t100.0%\n"
    "example.com/m/pkg/b/b.go:5:\t\tB\t\t\t80.0%\n"
    "example.com/m/cmd/main.go:7:\t\tmain\t\t\t0.0%\n"
    "total:\t\t\t\t\t(statements)\t\t81.3%\n"
)


def _runner_go(chamadas: list, *, teste: ToolResult, cover: ToolResult | None = None):
    """`run_external_tool` falso para a receita Go: `go test` devolve `teste`,
    `go tool cover` devolve `cover`; o resto (mod download, vet) dá ok."""
    def _fake(cmd, *, cwd=None, timeout=120, **k):
        chamadas.append(list(cmd))
        if cmd[:2] == ["go", "test"]:
            return teste
        if cmd[:3] == ["go", "tool", "cover"]:
            return cover or ToolResult(ok=True, returncode=0, stdout=_GO_COVER_FUNC)
        return ToolResult(ok=True, returncode=0)
    return _fake


@pytest.fixture
def _gates_ligados(monkeypatch):
    monkeypatch.setenv("VALIDATOR_ALLOW_EXEC", "true")
    monkeypatch.setenv("VALIDATOR_ALLOW_NETWORK", "true")


def test_receita_go_roda_verboso_e_mede_a_cobertura_total(tmp_path):
    """`-v` (senão não há contagem) e perfil de cobertura + `go tool cover -func` (o
    TOTAL ponderado por statements; a média por pacote distorceria)."""
    passos = dict(rv._plano_execucao({"linguagem": "go"}, tmp_path))
    assert passos["test"][:3] == ["go", "test", "./..."]
    assert "-v" in passos["test"]
    perfil = [a for a in passos["test"] if a.startswith("-coverprofile=")]
    assert len(perfil) == 1
    assert passos["coverage"] == ["go", "tool", "cover", "-func=" + perfil[0].split("=", 1)[1]]


def test_parse_metricas_conta_os_testes_do_go_verboso():
    m = rv._parse_metricas(_GO_TESTE_OK)
    assert (m["tests_pass"], m["tests_total"]) == (3, 3)   # TestSoma, TestTabela, TestB
    m = rv._parse_metricas(_GO_TESTE_FALHAS)
    # TestSoma e TestB passam; TestTabela falha; o pacote que não compila conta 1 falha
    assert (m["tests_pass"], m["tests_total"]) == (2, 4)


def test_go_com_todos_os_testes_passando_nao_sai_not_recommended(tmp_path, monkeypatch, _gates_ligados):
    """Gatilho do achado: repo com go.mod, tudo passando, ~80-90% de cobertura."""
    repo = _repo(tmp_path / "repo", "go")
    chamadas: list = []
    monkeypatch.setattr(rv, "run_external_tool", _runner_go(
        chamadas, teste=ToolResult(ok=True, returncode=0, stdout=_GO_TESTE_OK)))

    out = rv.executar(repo, aprovado=True)

    m = out["metrics"]
    assert (m["tests_pass"], m["tests_total"]) == (3, 3)
    assert m["coverage"] == 81.3
    assert out["veredito"] == "RECOMMENDED"               # antes: NOT RECOMMENDED (0/0, 0%)
    md = rv.render_report_md(out)
    assert "| Testes | 3/3 (100%) |" in md and "| Coverage | 81.3% |" in md
    assert [c[:3] for c in chamadas] == [["go", "mod", "download"], ["go", "vet", "./..."],
                                         ["go", "test", "./..."], ["go", "tool", "cover"]]


def test_go_com_falhas_e_pacote_que_nao_compila_reprova(tmp_path, monkeypatch, _gates_ligados):
    repo = _repo(tmp_path / "repo", "go")
    monkeypatch.setattr(rv, "run_external_tool", _runner_go(
        [], teste=ToolResult(ok=False, returncode=1, stdout=_GO_TESTE_FALHAS)))

    out = rv.executar(repo, aprovado=True)

    assert (out["metrics"]["tests_pass"], out["metrics"]["tests_total"]) == (2, 4)
    assert out["veredito"] == "NOT RECOMMENDED"          # 50% < 70%


def test_go_sem_contagem_nenhuma_nao_reprova_diz_que_nao_validou(tmp_path, monkeypatch, _gates_ligados):
    """Sem nenhum teste contado (ex.: nenhum pacote tem teste) não há taxa para reprovar:
    é "não foi possível rodar testes" (UNABLE TO VALIDATE), não NOT RECOMMENDED."""
    repo = _repo(tmp_path / "repo", "go")
    sem_testes = "?   \texample.com/m\t[no test files]\n?   \texample.com/m/cmd\t[no test files]\n"
    monkeypatch.setattr(rv, "run_external_tool", _runner_go(
        [], teste=ToolResult(ok=True, returncode=0, stdout=sem_testes),
        cover=ToolResult(ok=True, returncode=0, stdout="total:\t\t(statements)\t0.0%\n")))

    out = rv.executar(repo, aprovado=True)

    assert out["metrics"]["tests_total"] == 0
    assert out["veredito"] == "UNABLE TO VALIDATE"


def test_go_cobertura_indisponivel_nao_quebra(tmp_path, monkeypatch, _gates_ligados):
    """Perfil ausente (ex.: o `go test` morreu antes): o `go tool cover` falha, o motivo
    vai para o log e a contagem dos testes continua valendo."""
    repo = _repo(tmp_path / "repo", "go")
    monkeypatch.setattr(rv, "run_external_tool", _runner_go(
        [], teste=ToolResult(ok=True, returncode=0, stdout=_GO_TESTE_OK),
        cover=ToolResult(ok=False, returncode=1, stderr="open .validator-cover.out: no such file\n")))

    out = rv.executar(repo, aprovado=True)

    assert (out["metrics"]["tests_pass"], out["metrics"]["tests_total"]) == (3, 3)
    assert out["metrics"]["coverage"] == 0
    assert "no such file" in out["logs"]["coverage"]


def test_go_install_falhou_nao_roda_teste_nem_cobertura(tmp_path, monkeypatch, _gates_ligados):
    repo = _repo(tmp_path / "repo", "go")
    chamadas: list = []

    def _fake(cmd, *, cwd=None, timeout=120, **k):
        chamadas.append(list(cmd))
        return ToolResult(ok=False, returncode=1, stderr="go: módulo inacessível")

    monkeypatch.setattr(rv, "run_external_tool", _fake)

    out = rv.executar(repo, aprovado=True)

    assert chamadas == [["go", "mod", "download"]]
    assert out["veredito"] == "UNABLE TO VALIDATE"


def test_veredito_sem_contagem_de_testes():
    base = {"installed": True, "build_success": True, "tests_pass": 0, "tests_total": 0, "coverage": 0}
    assert rv.veredito(base) == "UNABLE TO VALIDATE"
    # build falhou ou vuln critical continuam reprovando
    assert rv.veredito({**base, "build_success": False}) == "NOT RECOMMENDED"
    assert rv.veredito({**base, "vulns_critical": 1}) == "NOT RECOMMENDED"


# ----------------------------- services-misc#19 -----------------------------

# Saída REAL do pytest com os flags do validador (--cov=. --cov-report=term-missing
# --tb=short -q) num repo com 3 testes que passam e 2 cuja fixture levanta exceção
# (capturada pelo verificador: probes_reproducao/vb-services-misc-2/p19_real_pytest_output.txt).
_PYTEST_COM_ERROS = (
    "...EE                                                                    [100%]\n"
    "=================================== ERRORS ====================================\n"
    "__________________________ ERROR at setup of test_d ___________________________\n"
    "test_x.py:4: in broken\n"
    "    raise RuntimeError(\"setup boom\")\n"
    "E   RuntimeError: setup boom\n"
    "__________________________ ERROR at setup of test_e ___________________________\n"
    "test_x.py:4: in broken\n"
    "    raise RuntimeError(\"setup boom\")\n"
    "E   RuntimeError: setup boom\n"
    "=============================== tests coverage ================================\n"
    "______________ coverage: platform win32, python 3.12.10-final-0 _______________\n"
    "\n"
    "Name        Stmts   Miss  Cover   Missing\n"
    "-----------------------------------------\n"
    "test_x.py       9      0   100%\n"
    "-----------------------------------------\n"
    "TOTAL           9      0   100%\n"
    "=========================== short test summary info ===========================\n"
    "ERROR test_x.py::test_d - RuntimeError: setup boom\n"
    "ERROR test_x.py::test_e - RuntimeError: setup boom\n"
    "3 passed, 2 errors in 0.37s\n"
)


@pytest.mark.parametrize("saida, esperado", [
    (_PYTEST_COM_ERROS, (3, 5)),
    (_PYTEST_COM_ERROS.replace("\n", "\r\n"), (3, 5)),          # CRLF, como no Windows
    ("1 failed, 3 passed, 1 error in 0.51s\n", (3, 5)),         # singular "error"
    ("=========== 10 passed, 200 errors in 3.10s ===========\n", (10, 210)),   # sem -q
    ("ERROR tests/test_x.py - ImportError\n!!!! Interrupted: 1 error during collection !!!!\n"
     "1 error in 0.12s\n", (0, 1)),                              # erro de COLETA
    ("5 passed, 1 warning in 0.20s\n", (5, 5)),                 # warning não é erro
], ids=["saida_real", "saida_real_crlf", "singular", "sem_q", "erro_de_coleta", "warning"])
def test_parse_metricas_conta_erros_do_pytest_como_nao_aprovados(saida, esperado):
    m = rv._parse_metricas(saida)
    assert (m["tests_pass"], m["tests_total"]) == esperado


def test_parse_metricas_nao_confunde_log_com_resumo_do_pytest():
    """"N errors" fora da linha de resumo do pytest (um log qualquer) não conta."""
    saida = "retrying after 3 errors from the mock server\n4 passed in 0.20s\n"
    m = rv._parse_metricas(saida)
    assert (m["tests_pass"], m["tests_total"]) == (4, 4)


def test_executar_repo_com_erros_de_fixture_nao_sai_recommended(tmp_path, monkeypatch, _gates_ligados):
    """Gatilho do achado, pelo `executar()`: pytest sai 1 com '3 passed, 2 errors'."""
    repo = _repo(tmp_path / "repo", "python")

    def _fake(cmd, *, cwd=None, timeout=120, **k):
        if len(cmd) > 2 and cmd[1] == "-m" and cmd[2] == "pytest":
            return ToolResult(ok=False, returncode=1, stdout=_PYTEST_COM_ERROS)
        if len(cmd) > 2 and cmd[1] == "-m" and cmd[2] == "pip_audit":
            return ToolResult(ok=True, returncode=0, stdout='{"dependencies": [], "fixes": []}\n')
        return ToolResult(ok=True, returncode=0)

    monkeypatch.setattr(rv, "run_external_tool", _fake)

    out = rv.executar(repo, aprovado=True)

    assert (out["metrics"]["tests_pass"], out["metrics"]["tests_total"]) == (3, 5)
    assert out["veredito"] == "NOT RECOMMENDED"            # 60% < 70% (antes: 3/3, RECOMMENDED)
    assert "| Testes | 3/5 (60%) |" in rv.render_report_md(out)
