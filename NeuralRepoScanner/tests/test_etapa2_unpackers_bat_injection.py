"""Regressão ETAPA 2 (unpackers) — unpackers-js-decomp#0 (CRÍTICO).

Command injection via nome de arquivo binário FORJADO quando a ferramenta
externa resolvida é um `.bat`/`.cmd` do Windows (o descompilador nativo de
produção é o Ghidra `analyzeHeadless.bat`).

Mecânica confirmada nesta máquina (Windows, Python 3.12): mesmo com
`shell=False` e `cmd` como LISTA, o Windows roda um `.bat` via `cmd.exe /c`, que
RE-PARSEIA a string de argumentos. `subprocess.list2cmdline` cita espaços/aspas
mas NÃO os metacaracteres do cmd (`& | < > ^ " %`), então um nome de arquivo
SEM espaço como `a&md,NR_INJ&.exe` chega sem aspas e o cmd.exe executa o texto
após `&`. Como o `native_decompiler` monta `-import <binário>` com o MAIOR
arquivo nativo do alvo (escolhido por `_find_binary`) e o scanner analisa
programas NÃO confiáveis, o atacante controla esse nome -> execução arbitrária.

Correção esperada (fecha a classe inteira):
  1. `native_decompiler`: NUNCA passa o caminho controlado pelo alvo a um `.bat`;
     COPIA a entrada para um nome SEGURO gerado por nós (sem metacaractere) antes
     de invocar o Ghidra. Nomes legítimos (com espaços/acentos/&) também passam a
     ser inofensivos.
  2. `run_external_tool` (choke point): quando o executável é `.bat`/`.cmd`,
     RECUSA (fail-secure, ok=False, sem executar) qualquer argumento com
     metacaractere de cmd.exe — backstop para qualquer outra ferramenta `.bat`.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

external_tool = pytest.importorskip(
    "backend.unpackers.decompilers.external_tool",
    reason="external_tool ausente",
)
native = pytest.importorskip(
    "backend.unpackers.decompilers.native_decompiler",
    reason="native_decompiler ausente",
)

_SO_WINDOWS = pytest.mark.skipif(
    os.name != "nt", reason="a injeção via .bat só ocorre no Windows (cmd.exe re-parseia)"
)

# Metacaractere de cmd.exe SEM espaço: list2cmdline não cita -> cmd.exe re-parseia.
_NOME_FORJADO = "a&md,NR_INJETADO&.exe"


def _escrever_bat_log(caminho: Path) -> Path:
    """Fake `analyzeHeadless.bat`: só registra os args recebidos (nunca roda Ghidra)."""
    caminho.write_text(
        "@echo off\r\n>> \"%~dp0argslog.txt\" echo ARGS: %*\r\n",
        encoding="ascii",
    )
    return caminho


# ---------------------------------------------------------------------
# run_external_tool — backstop de classe: .bat + metachar -> recusa (fail-secure)
# ---------------------------------------------------------------------

def test_run_external_tool_recusa_arg_com_metachar_para_bat(monkeypatch, tmp_path):
    # Arrange — ferramenta .bat + argumento com metacaractere do cmd.
    bat = tmp_path / "faketool.bat"
    bat.write_text("@echo off\r\n", encoding="ascii")
    chamou = {"run": False}

    def _sentinela(*a, **k):
        chamou["run"] = True
        raise AssertionError("subprocess.run NÃO deveria ser chamado (backstop)")

    monkeypatch.setattr(subprocess, "run", _sentinela)

    # Act — NÃO deve levantar; deve recusar antes de executar.
    res = external_tool.run_external_tool([str(bat), r"C:\alvo\a&calc.exe"], timeout=10)

    # Assert
    assert res.ok is False
    assert res.error, "deve registrar o motivo da recusa"
    assert chamou["run"] is False, "não pode nem chegar ao subprocess"


def test_run_external_tool_aceita_arg_benigno_para_exe(monkeypatch, tmp_path):
    # Arrange — ferramenta .exe (NÃO passa pelo cmd.exe): '&' é literal, sem risco.
    record = {}

    class _Done:
        returncode = 0
        stdout = ""
        stderr = ""

    def _fake(*a, **k):
        record["cmd"] = a[0]
        return _Done()

    monkeypatch.setattr(subprocess, "run", _fake)

    res = external_tool.run_external_tool(["ferramenta.exe", "a&b.dll"], timeout=10)

    assert res.ok is True
    assert "a&b.dll" in record["cmd"], "para .exe o token perigoso permanece literal"


@_SO_WINDOWS
def test_run_external_tool_bat_nome_legitimo_com_espaco_e_acento_funciona(tmp_path):
    # Arrange — nome LEGÍTIMO com espaços e acentos (sem metacaractere): deve rodar
    # o .bat normalmente (a correção não pode quebrar nomes válidos).
    bat = _escrever_bat_log(tmp_path / "faketool.bat")
    marcador = tmp_path / "rodou.txt"
    bat.write_text(
        "@echo off\r\n> \"%~dp0rodou.txt\" echo ok\r\n",
        encoding="ascii",
    )
    alvo = tmp_path / "Aplicação de Teste.exe"  # espaços + acento, sem metachar

    res = external_tool.run_external_tool([str(bat), str(alvo)], cwd=str(tmp_path), timeout=30)

    assert res.ok is True, "nome legítimo com espaço/acento não pode ser recusado"
    assert marcador.exists(), "o .bat deveria ter rodado com o argumento benigno"


# ---------------------------------------------------------------------
# native_decompiler — copia a entrada para um nome SEGURO (mecanismo, cross-OS)
# ---------------------------------------------------------------------

def test_native_decompile_passa_import_com_nome_seguro(monkeypatch, tmp_path):
    # Arrange — alvo com nome FORJADO como maior arquivo nativo.
    alvo = tmp_path / "AppNativo"
    alvo.mkdir()
    (alvo / _NOME_FORJADO).write_bytes(b"MZ\x00\x00" + b"x" * 200)  # maior -> _find_binary
    (alvo / "menor.dll").write_bytes(b"MZ\x00\x00")

    monkeypatch.setattr(native, "which_tool", lambda *a, **k: str(tmp_path / "analyzeHeadless.bat"))

    capt = {}

    def _fake_run(cmd, **kwargs):
        cmd_s = [str(x) for x in cmd]
        imp = cmd_s[cmd_s.index("-import") + 1]
        capt["import"] = imp
        capt["existe_no_call"] = os.path.isfile(imp)
        return external_tool.ToolResult(ok=True, returncode=0)

    monkeypatch.setattr(native, "run_external_tool", _fake_run)

    # Act
    native.decompile(alvo, tmp_path / "out", timeout=30)

    # Assert — o -import é um caminho CONTROLADO por nós, sem metacaractere.
    imp = capt["import"]
    base = os.path.basename(imp)
    assert base.startswith("nr_import"), f"import deveria ser nome seguro, veio {base!r}"
    assert not any(c in imp for c in '&|<>^"%'), f"import não pode ter metachar: {imp!r}"
    assert "NR_INJETADO" not in imp and "&" not in base
    assert capt["existe_no_call"] is True, "a cópia segura deve existir quando a ferramenta roda"


@_SO_WINDOWS
def test_native_decompile_nome_forjado_nao_injeta_comando_via_bat(monkeypatch):
    # Arrange — reprodução E2E: fake analyzeHeadless.bat REAL via GHIDRA_HEADLESS_PATH,
    # alvo cujo maior arquivo nativo tem metacaractere de injeção no nome.
    #
    # A injeção só dispara quando o ARGUMENTO inteiro (caminho absoluto) não tem
    # espaço — com espaço, list2cmdline cita e o cmd.exe não re-parseia. O tmp_path
    # do pytest fica sob "pytest-of-<user>" (que aqui contém espaço), então usamos
    # um diretório de trabalho SEM espaço (mkdtemp usa %TEMP% direto).
    base = Path(tempfile.mkdtemp(prefix="nrinj_"))
    if " " in str(base):
        shutil.rmtree(base, ignore_errors=True)
        pytest.skip("TEMP contém espaço: cmd.exe cita o arg e a injeção não reproduz")
    try:
        bat = _escrever_bat_log(base / "analyzeHeadless.bat")
        monkeypatch.setenv("GHIDRA_HEADLESS_PATH", str(bat))

        alvo = base / "AppNativo"
        alvo.mkdir()
        (alvo / _NOME_FORJADO).write_bytes(b"MZ\x00\x00" + b"x" * 200)

        out = base / "out"  # SEM espaço: só um -import de nome seguro evita a injeção

        # Act — roda o run_external_tool REAL (que invoca o .bat de verdade).
        native.decompile(alvo, out, timeout=60)

        # Assert — a injeção `md,NR_INJETADO` (rodaria em cwd=out) NÃO disparou.
        assert not (out / "NR_INJETADO").exists(), (
            "COMMAND INJECTION: o cmd.exe re-parseou o nome forjado e executou 'md NR_INJETADO'"
        )
        # E o .bat viu um -import com nome seguro (não truncado no '&').
        log = bat.parent / "argslog.txt"
        if log.exists():
            conteudo = log.read_text(encoding="ascii", errors="replace")
            assert "NR_INJETADO" not in conteudo
    finally:
        shutil.rmtree(base, ignore_errors=True)
