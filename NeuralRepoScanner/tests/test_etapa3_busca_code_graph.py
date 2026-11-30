"""Etapa 3 (busca) — regressões do knowledge graph (`backend/code_graph.py`).

search#13: arquivo Python salvo com BOM UTF-8 sumia do grafo (o texto começava com
U+FEFF e o `ast.parse` falhava) mas era contado como analisado.
agents-b#0: no parser regex (JS/TS/Go/...), `^\\s*` atravessava linhas em branco e a
`linha_inicio` apontava para a linha VAZIA acima da declaração (evidência errada na
matriz de rastreabilidade do Tracer); `export default function/class` não era extraído.
"""
from __future__ import annotations

import codecs
from pathlib import Path

from backend.code_graph import build_graph, members_of_module, imports_from_module


def _escrever(raiz: Path, rel: str, conteudo: bytes) -> None:
    p = raiz / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(conteudo)


def _nos(g, arquivo: str) -> list[tuple[str, str, int]]:
    """(tipo, nome, linha_inicio) dos nós de um arquivo, na ordem do grafo."""
    return [(n.tipo, n.nome, n.linha_inicio) for n in g.nodes if n.arquivo == arquivo]


# ---------------------------------------------------------------------------
# search#13 — BOM UTF-8 (e UTF-16) em arquivos Python
# ---------------------------------------------------------------------------

def test_python_com_bom_utf8_entra_no_grafo(tmp_path: Path):
    _escrever(tmp_path, "bom.py", codecs.BOM_UTF8 + b"import os\n\ndef with_bom():\n    pass\n")
    _escrever(tmp_path, "ok.py", b"def ok():\n    return 1\n")

    g = build_graph(tmp_path)

    assert _nos(g, "bom.py") == [("module", "bom", 1), ("function", "with_bom", 3)]
    assert imports_from_module(g, "module:bom.py") == ["os"]
    assert g.arquivos_analisados == 2
    assert g.arquivos_ignorados == 0


def test_python_com_bom_utf16_entra_no_grafo(tmp_path: Path):
    """`Out-File` do PowerShell 5.1 grava UTF-16 LE com BOM por padrão."""
    _escrever(tmp_path, "u16.py", "import sys\n\nclass Pedido:\n    pass\n".encode("utf-16"))

    g = build_graph(tmp_path)

    assert _nos(g, "u16.py") == [("module", "u16", 1), ("class", "Pedido", 3)]
    assert imports_from_module(g, "module:u16.py") == ["sys"]


def test_bom_nao_esconde_declaracao_da_primeira_linha_no_parser_regex(tmp_path: Path):
    _escrever(tmp_path, "a.js", codecs.BOM_UTF8 + b"class Carrinho {}\nfunction total() {}\n")

    g = build_graph(tmp_path)

    assert _nos(g, "a.js") == [("module", "a", 1), ("class", "Carrinho", 1), ("function", "total", 2)]


def test_python_que_nao_parseia_conta_como_ignorado_nao_analisado(tmp_path: Path):
    _escrever(tmp_path, "ok.py", b"def ok():\n    return 1\n")
    _escrever(tmp_path, "quebrado.py", b"def quebrado(:\n    pass\n")
    _escrever(tmp_path, "nulos.py", b"x = 1\x00\n")

    g = build_graph(tmp_path)

    assert _nos(g, "quebrado.py") == [] and _nos(g, "nulos.py") == []
    assert g.arquivos_analisados == 1
    assert g.arquivos_ignorados == 2
    d = g.to_dict()
    assert d["totais"]["modulos"] == d["arquivos_analisados"] == 1


def test_python_vazio_continua_analisado_sem_no(tmp_path: Path):
    """`__init__.py` vazio não é falha de parse: segue analisado (comportamento anterior)."""
    _escrever(tmp_path, "pkg/__init__.py", b"")
    _escrever(tmp_path, "pkg/m.py", b"def f():\n    pass\n")

    g = build_graph(tmp_path)

    assert g.arquivos_analisados == 2 and g.arquivos_ignorados == 0
    classes, funcoes = members_of_module(g, "module:pkg/m.py")
    assert [f.nome for f in funcoes] == ["f"]


