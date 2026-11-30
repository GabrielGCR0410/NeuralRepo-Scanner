"""Etapa 4 (busca) — regressões do knowledge graph (`backend/code_graph.py`).

search#22: o parser Python (`ast.walk`) transformava toda classe ANINHADA (o `class
Meta:` de cada model do Django) num nó de classe do MÓDULO com o id
`class:<arquivo>:Meta` — ids repetidos, 'Meta, Meta, Meta' nas classes do módulo e
no 'Classes Principais' do resumo que vai ao LLM.
search#11: no parser regex (JS/TS/Go/...) a `linha_inicio` caía na linha em branco
acima da declaração (mesmo bug de agents-b#0, corrigido na etapa 3).
search#23: `graph_to_json_compact` nunca emitia aresta de import/herança: os alvos
(`module:shop.base`, `class:?:Base`) não eram resolvidos para ids de nós.
"""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from backend.code_graph import (
    build_graph, members_of_module, graph_summary_md, extract_node_source,
    graph_to_json_compact,
)


def _escrever(raiz: Path, rel: str, conteudo: str) -> None:
    p = raiz / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(conteudo.encode("utf-8"))


# ---------------------------------------------------------------------------
# search#22 — classes aninhadas (Django `class Meta`) no parser Python
# ---------------------------------------------------------------------------

_MODELS_DJANGO = '''from django.db import models

from shop.base import BaseModel


class Cliente(BaseModel):
    nome = models.CharField(max_length=80)

    class Meta:
        ordering = ["nome"]

    def __str__(self):
        return self.nome


class Produto(BaseModel):
    preco = models.DecimalField()

    class Meta:
        verbose_name = "produto"


class Pedido(BaseModel):
    cliente = models.ForeignKey(Cliente, on_delete=models.CASCADE)

    class Meta:
        verbose_name = "pedido"

        class Interna:
            pass

    @property
    def total(self):
        return 0

    @total.setter
    def total(self, valor):
        pass
'''

_BASE = '''from django.db import models


class BaseModel(models.Model):
    criado = models.DateTimeField(auto_now_add=True)

    class Meta:
        abstract = True
'''


def _repo_django(raiz: Path) -> Path:
    _escrever(raiz, "shop/__init__.py", "")
    _escrever(raiz, "shop/base.py", _BASE)
    _escrever(raiz, "shop/models.py", _MODELS_DJANGO)
    return raiz


def test_classes_aninhadas_nao_geram_ids_repetidos(tmp_path: Path):
    g = build_graph(_repo_django(tmp_path))

    repetidos = {i: n for i, n in Counter(n.id for n in g.nodes).items() if n > 1}
    assert repetidos == {}


def test_classe_aninhada_qualificada_e_contida_na_classe_externa(tmp_path: Path):
    g = build_graph(_repo_django(tmp_path))

    classes = {n.nome: n for n in g.nodes if n.tipo == "class" and n.arquivo == "shop/models.py"}
    assert set(classes) == {"Cliente", "Produto", "Pedido", "Cliente.Meta", "Produto.Meta",
                            "Pedido.Meta", "Pedido.Meta.Interna"}
    assert classes["Pedido.Meta"].id == "class:shop/models.py:Pedido.Meta"
    assert classes["Cliente.Meta"].linha_inicio == 9
    assert classes["Pedido.Meta.Interna"].linha_inicio == 29

    contem = {(e.source, e.target) for e in g.edges if e.tipo == "contains"}
    assert ("class:shop/models.py:Pedido", "class:shop/models.py:Pedido.Meta") in contem
    assert ("class:shop/models.py:Pedido.Meta", "class:shop/models.py:Pedido.Meta.Interna") in contem
    assert not [t for s, t in contem if s == "module:shop/models.py" and "Meta" in t]

    # O módulo contém só as classes de verdade (antes: ... 'Meta', 'Meta', 'Meta').
    cls_mod, _funcs = members_of_module(g, "module:shop/models.py")
    assert [c.nome for c in cls_mod] == ["Cliente", "Produto", "Pedido"]


