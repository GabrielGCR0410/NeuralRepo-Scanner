"""Testes TDD — inventario nativo aprofundado (PE/ELF: headers/imports/strings).

Para binario nativo (C/C++/Rust/Go) NAO ha metadados de alto nivel -> nao ha
skeleton source. O alvo in-house e um INVENTARIO aprofundado em Python puro:
deteccao de formato, seccoes, imports/exports, strings (ASCII/UTF-16), entropia.

>>> ESTADO: implementacao NAO existe; `importorskip` mantem a suite verde.

Determinismo: deteccao de formato e extracao de strings sobre blobs CRAFTADOS.
"""
from __future__ import annotations

import struct

import pytest

native = pytest.importorskip(
    "backend.unpackers.extractors.native_inventory",
    reason="extratores in-house ainda nao implementados (codificacao sob autorizacao)",
)


def _pe_minimo() -> bytes:
    """PE valido o suficiente p/ deteccao: MZ + e_lfanew(0x40) -> 'PE\\0\\0'."""
    buf = bytearray(b"MZ")
    buf += b"\x00" * (0x3C - len(buf))
    buf += struct.pack("<I", 0x40)          # e_lfanew aponta p/ 0x40
    buf += b"\x00" * (0x40 - len(buf))
    buf += b"PE\x00\x00"
    return bytes(buf)


def test_dado_pe_quando_detecta_formato_entao_pe():
    assert native.detect_format(_pe_minimo()) == "pe"


def test_dado_elf_quando_detecta_formato_entao_elf():
    assert native.detect_format(b"\x7fELF" + b"\x00" * 60) == "elf"


def test_dado_nao_binario_quando_detecta_formato_entao_none():
    assert native.detect_format(b"#!/bin/sh\necho ola\n") is None
    assert native.detect_format(b"") is None


def test_dado_strings_ascii_e_utf16_quando_extrai_entao_recupera():
    blob = (
        b"\x01\x02" + b"ConnectToServer" + b"\x00"
        + b"\x05" + "Configuração".encode("utf-16-le") + b"\x00\x00"
        + b"\x03ab"  # "ab" tem 2 chars < min_len -> ignorado
    )
    achadas = native.extract_strings(blob, min_len=4)
    assert any("ConnectToServer" in s for s in achadas)
    assert any("Configura" in s for s in achadas)  # UTF-16 decodificado
    assert all(len(s) >= 4 for s in achadas)


def test_dado_muitas_strings_quando_extrai_entao_bounded():
    # Anti-DoS: extract_strings nao pode explodir em binario gigante de lixo.
    blob = (b"PALAVRA\x00" * 100000)
    achadas = native.extract_strings(blob, min_len=4, max_count=500)
    assert len(achadas) <= 500
