"""Etapa 3 — JSON mal tipado do LLM derrubando fases (confirmação da etapa 2).

agents-a#3: array JSON (ou lista nula) na Call A do Archaeologist / no C4 do
Architect derrubava a fase inteira em vez de usar o fallback determinístico.
agents-a#4: `regras_negocio: null` / entidade com `atributos: null` passavam crus
pelo Archaeologist e derrubavam Detective, Architect e DataMaster.
agents-b#4: Verifier e Scout quebravam com array JSON (o Scout perdia o grafo).
agents-b#5: null / tipo trocado vindo de Scout/Archaeologist/Architect derrubava
Writer, Reviewer, Reconstructor e SecurityAuditor (sem Writer, sem Blueprint).

A etapa 2 (xcut-contracts#3) passou o JSON de cada PRODUTOR por `_json_do_llm` +
`_normalizar_campos` (backend/agents/_helpers.py). Estes testes reproduzem os
gatilhos EXATOS de cada achado, encadeando os agentes reais (LLM dublado no shim
backend.reversa_agents, sem rede), e travam o comportamento.
"""
from __future__ import annotations

import copy
from contextlib import contextmanager
from unittest import mock

import pytest

import backend.reversa_agents as ra
from backend.agents.archaeologist_agent import ArchaeologistAgent
from backend.agents.architect_agent import ArchitectAgent
from backend.agents.clarify_agent import ClarifyAgent
from backend.agents.data_master_agent import DataMasterAgent
from backend.agents.detective_agent import DetectiveAgent
from backend.agents.extract_soul_agent import ExtractSoulAgent
from backend.agents.reconstructor_agent import ReconstructorAgent
from backend.agents.reviewer_agent import ReviewerAgent
from backend.agents.scout_agent import ScoutAgent
from backend.agents.security_auditor_agent import SecurityAuditorAgent
from backend.agents.verifier_agent import VerifierAgent
from backend.agents.writer_agent import WriterAgent

MODELS_PY = (
    "from dataclasses import dataclass\n\n\n"
    "@dataclass\n"
    "class Pedido:\n"
    "    id: int\n"
    "    status: str = 'aberto'\n\n\n"
    "def criar_pedido(total):\n"
    "    if total <= 0:\n"
    "        raise ValueError('total deve ser positivo')\n"
    "    return Pedido(id=1)\n"
)
SCHEMA_SQL = "CREATE TABLE pedido (id INTEGER PRIMARY KEY, status TEXT NOT NULL);\n"


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "loja"
    (r / "app").mkdir(parents=True)
    (r / "app" / "models.py").write_text(MODELS_PY, encoding="utf-8")
    (r / "app" / "auth.py").write_text("def exige_admin(u):\n    return u.admin\n", encoding="utf-8")
    (r / "schema.sql").write_text(SCHEMA_SQL, encoding="utf-8")
    (r / "README.md").write_text("# Loja\nSistema de pedidos.\n", encoding="utf-8")
    return r


@contextmanager
def llm(json_por_chamada, texto="## Seção\nConteúdo.\n"):
    """Dubla o LLM no shim: cada chamada JSON recebe o próximo item da lista
    (o último se repete); chamadas de texto recebem `texto`."""
    fila = list(json_por_chamada)

    def _json(prompt, *a, **k):
        data = fila.pop(0) if len(fila) > 1 else fila[0]
        return {"success": True, "data": copy.deepcopy(data)}

    with mock.patch.object(ra, "_call_ollama", _json), \
         mock.patch.object(ra, "_call_ollama_text", lambda *a, **k: texto):
        yield


SCOUT_OK = {"inventory_md": "- app/models.py", "dependencies_md": "- fastapi", "tech_stack": ["Python"],
            "sistema_resumo": "Sistema de pedidos."}


def _scout(repo, data=SCOUT_OK):
    with llm([data]):
        return ScoutAgent(repo).run()


@pytest.fixture(autouse=True)
def _so_passada_global(monkeypatch):
    for gate in ("BRAIN", "KEYWORD", "CLUSTER"):
        monkeypatch.setenv(f"ENABLE_ARCHAEOLOGIST_{gate}_PASS", "false")


# ---------------------------------------------------------------------------
# agents-a#3 — array JSON / listas nulas no Archaeologist e no Architect
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("data_a", [
    [{"modules": [], "regras_negocio": ["r1"]}, {"x": 1}],          # array no topo
    {"modules": None, "regras_negocio": [], "adrs": [], "entidades": []},
    {"modules": [], "regras_negocio": [], "adrs": [], "entidades": None},
], ids=["json_array", "modules_null", "entidades_null"])
def test_archaeologist_nao_cai_com_array_ou_lista_nula(repo, data_a):
    scout = _scout(repo)
    with llm([data_a]):
        out = ArchaeologistAgent(repo, scout).run()
    assert isinstance(out["modules"], list) and isinstance(out["entidades"], list)
    if isinstance(data_a, list):  # array = falha → fallback determinístico do grafo
        assert out["modules"] and all(m.get("arquivo") for m in out["modules"])


