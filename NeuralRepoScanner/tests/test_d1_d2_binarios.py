"""
test_d1_d2_binarios.py - Testes do MODO BINÁRIO do LocalSurveyor (D-1, D-2).

Cobre a detecção de artefatos binários (.exe/.dll/.bin/...), a extração de
metadados sem crashar (tamanho, confirmação PE via header, strings notáveis)
e a garantia de que uma pasta SÓ com binários produz survey útil (não vazio).

Os testes funcionam SEM a dependência opcional 'pefile' (ambiente air-gapped):
nesse cenário, a versão PE permanece None e o tipo é confirmado pelo header.
"""
from __future__ import annotations

from pathlib import Path

from backend.local_surveyor import (
    _BINARY_EXTS,
    _extract_binary_metadata,
    _is_pe_header,
    survey_local_directory,
)


def _make_pe_file(base: Path, rel: str, extra: bytes = b"") -> Path:
    """Cria um binário PE falso (header MZ + offset e_lfanew → 'PE\\0\\0')."""
    fpath = base / rel
    fpath.parent.mkdir(parents=True, exist_ok=True)
    # Monta um header mínimo porém válido: 'MZ' + e_lfanew=0x40 em 0x3C.
    buf = bytearray(b"\x00" * 0x40)
    buf[0:2] = b"MZ"
    buf[0x3C:0x40] = (0x40).to_bytes(4, "little")
    buf[0x40:0x44] = b"PE\x00\x00"
    fpath.write_bytes(bytes(buf) + extra)
    return fpath


def _make_raw_binary(base: Path, rel: str, payload: bytes) -> Path:
    """Cria um binário arbitrário (sem header PE) com bytes crus."""
    fpath = base / rel
    fpath.parent.mkdir(parents=True, exist_ok=True)
    fpath.write_bytes(payload)
    return fpath


def _make_file_text(base: Path, rel: str, content: str = "") -> Path:
    """Cria um arquivo de texto comum (código-fonte) para testes de convivência."""
    fpath = base / rel
    fpath.parent.mkdir(parents=True, exist_ok=True)
    fpath.write_text(content, encoding="utf-8")
    return fpath


def test_extensoes_binarias_cobrem_pe_e_objetos():
    # D-1: o conjunto de extensões deve cobrir os formatos pedidos.
    for ext in (".exe", ".dll", ".so", ".bin", ".msi", ".pdb", ".jar", ".wasm"):
        assert ext in _BINARY_EXTS


def test_is_pe_header_reconhece_e_rejeita():
    # D-1: header MZ/PE bem-formado é reconhecido.
    head = bytearray(b"\x00" * 0x44)
    head[0:2] = b"MZ"
    head[0x3C:0x40] = (0x40).to_bytes(4, "little")
    head[0x40:0x44] = b"PE\x00\x00"
    assert _is_pe_header(bytes(head)) is True
    # Conteúdo de texto comum não é PE.
    assert _is_pe_header(b"hello world, not a binary at all") is False
    # Buffer curto não derruba a função.
    assert _is_pe_header(b"MZ") is False


def test_extract_metadata_dll_fake_sem_crashar(tmp_path):
    # D-1: .dll fake começando com 'MZ' é tratado sem exceção.
    dll = _make_pe_file(tmp_path, "fake_lib.dll")
    meta = _extract_binary_metadata(dll)
    assert meta["name"] == "fake_lib.dll"
    assert meta["extension"] == ".dll"
    assert meta["size"] > 0
    assert meta["is_pe"] is True  # confirmado pelo header (sem pefile).
    assert meta["version"] is None  # sem pefile, versão fica None (fallback).
    assert isinstance(meta["notable_strings"], list)