# ---------------------------------------------------------------------------
# agents-b#0 — linha da declaração no parser regex + `export default`
# ---------------------------------------------------------------------------

_FIXTURE_LINHAS = {
    "src/cart.js": b"import x from 'y';\n\nexport class CarrinhoCompras {\n  total() { return 1; }\n}\n"
                   b"\n\nexport function aplicarDesconto(v) {\n  return v;\n}\n",
    "src/models.ts": b"import { a } from 'b';\n\nexport interface Pagamento {\n  valor: number;\n}\n",
    "main.go": b"package main\n\nimport \"fmt\"\n\n\ntype Cliente struct {\n  Nome string\n}\n",
    "src/win.js": b"const a = 1;\r\n\r\nfunction estornarPagamento(x) {\r\n return x;\r\n}\r\n",
    "src/App.jsx": b"import React from 'react';\n\nexport default function CheckoutPage() {\n  return null;\n}\n",
    "src/View.jsx": b"\n\nexport default class CarrinhoView extends Base {\n}\n",
    "src/first.js": b"function primeira() {}\nfunction segunda() {}\n",
    "Pedido.java": b"package app;\n\nimport java.util.List;\n\n\npublic class Pedido extends Base {\n\n"
                   b"    public void salvar() {\n    }\n}\n",
    "Conta.cs": b"using System;\n\n\nclass Conta : Base {\n\n    public void Depositar() {\n    }\n}\n",
    "loja.php": b"<?php\n\nuse App\\Models;\n\n\nclass Loja extends Base {\n\n    function vender() {}\n}\n",
    "carrinho.rb": b"require 'json'\n\n\nclass Carrinho < Base\n\n  def total\n  end\nend\n",
    "lib.rs": b"use std::io;\n\n\npub struct Cfg {}\n\n\npub fn api() {}\n",
}


def _repo_linhas(tmp_path: Path) -> Path:
    for rel, conteudo in _FIXTURE_LINHAS.items():
        _escrever(tmp_path, rel, conteudo)
    return tmp_path


def test_linha_inicio_e_a_da_declaracao_nao_a_linha_em_branco(tmp_path: Path):
    g = build_graph(_repo_linhas(tmp_path))

    simbolos = {(n.arquivo, n.nome): n.linha_inicio for n in g.nodes if n.tipo != "module"}
    assert simbolos[("src/cart.js", "CarrinhoCompras")] == 3
    assert simbolos[("src/cart.js", "aplicarDesconto")] == 8
    assert simbolos[("src/models.ts", "Pagamento")] == 3
    assert simbolos[("main.go", "Cliente")] == 6
    assert simbolos[("src/win.js", "estornarPagamento")] == 3      # CRLF
    assert simbolos[("src/first.js", "primeira")] == 1
    assert simbolos[("src/first.js", "segunda")] == 2
    assert simbolos[("Pedido.java", "Pedido")] == 6
    assert simbolos[("Pedido.java", "salvar")] == 8
    assert simbolos[("Conta.cs", "Conta")] == 4
    assert simbolos[("Conta.cs", "Depositar")] == 6
    assert simbolos[("loja.php", "Loja")] == 6
    assert simbolos[("loja.php", "vender")] == 8
    assert simbolos[("carrinho.rb", "Carrinho")] == 4
    assert simbolos[("carrinho.rb", "total")] == 6
    assert simbolos[("lib.rs", "Cfg")] == 4
    assert simbolos[("lib.rs", "api")] == 7


def test_export_default_function_e_class_entram_no_grafo(tmp_path: Path):
    g = build_graph(_repo_linhas(tmp_path))

    assert ("function", "CheckoutPage", 3) in _nos(g, "src/App.jsx")
    assert ("class", "CarrinhoView", 3) in _nos(g, "src/View.jsx")
    herancas = {(e.source, e.target) for e in g.edges if e.tipo == "inherits"}
    assert ("class:src/View.jsx:CarrinhoView", "class:?:Base") in herancas


