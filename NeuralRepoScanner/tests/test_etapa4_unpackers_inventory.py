"""Regressão ETAPA 4 (unpackers) — `binary_inventory` (Inventário de Binário).

unpackers-core#15: a nota de degradação era emitida quando
`not pefile_ok or _tem_pe_sem_metadados(bins)`, mas o TEXTO sempre culpava a lib
ausente ("`pefile` está indisponível neste ambiente (air-gapped)"). Com o pefile
INSTALADO, basta um PE sem recurso de versão (VERSIONINFO) — muitas DLLs/.pyd
reais não têm — para o relatório afirmar algo falso sobre o ambiente. Só se pode
alegar pefile indisponível quando ele de fato está; com ele presente, a nota diz
que o BINÁRIO não tem recurso de versão.
"""
from __future__ import annotations

import struct
from pathlib import Path

import pytest

import backend.local_surveyor as ls
from backend.local_surveyor import survey_local_directory
from backend.unpackers.binary_inventory import build_binary_inventory
from backend.unpackers.classifier import ProgramKind

_ALEGA_PEFILE_AUSENTE = "`pefile` está indisponível"


def _pe_sem_versioninfo() -> bytes:
    """PE32+ mínimo VÁLIDO para o pefile (0 seções, sem recurso de versão)."""
    dos = bytearray(0x40)
    dos[0:2] = b"MZ"
    struct.pack_into("<I", dos, 0x3C, 0x40)
    coff = struct.pack("<HHIIIHH", 0x8664, 0, 0, 0, 0, 0xF0, 0x0022)
    opt = bytearray(0xF0)
    struct.pack_into("<H", opt, 0, 0x20B)          # Magic PE32+
    struct.pack_into("<Q", opt, 24, 0x140000000)   # ImageBase
    struct.pack_into("<I", opt, 32, 0x1000)        # SectionAlignment
    struct.pack_into("<I", opt, 36, 0x200)         # FileAlignment
    struct.pack_into("<H", opt, 40, 6)             # MajorOperatingSystemVersion
    struct.pack_into("<H", opt, 48, 6)             # MajorSubsystemVersion
    struct.pack_into("<I", opt, 56, 0x1000)        # SizeOfImage
    struct.pack_into("<I", opt, 60, 0x200)         # SizeOfHeaders
    struct.pack_into("<H", opt, 68, 3)             # Subsystem (console)
    struct.pack_into("<I", opt, 108, 16)           # NumberOfRvaAndSizes
    corpo = bytes(dos) + b"PE\x00\x00" + coff + bytes(opt)
    return corpo + b"\x00" * (0x200 - len(corpo))


def _survey_pe(version, signed) -> dict:
    return {
        "root_path": "D:/apps/Motor",
        "project_type": "mixed",
        "binary_count": 1,
        "binaries_detected": [{
            "name": "engine.dll", "extension": ".dll", "path": "engine.dll",
            "size": 512, "size_human": "512B", "is_pe": True,
            "version": version, "signed": signed, "notable_strings": [],
        }],
        "configs": [],
        "assets": {},
    }


@pytest.mark.skipif(not ls._HAS_PEFILE, reason="pefile não instalado neste ambiente")
def test_pefile_instalado_e_pe_sem_versioninfo_nao_alega_pefile_indisponivel(tmp_path: Path):
    # Arrange — survey REAL de uma pasta com um PE válido sem recurso de versão.
    (tmp_path / "engine.dll").write_bytes(_pe_sem_versioninfo())
    survey = survey_local_directory(str(tmp_path))
    bins = survey["binaries_detected"]
    assert [(b["name"], b["is_pe"], b["version"]) for b in bins] == [("engine.dll", True, None)]

    # Act
    relatorio = build_binary_inventory(survey, ProgramKind.NATIVE)

    # Assert — não mente sobre o ambiente; explica que o BINÁRIO não tem versão.
    assert _ALEGA_PEFILE_AUSENTE not in relatorio
    assert "air-gapped" not in relatorio
    assert "recurso de versão" in relatorio


def test_pefile_disponivel_nota_fala_do_binario_e_nao_da_lib(monkeypatch):
    monkeypatch.setattr(ls, "_HAS_PEFILE", True)

    relatorio = build_binary_inventory(_survey_pe(None, False), ProgramKind.NATIVE)

    assert _ALEGA_PEFILE_AUSENTE not in relatorio
    assert "Degradação" not in relatorio
    assert "recurso de versão" in relatorio
    assert "VERSIONINFO" in relatorio


def test_pefile_ausente_continua_alegando_degradacao(monkeypatch):
    # Controle: sem a lib, a nota de degradação (texto original) permanece.
    monkeypatch.setattr(ls, "_HAS_PEFILE", False)

    relatorio = build_binary_inventory(_survey_pe(None, None), ProgramKind.NATIVE)

    assert "**Degradação:**" in relatorio
    assert _ALEGA_PEFILE_AUSENTE in relatorio


def test_pefile_disponivel_e_pe_com_versao_sem_nota_alguma(monkeypatch):
    monkeypatch.setattr(ls, "_HAS_PEFILE", True)

    relatorio = build_binary_inventory(_survey_pe("1.2.3.4", True), ProgramKind.NATIVE)

    assert "Degradação" not in relatorio
    assert "recurso de versão" not in relatorio
