"""Testes TDD — extrator in-house Java (.class/.jar -> .java skeleton).

Parseia o `.class` (magic 0xCAFEBABE, constant pool, fields, methods, atributo
Code) e desassembla o bytecode JVM em PYTHON PURO, SEM CFR. `.jar` = zip de
`.class` (extracao segura via archive_handler). Emite `.java` esqueleto.

>>> ESTADO: implementacao NAO existe; `importorskip` mantem a suite verde.

Determinismo: deteccao de magic + graceful em lixo. Extracao COMPLETA depende de
um `.class` REAL minusculo em tests/fixtures/java/ — `skipif` quando ausente.
"""
from __future__ import annotations

import struct
from pathlib import Path

import pytest

java = pytest.importorskip(
    "backend.unpackers.extractors.java_classfile",
    reason="extratores in-house ainda nao implementados (codificacao sob autorizacao)",
)

_FIXTURE = Path(__file__).parent / "fixtures" / "java" / "Tiny.class"

_CAFEBABE = b"\xca\xfe\xba\xbe"


def test_is_available_sempre_true_pure_python():
    assert java.is_available() is True


def test_dado_magic_cafebabe_quando_detecta_entao_true():
    # Um .class comeca SEMPRE com 0xCAFEBABE (+ minor/major version).
    blob = _CAFEBABE + struct.pack(">HH", 0, 52)  # major 52 = Java 8
    assert java.is_class_file(blob) is True


def test_dado_magic_errado_quando_detecta_entao_false():
    assert java.is_class_file(b"PK\x03\x04 zip, nao class") is False
    assert java.is_class_file(b"\x00\x00\x00\x00") is False


def test_dado_class_lixo_quando_extrai_entao_falha_graciosa_sem_levantar(tmp_path):
    # Magic certo, resto corrompido -> nao deve levantar.
    alvo = tmp_path / "app"
    alvo.mkdir()
    (alvo / "Quebrado.class").write_bytes(_CAFEBABE + b"\xff\xff lixo apos a magic")
    out = tmp_path / "out"

    res = java.extract(alvo, out)

    assert res.ok is False


@pytest.mark.skipif(not _FIXTURE.exists(), reason="fixture tests/fixtures/java/Tiny.class ausente")
def test_dado_class_real_quando_extrai_entao_recupera_estrutura_em_java(tmp_path):
    alvo = tmp_path / "app"
    alvo.mkdir()
    (alvo / "Tiny.class").write_bytes(_FIXTURE.read_bytes())
    out = tmp_path / "out"

    res = java.extract(alvo, out)

    assert res.ok is True
    assert res.files_recovered >= 1
    texto = "\n".join(p.read_text(encoding="utf-8", errors="ignore") for p in out.rglob("*.java"))
    assert "class" in texto
    # Honestidade: corpos sao bytecode disassembly, nao fonte Java original.
    assert "bytecode" in texto.lower()
