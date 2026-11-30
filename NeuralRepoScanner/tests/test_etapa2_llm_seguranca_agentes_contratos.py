"""Etapa 2 (xcut-contracts#3) — JSON do LLM sem normalização derrubava as fases seguintes.

BUG: Scout, Archaeologist e Architect repassavam os valores do JSON do LLM crus em
arts[...]. O JSON é VÁLIDO, mas modelos pequenos emitem `null`, objeto
({"RN01": ...}) ou string solta num campo documentado como lista, ou objeto num
campo Markdown/Mermaid. Os consumidores (`regras[:5]`, `len(adrs)`,
`tech_stack[:12]`, `c4_context.strip()`, `m.get(...)` num módulo-string) quebravam:
até 8 fases caíam e, sem o Writer, o pipeline terminava 'Falha' (D-4) — sem Blueprint.
JSON que não é objeto (lista/escalar no topo) derrubava o próprio produtor.

FIX: cada produtor passa o JSON pelos coersores de backend/agents/_helpers.py
(`_json_do_llm` + `_normalizar_campos` com o esquema documentado) na fronteira em
que o recebe; a fase seguinte recebe sempre lista/str.

LLM dublado (sem rede); pipeline em tmp_path.
"""
from __future__ import annotations

import copy
from unittest import mock

import pytest

import backend.reversa_agents as ra
from backend.agents import _helpers as H
from backend.agents import archaeologist_agent as arch_mod
from backend.agents import architect_agent as architect_mod
from backend.agents import scout_agent as scout_mod
from backend.agents import verifier_agent as verifier_mod
from backend.reversa_orchestrator import ReversaOrchestrator

MAIN_PY = (
    '"""Mini app de pedidos."""\n'
    "from dataclasses import dataclass\n\n\n"
    "@dataclass\n"
    "class Pedido:\n"
    "    id: int\n"
    "    email: str\n"
    "    total: float\n"
    '    status: str = "aberto"\n\n\n'
    "class PedidoService:\n"
    "    def criar(self, email: str, total: float) -> Pedido:\n"
    "        if total <= 0:\n"
    '            raise ValueError("total deve ser positivo")\n'
    "        return Pedido(id=1, email=email, total=total)\n"
)


@pytest.fixture
def mini_repo(tmp_path):
    repo = tmp_path / "mini_pedidos"
    (repo / "app").mkdir(parents=True)
    (repo / "app" / "main.py").write_text(MAIN_PY, encoding="utf-8")
    (repo / "README.md").write_text("# Mini Pedidos\nSistema de pedidos: ação, régua.\n", encoding="utf-8")
    (repo / "requirements.txt").write_text("fastapi==0.110\n", encoding="utf-8")
    return repo


# ---------------------------------------------------------------------------
# Coersores compartilhados (_helpers)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("res, esperado", [
    ({"success": True, "data": {"a": 1}}, {"a": 1}),
    ({"success": True, "data": [{"a": 1}]}, {"a": 1}),          # objeto embrulhado em [...]
    ({"success": True, "data": [{"a": 1}, {"b": 2}]}, {}),
    ({"success": True, "data": "ok"}, {}),
    ({"success": True, "data": 3}, {}),
    ({"success": True, "data": None}, {}),
    ({"success": False, "error": "x"}, {}),
    ({"error": "x"}, {}),
    (None, {}),
])
def test_json_do_llm_so_entrega_objeto(res, esperado):
    assert H._json_do_llm(res) == esperado


@pytest.mark.parametrize("valor, esperado", [
    (None, []),
    ({}, []),
    ("", []),
    ("total > 0", ["total > 0"]),
    ({"RN01": "total > 0", "RN02": "email valido"}, ["RN01: total > 0", "RN02: email valido"]),
    ({"backend": ["fastapi", "sqlalchemy"]}, ["backend: fastapi, sqlalchemy"]),
    (["a", None, {"regra": "x", "arquivo": "a.py:3"}, 3], ["a", "regra: x; arquivo: a.py:3", "3"]),
    (7, ["7"]),
])
def test_lista_de_textos_coage_null_objeto_e_escalar(valor, esperado):
    assert H._lista_de_textos(valor) == esperado


def test_lista_de_textos_preserva_lista_valida():
    assert H._lista_de_textos(["a", "b", ""]) == ["a", "b", ""]


@pytest.mark.parametrize("valor, esperado", [
    (None, ""),
    ("x", "x"),
    (["- a", "- b"], "- a\n- b"),
    ({"backend": "fastapi"}, "backend: fastapi"),
    (3, "3"),
])
def test_como_texto(valor, esperado):
    assert H._como_texto(valor) == esperado


@pytest.mark.parametrize("valor, esperado", [
    ({"a": 1}, ""),                      # objeto não é diagrama → fallback do consumidor
    (["graph TD", "A-->B"], "graph TD\nA-->B"),
    ("graph TD\nA-->B", "graph TD\nA-->B"),
    (5, ""),
    (None, ""),
])
def test_como_texto_mermaid(valor, esperado):
    assert H._como_texto(valor, mermaid=True) == esperado


