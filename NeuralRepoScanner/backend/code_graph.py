"""
Knowledge graph construction inspirado no Google Code Wiki.

Lê o código-fonte do repositório clonado e produz um grafo estruturado de
módulos, classes, funções, imports e chamadas. O grafo serve como base de
fatos para os agentes Reversa, substituindo a abordagem antiga de jogar
texto bruto no LLM.

Estratégia em camadas:
  1. Tree-sitter quando disponível (parser oficial, máxima precisão).
  2. AST nativo do Python (fallback para arquivos .py sem Tree-sitter).
  3. Regex resilientes (fallback universal para outras linguagens).

A função pública é build_graph(repo_dir) que devolve um dict com nodes
e edges. Cada node tem id, tipo, nome, arquivo, linha_inicio, linha_fim,
assinatura. Cada edge tem source, target, tipo (calls, inherits, imports).
"""
from __future__ import annotations

import ast
import bisect
import codecs
import json
import logging
import os
import re
from collections import deque
from dataclasses import dataclass, field, asdict
from pathlib import Path

from backend.unpackers.safe_extract import (
    path_within_root,
    prune_walk_dirs,
    filtrar_ignore_para_modo,
)

logger = logging.getLogger(__name__)

_TS_AVAILABLE = False
try:
    import tree_sitter_languages  # type: ignore
    _TS_AVAILABLE = True
except Exception:
    _TS_AVAILABLE = False

_MAX_FILE_SIZE = 250_000
_MAX_FILES_TO_PARSE = 600


def _max_file_size() -> int:
    """Sprint 56: cap de tamanho de arquivo env-configurável (`RE_MAX_FILE_SIZE`).

    Default 250 KB. Elevar inclui no knowledge graph os bundles JS GRANDES
    (de-minificados/de-bundlados — 284 KB+) onde mora a lógica real do app, que de
    outro modo ficariam de fora. Lido por chamada (não no import) para ser testável
    e configurável por análise."""
    try:
        return int(os.environ.get("RE_MAX_FILE_SIZE", "") or _MAX_FILE_SIZE)
    except (ValueError, TypeError):
        return _MAX_FILE_SIZE
_DIRS_IGNORADAS = {
    ".git", "node_modules", "__pycache__", ".reversa", "venv", ".venv",
    "dist", "build", ".next", ".nuxt", "coverage", ".pytest_cache",
    "target", "out", ".idea", ".vscode", ".cache", ".mypy_cache",
}

_LANG_POR_EXT = {
    ".py": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".cs": "csharp",
    ".rb": "ruby",
    ".php": "php",
    ".kt": "kotlin",
    ".swift": "swift",
    ".cpp": "cpp",
    ".c": "c",
    ".h": "c",
    ".hpp": "cpp",
}


@dataclass
class Node:
    id: str
    tipo: str  # module | class | function | method
    nome: str
    arquivo: str
    linha_inicio: int = 0
    linha_fim: int = 0
    assinatura: str = ""
    docstring: str = ""
    linguagem: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Edge:
    source: str
    target: str
    tipo: str  # imports | calls | inherits | contains

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class CodeGraph:
    nodes: list[Node] = field(default_factory=list)
    edges: list[Edge] = field(default_factory=list)
    arquivos_analisados: int = 0
    arquivos_ignorados: int = 0
    parser_usado: str = "regex"  # regex | python_ast | tree_sitter

    def to_dict(self) -> dict:
        return {
            "nodes": [n.to_dict() for n in self.nodes],
            "edges": [e.to_dict() for e in self.edges],
            "arquivos_analisados": self.arquivos_analisados,
            "arquivos_ignorados": self.arquivos_ignorados,
            "parser_usado": self.parser_usado,
            "totais": {
                "modulos": sum(1 for n in self.nodes if n.tipo == "module"),
                "classes": sum(1 for n in self.nodes if n.tipo == "class"),
                "funcoes": sum(1 for n in self.nodes if n.tipo in ("function", "method")),
                "imports": sum(1 for e in self.edges if e.tipo == "imports"),
                "chamadas": sum(1 for e in self.edges if e.tipo == "calls"),
                "herancas": sum(1 for e in self.edges if e.tipo == "inherits"),
            },
        }

    def add_node(self, node: Node) -> None:
        self.nodes.append(node)

    def add_edge(self, edge: Edge) -> None:
        self.edges.append(edge)

    def nodes_by_type(self, tipo: str) -> list[Node]:
        return [n for n in self.nodes if n.tipo == tipo]

    def entry_points(self) -> list[Node]:
        """Heurística: arquivos main/app/server/index/__main__ são entry points."""
        nomes = ("main", "app", "server", "index", "__main__", "manage", "wsgi", "asgi")
        ep = []
        for n in self.nodes:
            if n.tipo != "module":
                continue
            base = Path(n.arquivo).stem.lower()
            if base in nomes:
                ep.append(n)
        return ep

    def central_modules(self, top_n: int = 12) -> list[Node]:
        """Modulos com mais imports apontando para eles (mais centrais)."""
        modulos = self.nodes_by_type("module")

        def _chave(node: Node) -> str:
            # Normaliza o id do modulo (module:caminho/arquivo.ext) para a forma
            # pontilhada sem extensao usada pelos alvos de import (module:a.b.c).
            rel = node.id[len("module:"):] if node.id.startswith("module:") else node.id
            rel = re.sub(r"\.[^./\\]+$", "", rel)
            return rel.replace("/", ".").replace("\\", ".").lstrip(".")

        chaves_por_modulo = {m.id: _chave(m) for m in modulos}
        contagem: dict[str, int] = {k: 0 for k in chaves_por_modulo.values()}
        for e in self.edges:
            if e.tipo != "imports":
                continue
            alvo = e.target[len("module:"):] if e.target.startswith("module:") else e.target
            alvo = alvo.replace("/", ".").replace("\\", ".").lstrip("./").lstrip(".")
            alvo = re.sub(r"\.[^.]+$", "", alvo) if alvo.endswith((".js", ".ts", ".py", ".jsx", ".tsx")) else alvo
            for chave in contagem:
                # Casa por sufixo: import "a.b.c" credita o modulo cujo caminho
                # termina em ".c", ".b.c" ou "a.b.c" (resolve a divergencia de namespace).
                if chave == alvo or chave.endswith("." + alvo) or alvo.endswith("." + chave):
                    contagem[chave] += 1
        ordenado = sorted(modulos,
                          key=lambda n: contagem.get(chaves_por_modulo.get(n.id, ""), 0), reverse=True)
        return ordenado[:top_n]


# --------------------------------------------------------------------
# Coleta de arquivos
# --------------------------------------------------------------------


_MAX_FILES_COLETA = 50_000  # teto duro de candidatos coletados (anti-DoS no walk)


