"""Testes TDD para `backend/unpackers/binary_inventory.py` (Sprint 3, Peça A).

`build_binary_inventory(survey, kind)` é uma função PURA: monta o Markdown
"Inventário de Binário" a partir do dict `survey` (de `survey_local_directory`)
e do `kind` (de `classify_program_kind`). SEM I/O, SEM rede, determinística.

Contrato coberto aqui:
  - Seções NOMEADAS específicas (asserta os títulos exatos, não "contém seções"
    genérico): "Tipo Detectado", "Binários", "Configs e Assets",
    "Desempacotamento".
  - Nota da v2 sobre desempacotamento .NET/Java/Python congelado.
  - Nota de degradação quando `pefile` está ausente (version/signed PE vazios).
  - Nota de que notable_strings vem do head de 64KB (não o arquivo inteiro).

Estilo: AAA, nomes comportamentais em PT-BR.
"""
from __future__ import annotations

import pytest

from backend.unpackers.binary_inventory import build_binary_inventory
from backend.unpackers.classifier import ProgramKind


# ---------------------------------------------------------------------
# Fixtures de survey sintético (dicts no shape de survey_local_directory)
# ---------------------------------------------------------------------

def _survey_native_com_pe() -> dict:
    """Survey de um app NATIVE com 2 binários PE (um com version/signed)."""
    return {
        "root_path": "D:/apps/MeuApp",
        "project_type": "mixed",
        "binary_count": 2,
        "binaries_detected": [
            {
                "name": "MeuApp.exe",
                "extension": ".exe",
                "path": "MeuApp.exe",
                "size": 1048576,
                "size_human": "1.0MB",
                "is_pe": True,
                "version": "1.2.3.4",
                "signed": True,
                "notable_strings": ["ProductVersion 1.2.3.4", "KERNEL32.dll"],
            },
            {
                "name": "helper.dll",
                "extension": ".dll",
                "path": "lib/helper.dll",
                "size": 51200,
                "size_human": "50.0KB",
                "is_pe": True,
                "version": None,
                "signed": None,
                "notable_strings": [],
            },
        ],
        "configs": [
            {"path": "config.ini", "type": "ini"},
            {"path": "appsettings.json", "type": "json"},
        ],
        "assets": {
            "images": ["icon.png", "banner.jpg"],
            "icons": ["favicon.ico"],
            "videos": [],
            "audios": [],
            "fonts": [],
        },
        "code_files_by_lang": {},
    }


# ---------------------------------------------------------------------
# Seções nomeadas + nota da v2
# ---------------------------------------------------------------------

def test_dado_survey_native_quando_inventaria_entao_relatorio_contem_secoes_nomeadas_e_nota_v2():
    # Arrange — survey de app nativo com binários, configs e assets
    survey = _survey_native_com_pe()

    # Act
    relatorio = build_binary_inventory(survey, ProgramKind.NATIVE)

    # Assert — é uma string Markdown não-vazia
    assert isinstance(relatorio, str)
    assert relatorio.strip()

    # Assert — TÍTULOS DE SEÇÃO ESPECÍFICOS (não checagem genérica de "seções")
    assert "Tipo Detectado" in relatorio
    assert "Binários" in relatorio
    assert "Configs e Assets" in relatorio
    assert "Desempacotamento" in relatorio

    # Assert — (1) Tipo Detectado expõe o kind
    assert "native" in relatorio.lower()

    # Assert — (2) Binários: cada binário aparece com seus metadados
    assert "MeuApp.exe" in relatorio
    assert "helper.dll" in relatorio
    assert "1.2.3.4" in relatorio  # version quando presente
    assert "KERNEL32.dll" in relatorio  # notable_strings quando presente

    # Assert — (3) Configs e Assets vêm do survey
    assert "config.ini" in relatorio
    assert "icon.png" in relatorio or "favicon.ico" in relatorio

    # Assert — (4) Desempacotamento traz a NOTA da v2
    assert "v2" in relatorio.lower()
    # menciona os runtimes gerenciados adiados para a v2
    relatorio_lower = relatorio.lower()
    assert ".net" in relatorio_lower
    assert "java" in relatorio_lower
    assert "python" in relatorio_lower

    # Assert — NOTA: notable_strings vem do head de 64KB (não o arquivo inteiro)
    assert "64" in relatorio  # "64KB" / "64 KB"


# ---------------------------------------------------------------------
# Nota de degradação quando pefile está ausente
# ---------------------------------------------------------------------

def test_dado_pefile_ausente_quando_inventaria_entao_relatorio_marca_degradacao(
    monkeypatch: pytest.MonkeyPatch,
):
    # Arrange — força _HAS_PEFILE=False no surveyor: version/signed PE ficam vazios
    import backend.local_surveyor as ls
    monkeypatch.setattr(ls, "_HAS_PEFILE", False)

    # Survey onde os binários PE NÃO têm version/signed (degradação air-gapped)
    survey = {
        "root_path": "D:/apps/SemPefile",
        "project_type": "mixed",
        "binary_count": 1,
        "binaries_detected": [
            {
                "name": "tool.exe",
                "extension": ".exe",
                "path": "tool.exe",
                "size": 2048,
                "size_human": "2.0KB",
                "is_pe": True,
                "version": None,   # sem pefile -> None
                "signed": None,    # sem pefile -> None
                "notable_strings": [],
            },
        ],
        "configs": [],
        "assets": {"images": [], "icons": [], "videos": [], "audios": [], "fonts": []},
        "code_files_by_lang": {},
    }

    # Act
    relatorio = build_binary_inventory(survey, ProgramKind.NATIVE)

    # Assert — o relatório SINALIZA a degradação (pefile ausente)
    assert "pefile" in relatorio.lower()
    # Deve deixar claro que version/signed ficam vazios sem a lib
    relatorio_lower = relatorio.lower()
    assert "degrada" in relatorio_lower or "indisponível" in relatorio_lower or "indisponivel" in relatorio_lower