def test_metodos_de_classe_aninhada_e_property_um_no_por_metodo(tmp_path: Path):
    g = build_graph(_repo_django(tmp_path))

    metodos = [n.nome for n in g.nodes if n.tipo == "method" and n.arquivo == "shop/models.py"]
    assert sorted(metodos) == ["Cliente.__str__", "Pedido.total"]   # getter + setter: um nó


def test_resumo_lista_as_classes_do_modulo_antes_das_aninhadas(tmp_path: Path):
    g = build_graph(_repo_django(tmp_path))

    resumo = graph_summary_md(g, max_classes=4)
    principais = resumo.split("## Classes Principais", 1)[1]
    nomes = [linha.split("**")[1] for linha in principais.strip().splitlines()]
    assert nomes == ["BaseModel", "Cliente", "Produto", "Pedido"]
    assert "Meta" not in principais


def test_classe_em_bloco_condicional_do_modulo_continua_do_modulo(tmp_path: Path):
    """`try/except ImportError` e `if TYPE_CHECKING` no topo: a classe é do módulo
    (o `ast.walk` antigo já a achava; o novo percurso não pode perdê-la)."""
    _escrever(tmp_path, "compat.py", (
        "try:\n"                                  # 1
        "    from rapido import Parser\n"         # 2
        "except ImportError:\n"                   # 3
        "    class Parser:\n"                     # 4
        "        def ler(self):\n"                # 5
        "            pass\n"                      # 6
        "\n"                                      # 7
        "if True:\n"                              # 8
        "    class Config:\n"                     # 9
        "        class Meta:\n"                   # 10
        "            pass\n"))                    # 11
    g = build_graph(tmp_path)

    cls_mod, _ = members_of_module(g, "module:compat.py")
    assert sorted((c.nome, c.linha_inicio) for c in cls_mod) == [("Config", 9), ("Parser", 4)]
    assert ("method", "Parser.ler") in {(n.tipo, n.nome) for n in g.nodes}
    assert "class:compat.py:Config.Meta" in {n.id for n in g.nodes}
    imports = [e.target for e in g.edges if e.tipo == "imports"]
    assert imports == ["module:rapido"]


def test_classes_locais_de_funcoes_nao_colidem(tmp_path: Path):
    """Classe definida dentro de função (fábricas, testes) é qualificada pela função
    e contida nela — duas funções com `class Fake` não geram o mesmo id."""
    _escrever(tmp_path, "fabrica.py", (
        "def criar_a():\n"
        "    class Fake:\n"
        "        pass\n"
        "    return Fake\n"
        "\n"
        "\n"
        "def criar_b():\n"
        "    class Fake:\n"
        "        pass\n"
        "    return Fake\n"
        "\n"
        "\n"
        "class Servico:\n"
        "    def montar(self):\n"
        "        class Local:\n"
        "            pass\n"
        "        return Local\n"))
    g = build_graph(tmp_path)

    classes = {n.id: n for n in g.nodes if n.tipo == "class"}
    assert set(classes) == {"class:fabrica.py:criar_a.Fake", "class:fabrica.py:criar_b.Fake",
                            "class:fabrica.py:Servico", "class:fabrica.py:Servico.montar.Local"}
    contem = {(e.source, e.target) for e in g.edges if e.tipo == "contains"}
    assert ("function:fabrica.py:criar_a", "class:fabrica.py:criar_a.Fake") in contem
    assert ("method:fabrica.py:Servico.montar", "class:fabrica.py:Servico.montar.Local") in contem
    cls_mod, funcs = members_of_module(g, "module:fabrica.py")
    assert [c.nome for c in cls_mod] == ["Servico"]
    assert [f.nome for f in funcs] == ["criar_a", "criar_b"]


# ---------------------------------------------------------------------------
# search#11 — linha do parser regex (já corrigido na etapa 3 como agents-b#0)
# ---------------------------------------------------------------------------

_APP_JS = ("import x from './x';\n"      # 1
           "\n"                          # 2
           "\n"                          # 3
           "function handler(req) {\n"   # 4
           "  return req;\n"             # 5
           "}\n"                         # 6
           "\n"                          # 7
           "\n"                          # 8
           "class Foo {\n"               # 9
           "  run() {}\n"                # 10
           "}\n")