def test_esquema_dominio_coage_modulos_e_entidades():
    bruto = {
        "modules": ["main", {"nome": None, "responsabilidade": {"cria": "pedidos"}, "funcoes_principais": None}, None],
        "entidades": {"Pedido": ["id", "total"], "Cliente": {"atributos": None}},
        "regras_negocio": {"RN01": "total > 0"},
        "adrs": None,
    }
    out = H._normalizar_campos(bruto, H._ESQUEMA_DOMINIO)
    assert out["modules"] == [
        {"nome": "main"},
        {"nome": "", "responsabilidade": "cria: pedidos", "funcoes_principais": []},
    ]
    assert out["entidades"] == [
        {"nome": "Pedido", "atributos": ["id", "total"]},
        {"nome": "Cliente", "atributos": []},
    ]
    assert out["regras_negocio"] == ["RN01: total > 0"]
    assert out["adrs"] == []


def test_esquema_dominio_objeto_unico_com_nome_e_embrulhado():
    out = H._normalizar_campos({"entidades": {"nome": "Pedido", "atributos": "id"}}, H._ESQUEMA_DOMINIO)
    assert out["entidades"] == [{"nome": "Pedido", "atributos": ["id"]}]


def test_normalizar_campos_so_toca_chaves_do_esquema_presentes():
    grafo = {"nodes": [], "edges": []}
    out = H._normalizar_campos({"tech_stack": None, "_graph": grafo}, H._ESQUEMA_SCOUT)
    assert out == {"tech_stack": [], "_graph": grafo}
    assert H._normalizar_campos(out, H._ESQUEMA_SCOUT) == out  # idempotente


# ---------------------------------------------------------------------------
# Fronteira de cada produtor (LLM dublado no módulo do agente)
# ---------------------------------------------------------------------------

def test_scout_coage_tipos_do_json(mini_repo, monkeypatch):
    monkeypatch.setattr(scout_mod, "_call_ollama", lambda *a, **k: {"success": True, "data": {
        "inventory_md": ["- app/main.py", "- README.md"],
        "dependencies_md": None,
        "tech_stack": {"backend": "fastapi"},
        "sistema_resumo": {"resumo": "Sistema de pedidos"},
    }})
    out = scout_mod.ScoutAgent(mini_repo).run()
    assert out["inventory_md"] == "- app/main.py\n- README.md"
    assert out["dependencies_md"] == ""
    assert out["tech_stack"] == ["backend: fastapi"]
    assert out["sistema_resumo"] == "resumo: Sistema de pedidos"


@pytest.mark.parametrize("data", [["lista", "solta"], "ok", 42])
def test_scout_json_que_nao_e_objeto_nao_derruba_a_fase(mini_repo, monkeypatch, data):
    monkeypatch.setattr(scout_mod, "_call_ollama", lambda *a, **k: {"success": True, "data": data})
    out = scout_mod.ScoutAgent(mini_repo).run()
    assert out["tech_stack"] == [] and out["sistema_resumo"] == ""


def test_archaeologist_coage_dominio(mini_repo, monkeypatch):
    for gate in ("BRAIN", "KEYWORD", "CLUSTER"):
        monkeypatch.setenv(f"ENABLE_ARCHAEOLOGIST_{gate}_PASS", "false")
    monkeypatch.setattr(arch_mod, "_call_ollama", lambda *a, **k: {"success": True, "data": {
        "modules": ["main"],
        "regras_negocio": {"RN01": "total > 0"},
        "adrs": None,
        "entidades": {"Pedido": ["id", "total"]},
    }})
    monkeypatch.setattr(arch_mod, "_call_ollama_text", lambda *a, **k: "## Dicionário de Dados\n")
    out = arch_mod.ArchaeologistAgent(mini_repo, {"sistema_resumo": "x", "tech_stack": []}).run()
    assert out["modules"] == [{"nome": "main"}]
    assert out["regras_negocio"] == ["RN01: total > 0"]
    assert out["adrs"] == []
    assert out["entidades"] == [{"nome": "Pedido", "atributos": ["id", "total"]}]


def test_architect_objeto_no_lugar_do_mermaid_vira_fallback(monkeypatch):
    grafo = {"nodes": [{"id": "c1", "tipo": "class", "nome": "Pedido", "arquivo": "app/main.py", "linha": 5}]}
    monkeypatch.setattr(architect_mod, "_call_ollama", lambda *a, **k: {"success": True, "data": {
        "c4_context": {"a": 1},
        "c4_containers": ["graph LR", "A-->B"],
        "c4_components": None,
        "erd_mermaid": {"PEDIDO": ["id"]},
        "spec_impact_matrix_md": ["| main | Pedido | C |"],
    }})
    monkeypatch.setattr(architect_mod, "_call_ollama_text", lambda *a, **k: "## Topologia\n")
    out = architect_mod.ArchitectAgent(
        {"modules": [], "entidades": [{"nome": "Pedido"}]},
        {"sistema_resumo": "x", "tech_stack": [], "_graph": grafo},
    ).run()
    assert out["c4_context"] == ""
    assert out["c4_containers"] == "graph LR\nA-->B"
    assert isinstance(out["c4_components"], str) and out["c4_components"]  # fallback determinístico
    assert out["erd_mermaid"] == ""
    assert out["spec_impact_matrix_md"] == "| main | Pedido | C |"


