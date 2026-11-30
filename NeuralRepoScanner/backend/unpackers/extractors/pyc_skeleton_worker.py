"""Worker ISOLADO: bytes de um `.pyc` -> texto-esqueleto `.py` (subprocess curto).

Por que existe (unpackers-core#0): `marshal.loads` sobre bytecode NAO confiavel
NAO e seguro. Algumas mutacoes de um `.pyc` 3.12 valido fazem o `marshal.loads`
SEGFAULTAR (access violation 0xC0000005). Um segfault NAO e capturavel por
try/except: derrubaria TODO o processo do servidor (uvicorn e todas as tasks).
Por isso o parse (`marshal.loads`) e o disassembly (`dis`) do bytecode hostil
rodam AQUI, num processo DESCARTAVEL: um crash mata SO este processo; o pai ve
`returncode != 0`, conta 1 falha e segue — o servidor sobrevive.

Puro stdlib (`marshal`/`dis`/`types`) de proposito: e invocado por CAMINHO
absoluto com um ambiente minimo (sem PYTHONPATH), entao NAO pode depender do
pacote `backend` estar no `sys.path`. Nenhum import relativo aqui.

SEGURANCA (T3): assim como o extrator in-house, este worker JAMAIS executa o
alvo — `marshal.loads` desserializa o code object mas nao o roda; `dis` e
estatico. Proibido exec/eval/import/compile-and-run do conteudo do `.pyc`.

Uso: `python pyc_skeleton_worker.py <pyc_in> <py_out>`
  exit 0 -> escreveu o esqueleto UTF-8 em <py_out>
  exit 3 -> `.pyc` invalido (marshal nao decodifica p/ CodeType) -> nada escrito
  exit 2/4/5 -> uso incorreto / erro de leitura / erro de escrita
  crash/segfault -> o SO mata o processo; o PAI le o returncode != 0 como falha.
"""
from __future__ import annotations

import dis
import keyword
import marshal
import sys
import types

# Profundidade maxima de aninhamento de code objects (funcao->classe->metodo...).
_MAX_DEPTH = 16
# Teto de linhas de disassembly emitidas por code object (corpo gigante nao explode).
_MAX_DIS_LINES = 4000
# Offsets candidatos do cabecalho .pyc: 16 bytes (3.7+), 12 (3.3-3.6), 8 (<=3.2).
_PYC_HEADER_OFFSETS = (16, 12, 8)

# Flags de code object (Include/cpython/code.h). Funcao/lambda/genexpr tem
# CO_NEWLOCALS; o corpo de CLASSE (e o do modulo) nao — e assim que o esqueleto
# distingue `class` de `def` (unpackers-core#4).
_CO_NEWLOCALS = 0x02
_CO_VARARGS = 0x04
_CO_VARKEYWORDS = 0x08


def _load_code(raw: bytes) -> types.CodeType | None:
    """Desserializa o code object de um `.pyc` (header + marshal), sem executar.

    Tenta os offsets de header conhecidos (16/12/8). Entrada malformada ou que nao
    decodifica para um `CodeType` -> `None` (fail-secure). NUNCA levanta. Um
    `.pyc` HOSTIL pode fazer `marshal.loads` SEGFAULTAR — por isso esta funcao so
    e chamada dentro do worker isolado, jamais no processo do servidor.
    """
    if not raw or len(raw) < 5:
        return None
    for off in _PYC_HEADER_OFFSETS:
        if len(raw) <= off:
            continue
        try:
            obj = marshal.loads(raw[off:])
        except Exception:  # ValueError/EOFError/TypeError/... — entrada hostil
            continue
        if isinstance(obj, types.CodeType):
            return obj
    return None