def test_toda_linha_inicio_do_parser_regex_contem_o_simbolo(tmp_path: Path):
    """Invariante que o Tracer assume: a linha citada contém o nome do símbolo."""
    raiz = _repo_linhas(tmp_path)
    g = build_graph(raiz)

    simbolos = [n for n in g.nodes if n.tipo != "module"]
    assert len(simbolos) >= 19
    for n in simbolos:
        linhas = (raiz / n.arquivo).read_bytes().decode("utf-8").splitlines()
        assert n.nome.split(".")[-1] in linhas[n.linha_inicio - 1], (n.arquivo, n.nome, n.linha_inicio)


def test_tracer_cita_a_linha_da_declaracao(tmp_path: Path):
    from backend.agents.tracer_agent import TracerAgent

    raiz = _repo_linhas(tmp_path)
    g = build_graph(raiz)
    entidades = ["CarrinhoCompras", "Cliente", "CheckoutPage", "CarrinhoView", "Pagamento"]
    out = TracerAgent({"_graph": g.to_dict()}, {"entidades": [{"nome": e} for e in entidades]}).run()

    por_requisito = {r["requisito"]: r["evidencias"] for r in out["rows"]}
    for ent in entidades:
        evs = [e for e in por_requisito[f"Entidade: {ent}"] if e["nome"] == ent]
        assert evs, f"{ent} ficou órfã: {por_requisito[f'Entidade: {ent}']}"
        linhas = (raiz / evs[0]["arquivo"]).read_bytes().decode("utf-8").splitlines()
        assert ent in linhas[evs[0]["linha"] - 1], (ent, evs[0])


# ---------------------------------------------------------------------------
# search#12 — regras por linguagem no parser regex (o único parser não-Python:
# tree_sitter_languages não está instalado)
# ---------------------------------------------------------------------------

def _grafo_de(tmp_path: Path, rel: str, codigo: str):
    _escrever(tmp_path, rel, codigo.encode("utf-8"))
    g = build_graph(tmp_path)
    return g


def _resumo(g, rel: str) -> dict:
    """Nós (tipo, nome, linha), imports e heranças de um arquivo — para comparação exata."""
    nos = sorted((n.tipo, n.nome, n.linha_inicio) for n in g.nodes if n.arquivo == rel and n.tipo != "module")
    imports = sorted(imports_from_module(g, f"module:{rel}"))
    herancas = sorted((e.source.split(":", 2)[-1], e.target) for e in g.edges
                      if e.tipo == "inherits" and e.source.startswith(f"class:{rel}:"))
    return {"nos": nos, "imports": imports, "herancas": herancas}


def test_c_funcoes_structs_e_includes(tmp_path: Path):
    codigo = (
        '#include <stdio.h>\n'                   # 1
        '#include "util.h"\n'                    # 2
        '\n'                                     # 3
        'struct Ponto {\n'                       # 4
        '    int x;\n'                           # 5
        '};\n'                                   # 6
        '\n'                                     # 7
        'static int helper(int x) { return x; }\n'   # 8
        '\n'                                     # 9
        'int main(int argc, char **argv) {\n'    # 10
        '    struct Ponto p = {0};\n'            # 11
        '    if (argc > 1) {\n'                  # 12
        '        return helper(argc);\n'         # 13
        '    }\n'                                # 14
        '    while (argc--) {\n'                 # 15
        '    }\n'                                # 16
        '    return 0;\n'                        # 17
        '}\n'                                    # 18
        '\n'                                     # 19
        'int prototipo(int x);\n'                # 20
        '\n'                                     # 21
        'static char *\n'                        # 22
        'nome_gnu (void)\n'                      # 23
        '{\n'                                    # 24
        '    return "x";\n'                      # 25
        '}\n'                                    # 26
    )
    g = _grafo_de(tmp_path, "main.c", codigo)

    assert _resumo(g, "main.c") == {
        "nos": [("class", "Ponto", 4), ("function", "helper", 8), ("function", "main", 10),
                ("function", "nome_gnu", 23)],
        "imports": ["stdio.h", "util.h"],
        "herancas": [],
    }


