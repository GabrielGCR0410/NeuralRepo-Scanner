"""Etapa 3 — agentes da Reversa: Archaeologist, Architect, DataMaster e Detective.

LLM dublado (sem rede); repositórios mínimos em tmp_path.
"""
from __future__ import annotations

import pytest

from backend.agents import archaeologist_agent as arch_mod

# ---------------------------------------------------------------------------
# agents-a#7 — passadas extras (keyword/cluster/cérebro) disparavam em repo comum
# ---------------------------------------------------------------------------

CI_YML = (
    "name: ci\non: [push]\njobs:\n  build:\n    runs-on: ubuntu-latest\n    steps:\n"
    "      - uses: actions/checkout@v4\n      - run: pytest\n"
    "      - uses: actions/upload-artifact@v4\n        with:\n          name: relatorio\n"
)


@pytest.fixture
def repo_comum(tmp_path):
    r = tmp_path / "repo_comum"
    for rel, conteudo in {
        "app/main.py": "from app.service import calcular\n\nprint(calcular(2))\n",
        "app/service.py": "def calcular(x):\n    return x * 2\n",
        "tests/test_service.py": "from app.service import calcular\n\ndef test_calc():\n    assert calcular(2) == 4\n",
        "docs/conf.py": "project = 'repo'\nextensions = []\n",
        "scripts/deploy.sh": "#!/bin/sh\necho deploy\n",
        ".github/workflows/ci.yml": CI_YML,
    }.items():
        p = r / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(conteudo, encoding="utf-8")
    return r


def _contar_call_a(monkeypatch) -> list[str]:
    prompts: list[str] = []

    def _json(prompt, *a, **k):
        prompts.append(prompt)
        return {"success": True, "data": {"modules": [], "regras_negocio": [], "adrs": [], "entidades": []}}

    monkeypatch.setattr(arch_mod, "_call_ollama", _json)
    monkeypatch.setattr(arch_mod, "_call_ollama_text", lambda *a, **k: "## Dicionário de Dados\n")
    return prompts


def test_repo_comum_faz_uma_unica_call_a(repo_comum, monkeypatch):
    for gate in ("BRAIN", "KEYWORD", "CLUSTER"):
        monkeypatch.delenv(f"ENABLE_ARCHAEOLOGIST_{gate}_PASS", raising=False)  # defaults (ligadas)
    prompts = _contar_call_a(monkeypatch)
    arch_mod.ArchaeologistAgent(repo_comum, {"sistema_resumo": "x", "tech_stack": []}).run()
    assert len(prompts) == 1, f"{len(prompts)} Call A num repositório comum (esperado 1)"


def test_vocabulario_de_ci_nao_ativa_a_passada_keyword(repo_comum):
    ag = arch_mod.ArchaeologistAgent(repo_comum, {})
    assert ag._identificar_arquivos_keyword(arch_mod._keywords_dominio()) == []


def test_testes_docs_scripts_e_ci_nao_sao_clusters_de_feature(repo_comum):
    ag = arch_mod.ArchaeologistAgent(repo_comum, {})
    nomes = {c.name for c in ag._identificar_clusters_feature()}
    assert nomes == {"app"}


def test_pasta_de_testes_grande_nao_vira_cerebro(tmp_path, monkeypatch):
    monkeypatch.setenv("ARCHAEOLOGIST_BRAIN_MIN_FILES", "40")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "core.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    for i in range(45):
        (tmp_path / "tests" / f"test_{i}.py").write_text("def test():\n    pass\n", encoding="utf-8")
    assert arch_mod.ArchaeologistAgent(tmp_path, {})._identificar_cerebro() is None


def test_um_unico_termo_generico_nao_basta_mas_dois_distintos_sim(tmp_path):
    (tmp_path / "upload.js").write_text("uploadArtifact(); uploadArtifact(); uploadArtifact();\n",
                                        encoding="utf-8")
    (tmp_path / "chat.js").write_text("const conversation = []; addAssistantMessage(conversation);\n",
                                      encoding="utf-8")
    ag = arch_mod.ArchaeologistAgent(tmp_path, {})
    assert [p.name for p in ag._identificar_arquivos_keyword(arch_mod._keywords_dominio())] == ["chat.js"]


