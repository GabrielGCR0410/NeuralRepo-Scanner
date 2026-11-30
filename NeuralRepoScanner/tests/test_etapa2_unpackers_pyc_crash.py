"""Regressão ETAPA 2 (unpackers) — unpackers-core#0 (HIGH).

`marshal.loads` sobre um `.pyc` NÃO confiável pode SEGFAULTAR (access violation
0xC0000005). Um segfault NÃO é capturável por try/except -> derrubaria o processo
INTEIRO do servidor (uvicorn + todas as tasks) durante um scan_local de um
programa classificado PYTHON_FROZEN cujo .pyc é corrompido/forjado.

Prova do bug (código pré-correção), obtida em subprocess p/ não matar o pytest:
`python_bytecode.extract()` no `.pyc` hostil abaixo -> rc=0xC0000005 (a linha
"SOBREVIVEU" nunca imprime).

Correção: o parse (`marshal.loads` + `dis`) roda num SUBPROCESS descartável
(`pyc_skeleton_worker` via `run_external_tool`). Um crash mata só o worker; o
extrator conta 1 falha e o servidor sobrevive.

O `.pyc` fixture foi obtido fuzzando um módulo 3.12 real nesta máquina (Python
3.12.10) e é reproduzível de forma determinística (marshal.loads(raw[16:]) ->
0xC0000005). Se um dia deixar de crashar (outro patch de CPython), os testes E2E
ainda passam: a correção só precisa que `extract()` sobreviva e conte a falha.
"""
from __future__ import annotations

import base64
import importlib.util
import marshal
import struct
import sys
from pathlib import Path

import pytest

python_bytecode = pytest.importorskip(
    "backend.unpackers.extractors.python_bytecode",
    reason="python_bytecode ausente",
)
from backend.unpackers.decompilers.external_tool import ToolResult, run_external_tool


# .pyc 3.12 cujo marshal.loads(raw[16:]) SEGFAULTA (0xC0000005) — fixture real.
_CRASH_PYC_B64 = (
    "yw0NCgAAAAAAAAAAAAAAAOMAAAAAAAAAAAAAAAAEAAAAAAAAAPMeAAAAlwBkAIQAWgACAEcAZAGE"
    "AGQCqwIAAAAAAABaAXkDKQRjAQAAAAAAAAAAAAAABAAAAAMAAADzSAAAAJcAfABkAXoAAAD+AXQB"
    "AAAAAAAAAAB8AasBAAAAAAAARACPAmMCZwBjAl0EAAB9AnwCkQKMBgQAYwJ9AlMAYwIBAGMCfQJ3"
    "ACkCTukBAAAAKQHaBXJhbmdlKQPaAXjaAXnaAWlzAwAAACAgIPoDPG0+2gFmcgkAAAABAAAAcycA"
    "AACAANgICYhBiQWAQdwXHJhRlHjTCyCReJAhikGQeNELINAEIPnSCyBzBAAAAJMJHwRjAAAAAAAA"
    "AAAAAAAAAQAAAAAAAADzEgAAAJcAZQBaAWQAWgJkAYQAWgN5AikD2gFDYwEAAAAAAAAAAAAAAAAA"
    "AAADAAAA8wQAAACXAHkBKQJO6SoAAACpACkB2gRzZWxmcwEAAAAgcggAAADaAW16A0MubQYAAABz"
    "BQAAAIAA2A8R8wAAAABOKQTaCF9fbmFtZV9f2gpfX21vZHVsZV9f2gxfX3F1YWxuYW1lX19yEAAA"
    "AHIOAAAAchEAAAByCAAAAHILAAAAcgsAAAAFAAAAcwcAAACEAPMCAQUSchEAAAByCwAAAE4pAnIJ"
    "AAAAcgsAAAByDgAAAHIRAAAAcggAAADaCDxtb2R1bGU+chUAAAABAAAAcxQAAADwAwEBAfICAgEh"
    "9wgCARLyAAIBEnIRAAAA"
)


def _crash_pyc_bytes() -> bytes:
    return base64.b64decode(_CRASH_PYC_B64)


