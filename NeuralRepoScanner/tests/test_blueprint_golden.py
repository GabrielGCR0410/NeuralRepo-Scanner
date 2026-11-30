"""Sprint 49 Bloco 4 — Golden test do Blueprint (fidelidade de CONTEÚDO).

Gap fechado: nenhum teste validava que o CONTEÚDO do Blueprint menciona os
módulos/classes REAIS de uma fixture conhecida — tudo que tocava o pipeline
validava estrutura/plumbing.

Estratégia (não circular): o LLM é mockado por um ECO que só devolve nomes
que encontrar NO PRÓPRIO PROMPT. Os nomes (`InvoiceProcessor`, `RoleManager`)
só chegam ao prompt através da cadeia determinística
fixture → knowledge graph / contexto de código → prompt. Se essa cadeia de
grounding quebrar em qualquer elo, o eco não encontra nada e o golden falha.

O eco também injeta a entidade falsa "Unicornio" (alucinação simulada): o
Tracer determinístico deve marcá-la como órfã (🔴 LACUNA) e o §19 deve exibir
o disclaimer — golden do mecanismo anti-alucinação da Sprint 49.

O pipeline roda UMA vez (fixture module-scoped); os testes asseveram sobre os
artefatos gravados.
"""
from __future__ import annotations

import json
import re
from unittest import mock

import pytest

import backend.reversa_agents as ra
from backend.reversa_orchestrator import ReversaOrchestrator

_NOMES_REAIS = ("InvoiceProcessor", "RoleManager")


def _achados(prompt) -> list[str]:
    texto = str(prompt)
    return [n for n in _NOMES_REAIS if n in texto]


def _eco_json(prompt, *args, **kwargs) -> dict:
    """Eco JSON no ENVELOPE real do _call_ollama ({success, data}): devolve um
    dict composto que satisfaz qualquer agente consumidor (todos usam .get com
    default), SÓ com fatos achados no prompt — mais a alucinação proposital
    'Unicornio'."""
    achados = _achados(prompt)
    data = {
        "sistema_resumo": f"Sistema de cobranca com {', '.join(achados) or 'componentes'}.",
        "inventory_md": "\n".join(f"- {n}" for n in achados) or "- (nada encontrado no prompt)",
        "dependencies_md": "Sem dependencias externas detectadas.",
        "modules": [{"nome": n, "responsabilidade": f"Modulo eco de {n}", "arquivo": "",
                     "funcoes_principais": []} for n in achados],
        "regras_negocio": [f"{n} valida os dados antes de processar" for n in achados],
        "entidades": [{"nome": n, "atributos": [], "relacionamentos": []} for n in achados]
                     + [{"nome": "Unicornio", "atributos": [], "relacionamentos": []}],
        "adrs": [],
        "vereditos": [],
    }
    return {"success": True, "data": data}


def _eco_text(prompt, *args, **kwargs) -> str:
    achados = _achados(prompt)
    return f"Analise eco do sistema. Componentes citados: {', '.join(achados) or 'nenhum'}."


@pytest.fixture(scope="module")
def golden(tmp_path_factory):
    base = tmp_path_factory.mktemp("golden")
    repo = base / "loja_golden"
    (repo / "billing").mkdir(parents=True)
    (repo / "auth").mkdir(parents=True)
    (repo / "billing" / "invoice.py").write_text(
        "class InvoiceProcessor:\n"
        "    \"\"\"Processa faturas da loja.\"\"\"\n"
        "    def calcular_total(self, itens):\n"
        "        return sum(i.get('valor', 0) for i in itens)\n",
        encoding="utf-8",
    )
    (repo / "auth" / "roles.py").write_text(
        "class RoleManager:\n"
        "    \"\"\"Gerencia papeis de acesso.\"\"\"\n"
        "    def listar_papeis(self):\n"
        "        return ['admin', 'viewer']\n",
        encoding="utf-8",
    )
    (repo / "README.md").write_text("# Loja Golden\nFixture de teste.\n", encoding="utf-8")

    orch = ReversaOrchestrator(
        workspace_dir=base / "ws", sdd_base=base / "sdd", state_base=base / "st",
    )
    with mock.patch.object(ra, "_call_ollama", _eco_json), \
         mock.patch.object(ra, "_call_ollama_text", _eco_text):
        result = orch.execute_full_pipeline(
            repo_url="",
            local_path=str(repo),
            doc_level="completo",
            skip_independent=True,
        )

    sdd_dir = orch.sdd_base / result["repo_name"]
    return {"result": result, "sdd_dir": sdd_dir, "repo": repo}