def test_cpp_base_depois_do_especificador_de_acesso_e_metodos_qualificados(tmp_path: Path):
    codigo = (
        '#include "base.hpp"\n'                                  # 1
        '#include <vector>\n'                                    # 2
        '\n'                                                     # 3
        'namespace app {\n'                                      # 4
        '\n'                                                     # 5
        'class Foo : public Bar {\n'                             # 6
        'public:\n'                                              # 7
        '    void run();\n'                                      # 8
        '};\n'                                                   # 9
        '\n'                                                     # 10
        'template <typename T>\n'                                # 11
        'class Box final : public std::vector<T>, private Outro {\n'  # 12
        '};\n'                                                   # 13
        '\n'                                                     # 14
        'void Foo::run() {\n'                                    # 15
        '    if constexpr (true) {\n'                            # 16
        '    }\n'                                                # 17
        '}\n'                                                    # 18
        '\n'                                                     # 19
        'Foo::Foo(int x) : x_(x) {\n'                            # 20
        '}\n'                                                    # 21
        '\n'                                                     # 22
        'std::vector<int> Foo::itens() const {\n'                # 23
        '    return {};\n'                                       # 24
        '}\n'                                                    # 25
        '\n'                                                     # 26
        'class Adiantada;\n'                                     # 27
        '\n'                                                     # 28
        '}  // namespace app\n'                                  # 29
    )
    g = _grafo_de(tmp_path, "foo.cpp", codigo)

    assert _resumo(g, "foo.cpp") == {
        "nos": [("class", "Box", 12), ("class", "Foo", 6), ("method", "Foo.Foo", 20),
                ("method", "Foo.itens", 23), ("method", "Foo.run", 15)],
        "imports": ["base.hpp", "vector"],
        "herancas": [("Box", "class:?:std::vector"), ("Foo", "class:?:Bar")],
    }


def test_go_bloco_de_imports_structs_interfaces_e_receivers(tmp_path: Path):
    codigo = (
        'package main\n'                                         # 1
        '\n'                                                     # 2
        'import (\n'                                             # 3
        '\t"fmt"\n'                                              # 4
        '\tnethttp "net/http"\n'                                 # 5
        ')\n'                                                    # 6
        '\n'                                                     # 7
        'import "os"\n'                                          # 8
        '\n'                                                     # 9
        'type Server struct{}\n'                                 # 10
        '\n'                                                     # 11
        'type Store interface {\n'                               # 12
        '\tGet() error\n'                                        # 13
        '}\n'                                                    # 14
        '\n'                                                     # 15
        'type Pilha[T any] struct {\n'                           # 16
        '}\n'                                                    # 17
        '\n'                                                     # 18
        'func (s *Server) Start() error { return nil }\n'        # 19
        '\n'                                                     # 20
        'func (p *Pilha[T]) Push(v T) {}\n'                      # 21
        '\n'                                                     # 22
        'func main() { fmt.Println("x") }\n'                     # 23
    )
    g = _grafo_de(tmp_path, "server.go", codigo)

    assert _resumo(g, "server.go") == {
        "nos": [("class", "Pilha", 16), ("class", "Server", 10), ("class", "Store", 12),
                ("function", "Push", 21), ("function", "Start", 19), ("function", "main", 23)],
        "imports": ["fmt", "net/http", "os"],
        "herancas": [],
    }