_TYPES_TS = ("\n"                        # 1
             "export interface Props {\n"  # 2
             "  a: number;\n"            # 3
             "}\n"                       # 4
             "\n"                        # 5
             "\n"                        # 6
             "export class Service {\n"  # 7
             "}\n"                       # 8
             "\n"                        # 9
             "export function loadIt() {}\n")  # 10


def test_linha_do_parser_regex_ignora_linhas_em_branco_acima(tmp_path: Path):
    _escrever(tmp_path, "src/app.js", _APP_JS)
    _escrever(tmp_path, "src/types.ts", _TYPES_TS)
    g = build_graph(tmp_path)

    linhas = {n.id: n.linha_inicio for n in g.nodes}
    assert linhas["class:src/app.js:Foo"] == 9
    assert linhas["function:src/app.js:handler"] == 4
    assert linhas["class:src/types.ts:Props"] == 2
    assert linhas["class:src/types.ts:Service"] == 7
    assert linhas["function:src/types.ts:loadIt"] == 10

    foo = next(n for n in g.nodes if n.id == "class:src/app.js:Foo")
    assert extract_node_source(foo, tmp_path).startswith("class Foo {")
    assert "`src/app.js:9`" in graph_summary_md(g)


# ---------------------------------------------------------------------------
# search#23 — graph_to_json_compact sem nenhuma aresta de import/herança
# ---------------------------------------------------------------------------

def _repo_misto(raiz: Path) -> Path:
    _repo_django(raiz)
    _escrever(raiz, "shop/views.py", "import shop.models\nfrom shop import base\n\n\ndef listar():\n    pass\n")
    _escrever(raiz, "src/b.js", "export class Base {}\n")
    _escrever(raiz, "src/a.js", "import { Base } from './b';\n\nclass Filho extends Base {}\n")
    return raiz


def test_json_compacto_resolve_imports_e_herancas_para_ids_de_nos(tmp_path: Path):
    g = build_graph(_repo_misto(tmp_path))
    # Antes: 'edges': [] (alvos 'module:shop.base' e 'class:?:BaseModel' nunca são ids).
    assert {e.target for e in g.edges if e.tipo == "imports"} >= {"module:shop.base", "module:./b"}

    payload = json.loads(graph_to_json_compact(g))

    arestas = {(e["source"], e["target"], e["tipo"]) for e in payload["edges"]}
    assert arestas == {
        ("module:shop/models.py", "module:shop/base.py", "imports"),
        ("module:shop/views.py", "module:shop/models.py", "imports"),
        ("class:shop/models.py:Cliente", "class:shop/base.py:BaseModel", "inherits"),
        ("class:shop/models.py:Produto", "class:shop/base.py:BaseModel", "inherits"),
        ("class:shop/models.py:Pedido", "class:shop/base.py:BaseModel", "inherits"),
        ("module:src/a.js", "module:src/b.js", "imports"),
        ("class:src/a.js:Filho", "class:src/b.js:Base", "inherits"),
    }
    ids = {n["id"] for n in payload["nodes"]}
    assert all(s in ids and t in ids for s, t, _ in arestas)
    assert len(payload["edges"]) == len(arestas)   # sem aresta repetida


def test_json_compacto_heranca_ambigua_nao_vira_aresta(tmp_path: Path):
    """Base com o mesmo nome em dois OUTROS arquivos: sem como saber qual — sem aresta
    (a do mesmo arquivo, se houver, é a escolhida)."""
    _escrever(tmp_path, "a.py", "class Base:\n    pass\n")
    _escrever(tmp_path, "b.py", "class Base:\n    pass\n")
    _escrever(tmp_path, "c.py", "class Filho(Base):\n    pass\n")
    _escrever(tmp_path, "d.py", "class Base:\n    pass\n\n\nclass Neto(Base):\n    pass\n")
    g = build_graph(tmp_path)

    arestas = {(e["source"], e["target"]) for e in json.loads(graph_to_json_compact(g))["edges"]
               if e["tipo"] == "inherits"}
    assert arestas == {("class:d.py:Neto", "class:d.py:Base")}