def test_verifier_json_lista_nao_derruba(mini_repo, monkeypatch):
    monkeypatch.setattr(verifier_mod, "_call_ollama", lambda *a, **k: {
        "success": True, "data": [{"id": 1, "veredito": "refuta"}, {"id": 2, "veredito": "confirma"}]})
    tracer = {"rows": [{"requisito": "total deve ser positivo em app/main.py:13", "tipo": "Regra",
                        "evidencias": [{"arquivo": "app/main.py", "linha": 13, "nome": "criar"}]}]}
    out = verifier_mod.VerifierAgent(mini_repo, tracer).run()
    assert out["verifier_status"] == "ok"
    assert out["refutados"] == 0  # sem vocabulário válido nunca acusa


# ---------------------------------------------------------------------------
# Ponta a ponta: um campo mal tipado NÃO pode apagar o Blueprint
# ---------------------------------------------------------------------------

JSON_BOM = {
    "inventory_md": "- app/main.py — ponto de entrada",
    "dependencies_md": "- fastapi 0.110 — API",
    "tech_stack": ["Python", "FastAPI"],
    "sistema_resumo": "Sistema de pedidos.",
    "modules": [{"nome": "main", "arquivo": "app/main.py", "responsabilidade": "cria pedidos",
                 "funcoes_principais": ["criar"]}],
    "regras_negocio": ["total deve ser positivo (app/main.py:13)"],
    "adrs": ["dataclasses para as entidades"],
    "entidades": [{"nome": "Pedido", "atributos": ["id", "email", "total", "status"], "relacionamentos": []}],
    "c4_context": "graph TD\n  A-->B",
    "c4_containers": "graph TD\n  A-->B",
    "c4_components": "graph TD\n  A-->B",
    "erd_mermaid": "erDiagram\n  PEDIDO {int id}",
    "spec_impact_matrix_md": "| main | Pedido | C |",
    "vereditos": [],
}
TEXTO = "## Seção\nConteúdo gerado com acentuação: ação.\n" * 5

CENARIOS = {
    "controle_json_bom": {},
    "regras_negocio_null": {"regras_negocio": None},
    "regras_negocio_objeto": {"regras_negocio": {"RN01": "total > 0", "RN02": "email valido"}},
    "regras_negocio_objeto_vazio": {"regras_negocio": {}},
    "adrs_null": {"adrs": None},
    "entidades_null": {"entidades": None},
    "modules_null": {"modules": None},
    "modules_strings": {"modules": ["main"]},
    "tech_stack_objeto": {"tech_stack": {"backend": "fastapi"}},
    "tech_stack_null": {"tech_stack": None},
    "sistema_resumo_null": {"sistema_resumo": None},
    "inventory_lista": {"inventory_md": ["- a", "- b"]},
    "c4_context_objeto": {"c4_context": {"a": 1}},
    "erd_lista": {"erd_mermaid": ["erDiagram", "  PEDIDO {int id}"]},
    "tipos_trocados": {
        "tech_stack": "python, fastapi", "entidades": "Pedido", "modules": "main",
        "regras_negocio": {"r1": "total > 0"}, "sistema_resumo": ["a", "b"], "adrs": "usar dataclass",
    },
}


def _rodar_pipeline(tmp_path, repo, data):
    def _json(prompt, *a, **k):
        return {"success": True, "data": copy.deepcopy(data)}

    def _texto(prompt, *a, **k):
        return TEXTO

    orch = ReversaOrchestrator(workspace_dir=tmp_path / "ws", sdd_base=tmp_path / "sdd",
                               state_base=tmp_path / "st")
    with mock.patch.object(ra, "_call_ollama", _json), mock.patch.object(ra, "_call_ollama_text", _texto):
        return orch.execute_full_pipeline(repo_url="", local_path=str(repo), doc_level="completo",
                                          skip_independent=True)


def _assert_pipeline_integro(res):
    assert res.get("phase_errors") in (None, {}), res.get("phase_errors")
    assert res.get("blueprint_ok") is True
    assert res["status"] != "Falha"


@pytest.mark.parametrize("cenario", list(CENARIOS))
def test_campo_mal_tipado_nao_derruba_fases_nem_o_blueprint(tmp_path, mini_repo, cenario):
    data = {**copy.deepcopy(JSON_BOM), **CENARIOS[cenario]}
    _assert_pipeline_integro(_rodar_pipeline(tmp_path, mini_repo, data))


@pytest.mark.parametrize("data", [[JSON_BOM], "ok"], ids=["json_lista_no_topo", "json_escalar"])
def test_json_que_nao_e_objeto_nao_derruba_produtores(tmp_path, mini_repo, data):
    _assert_pipeline_integro(_rodar_pipeline(tmp_path, mini_repo, data))
