"""Testes de regressao do extrator PyInstaller + do seam de caps do router (v2).

NASCEU da Regra 31 Fase 3 (revisao integrada): o router chamava
`python_decompiler.decompile(..., max_files=None, max_total_bytes=None)`, mas o
extrator CONSOME esses caps em aritmetica (`budget >= max_files`) — `None`
estourava `TypeError`, engolido pelo fail-secure, devolvendo 0 arquivos. Resultado:
descompilacao de Python congelado MORTA para todo PyInstaller real. Estes testes:

  1. exercitam o extrator REAL sobre um CArchive PyInstaller sintetico (debito de
     cobertura da S4 — o extrator so tinha sido sondado ao vivo pelo validador);
  2. travam a tolerancia a caps None (defesa-em-profundidade do python_decompiler);
  3. travam o seam: o router NAO passa caps None (deixa o default seguro valer);
  4. travam o cap de zip-bomb incremental (B9).

Determinismo total: nenhuma ferramenta externa (ilspycmd/CFR/decompyle3) e exigida —
o extrator e puro struct/zlib; a stage-2 (decompyle3) e irrelevante para estes
asserts (testamos a EXTRACAO e o roteamento). Estilo AAA, PT-BR.
"""
from __future__ import annotations

import struct
import zlib
from unittest.mock import MagicMock

from backend.unpackers.decompilers import external_tool
from backend.unpackers.decompilers import python_decompiler as python_dec


# ---------------------------------------------------------------------
# Fixture: CArchive PyInstaller sintetico minimo ([data][toc][cookie])
# ---------------------------------------------------------------------

def _build_pyinstaller_exe(payload: bytes, name: str, *, compressed: bool) -> bytes:
    """Monta um `.exe` PyInstaller minimo com UMA entrada de codigo ('m').

    Layout (archive_start = 0): `[data][toc][cookie_nolib(24)]`. Espelha
    exatamente o que `_find_cookie`/`_parse_toc`/`_extract_one_pyinstaller` leem.
    """
    name_b = name.encode("utf-8")
    if compressed:
        data = zlib.compress(payload)
        comp_flag = 1
    else:
        data = payload
        comp_flag = 0
    comp_size = len(data)
    uncomp_size = len(payload)

    # TOC: entry_len(!I) + data_pos(!I) + comp_size(!I) + uncomp_size(!I) +
    # comp_flag(!B) + typecode(!c) + name. data_pos=0 (dados no inicio do archive).
    entry = struct.pack(
        "!IIIIBc", 18 + len(name_b), 0, comp_size, uncomp_size, comp_flag, b"m"
    ) + name_b
    toc = entry
    toc_off = comp_size              # TOC vem logo apos os dados
    toc_len = len(toc)

    # length_pkg = bytes de archive_start(0) ate o fim do cookie = file_size.
    length_pkg = comp_size + toc_len + python_dec._COOKIE_SIZE_NOLIB
    cookie = struct.pack(
        "!8sIIii", python_dec._PYINST_MAGIC, length_pkg, toc_off, toc_len, 311
    )
    return data + toc + cookie


def _make_frozen_app(tmp_path, *, payload: bytes = b"c\x00marshal-falso", compressed=False):
    app = tmp_path / "app"
    app.mkdir()
    (app / "App.exe").write_bytes(_build_pyinstaller_exe(payload, "main", compressed=compressed))
    return app


def _fake_orch(tmp_path) -> MagicMock:
    orch = MagicMock()
    orch.workspace_dir = tmp_path / "ws"
    orch.sdd_base = tmp_path / "sdd"
    orch.workspace_dir.mkdir(parents=True, exist_ok=True)
    orch.sdd_base.mkdir(parents=True, exist_ok=True)
    orch.execute_full_pipeline = MagicMock(return_value={"status": "Sucesso", "blueprint_ok": True})
    return orch


# ---------------------------------------------------------------------
# 1. Extrator REAL sobre CArchive sintetico (debito de cobertura S4)
# ---------------------------------------------------------------------

def test_extrator_recupera_pyc_de_carchive_sintetico(tmp_path):
    app = _make_frozen_app(tmp_path, payload=b"c\x00\x00\x00bytecode")
    staging = tmp_path / "stg"

    written = python_dec._extract_all_pyinstaller(
        app, staging,
        max_files=python_dec._MAX_FILES,
        max_total_bytes=python_dec._MAX_TOTAL_BYTES,
    )

    assert len(written) == 1
    assert written[0].name == "main.pyc"
    assert written[0].read_bytes()  # algo foi gravado (com cabecalho .pyc reanexado)