def _coletar_arquivos_codigo(repo_dir: Path) -> list[Path]:
    """Coleta arquivos de código para o grafo, com cobertura JUSTA entre diretórios.

    Sprint 57 (b.2 push): antes parava nos primeiros `_MAX_FILES_TO_PARSE` em
    ordem de walk — em app empacotado o cluster de infra gigante (`.vite/build/index/`,
    1879 nós) consumia TODO o orçamento e os clusters de feature (`mcp-runtime/`,
    `mainView/`...) ficavam FORA do grafo. Sem eles no grafo, o Tracer/grounding não
    têm onde ancorar entidades como `MCP` (viram órfãs). Agora coletamos os candidatos
    agrupados por DIRETÓRIO e selecionamos em ROUND-ROBIN: cada diretório contribui um
    arquivo por rodada até o cap → o orçamento se espalha por todos os clusters
    (breadth), garantindo que as features entrem no grafo. Determinístico.
    """
    root_real = os.path.realpath(repo_dir)
    grupos: dict[str, list[Path]] = {}
    total = 0
    for root, dirs, files in os.walk(repo_dir):
        # Poda: ignora pastas conhecidas E qualquer dir cujo realpath escape
        # da raiz (junction/symlink-de-diretorio apontando pra fora).
        # Sprint 57: em modo "código recuperado", não poda build/dist/out — o código
        # desempacotado de apps Electron/Vite vive sob `.vite/build/...`.
        prune_walk_dirs(dirs, root, root_real, filtrar_ignore_para_modo(_DIRS_IGNORADAS))
        for f in files:
            ext = os.path.splitext(f)[1].lower()
            if ext not in _LANG_POR_EXT:
                continue
            p = Path(root) / f
            # Guarda per-arquivo: um arquivo individual (ex.: symlink de
            # arquivo) cujo realpath sai da raiz nao deve ser lido.
            if not path_within_root(p, root_real):
                continue
            try:
                if p.stat().st_size > _max_file_size():
                    continue
            except OSError:
                continue
            grupos.setdefault(root, []).append(p)
            total += 1
            if total >= _MAX_FILES_COLETA:
                break
        if total >= _MAX_FILES_COLETA:
            break

    # Seleção round-robin entre diretórios (determinística): cada dir contribui
    # um arquivo por rodada (arquivos ordenados por nome) até atingir o cap.
    listas = [sorted(grupos[k], key=lambda x: x.name) for k in sorted(grupos)]
    arquivos: list[Path] = []
    rodada = 0
    while listas and len(arquivos) < _MAX_FILES_TO_PARSE:
        progrediu = False
        for lst in listas:
            if rodada < len(lst):
                arquivos.append(lst[rodada])
                progrediu = True
                if len(arquivos) >= _MAX_FILES_TO_PARSE:
                    break
        if not progrediu:
            break
        rodada += 1
    return arquivos


def _ler(path: Path) -> str:
    """Lê o arquivo de código como texto, descartando o BOM.

    search#13: com `utf-8` puro o BOM UTF-8 (PowerShell 5.1 `-Encoding utf8`, Visual
    Studio) virava um U+FEFF no início do texto — o `ast.parse` falhava e o arquivo
    sumia do grafo. `utf-8-sig` o descarta; BOM UTF-16 (padrão do `Out-File` no PS 5.1)
    é lido como UTF-16. Continua em modo texto (quebras de linha normalizadas).
    """
    try:
        with open(path, "rb") as fh:
            inicio = fh.read(2)
        enc = "utf-16" if inicio in (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE) else "utf-8-sig"
        return path.read_text(encoding=enc, errors="ignore")
    except Exception as e:
        logger.debug(f"_ler falhou em {path}: {e}")
        return ""


# --------------------------------------------------------------------
# Parser Python via ast nativo (sem Tree-sitter)
# --------------------------------------------------------------------


def _parse_python(graph: CodeGraph, path: Path, repo_dir: Path) -> bool:
    """Adiciona ao grafo os nós/arestas de um arquivo Python.

    Devolve False quando o arquivo NÃO pôde ser parseado (sintaxe inválida, bytes
    nulos...): o `build_graph` o conta como ignorado, não como analisado (search#13).
    Arquivo vazio (ex.: `__init__.py`) não é falha: True, sem nós.
    """
    rel = str(path.relative_to(repo_dir)).replace("\\", "/")
    src = _ler(path)
    if not src.strip():
        return True
    try:
        tree = ast.parse(src, filename=rel)
    except Exception as e:
        logger.debug(f"AST falhou em {rel}: {e}")
        return False

    module_id = f"module:{rel}"
    graph.add_node(Node(
        id=module_id, tipo="module", nome=path.stem, arquivo=rel,
        linha_inicio=1, linha_fim=src.count("\n") + 1, linguagem="python",
    ))

    def _import_target(modname: str) -> str:
        return f"module:{modname}"

    vistos: set[str] = set()

    def _adicionar(no: Node, dono: str) -> bool:
        """Adiciona o nó contido em `dono`; False se o id já existe (redefinição
        condicional da mesma classe, getter/setter de `@property`)."""
        if no.id in vistos:
            return False
        vistos.add(no.id)
        graph.add_node(no)
        graph.add_edge(Edge(dono, no.id, "contains"))
        return True

    # search#22: percurso em LARGURA (a mesma ordem do antigo `ast.walk`: as classes do
    # topo antes das aninhadas) levando o ESCOPO de cada nó — o prefixo qualificado e
    # o nó do grafo que o contém. Antes toda classe aninhada (o `class Meta:` de cada
    # model do Django) virava `class:<arquivo>:Meta` contida no MÓDULO: ids repetidos
    # e 'Meta, Meta, Meta' nas classes do módulo. Agora é `Pedido.Meta`, contida em
    # `Pedido`; classe local de função é `f.Classe`, contida na função/método.
    # Blocos `if`/`try`/`with` não mudam o escopo (classe em `except ImportError:` no
    # topo continua do módulo); imports continuam valendo em qualquer profundidade.
    metodos: dict[int, str] = {}  # id() do FunctionDef de método -> id do nó `method`
    fila = deque((filho, "", module_id) for filho in ast.iter_child_nodes(tree))
    while fila:
        node, prefixo, dono = fila.popleft()
        prefixo_filhos, dono_filhos = prefixo, dono
        if isinstance(node, ast.Import):
            for alias in node.names:
                graph.add_edge(Edge(module_id, _import_target(alias.name), "imports"))
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            graph.add_edge(Edge(module_id, _import_target(mod), "imports"))
        elif isinstance(node, ast.ClassDef):
            nome = prefixo + node.name
            cls_id = f"class:{rel}:{nome}"
            sig = f"class {node.name}({', '.join(_ast_to_str(b) for b in node.bases)})"
            doc = ast.get_docstring(node) or ""
            if _adicionar(Node(
                id=cls_id, tipo="class", nome=nome, arquivo=rel,
                linha_inicio=node.lineno, linha_fim=getattr(node, "end_lineno", node.lineno),
                assinatura=sig, docstring=doc[:500], linguagem="python",
            ), dono):
                for base in node.bases:
                    base_name = _ast_to_str(base)
                    if base_name and base_name != "object":
                        graph.add_edge(Edge(cls_id, f"class:?:{base_name}", "inherits"))
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    m_id = f"method:{rel}:{nome}.{child.name}"
                    metodos[id(child)] = m_id
                    args = ", ".join(a.arg for a in child.args.args)
                    sig = f"def {child.name}({args})"
                    _adicionar(Node(
                        id=m_id, tipo="method", nome=f"{nome}.{child.name}",
                        arquivo=rel, linha_inicio=child.lineno,
                        linha_fim=getattr(child, "end_lineno", child.lineno),
                        assinatura=sig,
                        docstring=(ast.get_docstring(child) or "")[:500],
                        linguagem="python",
                    ), cls_id)
            prefixo_filhos, dono_filhos = nome + ".", cls_id
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            prefixo_filhos = f"{prefixo}{node.name}."
            if id(node) in metodos:
                dono_filhos = metodos[id(node)]
            elif _is_top_level(tree, node):
                # Funções top-level apenas (função aninhada não vira nó)
                f_id = f"function:{rel}:{node.name}"
                args = ", ".join(a.arg for a in node.args.args)
                sig = f"def {node.name}({args})"
                _adicionar(Node(
                    id=f_id, tipo="function", nome=node.name, arquivo=rel,
                    linha_inicio=node.lineno,
                    linha_fim=getattr(node, "end_lineno", node.lineno),
                    assinatura=sig,
                    docstring=(ast.get_docstring(node) or "")[:500],
                    linguagem="python",
                ), module_id)
                dono_filhos = f_id
        fila.extend((filho, prefixo_filhos, dono_filhos) for filho in ast.iter_child_nodes(node))
    return True


