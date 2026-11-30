"""Regressão ETAPA 3 (unpackers) — extrator in-house `python_bytecode`.

unpackers-core#4: os esqueletos `.py` NUNCA eram Python válido (docstring do
módulo e defs aninhadas indentadas sob um comentário na coluna 0, defs com corpo
só de comentários, nomes como `<lambda>`/`<genexpr>`), então o `code_graph`
(ast.parse) descartava TODOS — 0 funções/classes no grafo, contrariando a
docstring ("entram no code_graph"). E um `.pyc` em `__pycache__` mantinha esse
componente no caminho de saída, que o survey e o code_graph ignoram.
"""
from __future__ import annotations

import ast
import importlib.util
import marshal
import struct
from pathlib import Path

from backend.code_graph import build_graph
from backend.local_surveyor import survey_local_directory
from backend.unpackers.extractors import python_bytecode

_FONTE = '''"""Docstring do modulo com "aspas" e barra \\\\ no fim \\\\"""
import os

TOKEN_PUBLICO = "valor-de-constante"


def soma(a, b, *resto, chave=1, **extras):
    """Soma com "aspas triplas" \\"\\"\\" e escape \\\\N{inexistente}."""
    return a + b + sum(resto)


def sem_doc(x):
    def interna(y):
        return [v * 2 for v in y]
    f = lambda z: z + 1
    return sum(i for i in range(x)), interna, f


class Servico(object):
    """Classe de servico."""

    def __init__(self, nome):
        self.nome = nome

    def processar(self, itens):
        """Processa itens."""
        return [self.nome + str(i) for i in itens]

    class Interna:
        def m(self):
            return 1


class Vazia:
    pass
'''


def _gravar_pyc(caminho: Path, fonte: str = _FONTE, nome: str = "modulo") -> None:
    code = compile(fonte, nome, "exec")
    caminho.parent.mkdir(parents=True, exist_ok=True)
    caminho.write_bytes(importlib.util.MAGIC_NUMBER + struct.pack("<III", 0, 0, 0) + marshal.dumps(code))


# ---------------------------------------------------------------------
# unpackers-core#4 — esqueleto é Python válido e alimenta o code_graph
# ---------------------------------------------------------------------

def test_esqueletos_sao_python_valido_e_entram_no_code_graph(tmp_path: Path):
    alvo = tmp_path / "Programa Congelado [x64]"
    _gravar_pyc(alvo / "lib" / "pkg" / "app.pyc")
    _gravar_pyc(alvo / "lib" / "pkg" / "__pycache__" / "util.cpython-312.pyc")
    out = tmp_path / "skel"

    res = python_bytecode.extract(alvo, out)

    assert res.ok and res.files_recovered == 2
    emitidos = sorted(p.relative_to(out).as_posix() for p in out.rglob("*.py"))
    # Sem o componente __pycache__ nem a tag .cpython-312 no caminho de saída.
    assert emitidos == ["lib/pkg/app.py", "lib/pkg/util.py"]
    for rel in emitidos:
        texto = (out / rel).read_text(encoding="utf-8")
        ast.parse(texto, filename=rel)  # levanta SyntaxError se inválido

    grafo = build_graph(out)
    ids = {n.id for n in grafo.nodes}
    assert grafo.arquivos_analisados == 2
    for rel in emitidos:
        assert f"function:{rel}:soma" in ids
        assert f"function:{rel}:sem_doc" in ids
        assert f"class:{rel}:Servico" in ids
        assert f"method:{rel}:Servico.processar" in ids
        assert f"method:{rel}:Servico.__init__" in ids
    docs = {n.id: n.docstring for n in grafo.nodes}
    assert docs["class:lib/pkg/app.py:Servico"] == "Classe de servico."
    assert docs["method:lib/pkg/app.py:Servico.processar"] == "Processa itens."

    # O survey enxerga os dois esqueletos (nenhum sob __pycache__).
    survey = survey_local_directory(out)
    assert survey["code_files_by_lang"].get("python") == 2


def test_assinatura_usa_nomes_reais_de_varargs_e_kwargs(tmp_path: Path):
    alvo = tmp_path / "app"
    _gravar_pyc(alvo / "m.pyc")
    out = tmp_path / "skel"

    python_bytecode.extract(alvo, out)

    arvore = ast.parse((out / "m.py").read_text(encoding="utf-8"))
    soma = next(n for n in arvore.body if isinstance(n, ast.FunctionDef) and n.name == "soma")
    todos = [a.arg for a in soma.args.args + soma.args.kwonlyargs]
    assert todos[:2] == ["a", "b"] and "chave" in todos
    assert soma.args.vararg.arg == "resto"
    assert soma.args.kwarg.arg == "extras"


def test_pycache_de_varias_tags_nao_duplica_o_modulo(tmp_path: Path):
    alvo = tmp_path / "app"
    _gravar_pyc(alvo / "__pycache__" / "mod.cpython-312.pyc")
    _gravar_pyc(alvo / "__pycache__" / "mod.cpython-312.opt-1.pyc")
    out = tmp_path / "skel"

    res = python_bytecode.extract(alvo, out)

    assert res.files_recovered == 1
    assert sorted(p.name for p in out.rglob("*.py")) == ["mod.py"]