def _identificador(nome, reserva: str) -> str:
    """`nome` como identificador Python VALIDO (o esqueleto precisa parsear).

    `<lambda>`/`<genexpr>`/`.0` (e nomes de um `.pyc` hostil) viram identificador:
    caractere invalido -> `_`, inicio invalido -> prefixo `_`, palavra reservada ->
    sufixo `_`. Sem salvacao -> `reserva`.
    """
    limpo = "".join(c if ("_" + c).isidentifier() else "_" for c in str(nome or ""))
    if limpo and not limpo.isidentifier():
        limpo = "_" + limpo
    if not limpo.isidentifier():
        return reserva
    if keyword.iskeyword(limpo):
        limpo += "_"
    return limpo


def _sig(code: types.CodeType) -> str:
    """Assinatura `nome(a, /, b, *resto, k, **extras)` reconstruida dos metadados.

    Usa os nomes REAIS de `*args`/`**kwargs` (vem logo apos os argumentos em
    `co_varnames`), com `/` e `*` nos lugares certos; todo nome passa por
    `_identificador` (e sem repeticao) para a linha `def` ser sempre valida.
    """
    nomes = list(code.co_varnames or ())
    posicionais = max(int(code.co_argcount or 0), 0)
    so_posicao = min(max(int(getattr(code, "co_posonlyargcount", 0) or 0), 0), posicionais)
    so_chave = max(int(getattr(code, "co_kwonlyargcount", 0) or 0), 0)
    usados: set[str] = set()

    def _nome(i: int, reserva: str) -> str:
        base = _identificador(nomes[i] if i < len(nomes) else reserva, reserva)
        nome, n = base, 1
        while nome in usados:
            n += 1
            nome = f"{base}_{n}"
        usados.add(nome)
        return nome

    partes = [_nome(i, f"arg{i}") for i in range(posicionais)]
    if so_posicao:
        partes.insert(so_posicao, "/")
    kw = [_nome(posicionais + i, f"kw{i}") for i in range(so_chave)]
    prox = posicionais + so_chave
    if code.co_flags & _CO_VARARGS:
        partes.append("*" + _nome(prox, "args"))
        prox += 1
    elif kw:
        partes.append("*")
    partes.extend(kw)
    if code.co_flags & _CO_VARKEYWORDS:
        partes.append("**" + _nome(prox, "kwargs"))
    return f"{_identificador(code.co_name, '_anon')}({', '.join(partes)})"


def _doc_armazenado(code: types.CodeType) -> str | None:
    """Docstring de corpo de MODULO/CLASSE: a string gravada em `__doc__`.

    Nesses corpos o 1o const e o `__qualname__` (classe), nao a docstring — ela
    aparece como `LOAD_CONST <str>` seguido de `STORE_NAME __doc__`. Estatico
    (so `dis`); patologico -> None.
    """
    try:
        anterior = None
        for ins in dis.get_instructions(code):
            if (ins.opname == "STORE_NAME" and ins.argval == "__doc__"
                    and anterior is not None and anterior.opname == "LOAD_CONST"
                    and isinstance(anterior.argval, str)):
                return anterior.argval
            anterior = ins
    except Exception:  # bytecode patologico nao aborta o lote
        return None
    return None