def _is_top_level(tree: ast.Module, fn_node) -> bool:
    return any(child is fn_node for child in tree.body)


def _ast_to_str(node) -> str:
    try:
        return ast.unparse(node) if hasattr(ast, "unparse") else ""
    except Exception as e:
        logger.debug(f"_ast_to_str falhou: {e}")
        return ""


# --------------------------------------------------------------------
# Parser regex (fallback universal para qualquer linguagem)
# --------------------------------------------------------------------

# Todos os padrões começam em `(?m)^[ \t]*` (início de linha + indentação) e NUNCA em
# `^\s*`: `\s` também casa quebra de linha, então o match começava na 1ª linha em
# branco ACIMA da declaração e a `linha_inicio` (contada a partir de m.start()) apontava
# para uma linha vazia — evidência `arquivo:linha` errada no Tracer (agents-b#0). Pelo
# mesmo motivo um modificador opcional é `(?:public\s+)?`, não `(?:public)?\s*`.
_INI = r"(?m)^[ \t]*"
# Parâmetros genéricos balanceados (até 3 níveis): `<T>`, `<T = string>`, `<K, V<T>>`.
# O antigo `<[^{]*>` (guloso) engolia o `extends` seguinte e a herança se perdia
# (`interface Props<T> extends Base<T>`); `<[^=]*>` recusava `type Maybe<T = U> =`.
_GEN = r"(?:\s*<(?:[^<>{}]|<(?:[^<>{}]|<[^<>{}]*>)*>)*>)?"

# search#12: com `tree_sitter_languages` fora do requirements, este parser é o ÚNICO
# para toda linguagem não-Python. Cada linguagem tem regras próprias — antes C/C++
# usavam as de C# (função exigia `public`), Kotlin as de Java e Swift as de JS, e
# faltavam formas usuais (bloco `import (...)` do Go, `pub(crate) fn`, `export
# default`, `require()`, métodos de classe JS/TS...).
_IMPORTS_JS = [
    (re.compile(_INI + r"import\s+(?:[^'\";]*from\s*)?['\"]([^'\"]+)['\"]"), "imports"),
    # re-export: `export * from 'x'`, `export * as ns from 'x'`, `export { a } from 'x'`
    (re.compile(_INI + r"export\s+(?:type\s+)?(?:\*(?:\s+as\s+[\w$]+)?|\{[^}]*\})\s*from\s*['\"]([^'\"]+)['\"]"),
     "imports"),
    # CommonJS e import dinâmico, em qualquer posição: `require('x')`, `import('x')`
    (re.compile(r"\b(?:require|import)\s*\(\s*['\"]([^'\"]+)['\"]\s*\)"), "imports"),
]
# C e C++ (inclusive `.h`): `#include`, struct/class com corpo, definição de função.
_DECL_C_CPP = [
    (re.compile(_INI + r"#[ \t]*include[ \t]*[<\"]([^>\"\n]+)[>\"]"), "imports"),
    # Só com corpo (`class Foo;` adiantada não é nó). A base vem DEPOIS do especificador
    # de acesso: `class Foo : public Bar` → Bar (antes a base registrada era `public`).
    (re.compile(_INI + r"(?:typedef[ \t]+)?(?:template[ \t]*<[^>\n]*>[ \t]*)?(?:class|struct)[ \t]+"
                r"(?:[A-Z_][A-Z0-9_]*[ \t]+)?(\w+)(?:[ \t]+final)?"
                r"(?:\s*:\s*(?:(?:public|protected|private|virtual)\s+)*([\w:]+)[^{;]*)?\s*\{"), "class"),
    # Definição com o tipo de retorno na mesma linha (`static int f(int x) {`,
    # `void Foo::run() const {`). Protótipo (`;`) e controle de fluxo não casam.
    (re.compile(_INI + r"(?!(?:if|for|while|switch|do|else|return|case|goto|delete|new|throw|typedef|using|"
                r"namespace|friend|catch|sizeof)\b)(?:[\w:<>,]+[ \t*&]+)+?"
                r"(?!(?:if|for|while|switch|return|sizeof|catch|constexpr|decltype|alignof|typeid)\b)"
                r"((?:\w+::)*~?\w+)[ \t]*\([^;{}]*\)\s*(?:(?:const|noexcept|override|final)\s*)*(?::[^;{}]*)?\{"),
     "function"),
    # Estilo GNU/K&R (tipo de retorno na linha de cima) e construtor fora da classe:
    # nome na coluna 0 — `nome (void)\n{`, `Foo::Foo(int x) : x_(x) {`.
    (re.compile(r"(?m)^(?!(?:if|for|while|switch|do|else|return|sizeof|catch)\b)((?:\w+::)*~?\w+)[ \t]*"
                r"\([^;{}]*\)\s*(?:(?:const|noexcept)\s*)*(?::[^;{}]*)?\{"), "function"),
]
_ATRIB_SWIFT = r"(?:@\w+(?:\([^)\n]*\))?[ \t]+)*"
_PUB_RUST = r"(?:pub(?:[ \t]*\([^)\n]*\))?[ \t]+)?"

