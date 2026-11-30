"""Regressão ETAPA 3 (unpackers) — unpackers-js-decomp#3 (`_ensure_pyc_header`).

O CArchive do PyInstaller guarda o code object SEM o cabeçalho `.pyc`; o
extrator reanexava um cabeçalho com magic ZERADA (`00000000`) e descartava o
`pyvers` que o próprio `_find_cookie` lia do cookie. decompyle3/xdis escolhem o
desassemblador pela magic -> magic desconhecida -> falha em TODO módulo extraído
(stage-2 recupera 0 mesmo nas versões suportadas). O proxy verificável aqui é o
`_classify_pyc` do próprio CPython, que rejeita a magic zerada.

Correção: `_find_cookie` devolve o `pyvers`; o cabeçalho usa a magic da versão
congelada (tabela por versão + a do interpretador atual) e o TAMANHO de cabeçalho
da época (16 bytes >= 3.7, 12 bytes 3.3-3.6, 8 bytes antes). Versão desconhecida
mantém o placeholder anterior.
"""
from __future__ import annotations

import importlib._bootstrap_external as bootstrap_external
import importlib.util
import marshal
import struct
import sys
from pathlib import Path

import pytest

from backend.unpackers.decompilers import python_decompiler as python_dec
from backend.unpackers.decompilers.external_tool import ToolResult


def _exe_pyinstaller(payload: bytes, nome: str, pyvers: int) -> bytes:
    """CArchive mínimo `[data][toc][cookie sem pylib]` com UMA entrada 'm'."""
    nome_b = nome.encode("utf-8")
    entrada = struct.pack("!IIIIBc", 18 + len(nome_b), 0, len(payload), len(payload), 0, b"m") + nome_b
    length_pkg = len(payload) + len(entrada) + python_dec._COOKIE_SIZE_NOLIB
    cookie = struct.pack("!8sIIii", python_dec._PYINST_MAGIC, length_pkg, len(payload), len(entrada), pyvers)
    return payload + entrada + cookie


def _corpo_code_object() -> bytes:
    code = compile('"""Modulo."""\ndef f(a):\n    return a + 1\n', "main", "exec")
    corpo = marshal.dumps(code)
    assert corpo[:1] in (b"c", b"\xe3")
    return corpo


def _extrair(tmp_path: Path, pyvers: int) -> bytes:
    app = tmp_path / "Meu App [x64]"
    app.mkdir()
    (app / "App.exe").write_bytes(_exe_pyinstaller(_corpo_code_object(), "main", pyvers))
    escritos = python_dec._extract_all_pyinstaller(
        app, tmp_path / "stg",
        max_files=python_dec._MAX_FILES, max_total_bytes=python_dec._MAX_TOTAL_BYTES,
    )
    assert len(escritos) == 1
    return escritos[0].read_bytes()


def _magic(numero: int) -> bytes:
    return numero.to_bytes(2, "little") + b"\r\n"


_HOST = sys.version_info[0] * 100 + sys.version_info[1]


def test_pyc_da_versao_do_interpretador_e_aceito_pelo_proprio_cpython(tmp_path: Path):
    dados = _extrair(tmp_path, _HOST)

    assert dados[:4] == importlib.util.MAGIC_NUMBER
    # Proxy do "magic -> versão" do xdis: o classificador do CPython aceita.
    bootstrap_external._classify_pyc(dados, "main", {})
    assert dados[16:] == _corpo_code_object()


@pytest.mark.parametrize("pyvers,magic,tam_cabecalho", [
    (308, 3413, 16),   # PyInstaller >= 4: major*100+minor
    (309, 3425, 16),
    (310, 3439, 16),
    (37, 3394, 16),    # PyInstaller antigo: major*10+minor
    (36, 3379, 12),    # 3.3-3.6: sem o campo de flags
    (27, 62211, 8),    # 2.7: magic + mtime
], ids=["py3.8", "py3.9", "py3.10", "py3.7_antigo", "py3.6", "py2.7"])
def test_cabecalho_usa_magic_e_tamanho_da_versao_congelada(
    tmp_path: Path, pyvers: int, magic: int, tam_cabecalho: int,
):
    dados = _extrair(tmp_path, pyvers)

    assert dados[:4] == _magic(magic)
    assert dados[4:tam_cabecalho] == b"\x00" * (tam_cabecalho - 4)
    assert dados[tam_cabecalho:] == _corpo_code_object()


def test_versao_desconhecida_mantem_placeholder_sem_quebrar(tmp_path: Path):
    dados = _extrair(tmp_path, 399)

    assert dados[:16] == b"\x00" * 16
    assert dados[16:] == _corpo_code_object()


def test_stage2_recebe_pyc_identificavel(monkeypatch, tmp_path: Path):
    # decompyle3 é um stand-in: confere que o .pyc entregue tem a magic do host.
    app = tmp_path / "app"
    app.mkdir()
    (app / "App.exe").write_bytes(_exe_pyinstaller(_corpo_code_object(), "main", _HOST))
    monkeypatch.setattr(python_dec, "is_available", lambda: True)
    vistos: list[bytes] = []

    def _fake_decompyle3(cmd, **kwargs):
        dados = Path(cmd[-1]).read_bytes()
        vistos.append(dados[:4])
        bootstrap_external._classify_pyc(dados, "main", {})  # levanta se magic ruim
        return ToolResult(ok=True, stdout="def f(a):\n    return a + 1\n", returncode=0)

    monkeypatch.setattr(python_dec, "run_external_tool", _fake_decompyle3)

    res = python_dec.decompile(app, tmp_path / "out", timeout=5)

    assert vistos == [importlib.util.MAGIC_NUMBER]
    assert res.ok is True and res.files_recovered == 1