def test_kotlin_fun_import_sem_ponto_e_virgula_e_heranca(tmp_path: Path):
    codigo = (
        'package app\n'                                                  # 1
        '\n'                                                             # 2
        'import kotlinx.coroutines.launch\n'                             # 3
        'import java.util.*\n'                                           # 4
        '\n'                                                             # 5
        'data class Pedido(val id: Int) : Entidade(id), Serializable\n'  # 6
        '\n'                                                             # 7
        'class Repo : BaseRepo() {\n'                                    # 8
        '    fun load(): Int = 1\n'                                      # 9
        '\n'                                                             # 10
        '    suspend fun salvar(p: Pedido) {}\n'                         # 11
        '}\n'                                                            # 12
        '\n'                                                             # 13
        'object Registro\n'                                              # 14
        '\n'                                                             # 15
        'fun String.limpar(): String = trim()\n'                         # 16
        '\n'                                                             # 17
        'fun <T> main() {}\n'                                            # 18
    )
    g = _grafo_de(tmp_path, "App.kt", codigo)

    assert _resumo(g, "App.kt") == {
        "nos": [("class", "Pedido", 6), ("class", "Registro", 14), ("class", "Repo", 8),
                ("function", "limpar", 16), ("function", "load", 9), ("function", "main", 18),
                ("function", "salvar", 11)],
        "imports": ["java.util", "kotlinx.coroutines.launch"],
        "herancas": [("Pedido", "class:?:Entidade"), ("Repo", "class:?:BaseRepo")],
    }


def test_swift_func_import_e_tipos(tmp_path: Path):
    codigo = (
        'import Foundation\n'                                     # 1
        '@testable import MeuApp\n'                               # 2
        '\n'                                                      # 3
        '@MainActor\n'                                            # 4
        'final class ViewModel: ObservableObject {\n'             # 5
        '    @Published var itens: [String] = []\n'               # 6
        '\n'                                                      # 7
        '    func refresh() {}\n'                                 # 8
        '\n'                                                      # 9
        '    class func criar() -> ViewModel { ViewModel() }\n'   # 10
        '}\n'                                                     # 11
        '\n'                                                      # 12
        'struct Ponto {\n'                                        # 13
        '    var x: Int\n'                                        # 14
        '}\n'                                                     # 15
        '\n'                                                      # 16
        'protocol Repositorio {\n'                                # 17
        '    func buscar() -> [String]\n'                         # 18
        '}\n'                                                     # 19
        '\n'                                                      # 20
        'private func helper<T>(_ v: T) {}\n'                     # 21
    )
    g = _grafo_de(tmp_path, "View.swift", codigo)

    assert _resumo(g, "View.swift") == {
        "nos": [("class", "Ponto", 13), ("class", "Repositorio", 17), ("class", "ViewModel", 5),
                ("function", "buscar", 18), ("function", "criar", 10), ("function", "helper", 21),
                ("function", "refresh", 8)],
        "imports": ["Foundation", "MeuApp"],
        "herancas": [("ViewModel", "class:?:ObservableObject")],
    }


def test_rust_pub_crate_e_use_agrupado(tmp_path: Path):
    codigo = (
        'use std::io;\n'                                   # 1
        'use std::collections::{HashMap, HashSet};\n'      # 2
        '\n'                                               # 3
        'pub struct Cfg {}\n'                              # 4
        '\n'                                               # 5
        'pub(crate) enum Modo { A, B }\n'                  # 6
        '\n'                                               # 7
        'pub(crate) fn internal() {}\n'                    # 8
        '\n'                                               # 9
        'pub async fn api() {}\n'                          # 10
        '\n'                                               # 11
        'impl Cfg {\n'                                     # 12
        '    pub const fn novo() -> Self { Cfg {} }\n'     # 13
        '}\n'                                              # 14
    )
    g = _grafo_de(tmp_path, "lib.rs", codigo)

    assert _resumo(g, "lib.rs") == {
        "nos": [("class", "Cfg", 4), ("class", "Modo", 6), ("function", "api", 10),
                ("function", "internal", 8), ("function", "novo", 13)],
        "imports": ["std::collections", "std::io"],
        "herancas": [],
    }