# Tipos de regra: "class"/"function"/"imports"; "classe_js" = classe JS/TS cujo corpo é
# varrido atrás dos métodos; "imports_bloco" = bloco `import (...)` do Go.
_REGEX_DECL = {
    "javascript": [
        # `export default class`; base pontuada (`extends React.Component`)
        (re.compile(_INI + r"(?:export\s+(?:default\s+)?)?class\s+([\w$]+)(?:\s+extends\s+([\w$.]+))?"), "classe_js"),
        # `function f(`, `function* f(`, `async function f(`, `export default function f(`
        (re.compile(_INI + r"(?:export\s+(?:default\s+)?)?(?:async\s+)?function(?:\s*\*\s*|\s+)([\w$]+)\s*\("),
         "function"),
        # função atribuída: `const f = (...) =>`, `const f = x =>`, `const f = function (`
        (re.compile(_INI + r"(?:export\s+)?(?:const|let|var)\s+([\w$]+)\s*=\s*(?:async\s*)?"
                    r"(?:function\b|\(|[\w$]+\s*=>)"), "function"),
        *_IMPORTS_JS,
    ],
    "typescript": [
        (re.compile(_INI + r"(?:export\s+(?:default\s+)?)?(?:declare\s+)?(?:abstract\s+)?class\s+([\w$]+)" + _GEN
                    + r"(?:\s+extends\s+([\w$.]+))?"), "classe_js"),
        # Sprint 60 (lacuna #1): `interface` e `type` entram como nós de tipo
        # "class". Em TypeScript é AÍ que mora o modelo de domínio — um projeto
        # TS idiomático declara `interface Pedido {...}` em vez de `class`. Sem
        # esses nós, o knowledge graph ficava cego para as entidades e o
        # grounding (entity_grounding) descartava todas como órfãs/alucinação,
        # derrubando o score e esvaziando o ERD.
        (re.compile(_INI + r"(?:export\s+(?:default\s+)?)?(?:declare\s+)?interface\s+([\w$]+)" + _GEN
                    + r"(?:\s+extends\s+([\w$.]+))?"), "class"),
        # `type X = ...` (inclui genéricos: `type Maybe<T> = T | null`). Exige o
        # `=` para não casar um identificador chamado `type` em outra posição.
        (re.compile(_INI + r"(?:export\s+)?(?:declare\s+)?type\s+([\w$]+)" + _GEN + r"\s*="), "class"),
        (re.compile(_INI + r"(?:export\s+)?(?:declare\s+)?(?:const\s+)?enum\s+([\w$]+)"), "class"),
        (re.compile(_INI + r"(?:export\s+(?:default\s+)?)?(?:declare\s+)?(?:async\s+)?function(?:\s*\*\s*|\s+)"
                    r"([\w$]+)\s*[(<]"), "function"),
        (re.compile(_INI + r"(?:export\s+)?(?:declare\s+)?(?:const|let|var)\s+([\w$]+)\s*"
                    r"(?::\s*[(<]|(?::[^=;\n]*)?=\s*(?:async\s*)?(?:function\b|[(<]|[\w$]+\s*=>))"), "function"),
        *_IMPORTS_JS,
    ],
    "go": [
        (re.compile(_INI + r"type[ \t]+(\w+)(?:\[[^\]\n]*\])?[ \t]+(?:struct|interface)\b"), "class"),
        # `func f(`, `func (s *S) M(`, `func (p *Pilha[T]) Push(`, `func Map[T any](`
        (re.compile(_INI + r"func[ \t]+(?:\([^)\n]*\)[ \t]*)?(\w+)[ \t]*[(\[]"), "function"),
        (re.compile(_INI + r"import[ \t]+(?:[\w.]+[ \t]+)?\"([^\"\n]+)\""), "imports"),
        (re.compile(_INI + r"import[ \t]*\(([^)]*)\)"), "imports_bloco"),
    ],
    "rust": [
        (re.compile(_INI + _PUB_RUST + r"(?:struct|enum|trait)[ \t]+(\w+)"), "class"),
        # `pub(crate) fn`, `pub async fn`, `const fn`, `unsafe extern "C" fn`
        (re.compile(_INI + _PUB_RUST + r"(?:(?:default|const|async|unsafe|extern(?:[ \t]+\"[^\"\n]*\")?)[ \t]+)*"
                    r"fn[ \t]+(\w+)[ \t]*[(<]"), "function"),
        # `use std::collections::{A, B}` → `std::collections`
        (re.compile(_INI + _PUB_RUST + r"use[ \t]+(\w+(?:::\w+)*)"), "imports"),
    ],
    "java": [
        (re.compile(_INI + r"(?:(?:public|private|protected|abstract|final|static|sealed|strictfp)\s+)*"
                    r"(?:non-sealed\s+)?(?:class|interface|enum|record)\s+(\w+)" + _GEN
                    + r"(?:\s+extends\s+([\w.]+))?"), "class"),
        (re.compile(_INI + r"(?:public|private|protected)\s+(?:static\s+)?"
                    r"(?:(?!(?:class|interface|enum|record|new|return)\b)[\w<>\[\]]+\s+)+(\w+)\s*\("), "function"),
        (re.compile(_INI + r"import\s+([\w\.]+);"), "imports"),
    ],
    "kotlin": [
        # `class`/`interface`/`object`; base = 1º supertipo (`class Repo : BaseRepo()`)
        (re.compile(_INI + r"(?:(?:public|private|protected|internal|open|abstract|sealed|data|enum|annotation|"
                    r"inner|value|final|expect|actual|companion)[ \t]+)*(?:class|interface|object)[ \t]+(\w+)" + _GEN
                    + r"(?:[ \t]*(?:(?:public|private|protected|internal)[ \t]+)?constructor)?"
                    r"(?:[ \t]*\([^)]*\))?(?:\s*:\s*([\w.]+))?"), "class"),
        # `fun f(`, `suspend fun f(`, `fun <T> f(`, extensão `fun String.f(`
        (re.compile(_INI + r"(?:(?:public|private|protected|internal|open|override|abstract|final|suspend|inline|"
                    r"operator|infix|tailrec|external|actual|expect)[ \t]+)*fun[ \t]+(?:<[^>\n]*>[ \t]*)?"
                    r"(?:[\w.]+\.)?(\w+)[ \t]*\("), "function"),
        # sem `;` (Kotlin); `import a.b.*` → `a.b`
        (re.compile(_INI + r"import[ \t]+(\w+(?:\.\w+)*)"), "imports"),
    ],
    "csharp": [
        (re.compile(_INI + r"(?:(?:public|private|protected|internal|abstract|static|sealed|partial|unsafe|new|"
                    r"readonly|file)\s+)*(?:class|interface|struct|record(?:\s+(?:class|struct))?)\s+(\w+)" + _GEN
                    + r"(?:\s*:\s*([\w.]+))?"), "class"),
        (re.compile(_INI + r"(?:public|private|protected|internal)\s+(?:(?:static|async|virtual|override|abstract|"
                    r"sealed|new|extern|unsafe|partial)\s+)*(?!(?:class|interface|struct|record|enum)\b)"
                    r"[\w<>\[\],.?]+\s+(\w+)\s*[(<]"), "function"),
        (re.compile(_INI + r"using\s+([\w\.]+);"), "imports"),
    ],
    "swift": [
        # `class func`/`class var` são membros de tipo, não classes
        (re.compile(_INI + _ATRIB_SWIFT + r"(?:(?:public|private|fileprivate|internal|open|final)[ \t]+)*class[ \t]+"
                    r"(?!(?:func|var|let|subscript|init|deinit|typealias|override|final|static|convenience|"
                    r"required)\b)(\w+)" + _GEN + r"(?:[ \t]*:[ \t]*([\w.]+))?"), "class"),
        (re.compile(_INI + _ATRIB_SWIFT + r"(?:(?:public|private|fileprivate|internal|open|final|indirect)[ \t]+)*"
                    r"(?:struct|enum|protocol|actor)[ \t]+(\w+)"), "class"),
        (re.compile(_INI + _ATRIB_SWIFT + r"(?:(?:public|private|fileprivate|internal|open|final|override|static|"
                    r"class|mutating|nonmutating|dynamic|convenience|required|nonisolated)[ \t]+)*"
                    r"func[ \t]+(\w+)[ \t]*[(<]"), "function"),
        (re.compile(_INI + r"(?:@\w+[ \t]+)*import[ \t]+(?:(?:class|struct|func|enum|protocol|typealias|var|let)"
                    r"[ \t]+)?(\w+(?:\.\w+)*)"), "imports"),
    ],
    "ruby": [
        (re.compile(r"(?m)^[ \t]*class\s+(\w+)(?:\s*<\s*(\w+))?"), "class"),
        (re.compile(r"(?m)^[ \t]*def\s+(\w+)"), "function"),
        (re.compile(r"(?m)^[ \t]*require\s+['\"]([^'\"]+)['\"]"), "imports"),
    ],
    "php": [
        (re.compile(_INI + r"(?:(?:abstract|final|readonly)\s+)*(?:class|interface|trait|enum)\s+(\w+)"
                    r"(?:\s+extends\s+([\w\\]+))?"), "class"),
        (re.compile(_INI + r"(?:(?:public|private|protected|static|abstract|final)\s+)*function\s+&?\s*(\w+)\s*\("),
         "function"),
        (re.compile(r"(?m)^[ \t]*use\s+([\w\\]+);"), "imports"),
    ],
    "c": _DECL_C_CPP,
    "cpp": _DECL_C_CPP,
}
_REGEX_DECL["jsx"] = _REGEX_DECL["javascript"]
_REGEX_DECL["tsx"] = _REGEX_DECL["typescript"]
_RX_ALVO_IMPORT_GO = re.compile(r"\"([^\"\n]+)\"")