def _le(golden_env, nome: str) -> str:
    f = golden_env["sdd_dir"] / nome
    assert f.exists(), f"artefato esperado ausente: {f}"
    return f.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Golden 1 — a cadeia de grounding chega ao Blueprint
# ---------------------------------------------------------------------------

def test_golden_blueprint_menciona_modulos_reais_da_fixture(golden):
    repo_name = golden["result"]["repo_name"]
    bp = _le(golden, f"Blueprint_Reversa_{repo_name}.md")
    assert "InvoiceProcessor" in bp, "classe real da fixture não chegou ao Blueprint (cadeia de grounding quebrada)"
    assert "RoleManager" in bp


# ---------------------------------------------------------------------------
# Golden 2 — matriz cita arquivo:linha que EXISTEM
# ---------------------------------------------------------------------------

def test_golden_traceability_cita_arquivo_linha_reais(golden):
    matriz = _le(golden, "traceability_matrix.md")
    assert "invoice.py" in matriz

    m = re.search(r"invoice\.py:(\d+)", matriz)
    assert m, "evidência deve citar invoice.py:<linha>"
    linha = int(m.group(1))
    total_linhas = len((golden["repo"] / "billing" / "invoice.py").read_text(encoding="utf-8").splitlines())
    assert 1 <= linha <= total_linhas, f"linha citada ({linha}) não existe no arquivo ({total_linhas} linhas)"


# ---------------------------------------------------------------------------
# Golden 3 — manifest ancora a fonte (Bloco 1)
# ---------------------------------------------------------------------------

def test_golden_manifest_ancora_fonte(golden):
    manifest = json.loads(_le(golden, "manifest.json"))
    source = manifest.get("source")
    assert source, "manifest do pipeline deve conter o bloco source (ancoragem doc↔código)"
    assert re.fullmatch(r"[0-9a-f]{64}", source["source_digest"] or "")
    assert source["commit_hash"] is None  # fixture sem git
    assert source["source_files"] >= 3


# ---------------------------------------------------------------------------
# Golden 4 — alucinação simulada vira órfã com disclaimer (Bloco 2)
# ---------------------------------------------------------------------------

def test_golden_entidade_alucinada_vira_orfao_com_disclaimer(golden):
    matriz = _le(golden, "traceability_matrix.md")
    linha_unicornio = next(
        (ln for ln in matriz.splitlines() if "Unicornio" in ln), "",
    )
    assert linha_unicornio, "a entidade alucinada deve aparecer na matriz"
    assert "LACUNA" in linha_unicornio, "entidade sem lastro no código deve ser marcada como LACUNA"

    repo_name = golden["result"]["repo_name"]
    bp = _le(golden, f"Blueprint_Reversa_{repo_name}.md")
    assert "sem evidência no código" in bp, "§19 deve alertar sobre requisitos órfãos (possível alucinação)"
    assert "traceability_matrix.md" in bp


# ---------------------------------------------------------------------------
# Golden 5 — knowledge graph persistido com os nodes reais
# ---------------------------------------------------------------------------

def test_golden_code_graph_persistido_com_nodes_reais(golden):
    graph = json.loads(_le(golden, "code_graph.json"))
    nomes = {n.get("nome", "") for n in graph.get("nodes", [])}
    assert "InvoiceProcessor" in nomes
    assert "RoleManager" in nomes