def test_extrator_recupera_entrada_comprimida(tmp_path):
    # comp_flag=1 exercita _inflate_capped no caminho de extracao.
    app = _make_frozen_app(tmp_path, payload=b"c" + b"X" * 500, compressed=True)
    staging = tmp_path / "stg"

    written = python_dec._extract_all_pyinstaller(
        app, staging, max_files=python_dec._MAX_FILES, max_total_bytes=python_dec._MAX_TOTAL_BYTES,
    )

    assert len(written) == 1
    assert written[0].name == "main.pyc"


# ---------------------------------------------------------------------
# 2. Tolerancia a caps None (defesa-em-profundidade — o bug da Fase 3)
# ---------------------------------------------------------------------

def test_decompile_tolera_caps_none_e_extrai_mesmo_assim(monkeypatch, tmp_path):
    # is_available True p/ passar do guard; a stage-2 (decompyle3) pode faltar,
    # mas a EXTRACAO (stage-1) DEVE rodar mesmo com max_files/max_total_bytes None.
    monkeypatch.setattr(python_dec, "is_available", lambda: True)
    app = _make_frozen_app(tmp_path, payload=b"c\x00abc")
    out = tmp_path / "out"

    res = python_dec.decompile(app, out, timeout=30, max_files=None, max_total_bytes=None)

    # ANTES do fix: TypeError engolido -> error "extracao PyInstaller falhou" e 0 staging.
    assert "extracao PyInstaller falhou" not in (res.error or "")
    assert (out / "_pyc" / "main.pyc").is_file()  # stage-1 extraiu apesar do None


# ---------------------------------------------------------------------
# 3. Seam do router: NAO passar caps None (deixa o default seguro valer)
# ---------------------------------------------------------------------

def test_router_nao_passa_caps_none_para_o_descompilador(monkeypatch, tmp_path):
    from backend.unpackers.router import DECOMPILE_TIMEOUT_S, route_local_target

    capturado: dict = {}
    out = tmp_path / "ws" / "decomp_src"
    out.mkdir(parents=True)
    (out / "m.py").write_text("x = 1\n", encoding="utf-8")

    def _spy(target, out_dir, **kwargs):
        capturado.update(kwargs)
        return external_tool.DecompileResult(
            ok=True, out_dir=out, files_recovered=1, tool="decompyle3",
            tool_version="", partial=False, error="",
        )

    monkeypatch.setattr(python_dec, "is_available", lambda: True)
    monkeypatch.setattr(python_dec, "decompile", _spy)

    frozen = tmp_path / "frozen"
    frozen.mkdir()
    (frozen / "App.exe").write_bytes(b"MZ\x00\x00")
    (frozen / "base_library.zip").write_bytes(b"PK\x03\x04")
    (frozen / "python311.dll").write_bytes(b"MZ\x00\x00")
    (frozen / "select.pyd").write_bytes(b"MZ\x00\x00")
    survey = {
        "project_type": "", "total_files": 4, "binary_count": 3,
        "binaries_detected": [{"name": "App.exe", "path": "App.exe"}],
        "configs": [], "assets": {}, "code_files_by_lang": {},
    }

    route_local_target(str(frozen), survey, _fake_orch(tmp_path), "completo")

    # O router deve OMITIR os caps (None desligaria o cap B9 + estoura o extrator).
    assert "max_files" not in capturado, "router nao deve passar max_files=None"
    assert "max_total_bytes" not in capturado, "router nao deve passar max_total_bytes=None"
    assert capturado.get("timeout") == DECOMPILE_TIMEOUT_S


# ---------------------------------------------------------------------
# 4. Cap de zip-bomb incremental (B9)
# ---------------------------------------------------------------------

def test_inflate_capped_aborta_bomba_e_aceita_normal():
    bomba = zlib.compress(b"\x00" * (4 * 1024 * 1024))  # 4 MB descomprimido
    assert python_dec._inflate_capped(bomba, max_bytes=1024) is None  # aborta no cap

    normal = zlib.compress(b"conteudo pequeno")
    assert python_dec._inflate_capped(normal, max_bytes=1024) == b"conteudo pequeno"

    assert python_dec._inflate_capped(b"isto-nao-e-zlib", max_bytes=1024) is None  # invalido
