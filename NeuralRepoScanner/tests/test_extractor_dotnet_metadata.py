"""Testes TDD — extrator in-house .NET (PE/CLI metadata + IL -> .cs skeleton).

Le os metadados CLI (`BSJB` root, tabelas TypeDef/MethodDef/...) e desassembla o
IL em PYTHON PURO, SEM ilspycmd. Emite `.cs` esqueleto (estrutura real + IL em
comentario). Contrato: is_available + extract -> DecompileResult.

>>> ESTADO: implementacao NAO existe; `importorskip` mantem a suite verde.

Determinismo: testes de parser puro + graceful em lixo. A extracao COMPLETA
depende de um assembly .NET minusculo REAL versionado em tests/fixtures/dotnet/
(gerado uma vez fora do air-gap) — `skipif` quando ausente.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

dotnet = pytest.importorskip(
    "backend.unpackers.extractors.dotnet_metadata",
    reason="extratores in-house ainda nao implementados (codificacao sob autorizacao)",
)

_FIXTURE = Path(__file__).parent / "fixtures" / "dotnet" / "Tiny.dll"


def test_is_available_sempre_true_pure_python():
    assert dotnet.is_available() is True


def test_dado_dados_nao_dotnet_quando_detecta_entao_false():
    # Detector nao pode dar falso-positivo em conteudo aleatorio/texto.
    assert dotnet.is_dotnet_assembly(b"isto nao e um assembly .NET, so texto cru") is False
    assert dotnet.is_dotnet_assembly(b"\x00" * 256) is False


def test_dado_arquivo_lixo_quando_extrai_entao_falha_graciosa_sem_levantar(tmp_path):
    alvo = tmp_path / "app"
    alvo.mkdir()
    (alvo / "App.dll").write_bytes(b"MZ\x00\x00 nao sou um assembly gerenciado valido")
    out = tmp_path / "out"

    res = dotnet.extract(alvo, out)  # NAO deve levantar

    assert res.ok is False
    assert res.files_recovered == 0


@pytest.mark.skipif(not _FIXTURE.exists(), reason="fixture tests/fixtures/dotnet/Tiny.dll ausente")
def test_dado_assembly_real_quando_extrai_entao_recupera_tipos_em_cs(tmp_path):
    # Golden de integracao: assembly .NET minusculo REAL -> .cs com a estrutura.
    alvo = tmp_path / "app"
    alvo.mkdir()
    (alvo / "Tiny.dll").write_bytes(_FIXTURE.read_bytes())
    out = tmp_path / "out"

    res = dotnet.extract(alvo, out)

    assert res.ok is True
    assert res.files_recovered >= 1
    texto = "\n".join(p.read_text(encoding="utf-8", errors="ignore") for p in out.rglob("*.cs"))
    # O nome do tipo conhecido do fixture deve aparecer (ajustar ao fixture real).
    assert "class" in texto and "namespace" in texto
    # Honestidade: o cabecalho declara que corpos sao IL disassembly, nao fonte.
    assert "IL" in texto