def test_js_require_reexport_import_dinamico_e_funcoes_atribuidas(tmp_path: Path):
    codigo = (
        "import React from 'react';\n"                          # 1
        "import { a,\n"                                         # 2
        "  b } from './utils';\n"                               # 3
        "const fs = require('fs');\n"                           # 4
        "export * from './reexp';\n"                            # 5
        "export { c } from './c';\n"                            # 6
        "const Lazy = React.lazy(() => import('./Lazy'));\n"    # 7
        "\n"                                                    # 8
        "export const handler = async (req) => {};\n"           # 9
        "const legacy = function (x) {};\n"                     # 10
        "const dobro = x => x * 2;\n"                           # 11
        "function plain(a) {}\n"                                # 12
        "function* gerador() {}\n"                              # 13
        "\n"                                                    # 14
        "class Foo extends Bar {}\n"                            # 15
    )
    g = _grafo_de(tmp_path, "src/app.js", codigo)

    assert _resumo(g, "src/app.js") == {
        "nos": [("class", "Foo", 15), ("function", "dobro", 11), ("function", "gerador", 13),
                ("function", "handler", 9), ("function", "legacy", 10), ("function", "plain", 12)],
        "imports": ["./Lazy", "./c", "./reexp", "./utils", "fs", "react"],
        "herancas": [("Foo", "class:?:Bar")],
    }


def test_js_export_default_class_com_metodos(tmp_path: Path):
    codigo = (
        "import React from 'react';\n"                              # 1
        "\n"                                                        # 2
        "export default class Widget extends React.Component {\n"   # 3
        "  static defaultProps = {};\n"                             # 4
        "\n"                                                        # 5
        "  render() { return <div>{this.props.x}</div>; }\n"        # 6
        "\n"                                                        # 7
        "  async load() {\n"                                        # 8
        "    const re = /^\\d{3}}$/;\n"                             # 9
        "    return re.test('}');\n"                                # 10
        "  }\n"                                                     # 11
        "\n"                                                        # 12
        "  handleClick = () => {\n"                                 # 13
        "    this.setState({ ok: true });\n"                        # 14
        "  };\n"                                                    # 15
        "\n"                                                        # 16
        "  get total() {\n"                                         # 17
        "    return { render() {} };\n"                             # 18
        "  }\n"                                                     # 19
        "\n"                                                        # 20
        "  #privado() {}\n"                                         # 21
        "}\n"                                                       # 22
        "\n"                                                        # 23
        "Widget.propTypes = {};\n"                                  # 24
    )
    g = _grafo_de(tmp_path, "src/widget.jsx", codigo)

    assert _resumo(g, "src/widget.jsx") == {
        "nos": [("class", "Widget", 3), ("method", "Widget.#privado", 21), ("method", "Widget.handleClick", 13),
                ("method", "Widget.load", 8), ("method", "Widget.render", 6), ("method", "Widget.total", 17)],
        "imports": ["react"],
        "herancas": [("Widget", "class:?:React.Component")],
    }
    widget = next(n for n in g.nodes if n.id == "class:src/widget.jsx:Widget")
    assert widget.linha_fim == 22
    contidos = {e.target for e in g.edges if e.source == widget.id and e.tipo == "contains"}
    assert contidos == {f"method:src/widget.jsx:Widget.{m}"
                        for m in ("#privado", "handleClick", "load", "render", "total")}