# --- JS/TS: métodos de classe (não têm palavra-chave) --------------------------
_MODIFICADORES_MEMBRO_JS = (r"(?:(?:static|async|get|set|public|private|protected|readonly|override|"
                            r"abstract|declare|accessor)[ \t]+)*")
# `render() {`, `async load<T>(x) {`, `get total() {`, `*gen() {`, `#priv() {`
_RX_METODO_JS = re.compile(r"[ \t]*" + _MODIFICADORES_MEMBRO_JS + r"(?:\*[ \t]*)?(#?[\w$]+)[ \t]*\??" + _GEN
                           + r"[ \t]*\(")
# campo com função: `handleClick = () => {`, `onX = async (e) => {`, `f = function () {`
_RX_CAMPO_FUNCAO_JS = re.compile(
    r"[ \t]*" + _MODIFICADORES_MEMBRO_JS + r"(#?[\w$]+)[ \t]*[!?]?[ \t]*(?::[^=;\n]*)?=[ \t]*(?:async[ \t]*)?"
    r"(?:function\b|\([^()]*\)[ \t]*(?::[^=;\n]*)?=>|[\w$]+[ \t]*=>)")
_NAO_SAO_METODOS_JS = frozenset({
    "if", "for", "while", "switch", "catch", "return", "function", "super", "new", "typeof",
    "await", "yield", "do", "else", "try", "with", "throw", "delete", "void", "import", "export",
})
_RX_TOKEN_BLOCO_JS = re.compile(r"[\n{}()\[\]\"'`/]")
_RX_STRING_JS = {
    "'": re.compile(r"'(?:[^'\\\n]|\\(?s:.))*"),
    '"': re.compile(r'"(?:[^"\\\n]|\\(?s:.))*'),
    "`": re.compile(r"`(?:[^`\\]|\\(?s:.))*"),
}
# Depois destes caracteres/palavras uma `/` abre literal de regex (não é divisão).
# `<`/`>` ficam de fora: em JSX `</div>` não é regex.
_ANTES_DE_REGEX_JS = frozenset("(,=:[!&|?{};+-*%~^")
_PALAVRAS_ANTES_DE_REGEX_JS = frozenset({
    "return", "typeof", "case", "do", "else", "in", "of", "new", "delete", "void", "throw",
    "yield", "await", "instanceof",
})


def _abre_regex_js(src: str, i: int) -> bool:
    """A `/` em `src[i]` abre um literal de regex? (heurística pelo token anterior)."""
    j = i - 1
    while j >= 0 and src[j] in " \t\r\n":
        j -= 1
    if j < 0 or src[j] in _ANTES_DE_REGEX_JS:
        return True
    k = j
    while k >= 0 and (src[k].isalnum() or src[k] in "_$"):
        k -= 1
    return src[k + 1:j + 1] in _PALAVRAS_ANTES_DE_REGEX_JS


def _fim_de_regex_js(src: str, i: int) -> int:
    """Índice da `/` que fecha o literal de regex aberto em `src[i]` (ou do fim da linha)."""
    j, n, em_classe = i + 1, len(src), False
    while j < n:
        ch = src[j]
        if ch == "\\":
            j += 2
            continue
        if ch == "\n":
            return j - 1
        if em_classe:
            em_classe = ch != "]"
        elif ch == "[":
            em_classe = True
        elif ch == "/":
            return j
        j += 1
    return n


def _varrer_bloco_js(src: str, abre: int) -> tuple[int, list[int]]:
    """Varre o bloco `{...}` que abre em `src[abre]`, pulando strings, template
    literals, comentários e literais de regex.

    Devolve (índice do `}` que fecha o bloco — `len(src)` se não fechar —, inícios das
    linhas que estão DIRETAMENTE no corpo: um nível de chaves e fora de `(`/`[`).
    """
    n = len(src)
    prof = aninh = 0
    inicios: list[int] = []
    i = abre
    while True:
        m = _RX_TOKEN_BLOCO_JS.search(src, i)
        if m is None:
            return n, inicios
        i = m.start()
        c = src[i]
        if c == "\n":
            if prof == 1 and aninh == 0:
                inicios.append(i + 1)
        elif c == "{":
            prof += 1
        elif c == "}":
            prof -= 1
            if prof <= 0:
                return i, inicios
        elif c in "([":
            aninh += 1
        elif c in ")]":
            aninh = max(0, aninh - 1)
        elif c in "\"'`":
            fim = _RX_STRING_JS[c].match(src, i).end()
            # fechada → continua depois da aspa; sem fechamento (fim de linha/arquivo)
            # → para antes da quebra, que a próxima volta trata
            i = fim if fim < n and src[fim] == c else fim - 1
        elif src.startswith("//", i):
            fim = src.find("\n", i)
            if fim == -1:
                return n, inicios
            i = fim
            continue
        elif src.startswith("/*", i):
            fim = src.find("*/", i + 2)
            if fim == -1:
                return n, inicios
            i = fim + 2
            continue
        elif _abre_regex_js(src, i):
            i = _fim_de_regex_js(src, i)
        i += 1


