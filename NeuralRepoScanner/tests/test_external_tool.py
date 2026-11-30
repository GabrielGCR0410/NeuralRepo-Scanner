"""Testes TDD — `backend/unpackers/decompilers/external_tool.py` (v2, 3a capacidade).

Runner de ferramenta externa para os descompiladores (.NET/Java/Python congelado).
Infra COMPARTILHADA e a base de seguranca da capacidade: subprocess SEM shell,
timeout obrigatorio, deteccao de disponibilidade, truncamento de saida e
fail-secure (qualquer erro -> ok=False, nunca levanta, nunca derruba o servidor).

>>> ESTADO: implementacao NAO existe ainda. `pytest.importorskip` mantem a suite
verde (este arquivo fica em *skip*) ate a codificacao comecar. Quando
`external_tool.py` for criado, estes testes ficam VERMELHOS e guiam o dev (TDD).
Codificacao so sob autorizacao explicita do usuario.

Determinismo: nenhuma ferramenta real e necessaria — `subprocess.run` e
`shutil.which` sao mockados. Estilo AAA, nomes comportamentais em PT-BR.
"""
from __future__ import annotations

import shutil
import subprocess

import pytest

# Gate TDD: pula o modulo inteiro enquanto a implementacao nao existir.
external_tool = pytest.importorskip(
    "backend.unpackers.decompilers.external_tool",
    reason="v2 — external_tool ainda nao implementado (codificacao sob autorizacao)",
)


# ---------------------------------------------------------------------
# Helpers de mock de subprocess
# ---------------------------------------------------------------------

class _FakeCompleted:
    def __init__(self, returncode: int = 0, stdout: str = "", stderr: str = ""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _fake_run(record, *, returncode=0, stdout="", stderr="",
              timeout_exc=False, raise_exc=None):
    """Fabrica um substituto de subprocess.run que registra a chamada."""
    def _run(*args, **kwargs):
        record["args"] = args
        record["kwargs"] = kwargs
        if timeout_exc:
            cmd = args[0] if args else kwargs.get("args")
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=kwargs.get("timeout"))
        if raise_exc is not None:
            raise raise_exc
        return _FakeCompleted(returncode, stdout, stderr)
    return _run


def _cmd_passado(record):
    return record["args"][0] if record.get("args") else record["kwargs"].get("args")


# ---------------------------------------------------------------------
# Seguranca — NUNCA shell, comando sempre lista (sem command injection)
# ---------------------------------------------------------------------

def test_dado_comando_quando_roda_entao_passa_lista_e_nunca_usa_shell(monkeypatch):
    # Arrange
    record = {}
    monkeypatch.setattr(subprocess, "run", _fake_run(record, returncode=0, stdout="ok"))

    # Act — um nome de arquivo "malicioso" jamais pode virar injecao porque vai
    # como elemento de LISTA, nao interpolado numa string de shell.
    res = external_tool.run_external_tool(
        ["ferramenta", "--in", "a; rm -rf /.bin"], cwd=".", timeout=10
    )

    # Assert
    assert res.ok is True
    cmd = _cmd_passado(record)
    assert isinstance(cmd, list), "comando deve ser lista (sem shell=True)"
    assert record["kwargs"].get("shell") is not True
    # o argumento perigoso permanece UM token, nao foi interpretado
    assert "a; rm -rf /.bin" in cmd


# ---------------------------------------------------------------------
# Timeout — mata o processo e devolve timed_out (DoS via binario travado)
# ---------------------------------------------------------------------

def test_dado_timeout_quando_roda_entao_retorna_timed_out_sem_levantar(monkeypatch):
    record = {}
    monkeypatch.setattr(subprocess, "run", _fake_run(record, timeout_exc=True))

    res = external_tool.run_external_tool(["x"], cwd=".", timeout=1)

    assert res.ok is False
    assert res.timed_out is True
    # timeout deve ter sido REPASSADO ao subprocess (senao nao mata o hang)
    assert record["kwargs"].get("timeout") == 1