def test_ts_generics_heranca_de_interface_type_com_default_e_metodos(tmp_path: Path):
    codigo = (
        'import { Base } from "./base";\n'                        # 1
        "import type { Tipo } from './tipos';\n"                  # 2
        "\n"                                                      # 3
        "export interface Props<T> extends Base<T> {\n"           # 4
        "  x: T;\n"                                               # 5
        "  buscar(): Promise<T>;\n"                               # 6
        "}\n"                                                     # 7
        "\n"                                                      # 8
        "export type Maybe<T = string> = T | null;\n"             # 9
        "\n"                                                      # 10
        "export default class Service extends BaseService {\n"    # 11
        "  private cache = new Map<string, number>();\n"          # 12
        "  callback: (x: number) => void;\n"                      # 13
        "\n"                                                      # 14
        "  constructor(\n"                                        # 15
        "    private readonly repo: Repo,\n"                      # 16
        "  ) {\n"                                                 # 17
        "    super();\n"                                          # 18
        "  }\n"                                                   # 19
        "\n"                                                      # 20
        "  async load<T>(x: T): Promise<T> {\n"                   # 21
        "    return x;\n"                                         # 22
        "  }\n"                                                   # 23
        "\n"                                                      # 24
        "  protected abstract validar(): boolean;\n"              # 25
        "}\n"                                                     # 26
        "\n"                                                      # 27
        "export abstract class Repo<T> extends Base<T> {}\n"      # 28
        "\n"                                                      # 29
        "export async function load<T>(x: T): Promise<T> { return x; }\n"  # 30
        "\n"                                                      # 31
        "export enum Status { Aberto, Fechado }\n"                # 32
        "\n"                                                      # 33
        "export const handler: Handler = async (req) => {};\n"    # 34
    )
    g = _grafo_de(tmp_path, "src/types.ts", codigo)

    assert _resumo(g, "src/types.ts") == {
        "nos": [("class", "Maybe", 9), ("class", "Props", 4), ("class", "Repo", 28),
                ("class", "Service", 11), ("class", "Status", 32),
                ("function", "handler", 34), ("function", "load", 30),
                ("method", "Service.constructor", 15), ("method", "Service.load", 21),
                ("method", "Service.validar", 25)],
        "imports": ["./base", "./tipos"],
        "herancas": [("Props", "class:?:Base"), ("Repo", "class:?:Base"), ("Service", "class:?:BaseService")],
    }


def test_java_csharp_php_modificadores_comuns(tmp_path: Path):
    _escrever(tmp_path, "Pedido.java", (
        b"public final class Pedido extends Entidade {\n"        # 1
        b"    public static final class Item {}\n"               # 2
        b"}\n"                                                   # 3
        b"public interface Repo<T> extends Base<T> {}\n"         # 4
        b"public record Dto(int id) {}\n"                        # 5
    ))
    _escrever(tmp_path, "Conta.cs", (
        b"public sealed partial class Conta : Base {\n"          # 1
        b"    public static async Task Depositar() {}\n"         # 2
        b"}\n"                                                   # 3
    ))
    _escrever(tmp_path, "loja.php", (
        b"<?php\n"                                               # 1
        b"final class Loja extends Base {\n"                     # 2
        b"    public static function vender() {}\n"              # 3
        b"}\n"                                                   # 4
    ))
    g = build_graph(tmp_path)

    assert _resumo(g, "Pedido.java")["nos"] == [("class", "Dto", 5), ("class", "Item", 2),
                                                ("class", "Pedido", 1), ("class", "Repo", 4)]
    assert _resumo(g, "Pedido.java")["herancas"] == [("Pedido", "class:?:Entidade"), ("Repo", "class:?:Base")]
    assert _resumo(g, "Conta.cs") == {"nos": [("class", "Conta", 1), ("function", "Depositar", 2)],
                                      "imports": [], "herancas": [("Conta", "class:?:Base")]}
    assert _resumo(g, "loja.php") == {"nos": [("class", "Loja", 2), ("function", "vender", 3)],
                                      "imports": [], "herancas": [("Loja", "class:?:Base")]}


def test_sem_falso_positivo_de_chamadas_e_controle_de_fluxo(tmp_path: Path):
    """Chamadas/blocos de teste e controle de fluxo não viram declarações."""
    _escrever(tmp_path, "spec.js", (
        b"describe('carrinho', function () {\n"
        b"  it('soma', () => {\n"
        b"    expect(soma(1, 2)).toBe(3);\n"
        b"  });\n"
        b"});\n"
        b"app.get('/', (req, res) => {});\n"
        b"const config = { render() {} };\n"
    ))
    _escrever(tmp_path, "util.c", (
        b"void f(void) {\n"
        b"    for (int i = 0; i < 3; i++) {\n"
        b"    }\n"
        b"    switch (x) {\n"
        b"    }\n"
        b"    else if (y) {\n"
        b"    }\n"
        b"}\n"
    ))
    g = build_graph(tmp_path)

    assert _resumo(g, "spec.js")["nos"] == []
    assert _resumo(g, "util.c")["nos"] == [("function", "f", 1)]