def test_keyword_customizada_de_um_termo_so_continua_funcionando(tmp_path):
    (tmp_path / "a.js").write_text("const billing = 1;\n", encoding="utf-8")
    ag = arch_mod.ArchaeologistAgent(tmp_path, {})
    assert [p.name for p in ag._identificar_arquivos_keyword(["billing"])] == ["a.js"]


# ---------------------------------------------------------------------------
# agents-a#6 — imports entre clusters sempre vazios (C4 Containers sem setas)
# ---------------------------------------------------------------------------

from backend.agents import architect_agent as architect_mod  # noqa: E402
from backend.code_graph import build_graph  # noqa: E402


def _grafo(tmp_path, arquivos: dict[str, str]) -> dict:
    raiz = tmp_path / "proj"
    for rel, conteudo in arquivos.items():
        p = raiz / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(conteudo, encoding="utf-8")
    return build_graph(raiz).to_dict()


def _rodar_architect(monkeypatch, grafo) -> tuple[dict, list[str]]:
    prompts: list[str] = []

    def _json(prompt, *a, **k):  # C4 falha → fallback determinístico com o grafo
        prompts.append(prompt)
        return {"success": False, "error": "LLM fora"}

    monkeypatch.setattr(architect_mod, "_call_ollama", _json)
    monkeypatch.setattr(architect_mod, "_call_ollama_text", lambda *a, **k: "## Topologia\n")
    out = architect_mod.ArchitectAgent({"modules": [], "entidades": []},
                                       {"sistema_resumo": "x", "tech_stack": [], "_graph": grafo}).run()
    return out, prompts


PY_REPO = {
    "main.py": "from app.models import User\nfrom app import auth\n\nUser()\n",
    "app/models.py": "class User:\n    pass\n",
    "app/auth.py": "from .models import User\n\ndef login():\n    return User()\n",
    "app/services/pedido_service.py": "from ..models import User\nfrom app.auth import login\n",
    "lib/util.py": "import os\nimport app.services.pedido_service\n",
}


def test_imports_python_entre_clusters_viram_relacoes_reais(tmp_path, monkeypatch):
    out, prompts = _rodar_architect(monkeypatch, _grafo(tmp_path, PY_REPO))
    assert '"de": "raiz"' in prompts[0] and '"para": "app"' in prompts[0]
    assert '"de": "lib"' in prompts[0]
    assert "raiz -->|2 imports| app" in out["c4_containers"]
    assert "lib -->|1 imports| app" in out["c4_containers"]
    # imports dentro do mesmo cluster (app → app) e de terceiros (os) não viram seta
    assert "app -->" not in out["c4_containers"] and "os" not in out["c4_containers"].split("-->")[-1]


def test_imports_js_relativos_viram_relacoes_reais(tmp_path, monkeypatch):
    grafo = _grafo(tmp_path, {
        "index.js": "import App from './src/App.jsx';\nimport React from 'react';\n",
        "src/App.jsx": "import Button from './components/Button';\nimport api from '../lib/api';\n"
                       "export default function App() {}\n",
        "src/components/Button.jsx": "export default function Button() {}\n",
        "lib/api.js": "export default {};\n",
    })
    out, _ = _rodar_architect(monkeypatch, grafo)
    assert "raiz -->|1 imports| src" in out["c4_containers"]
    assert "src -->|1 imports| lib" in out["c4_containers"]
    assert "react" not in out["c4_containers"].lower().split("end")[-1]


def test_arestas_de_import_depois_das_300_primeiras_nao_sao_ignoradas(tmp_path, monkeypatch):
    grafo = _grafo(tmp_path, PY_REPO)
    ruido = [{"source": "module:main.py", "target": f"function:x{i}", "tipo": "calls"} for i in range(400)]
    grafo["edges"] = ruido + grafo["edges"]  # imports só depois de 400 arestas de chamada
    out, _ = _rodar_architect(monkeypatch, grafo)
    assert "raiz -->|2 imports| app" in out["c4_containers"]


# ---------------------------------------------------------------------------
# agents-a#8 — DataMaster dizia "sem DDL" quando o único schema era um dump > 250 KB
# ---------------------------------------------------------------------------

from backend.agents import data_master_agent as dm_mod  # noqa: E402

DDL = "CREATE TABLE pedido (\n  id INTEGER PRIMARY KEY,\n  status TEXT NOT NULL\n);\n"