def _metodos_de_classe_js(graph: CodeGraph, src: str, fim_cabecalho: int, cls: Node, linha_de) -> None:
    """JS/TS: métodos não têm palavra-chave (`render() {`, `async load() {`,
    `handleClick = () => {`), então só são reconhecíveis DENTRO do corpo da classe.

    Varre o corpo e testa as linhas do nível direto dele; cada método vira um nó
    `method` `Classe.metodo` contido na classe (o mesmo modelo do parser Python), e a
    classe ganha `linha_fim`.
    """
    abre = src.find("{", fim_cabecalho)
    if abre == -1 or abre - fim_cabecalho > 300 or ";" in src[fim_cabecalho:abre]:
        return
    fecha, inicios = _varrer_bloco_js(src, abre)
    cls.linha_fim = linha_de(fecha)
    vistos: set[str] = set()
    for pos in inicios:
        if pos >= fecha:
            break
        m = _RX_METODO_JS.match(src, pos) or _RX_CAMPO_FUNCAO_JS.match(src, pos)
        if m is None or m.group(1) in _NAO_SAO_METODOS_JS:
            continue
        nome = f"{cls.nome}.{m.group(1)}"
        m_id = f"method:{cls.arquivo}:{nome}"
        if m_id in vistos:  # sobrecarga TS / get+set: um nó por método
            continue
        vistos.add(m_id)
        fim_linha = src.find("\n", pos)
        graph.add_node(Node(
            id=m_id, tipo="method", nome=nome, arquivo=cls.arquivo,
            linha_inicio=linha_de(pos),
            assinatura=src[pos:fim_linha if fim_linha != -1 else len(src)].strip()[:200],
            linguagem=cls.linguagem,
        ))
        graph.add_edge(Edge(cls.id, m_id, "contains"))


def _indexador_de_linhas(src: str):
    """Devolve f(pos) -> número (1-based) da linha de `src[pos]`.

    Bisect nas quebras de linha, em vez de `src.count` do início do arquivo a cada
    declaração (O(n) por nó — caro nos bundles JS grandes).
    """
    quebras = [m.start() for m in re.finditer("\n", src)]
    return lambda pos: bisect.bisect_left(quebras, pos) + 1


def _parse_regex(graph: CodeGraph, path: Path, repo_dir: Path, lang: str) -> None:
    rel = str(path.relative_to(repo_dir)).replace("\\", "/")
    src = _ler(path)
    if not src.strip():
        return
    module_id = f"module:{rel}"
    graph.add_node(Node(
        id=module_id, tipo="module", nome=path.stem, arquivo=rel,
        linha_inicio=1, linha_fim=src.count("\n") + 1, linguagem=lang,
    ))
    linha_de = _indexador_de_linhas(src)

    regras = _REGEX_DECL.get(lang, [])
    for regex, kind in regras:
        for m in regex.finditer(src):
            if kind == "imports":
                target = m.group(1)
                graph.add_edge(Edge(module_id, f"module:{target}", "imports"))
            elif kind == "imports_bloco":
                for target in _RX_ALVO_IMPORT_GO.findall(m.group(1)):
                    graph.add_edge(Edge(module_id, f"module:{target}", "imports"))
            elif kind in ("class", "classe_js"):
                nome = m.group(1)
                cls_id = f"class:{rel}:{nome}"
                cls_node = Node(
                    id=cls_id, tipo="class", nome=nome, arquivo=rel,
                    linha_inicio=linha_de(m.start()), assinatura=m.group(0).strip()[:200],
                    linguagem=lang,
                )
                graph.add_node(cls_node)
                graph.add_edge(Edge(module_id, cls_id, "contains"))
                if m.lastindex and m.lastindex >= 2 and m.group(2):
                    graph.add_edge(Edge(cls_id, f"class:?:{m.group(2)}", "inherits"))
                if kind == "classe_js":
                    _metodos_de_classe_js(graph, src, m.end(), cls_node, linha_de)
            elif kind == "function":
                nome = m.group(1)
                tipo = "function"
                if "::" in nome:
                    # C++ `void Foo::run() {`: método definido fora da classe → `Foo.run`
                    # (a convenção `Classe.metodo` do parser Python).
                    nome, tipo = nome.replace("::", "."), "method"
                f_id = f"{tipo}:{rel}:{nome}"
                graph.add_node(Node(
                    id=f_id, tipo=tipo, nome=nome, arquivo=rel,
                    linha_inicio=linha_de(m.start()), assinatura=m.group(0).strip()[:200],
                    linguagem=lang,
                ))
                graph.add_edge(Edge(module_id, f_id, "contains"))


# --------------------------------------------------------------------
# Tree-sitter (preferencial quando disponível)
# --------------------------------------------------------------------


def _parse_tree_sitter(graph: CodeGraph, path: Path, repo_dir: Path, lang: str) -> bool:
    if not _TS_AVAILABLE:
        return False
    try:
        from tree_sitter_languages import get_parser  # type: ignore
        parser = get_parser(lang)
    except Exception as e:
        logger.debug(f"tree-sitter parser '{lang}' indisponível: {e}")
        return False
    rel = str(path.relative_to(repo_dir)).replace("\\", "/")
    src = _ler(path)
    if not src.strip():
        return False
    try:
        tree = parser.parse(bytes(src, "utf-8"))
    except Exception as e:
        logger.debug(f"tree-sitter parse falhou em {rel}: {e}")
        return False
    module_id = f"module:{rel}"
    graph.add_node(Node(
        id=module_id, tipo="module", nome=path.stem, arquivo=rel,
        linha_inicio=1, linha_fim=src.count("\n") + 1, linguagem=lang,
    ))
    # Walk básico: identifica class_declaration e function_declaration genericamente
    def _walk(node):
        ntype = node.type
        if ntype in ("class_declaration", "class_definition", "struct_item", "trait_item"):
            nome = _ts_text(node, src, "name") or "anon"
            cls_id = f"class:{rel}:{nome}"
            graph.add_node(Node(
                id=cls_id, tipo="class", nome=nome, arquivo=rel,
                linha_inicio=node.start_point[0] + 1,
                linha_fim=node.end_point[0] + 1,
                assinatura=src[node.start_byte:node.start_byte + 200].split("\n")[0],
                linguagem=lang,
            ))
            graph.add_edge(Edge(module_id, cls_id, "contains"))
        elif ntype in ("function_declaration", "function_definition", "method_definition", "function_item"):
            nome = _ts_text(node, src, "name") or "anon"
            f_id = f"function:{rel}:{nome}"
            graph.add_node(Node(
                id=f_id, tipo="function", nome=nome, arquivo=rel,
                linha_inicio=node.start_point[0] + 1,
                linha_fim=node.end_point[0] + 1,
                assinatura=src[node.start_byte:node.start_byte + 200].split("\n")[0],
                linguagem=lang,
            ))
            graph.add_edge(Edge(module_id, f_id, "contains"))
        for child in node.children:
            _walk(child)

    _walk(tree.root_node)
    return True