def _emit_code(code: types.CodeType, out: list[str], depth: int) -> bool:
    """Anexa a `out` o esqueleto de `code` e, recursivamente, dos aninhados.

    Para cada code object: `class`/`def` com o nome real, docstring real,
    constantes string embutidas e o bytecode como comentario `# dis:`. Nao executa
    nada — so le `co_consts`/`co_code` via `dis`.

    unpackers-core#4 — o texto e PYTHON VALIDO (o code_graph usa `ast.parse`): o
    corpo do modulo fica na coluna 0 e cada aninhado indenta sob um `class`/`def`
    real; a docstring sai como literal `repr` (aspas/barras/`\\N` nao quebram) e
    todo corpo sem instrucao ganha `...`. `depth` = nivel de indentacao da linha
    `class`/`def`. Devolve True se emitiu um bloco (False acima de `_MAX_DEPTH`).
    """
    if depth > _MAX_DEPTH:
        return False
    consts = code.co_consts or ()
    modulo = code.co_name == "<module>"
    eh_classe = not modulo and not (code.co_flags & _CO_NEWLOCALS)

    out.append("")
    if modulo:
        corpo = ""  # corpo do modulo: coluna 0
        doc = _doc_armazenado(code)
        out.append("# ===== modulo (nivel superior) =====")
    else:
        cab = "    " * depth
        corpo = cab + "    "
        if eh_classe:
            doc = _doc_armazenado(code)
            out.append(
                f"{cab}class {_identificador(code.co_name, '_Classe')}:"
                "  # nome/estrutura REAIS; corpo = disassembly"
            )
        else:
            doc = consts[0] if (consts and isinstance(consts[0], str)) else None
            out.append(f"{cab}def {_sig(code)}:  # nome/estrutura REAIS; corpo = disassembly")

    tem_instrucao = False
    if doc:
        doc_1l = " ".join(doc.split())
        out.append(f"{corpo}{doc_1l!r}")  # literal repr: sempre valido
        tem_instrucao = True

    strs = [c for c in consts if isinstance(c, str) and c is not doc and c.strip()]
    if strs:
        amostra = ", ".join(repr(s)[:60] for s in strs[:20])
        out.append(f"{corpo}# constantes string: {amostra}")

    try:
        texto_dis = dis.Bytecode(code).dis()
    except Exception:  # bytecode patologico nao aborta o lote
        texto_dis = ""
    for ln in texto_dis.splitlines()[:_MAX_DIS_LINES]:
        out.append(f"{corpo}# dis: {ln}")

    # Recursao nos code objects aninhados (funcoes/classes/metodos/comprehensions):
    # filhos do MODULO ficam na coluna 0; os demais, um nivel abaixo do pai.
    filhos = depth if modulo else depth + 1
    for c in consts:
        if isinstance(c, types.CodeType):
            tem_instrucao = _emit_code(c, out, filhos) or tem_instrucao

    if not modulo and not tem_instrucao:
        out.append(f"{corpo}...")  # corpo so de comentarios nao e bloco valido
    return True


def _pyc_to_skeleton(raw: bytes) -> str | None:
    """Converte os bytes de um `.pyc` em texto-esqueleto `.py`. `None` se invalido."""
    code = _load_code(raw)
    if code is None:
        return None
    linhas: list[str] = [
        '"""ESQUELETO reconstruido de bytecode Python (marshal + dis, in-house).',
        "",
        "ESTRUTURA (nomes de funcoes/classes, docstrings, constantes) e REAL;",
        "os corpos sao DISASSEMBLY estatico, NAO a fonte original. Nenhum codigo",
        'do alvo foi executado durante a extracao."""',
    ]
    _emit_code(code, linhas, depth=0)
    # NUL cru (ex.: nome hostil impresso pelo `dis` num comentario) tornaria o
    # arquivo imparseavel; os literais `repr` ja o escapam.
    return ("\n".join(linhas) + "\n").replace("\x00", "?")


def main(argv: list[str]) -> int:
    """Le <pyc_in>, escreve o esqueleto em <py_out>. Ver codigos de saida no topo."""
    if len(argv) < 3:
        return 2
    pyc_in, py_out = argv[1], argv[2]
    try:
        with open(pyc_in, "rb") as fh:
            raw = fh.read()
    except OSError:
        return 4
    # marshal.loads (dentro de _load_code) pode SEGFAULTAR aqui — e exatamente por
    # isso que estamos num subprocess isolado. Se sobreviver e for invalido -> 3.
    skeleton = _pyc_to_skeleton(raw)
    if skeleton is None:
        return 3
    try:
        with open(py_out, "wb") as fh:
            fh.write(skeleton.encode("utf-8", "replace"))
    except OSError:
        return 5
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