def _dump_grande(caminho, linhas=8000):
    inserts = "".join(f"INSERT INTO pedido VALUES ({i}, 'aberto-{i:06d}-xxxxxxxx');\n" for i in range(linhas))
    caminho.write_text(DDL + inserts, encoding="utf-8")
    return caminho.stat().st_size


def _rodar_datamaster(monkeypatch, repo):
    prompts: list[str] = []
    monkeypatch.setattr(dm_mod, "_call_ollama_text",
                        lambda prompt, *a, **k: prompts.append(prompt) or "## Inventário de Tabelas\n| pedido |")
    return dm_mod.DataMasterAgent(repo, {"sistema_resumo": "x"}, {"entidades": []}).run(), prompts


def test_dump_sql_maior_que_o_teto_ainda_e_documentado(tmp_path, monkeypatch):
    repo = tmp_path / "legado"
    repo.mkdir()
    (repo / "index.php").write_text("<?php echo 'oi'; ?>\n", encoding="utf-8")
    assert _dump_grande(repo / "schema.sql") > 300_000  # acima do teto de 250 KB
    out, prompts = _rodar_datamaster(monkeypatch, repo)
    assert out["tem_dados"] is True
    assert "Nenhum artefato" not in out["data_master_md"]
    assert prompts and "CREATE TABLE pedido" in prompts[0]


def test_teto_de_tamanho_configurado_continua_valendo_para_leitura_integral(tmp_path, monkeypatch):
    """Do arquivo grande só entra um prefixo curto (não o arquivo inteiro)."""
    repo = tmp_path / "legado"
    repo.mkdir()
    _dump_grande(repo / "dump.sql")
    _, prompts = _rodar_datamaster(monkeypatch, repo)
    assert "INSERT INTO pedido VALUES (7999" not in prompts[0]


def test_repo_sem_artefato_de_dados_continua_sem_dados(tmp_path, monkeypatch):
    repo = tmp_path / "sem_banco"
    repo.mkdir()
    (repo / "main.py").write_text("print('oi')\n", encoding="utf-8")
    out, prompts = _rodar_datamaster(monkeypatch, repo)
    assert out["tem_dados"] is False and prompts == []


# ---------------------------------------------------------------------------
# agents-a#9 — TODO/HACK por substring: 'todos' (PT-BR), 'hackathon', 'shackle'
# ---------------------------------------------------------------------------

from backend.agents.detective_agent import DetectiveAgent  # noqa: E402


def _todos(tmp_path, arquivos: dict[str, str]) -> list[str]:
    repo = tmp_path / "repo_todos"
    for rel, conteudo in arquivos.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(conteudo, encoding="utf-8")
    return DetectiveAgent(repo, {}, {})._coletar_todos_fixmes()


def test_palavras_comuns_nao_sao_todo(tmp_path):
    achados = _todos(tmp_path, {
        "svc.py": ("def listar():\n    # retorna todos os pedidos\n    todos = buscar_todos()\n"
                   "    return todos\n\n# de TODO o histórico, só o último mês\n"
                   "STATUS = 'TODO'\nif tarefa.status == \"TODO\":\n    pass\n"),
        "hack.js": "// hackathon demo page\nconst shackle = 1;\nconst TODOS_OS_ITENS = [];\n",
        "README.md": "## Funções/Métodos\n\nLista todos os métodos da API.\n",
    })
    assert achados == [], achados


def test_marcadores_reais_em_comentario_continuam_detectados(tmp_path):
    achados = _todos(tmp_path, {
        "svc.py": "def f():\n    # TODO: paginar\n    return 1  # FIXME corrida no cache\n",
        "app.js": "// HACK: contorna bug do Safari\n/* TODO revisar */\nfunction g() {}\n",
        "Lib.java": "/**\n * TODO(joao): tratar null\n */\nclass Lib {}\n",
        "schema.sql": "-- TODO: índice em pedido.status\nCREATE TABLE t (id int);\n",
        "index.html": "<!-- FIXME: acessibilidade -->\n<p>oi</p>\n",
        "NOTAS.md": "TODO: documentar a API\n- TODO revisar exemplos\n",
    })
    esperados = {"svc.py:2", "svc.py:3", "app.js:1", "app.js:2", "Lib.java:2", "schema.sql:1",
                 "index.html:1", "NOTAS.md:1", "NOTAS.md:2"}
    obtidos = {":".join(a.replace("\\", "/").split(":")[:2]) for a in achados}
    assert obtidos == esperados, achados