def _make_valid_pyc(path: Path, src: str) -> None:
    """.pyc válido (header 16 bytes 3.7+ + code object marshalado)."""
    code = compile(src, "<exemplo>", "exec")
    header = importlib.util.MAGIC_NUMBER + struct.pack("<III", 0, 0, 0)
    path.write_bytes(header + marshal.dumps(code))


# ---------------------------------------------------------------------
# Mecanismo — run_external_tool CONTÉM um crash duro (0xC0000005) do filho
# ---------------------------------------------------------------------

def test_run_external_tool_contem_crash_duro_do_filho():
    # Um filho que faz access violation (ler o endereço 0) NÃO pode derrubar o pai:
    # é a garantia em que o extrator isolado se apoia.
    res = run_external_tool(
        [sys.executable, "-c", "import ctypes; ctypes.string_at(0)"], timeout=30
    )
    assert res.ok is False, "crash do filho deve virar ok=False, não derrubar o pai"
    # Chegar aqui já prova a sobrevivência do processo de teste.


# ---------------------------------------------------------------------
# Roteamento — o parse de cada .pyc vai para um SUBPROCESS (worker isolado)
# ---------------------------------------------------------------------

def test_extract_delega_parse_a_subprocess_isolado(tmp_path, monkeypatch):
    alvo = tmp_path / "frozen"
    alvo.mkdir()
    _make_valid_pyc(alvo / "m.pyc", "def f(x):\n    return x\n")
    out = tmp_path / "out"

    capturado = {}

    def _fake_run(cmd, **kwargs):
        cmd_s = [str(x) for x in cmd]
        capturado["cmd"] = cmd_s
        # Emula o worker: escreve o esqueleto no destino (cmd[3]).
        Path(cmd_s[3]).parent.mkdir(parents=True, exist_ok=True)
        Path(cmd_s[3]).write_text("# esqueleto\n", encoding="utf-8")
        return ToolResult(ok=True, returncode=0)

    monkeypatch.setattr(python_bytecode, "run_external_tool", _fake_run)

    res = python_bytecode.extract(alvo, out)

    cmd = capturado["cmd"]
    assert cmd[0] == sys.executable, "parse deve rodar num interpretador FILHO"
    assert cmd[1].endswith("pyc_skeleton_worker.py"), "deve invocar o worker isolado"
    assert cmd[1] == str(python_bytecode._WORKER_PATH)
    assert cmd[2].endswith("m.pyc")   # entrada .pyc
    assert cmd[3].endswith(".py")     # saída esqueleto
    assert res.files_recovered == 1


# ---------------------------------------------------------------------
# E2E — um .pyc que faz marshal segfaultar NÃO derruba o processo
# ---------------------------------------------------------------------

def test_extract_pyc_que_segfalta_nao_derruba_o_processo(tmp_path):
    alvo = tmp_path / "frozen"
    alvo.mkdir()
    (alvo / "crash.pyc").write_bytes(_crash_pyc_bytes())
    out = tmp_path / "out"

    # Act — o worker isolado crasha (0xC0000005); extract NÃO deve levantar nem
    # derrubar este processo de teste.
    res = python_bytecode.extract(alvo, out)

    # Assert — chegar aqui já prova a sobrevivência; sem fonte útil -> ok=False.
    assert res.ok is False
    assert res.files_recovered == 0


def test_extract_pula_o_pyc_hostil_e_mantem_o_valido(tmp_path):
    # keep-bad-out, keep-good: cada .pyc é um subprocess próprio, então o crash de
    # um não impede a recuperação do outro.
    alvo = tmp_path / "frozen"
    alvo.mkdir()
    (alvo / "crash.pyc").write_bytes(_crash_pyc_bytes())
    _make_valid_pyc(alvo / "bom.pyc", "def saudacao(nome):\n    return 'Ola ' + nome\n")
    out = tmp_path / "out"

    res = python_bytecode.extract(alvo, out)

    # O válido foi recuperado; o hostil virou falha (partial), sem crash do processo.
    assert res.files_recovered >= 1
    texto = "\n".join(p.read_text(encoding="utf-8", errors="ignore") for p in out.rglob("*.py"))
    assert "saudacao" in texto, "o .pyc válido deve ter sido recuperado apesar do hostil"