def _ts_text(node, src: str, field_name: str) -> str:
    child = node.child_by_field_name(field_name)
    if child is None:
        return ""
    return src[child.start_byte:child.end_byte]


# --------------------------------------------------------------------
# Função pública
# --------------------------------------------------------------------


def build_graph(repo_dir: str | Path) -> CodeGraph:
    """Constrói o knowledge graph do repositório, escolhendo o melhor parser disponível
    para cada arquivo. Sempre retorna um CodeGraph mesmo que um arquivo individual falhe."""
    repo_dir = Path(repo_dir)
    graph = CodeGraph()
    usou_ts = False
    usou_python_ast = False
    arquivos = _coletar_arquivos_codigo(repo_dir)
    for path in arquivos:
        ext = path.suffix.lower()
        lang = _LANG_POR_EXT.get(ext, "")
        try:
            usado_ts = _parse_tree_sitter(graph, path, repo_dir, lang)
            if usado_ts:
                usou_ts = True
                graph.arquivos_analisados += 1
                continue
            if lang == "python":
                if not _parse_python(graph, path, repo_dir):
                    # search#13: o AST não parseou — o arquivo não entrou no grafo,
                    # então é ignorado (antes contava como analisado sem nó algum).
                    graph.arquivos_ignorados += 1
                    continue
                usou_python_ast = True
            else:
                _parse_regex(graph, path, repo_dir, lang)
            graph.arquivos_analisados += 1
        except Exception as e:
            logger.debug(f"Falha ao parsear {path}: {e}")
            graph.arquivos_ignorados += 1
    if usou_ts:
        graph.parser_usado = "tree_sitter"
    elif usou_python_ast:
        graph.parser_usado = "python_ast"
    return graph


def graph_summary_md(graph: CodeGraph, max_modulos: int = 15, max_classes: int = 15) -> str:
    """Retorna um resumo textual do grafo, pronto para ser injetado em prompts LLM."""
    totais = graph.to_dict()["totais"]
    out = []
    out.append("# Knowledge Graph — Resumo")
    out.append(f"- Parser usado: {graph.parser_usado}")
    out.append(f"- Arquivos analisados: {graph.arquivos_analisados}")
    out.append(f"- Módulos: {totais['modulos']}, Classes: {totais['classes']}, Funções/Métodos: {totais['funcoes']}")
    out.append(f"- Imports: {totais['imports']}, Chamadas: {totais['chamadas']}, Heranças: {totais['herancas']}")
    eps = graph.entry_points()
    if eps:
        out.append("\n## Entry Points")
        for ep in eps[:8]:
            out.append(f"- `{ep.arquivo}` ({ep.linguagem})")
    centrais = graph.central_modules(max_modulos)
    if centrais:
        out.append("\n## Módulos Centrais (mais importados)")
        for m in centrais:
            out.append(f"- `{m.arquivo}`")
    # search#22: classes do topo antes das aninhadas (`Pedido.Meta`): num projeto Django
    # o `class Meta:` de cada model ocupava as vagas das classes de verdade.
    classes = sorted(graph.nodes_by_type("class"), key=lambda c: "." in c.nome)[:max_classes]
    if classes:
        out.append("\n## Classes Principais")
        for c in classes:
            nome_safe = re.sub(r"[^\w.]", "", str(c.nome))[:80]
            sig_safe = (str(c.assinatura)
                        .replace("\r", " ").replace("\n", " ")
                        .replace("`", "'").replace("<<<", "").replace(">>>", ""))[:80]
            out.append(f"- **{nome_safe}** em `{c.arquivo}:{c.linha_inicio}` — {sig_safe}")
    return "\n".join(out)


def extract_node_source(node: Node, repo_dir: str | Path, max_chars: int = 4000) -> str:
    """Extrai o trecho de código correspondente a um nó (módulo, classe, função).
    Para módulos, retorna o início do arquivo. Para classes/funções, retorna apenas
    o intervalo de linhas relevante. Limita o tamanho para caber em prompts curtos."""
    repo_dir = Path(repo_dir)
    full_path = repo_dir / node.arquivo
    try:
        text = full_path.read_text(encoding="utf-8", errors="ignore")
    except Exception as e:
        logger.debug(f"extract_node_source: leitura falhou em {full_path}: {e}")
        return ""
    if not text:
        return ""
    if node.tipo == "module":
        return _neutralizar_fences(text[:max_chars])
    linhas = text.splitlines()
    inicio = max(node.linha_inicio - 1, 0)
    fim = node.linha_fim if node.linha_fim and node.linha_fim > inicio else min(inicio + 80, len(linhas))
    trecho = "\n".join(linhas[inicio:fim])
    return _neutralizar_fences(trecho[:max_chars])


def _neutralizar_fences(texto: str) -> str:
    """Torna inertes sequencias de crase que poderiam fechar um fenced code block.

    O retorno desta funcao e inserido dentro de blocos ```...``` em prompts do
    ExplorerAgent. Como o codigo-fonte vem de um repositorio sob auditoria (nao
    confiavel), um arquivo malicioso pode conter ``` para fechar a cerca e injetar
    instrucoes no LLM (prompt injection). Substituimos qualquer corrida de >=3
    crases por crases acompanhadas de um caractere zero-width, preservando a
    legibilidade do trecho sem permitir a quebra do fence."""
    if not texto or "```" not in texto:
        return texto
    return re.sub(r"`{3,}", lambda m: "`​" * len(m.group(0)), texto)


def imports_from_module(graph: CodeGraph, module_id: str) -> list[str]:
    """Lista os módulos que este módulo importa (saídas). Útil pra contexto local."""
    return [e.target.replace("module:", "") for e in graph.edges
            if e.source == module_id and e.tipo == "imports"][:20]


def members_of_module(graph: CodeGraph, module_id: str) -> tuple[list[Node], list[Node]]:
    """Devolve (classes, funções) que um módulo contém."""
    contidos_ids = {e.target for e in graph.edges if e.source == module_id and e.tipo == "contains"}
    classes = [n for n in graph.nodes if n.id in contidos_ids and n.tipo == "class"]
    funcoes = [n for n in graph.nodes if n.id in contidos_ids and n.tipo in ("function", "method")]
    return classes, funcoes


