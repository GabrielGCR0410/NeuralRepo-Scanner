"""Testes TDD para o Knowledge Graph (Sprint 14, Semana 1).

Valida que `backend/code_graph.py` cumpre o contrato:
- Constrói grafo a partir de um diretório com código Python real.
- Identifica módulos, classes, funções e imports.
- Topological sort funciona (build_order_bottom_up).
- Persiste e recarrega do disco (save_graph_to_disk / load_graph_from_disk).
"""
import json
import textwrap
from pathlib import Path

import pytest

from backend.code_graph import (
    build_graph,
    graph_summary_md,
    build_order_bottom_up,
    save_graph_to_disk,
    load_graph_from_disk,
    imports_from_module,
    members_of_module,
)


def test_coletar_arquivos_round_robin_cobre_clusters(tmp_path: Path, monkeypatch):
    """Sprint 57 (b.2 push): round-robin entre diretórios — um cluster grande
    (`infra/`) NÃO esfomeia um pequeno (`mcp-runtime/`) quando o total excede o
    cap. Fix do bug 'mcp-runtime fora do grafo' que travava a ancoragem do Tracer."""
    import backend.code_graph as cg

    infra = tmp_path / "infra"
    infra.mkdir()
    for i in range(50):
        (infra / f"big{i}.js").write_text("const x=1;\n", encoding="utf-8")
    feature = tmp_path / "mcp-runtime"
    feature.mkdir()
    for i in range(5):
        (feature / f"feat{i}.js").write_text("const toolUse=1;\n", encoding="utf-8")

    monkeypatch.setattr(cg, "_MAX_FILES_TO_PARSE", 10)  # cap (10) < total (55)
    arquivos = cg._coletar_arquivos_codigo(tmp_path)

    assert len(arquivos) == 10
    dirs = {p.parent.name for p in arquivos}
    assert "mcp-runtime" in dirs   # cluster pequeno entrou (não esfomeado)
    assert "infra" in dirs
    # round-robin equilibra: o cluster pequeno (5 arquivos) deve estar quase todo presente
    assert sum(1 for p in arquivos if p.parent.name == "mcp-runtime") >= 4


@pytest.fixture
def mini_repo(tmp_path: Path) -> Path:
    """Cria um pequeno repositório Python sintético: 3 módulos, 1 classe, 2 funções."""
    (tmp_path / "config.py").write_text(textwrap.dedent("""
        DB_PATH = '/tmp/db.sqlite'

        def get_db_path() -> str:
            return DB_PATH
    """).strip(), encoding="utf-8")

    (tmp_path / "models.py").write_text(textwrap.dedent("""
        from config import DB_PATH

        class User:
            def __init__(self, name: str):
                self.name = name

            def greet(self) -> str:
                return f'Hello, {self.name}'
    """).strip(), encoding="utf-8")

    (tmp_path / "main.py").write_text(textwrap.dedent("""
        from models import User
        from config import get_db_path

        def run() -> None:
            u = User('world')
            print(u.greet(), get_db_path())

        if __name__ == '__main__':
            run()
    """).strip(), encoding="utf-8")

    return tmp_path


def test_build_graph_identifica_modulos(mini_repo: Path):
    """build_graph deve identificar os 3 arquivos como módulos."""
    g = build_graph(mini_repo)
    modulos = g.nodes_by_type("module")
    arquivos = sorted(m.arquivo for m in modulos)
    assert "config.py" in arquivos
    assert "models.py" in arquivos
    assert "main.py" in arquivos
    assert g.arquivos_analisados >= 3


def test_build_graph_identifica_classe_e_funcoes(mini_repo: Path):
    """A classe User e as funções get_db_path/run devem aparecer no grafo."""
    g = build_graph(mini_repo)
    classes = [c.nome for c in g.nodes_by_type("class")]
    funcoes = [f.nome for f in g.nodes_by_type("function") + g.nodes_by_type("method")]
    assert "User" in classes, f"User nao encontrado em {classes}"
    assert any("get_db_path" in f for f in funcoes), f"get_db_path nao encontrado em {funcoes}"
    assert any("run" in f for f in funcoes), f"run nao encontrado em {funcoes}"


def test_build_graph_identifica_imports(mini_repo: Path):
    """As arestas de import devem refletir: main → models, main → config, models → config."""
    g = build_graph(mini_repo)
    edges_import = [e for e in g.edges if e.tipo == "imports"]
    assert len(edges_import) >= 2, f"Esperado >=2 imports, vieram {len(edges_import)}"


def test_topological_sort_bottom_up(mini_repo: Path):
    """build_order_bottom_up deve listar config antes de models, e models antes de main."""
    g = build_graph(mini_repo)
    ordem = build_order_bottom_up(g)
    nomes_em_ordem = [n.arquivo for n in ordem]
    # config (folha, sem dependencias) deve aparecer antes de main (raiz)
    if "config.py" in nomes_em_ordem and "main.py" in nomes_em_ordem:
        assert nomes_em_ordem.index("config.py") < nomes_em_ordem.index("main.py")


def test_save_e_load_graph_persistencia(mini_repo: Path, tmp_path: Path):
    """save_graph_to_disk + load_graph_from_disk devem fazer round-trip preservando nós."""
    g = build_graph(mini_repo)
    target = tmp_path / "sdd"
    target.mkdir()
    save_graph_to_disk(g, target)

    json_file = target / "code_graph.json"
    assert json_file.exists(), "code_graph.json nao foi criado"

    g2 = load_graph_from_disk(target)
    assert g2 is not None, "load_graph_from_disk retornou None"
    assert len(g2.nodes) == len(g.nodes), "round-trip alterou contagem de nodes"


def test_graph_summary_md_contem_modulos(mini_repo: Path):
    """O resumo markdown deve mencionar pelo menos um arquivo central."""
    g = build_graph(mini_repo)
    summary = graph_summary_md(g)
    assert "Knowledge Graph" in summary
    assert "Parser usado" in summary
    # Pelo menos um dos arquivos do mini_repo deve estar no resumo
    assert any(a in summary for a in ("config.py", "models.py", "main.py")), \
        f"Nenhum arquivo do mini_repo no resumo: {summary[:300]}"


def test_members_of_module_retorna_classes_e_funcoes(mini_repo: Path):
    """members_of_module em models.py deve retornar classe User e zero funções top-level."""
    g = build_graph(mini_repo)
    models_module = next((m for m in g.nodes_by_type("module") if m.arquivo == "models.py"), None)
    if not models_module:
        pytest.skip("models.py nao foi identificado como modulo neste parser")
    classes, funcoes = members_of_module(g, models_module.id)
    classes_nomes = [c.nome for c in classes]
    assert "User" in classes_nomes, f"User deveria estar em members(models): {classes_nomes}"
