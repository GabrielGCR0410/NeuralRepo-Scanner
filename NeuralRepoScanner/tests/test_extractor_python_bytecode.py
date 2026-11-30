"""Testes TDD — extrator in-house de Python congelado (.pyc -> estrutura + dis).

Recupera estrutura (funcoes/classes/docstrings/strings) e bytecode de `.pyc` em
PYTHON PURO (marshal + dis), SEM decompyle3 nem qualquer ferramenta externa.
Espelha o contrato dos descompiladores (is_available + extract -> DecompileResult).

>>> ESTADO: implementacao NAO existe ainda. `importorskip` mantem a suite verde
ate a codificacao (sob autorizacao). Quando
`backend/unpackers/extractors/python_bytecode.py` nascer, estes testes ativam.

Determinismo TOTAL: o `.pyc` e gerado em runtime (compile + marshal + header),
sem fixture externa e sem rede. SEGURANCA: um teste prova que o extrator NUNCA
EXECUTA o modulo (so disassembla estaticamente).
"""
from __future__ import annotations

import importlib.util
import marshal
import struct
from pathlib import Path

import pytest

extractor = pytest.importorskip(
    "backend.unpackers.extractors.python_bytecode",
    reason="extratores in-house ainda nao implementados (codificacao sob autorizacao)",
)


# Fonte com funcao + classe + docstring + EFEITO COLATERAL de import (sentinela):
# se o extrator EXECUTAR o modulo, o arquivo-sentinela e criado -> teste falha.
_SRC = '''\
"""Modulo de exemplo para o extrator."""
import os
def saudacao(nome):
    """Cumprimenta alguem pelo nome."""
    return "Ola, " + nome
class Pessoa:
    def __init__(self, nome):
        self.nome = nome
    def falar(self):
        return saudacao(self.nome)
# Efeito colateral de IMPORT: so dispara se o codigo for EXECUTADO.
open(os.environ["EXTRACTOR_SENTINELA"], "w").close()
'''


def _make_pyc(path: Path, src: str) -> None:
    """Gera um .pyc valido (header 16 bytes do 3.7+ + code object marshalado)."""
    code = compile(src, "<exemplo>", "exec")
    header = importlib.util.MAGIC_NUMBER + struct.pack("<III", 0, 0, 0)  # flags, mtime, size
    path.write_bytes(header + marshal.dumps(code))


def test_is_available_sempre_true_pure_python():
    # Pure-Python (marshal+dis): sem dependencia externa -> sempre disponivel.
    assert extractor.is_available() is True


def test_dado_pyc_quando_extrai_entao_recupera_estrutura_e_skeleton(tmp_path):
    # Arrange
    alvo = tmp_path / "frozen"
    alvo.mkdir()
    _make_pyc(alvo / "exemplo.pyc", _SRC)
    out = tmp_path / "out"

    # Act
    res = extractor.extract(alvo, out)

    # Assert — recuperou pelo menos 1 arquivo-esqueleto.
    assert res.ok is True
    assert res.files_recovered >= 1

    # O(s) .py emitido(s) contem a ESTRUTURA real recuperada.
    texto = "\n".join(p.read_text(encoding="utf-8", errors="ignore") for p in out.rglob("*.py"))
    assert "saudacao" in texto, "esperava o nome da funcao recuperado"
    assert "Pessoa" in texto, "esperava o nome da classe recuperado"
    assert "Cumprimenta alguem" in texto, "esperava a docstring real recuperada"


def test_dado_pyc_quando_extrai_entao_NAO_executa_o_modulo(tmp_path, monkeypatch):
    # Arrange — aponta o sentinela para um arquivo que NAO deve ser criado.
    sentinela = tmp_path / "NAO_DEVE_EXISTIR.flag"
    monkeypatch.setenv("EXTRACTOR_SENTINELA", str(sentinela))
    alvo = tmp_path / "frozen"
    alvo.mkdir()
    _make_pyc(alvo / "exemplo.pyc", _SRC)

    # Act
    extractor.extract(alvo, tmp_path / "out")

    # Assert — extracao e ESTATICA (marshal + dis), jamais exec/import do alvo.
    assert not sentinela.exists(), "o extrator EXECUTOU o modulo (falha de seguranca)!"


def test_dado_pyc_corrompido_quando_extrai_entao_falha_graciosa_sem_levantar(tmp_path):
    # Arrange — bytes que parecem .pyc mas o marshal nao decodifica.
    alvo = tmp_path / "frozen"
    alvo.mkdir()
    (alvo / "lixo.pyc").write_bytes(importlib.util.MAGIC_NUMBER + struct.pack("<III", 0, 0, 0) + b"\xff\xff\xff\xff lixo")

    # Act — NAO deve levantar.
    res = extractor.extract(alvo, tmp_path / "out")

    # Assert — sem fonte util -> ok=False (ou partial), nunca crash.
    assert res.ok is False


def test_dado_muitos_pyc_quando_max_files_limita_entao_respeita_o_teto(tmp_path):
    # Arrange — varios .pyc; o teto de arquivos emitidos e respeitado (anti-DoS).
    alvo = tmp_path / "frozen"
    alvo.mkdir()
    for i in range(5):
        _make_pyc(alvo / f"m{i}.pyc", f"def f{i}():\n    return {i}\n")
    out = tmp_path / "out"

    # Act
    res = extractor.extract(alvo, out, max_files=2)

    # Assert — nao emite mais que o teto.
    assert res.files_recovered <= 2
    assert len(list(out.rglob("*.py"))) <= 2