def _resolvedor_de_modulos(graph: CodeGraph):
    """f(alvo de import) -> id do nó de módulo, ou None (import externo/não resolvido).

    Os alvos de import são `module:<nome pontilhado ou caminho do import>`
    (`module:shop.base`, `module:./util`), nunca o id do nó de módulo, que é baseado
    no caminho do arquivo (`module:shop/base.py`).
    """
    modulos = graph.nodes_by_type("module")
    ids = {m.id for m in modulos}

    # Indice para resolver target de import (nome pontilhado / caminho relativo)
    # para o id real do node de modulo (que e baseado em caminho de arquivo).
    indice_por_sufixo: dict[str, str] = {}
    for m in modulos:
        rel = m.id[len("module:"):]  # ex.: backend/config.py
        sem_ext = rel.rsplit(".", 1)[0]  # backend/config
        chaves = {
            sem_ext.replace("/", "."),          # backend.config (import absoluto)
            sem_ext.rsplit("/", 1)[-1],         # config         (basename/stem)
            "./" + sem_ext.rsplit("/", 1)[-1],  # ./config       (import relativo JS)
        }
        for ch in chaves:
            indice_por_sufixo.setdefault(ch, m.id)

    def _resolver_target(t: str) -> str | None:
        if t in ids:
            return t
        nome = t[len("module:"):] if t.startswith("module:") else t
        for cand in (nome, "./" + nome.rsplit("/", 1)[-1], nome.rsplit(".", 1)[-1]):
            if cand in indice_por_sufixo:
                return indice_por_sufixo[cand]
        return None

    return _resolver_target


def _resolvedor_de_bases(graph: CodeGraph):
    """f(id da classe, alvo `class:?:<Base>`) -> id do nó da classe base, ou None.

    Casa pelo nome (inteiro ou, se pontilhado — `React.Component` —, o último
    componente). Entre homônimos vale o do MESMO arquivo; sem ele, só um candidato
    único (ambíguo → None: melhor sem aresta do que com a errada).
    """
    classes = graph.nodes_by_type("class")
    ids = {n.id for n in classes}
    por_nome: dict[str, list[Node]] = {}
    for n in classes:
        por_nome.setdefault(n.nome, []).append(n)

    def _resolver(origem: str, alvo: str) -> str | None:
        if alvo in ids:
            return alvo
        base = alvo[len("class:?:"):] if alvo.startswith("class:?:") else alvo.rsplit(":", 1)[-1]
        cands = por_nome.get(base) or por_nome.get(base.rsplit(".", 1)[-1]) or []
        arquivo = origem.split(":", 2)[1] if origem.count(":") >= 2 else ""
        mesmo_arquivo = [n for n in cands if n.arquivo == arquivo and n.id != origem]
        if mesmo_arquivo:
            return mesmo_arquivo[0].id
        outros = [n for n in cands if n.id != origem]
        return outros[0].id if len(outros) == 1 else None

    return _resolver


def build_order_bottom_up(graph: CodeGraph) -> list[Node]:
    """Topological sort dos modulos pelas arestas de import. Retorna a ordem
    bottom-up (folhas primeiro, raizes depois). Util para gerar a Secao 16.3
    do Blueprint (Ordem de Implementacao) deterministicamente, sem depender
    do LLM advinhar a sequencia."""
    modulos = graph.nodes_by_type("module")
    id_para_node = {m.id: m for m in modulos}
    indegree: dict[str, int] = {m.id: 0 for m in modulos}
    adjacencia: dict[str, list[str]] = {m.id: [] for m in modulos}
    _resolver_target = _resolvedor_de_modulos(graph)

    for e in graph.edges:
        if e.tipo != "imports":
            continue
        if e.source not in indegree:
            continue
        alvo = _resolver_target(e.target)
        if alvo is not None and alvo != e.source:
            adjacencia[alvo].append(e.source)
            indegree[e.source] += 1

    fila = [mid for mid, deg in indegree.items() if deg == 0]
    fila.sort()
    ordem: list[Node] = []
    while fila:
        atual = fila.pop(0)
        ordem.append(id_para_node[atual])
        for vizinho in adjacencia.get(atual, []):
            indegree[vizinho] -= 1
            if indegree[vizinho] == 0:
                fila.append(vizinho)
        fila.sort()

    # Modulos restantes (envolvidos em ciclos) entram no fim
    ja_inseridos = {n.id for n in ordem}
    for m in modulos:
        if m.id not in ja_inseridos:
            ordem.append(m)
    return ordem


def save_graph_to_disk(graph: CodeGraph, target_dir: str | Path) -> str:
    """Persiste o grafo em <target_dir>/code_graph.json para reuso por chat e auditorias."""
    target_dir = Path(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    path = target_dir / "code_graph.json"
    payload = graph.to_dict()
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(path)


def load_graph_from_disk(target_dir: str | Path) -> CodeGraph | None:
    """Recupera grafo previamente salvo em <target_dir>/code_graph.json. Devolve None se ausente."""
    path = Path(target_dir) / "code_graph.json"
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        logger.warning(f"load_graph_from_disk: JSON inválido em {path}: {e}")
        return None
    g = CodeGraph()
    g.parser_usado = payload.get("parser_usado", "regex")
    g.arquivos_analisados = payload.get("arquivos_analisados", 0)
    g.arquivos_ignorados = payload.get("arquivos_ignorados", 0)
    for nd in payload.get("nodes", []):
        g.add_node(Node(**{k: v for k, v in nd.items() if k in Node.__dataclass_fields__}))
    for ed in payload.get("edges", []):
        g.add_edge(Edge(**{k: v for k, v in ed.items() if k in Edge.__dataclass_fields__}))
    return g


def graph_to_json_compact(graph: CodeGraph, max_nodes: int = 80) -> str:
    """JSON compacto para injetar em prompts. Limita nodes para não estourar contexto."""
    nodes_principais = (
        graph.nodes_by_type("module")[:30]
        + sorted(graph.nodes_by_type("class"), key=lambda c: "." in c.nome)[:25]
        + graph.nodes_by_type("function")[:25]
    )[:max_nodes]
    edges_relevantes = []
    ids = {n.id for n in nodes_principais}
    # search#23: os alvos de import (`module:shop.base`) e de herança (`class:?:Base`)
    # nunca são ids de nós — sem resolvê-los, nenhuma aresta passava no filtro.
    resolver_modulo = _resolvedor_de_modulos(graph)
    resolver_base = _resolvedor_de_bases(graph)
    vistas: set[tuple[str, str, str]] = set()
    for e in graph.edges:
        if e.source not in ids:
            continue
        if e.tipo == "imports":
            alvo = resolver_modulo(e.target)
        elif e.tipo == "inherits":
            alvo = resolver_base(e.source, e.target)
        else:
            continue
        chave = (e.source, alvo, e.tipo)
        if alvo is None or alvo == e.source or alvo not in ids or chave in vistas:
            continue
        vistas.add(chave)
        edges_relevantes.append({"source": e.source, "target": alvo, "tipo": e.tipo})
        if len(edges_relevantes) >= 200:
            break
    payload = {
        "totais": graph.to_dict()["totais"],
        "parser_usado": graph.parser_usado,
        "nodes": [
            {"id": n.id, "tipo": n.tipo, "nome": n.nome,
             "arquivo": n.arquivo, "linha": n.linha_inicio,
             "assinatura": (n.assinatura or "")[:120]}
            for n in nodes_principais
        ],
        "edges": edges_relevantes,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)