# ---------------------------------------------------------------------
# Exit code e captura
# ---------------------------------------------------------------------

def test_dado_exit_nao_zero_quando_roda_entao_ok_false_e_captura_stderr(monkeypatch):
    record = {}
    monkeypatch.setattr(subprocess, "run", _fake_run(record, returncode=2, stderr="erro de parse"))

    res = external_tool.run_external_tool(["x"], cwd=".", timeout=10)

    assert res.ok is False
    assert res.returncode == 2
    assert "erro de parse" in res.stderr


def test_dado_exit_zero_quando_roda_entao_ok_true_e_captura_stdout(monkeypatch):
    record = {}
    monkeypatch.setattr(subprocess, "run", _fake_run(record, returncode=0, stdout="saida util"))

    res = external_tool.run_external_tool(["x"], cwd=".", timeout=10)

    assert res.ok is True
    assert "saida util" in res.stdout


# ---------------------------------------------------------------------
# Fail-secure — qualquer excecao inesperada vira ok=False (nunca levanta)
# ---------------------------------------------------------------------

def test_dado_excecao_inesperada_quando_roda_entao_fail_secure_sem_levantar(monkeypatch):
    record = {}
    monkeypatch.setattr(subprocess, "run", _fake_run(record, raise_exc=OSError("disco cheio")))

    # NAO deve levantar — o servidor nunca cai por causa de um descompilador.
    res = external_tool.run_external_tool(["x"], cwd=".", timeout=10)

    assert res.ok is False
    assert res.error  # motivo registrado, sem vazar stack para o usuario


# ---------------------------------------------------------------------
# Truncamento de saida (binario malicioso explodindo stdout)
# ---------------------------------------------------------------------

def test_dado_saida_gigante_quando_roda_entao_trunca_por_max_output_bytes(monkeypatch):
    record = {}
    gigante = "A" * 100_000
    monkeypatch.setattr(subprocess, "run", _fake_run(record, returncode=0, stdout=gigante))

    res = external_tool.run_external_tool(["x"], cwd=".", timeout=10, max_output_bytes=1000)

    assert res.ok is True
    assert len(res.stdout) < 2000, "stdout deve ser truncado por max_output_bytes"


# ---------------------------------------------------------------------
# which_tool — deteccao de disponibilidade (degradacao graciosa air-gapped)
# ---------------------------------------------------------------------

def test_dado_ferramenta_ausente_no_path_quando_which_entao_none(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda *_a, **_k: None)
    assert external_tool.which_tool("ferramenta_que_nao_existe_xyz") is None


def test_dado_ferramenta_no_path_quando_which_entao_devolve_o_caminho(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda nome, *a, **k: f"/usr/bin/{nome}")
    assert external_tool.which_tool("ilspycmd") == "/usr/bin/ilspycmd"


def test_dado_env_override_existente_quando_which_entao_prefere_o_override(monkeypatch, tmp_path):
    # Arrange — caminho explicito (ex.: ILSPYCMD_PATH) tem prioridade sobre o PATH.
    fake_exe = tmp_path / "ilspycmd.exe"
    fake_exe.write_bytes(b"MZ\x00\x00")
    # Mesmo que o PATH tenha outra coisa, o override valido vence.
    monkeypatch.setattr(shutil, "which", lambda *_a, **_k: "/outro/caminho")

    resolvido = external_tool.which_tool("ilspycmd", env_override=str(fake_exe))

    assert resolvido == str(fake_exe)


def test_dado_env_override_inexistente_quando_which_entao_cai_para_o_path(monkeypatch):
    # Arrange — override apontando para nada nao deve mascarar o PATH (falha aberta
    # seria pior: um override invalido nunca deve "fingir" que a ferramenta existe).
    monkeypatch.setattr(shutil, "which", lambda *_a, **_k: "/usr/bin/cfr")
    resolvido = external_tool.which_tool("cfr", env_override="/caminho/que/nao/existe")
    assert resolvido in ("/usr/bin/cfr", None)