@pytest.mark.parametrize("data_c4", [
    [{"c4_context": "graph TD\n A-->B"}, {"c4_containers": "x"}],   # array no topo
    {"c4_context": "graph TD\n A-->B", "c4_containers": "graph LR\n A-->B",
     "c4_components": {"Pedido": "classe"}},                         # components não-string
], ids=["json_array", "c4_components_dict"])
def test_architect_nao_cai_com_array_ou_components_dict(repo, data_c4):
    scout = _scout(repo)
    excavation = {"modules": [{"nome": "models", "arquivo": "app/models.py"}],
                  "entidades": [{"nome": "Pedido", "atributos": ["id"]}],
                  "regras_negocio": ["total > 0"], "adrs": []}
    with llm([data_c4, {"erd_mermaid": "erDiagram\n PEDIDO {int id}", "spec_impact_matrix_md": ""}]):
        out = ArchitectAgent(excavation, scout).run()
    for campo in ("c4_context", "c4_containers", "c4_components"):
        assert isinstance(out[campo], str) and out[campo].strip()


# ---------------------------------------------------------------------------
# agents-a#4 — nulls do Archaeologist derrubavam Detective/Architect/DataMaster
# ---------------------------------------------------------------------------

def test_nulls_do_archaeologist_nao_derrubam_as_fases_seguintes(repo):
    scout = _scout(repo)
    call_a = {"modules": [{"nome": "models", "arquivo": "app/models.py", "responsabilidade": None}],
              "regras_negocio": None, "adrs": [],
              "entidades": [{"nome": "Pedido", "atributos": None, "relacionamentos": []}]}
    with llm([call_a]):
        arch = ArchaeologistAgent(repo, scout).run()
    assert arch["regras_negocio"] == [] and arch["entidades"][0]["atributos"] == []

    with llm([{"c4_context": "graph TD\n A-->B"}, {"erd_mermaid": "erDiagram\n PEDIDO {int id}"}]):
        det = DetectiveAgent(repo, arch, scout).run()
        arq = ArchitectAgent(arch, scout, det).run()
        dm = DataMasterAgent(repo, scout, arch).run()
        soul = ExtractSoulAgent(scout, arch, det).run()
        ClarifyAgent(scout, arch, det).run()
    assert "todos_count" in det
    assert isinstance(arq["erd_mermaid"], str)
    assert dm["tem_dados"] is True
    assert isinstance(soul, dict)


# ---------------------------------------------------------------------------
# agents-b#4 — Verifier e Scout com array JSON
# ---------------------------------------------------------------------------

def test_scout_com_array_json_mantem_o_grafo(repo):
    out = _scout(repo, data=[{"tech_stack": ["x"]}, {"sistema_resumo": "y"}])
    assert out["_graph"]["nodes"], "o Scout perdeu o knowledge graph"
    assert out["tech_stack"] == [] and out["sistema_resumo"] == ""


def test_verifier_com_array_json_degrada_sem_acusar(repo):
    tracer = {"rows": [{"requisito": "total deve ser positivo (app/models.py:10)", "tipo": "Regra",
                        "evidencias": [{"arquivo": "app/models.py", "linha": 10, "nome": "criar_pedido"}]}]}
    with llm([[{"id": 1, "veredito": "refuta", "motivo": "x"}, {"id": 2, "veredito": "refuta"}]]):
        out = VerifierAgent(repo, tracer).run()
    assert out["inconsistencias"] == [] and out["refutados"] == 0


# ---------------------------------------------------------------------------
# agents-b#5 — consumidores com null/tipo trocado vindo dos produtores
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("scout_llm", [
    {**SCOUT_OK, "tech_stack": None, "dependencies_md": None},
    {**SCOUT_OK, "tech_stack": "Python, FastAPI"},
], ids=["tech_stack_e_deps_null", "tech_stack_string"])
def test_consumidores_do_scout_nao_quebram(repo, scout_llm):
    scout = _scout(repo, data=scout_llm)
    arch = {"modules": [{"nome": "models", "arquivo": "app/models.py"}], "entidades": [],
            "regras_negocio": [], "adrs": []}
    with llm([{}]):
        SecurityAuditorAgent(scout, arch, {}).run()
        writer = WriterAgent(scout, arch, {}, {}, {}, {}).run()
        ReconstructorAgent(scout, arch, {}, writer, {"score_geral": 10}, {}).run()
    blueprint = writer.get("blueprint_md") or writer.get("sdd_md", "")
    assert blueprint
    assert "| Stack | P |" not in blueprint  # string não vira uma linha por caractere


def test_consumidores_do_archaeologist_e_architect_nao_quebram(repo):
    scout = _scout(repo)
    call_a = {"modules": ["app/models.py", "app/auth.py"], "regras_negocio": None, "adrs": None,
              "entidades": None}
    with llm([call_a]):
        arch = ArchaeologistAgent(repo, scout).run()
    with llm([{"c4_context": "graph TD\n A-->B", "c4_containers": None, "c4_components": None}]):
        arquitetura = ArchitectAgent(arch, scout).run()
    with llm([{}]):
        writer = WriterAgent(scout, arch, arquitetura, {}, {}, {}).run()
        rev = ReviewerAgent(scout, arch, arquitetura, writer).run()
        ReconstructorAgent(scout, arch, arquitetura, writer, rev, {}).run()
    assert (writer.get("blueprint_md") or writer.get("sdd_md"))
    assert isinstance(rev["score_geral"], int)