def test_extract_metadata_exe_extrai_strings_notaveis(tmp_path):
    # D-2: strings imprimíveis úteis (versão, URL, .dll) são extraídas.
    payload = (
        b"\x00\x01garbage\x00"
        b"ProductVersion 1.2.3.4 "
        b"https://example.com/update "
        b"depends on KERNEL32.dll here"
    )
    exe = _make_pe_file(tmp_path, "tool.exe", extra=payload)
    meta = _extract_binary_metadata(exe)
    joined = " ".join(meta["notable_strings"])
    assert "1.2.3.4" in joined
    assert "https://example.com/update" in joined
    assert any("KERNEL32.dll" in s for s in meta["notable_strings"])
    # D-2: respeita o limite máximo de strings notáveis.
    assert len(meta["notable_strings"]) <= 10


def test_extract_metadata_bin_cru_nao_pe(tmp_path):
    # D-1: .bin sem header PE não crasha e não é marcado como PE.
    raw = _make_raw_binary(tmp_path, "data.bin", b"\x00\xff\x10\x20rawbytes\x00")
    meta = _extract_binary_metadata(raw)
    assert meta["size"] == len(b"\x00\xff\x10\x20rawbytes\x00")
    assert meta["is_pe"] is False
    assert meta["version"] is None


def test_survey_detecta_binarios(tmp_path):
    # D-1: binários aparecem em binaries_detected com contagem correta.
    _make_pe_file(tmp_path, "app.exe")
    _make_pe_file(tmp_path, "core.dll")
    _make_raw_binary(tmp_path, "model.bin", b"\x00\x01\x02" * 100)

    result = survey_local_directory(str(tmp_path))

    assert result["binary_count"] == 3
    names = {b["name"] for b in result["binaries_detected"]}
    assert {"app.exe", "core.dll", "model.bin"} <= names
    # Todo metadado tem 'size' e 'path' relativo.
    for b in result["binaries_detected"]:
        assert "size" in b
        assert "path" in b


def test_survey_pasta_so_binarios_nao_vazio(tmp_path):
    # D-1: pasta SÓ com binários produz survey útil (não vazio).
    _make_pe_file(tmp_path, "installer.exe")
    _make_pe_file(tmp_path, "runtime.dll")
    _make_raw_binary(tmp_path, "weights.bin", b"\x00\x01" * 500)

    result = survey_local_directory(str(tmp_path))

    assert result["total_files"] == 3
    assert result["binary_count"] == 3
    assert len(result["binaries_detected"]) == 3
    # Conteúdo informativo presente: tamanho total > 0 (chave real do survey).
    assert result["total_size_bytes"] > 0


def test_survey_backward_compat_chaves_preservadas(tmp_path):
    # D-1: regressão — adicionar binários NÃO remove chaves pré-existentes
    # do survey, e o novo modo binário convive com elas.
    _make_raw_binary(tmp_path, "data.bin", b"rawbytes")
    _make_file_text(tmp_path, "main.py", "print(1)")

    result = survey_local_directory(str(tmp_path))

    # Chaves antigas continuam presentes (compat retroativa).
    for chave in ("code_files_by_lang", "assets", "configs", "loose_docs",
                  "project_type", "total_files"):
        assert chave in result
    # Código-fonte segue sendo classificado normalmente.
    assert result["code_files_by_lang"].get("python") == 1
    # E o binário aparece no novo inventário dedicado.
    assert any(b["name"] == "data.bin" for b in result["binaries_detected"])


def test_extract_metadata_sem_pefile_usa_fallback_header(tmp_path, monkeypatch):
    # D-1: mesmo SEM a lib opcional pefile, um PE válido é confirmado pelo
    # header (is_pe=True) e a versão fica None (fallback gracioso air-gapped).
    import backend.local_surveyor as ls
    monkeypatch.setattr(ls, "_HAS_PEFILE", False)
    exe = _make_pe_file(tmp_path, "nopefile.exe")
    meta = ls._extract_binary_metadata(exe)
    assert meta["is_pe"] is True
    assert meta["version"] is None
    assert meta["signed"] is None
