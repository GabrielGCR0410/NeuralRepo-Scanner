"""Regressão (etapa 2 / router_frontend) — "Stack obrigatória" do prompt sintético.

Achado services-misc#2: `_extract_tech_stack` usava regexes com `[^:]*` e `\\s*`,
que também casam quebras de linha. Os Blueprints reais (gerados pelo writer_agent)
têm o heading `## 2. Stack Tecnológico Completo` SEM ':' seguido de uma tabela; o
match corria até o primeiro ':' dezenas de linhas abaixo e o prompt mandava o
agente de IA usar, como stack obrigatória, 'python_ast', 'regex', o cabeçalho de
outra tabela ou um emoji — em 33 de 33 Blueprints reais.

Correção: a stack vem da coluna "Tecnologia" da tabela da seção "Stack
Tecnológico" (sem a linha de LACUNA); os padrões de linha única continuam como
fallback, mas presos à MESMA linha. Sem stack identificável → [] (a seção
"Stack obrigatória" some do prompt), nunca texto alheio.
"""
from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

# Trecho no formato EXATO do writer_agent (espelha Blueprint_Reversa_aider.md):
# heading da §2 sem ':', tabela, parágrafo, e mais abaixo o resumo do knowledge
# graph com "Parser usado: python_ast" — o primeiro ':' depois do heading.
BLUEPRINT_WRITER = """# Blueprint Reversa — demo-app
**Versão:** 2.1  |  **Data:** 2026-06-19  |  **Status:** Gerado pelo Reversa

---

## 🌟 Alma do Projeto

### 1. Propósito
O demo-app resolve a dor de quem precisa de uma API de leilões com lances assíncronos e auditoria.

### 2. Padrões Macro
- **Validação com Pydantic em todas as bordas** — evidência: `app/models.py`.

---

## 1. Identidade do Sistema

| Campo | Valor |
|-------|-------|
| Nome | demo-app |
| Tipo | Python 3.10 |
| Linguagens principais | Python 3.10, Python 3.11, FastAPI |

---

## 2. Stack Tecnológico Completo

| Camada | Tecnologia | Versao | Proposito | Confianca |
|--------|------------|--------|-----------|-----------|
| Stack | Python 3.10 | - | - | 🟡 |
| Stack | Python 3.11 | - | - | 🟡 |
| Stack | FastAPI | - | - | 🟡 |
| Stack | Litellm | - | - | 🟡 |
| Stack | Click | - | - | 🟡 |
| Stack | Pydantic | - | - | 🟡 |
| Stack | HTTPX | - | - | 🟡 |
| Stack | AIOHTTP | - | - | 🟡 |
| Stack | Git | - | - | 🟡 |


O demo-app é uma API de leilões em tempo real.

---

## 3. Arquitetura de Diretórios

- app/main.py — ponto de entrada

### 3.1 Sumário Estrutural (knowledge graph)

# Knowledge Graph — Resumo
- Parser usado: python_ast
- Arquivos analisados: 171
"""

STACK_WRITER_TOP8 = ["Python 3.10", "Python 3.11", "FastAPI", "Litellm",
                     "Click", "Pydantic", "HTTPX", "AIOHTTP"]

# §2 com a linha de LACUNA do writer (stack não detectada) — espelha
# Blueprint_Reversa_awesome-ai-devtools.md, cujo 1º ':' seguinte é "faz: 🟢".
BLUEPRINT_LACUNA = """# Blueprint Reversa — lista-curada

## 2. Stack Tecnológico Completo

| Camada | Tecnologia | Versao | Proposito | Confianca |
|--------|------------|--------|-----------|-----------|
| - | 🔴 LACUNA — stack nao detectada | - | - | 🔴 |


Este sistema é um repositório curado que lista ferramentas de IA.
- (a) O que o sistema faz: 🟢
- (b) Para quem: 🟢
"""

# Blueprints mais antigos: "## 3. Stack Tecnologico Completo" (sem acento) e, na
# seção de variáveis de ambiente, um "**Stack:**" SOZINHO na linha seguido de
# outra tabela — espelha Blueprint_Reversa_Awesome-AI4Med.md.
BLUEPRINT_ANTIGO = """# Blueprint Reversa — med-app

## 3. Stack Tecnologico Completo

| Camada | Tecnologia | Versao | Proposito | Confianca |
|--------|------------|--------|-----------|-----------|
| Stack | Python 3.11 | - | - | 🟡 |
| Stack | FastAPI | - | - | 🟡 |

---

## 13. Configuracao e Variaveis de Ambiente

**Stack:**

| Variável | Obrigatoria | Padrao | Descricao |
| --- | --- | --- | --- |
| PYTHON_VERSION | Sim | 3.11 | Versão do Python instalada no sistema |
"""


# ---------------------------------------------------------------------------
# _extract_tech_stack
# ---------------------------------------------------------------------------

def test_stack_vem_da_coluna_tecnologia_da_tabela_do_writer():
    from backend.services.synthetic_prompt import _extract_tech_stack

    assert _extract_tech_stack(BLUEPRINT_WRITER) == STACK_WRITER_TOP8  # antes: ['python_ast']


def test_stack_lacuna_devolve_lista_vazia_e_nao_texto_alheio():
    from backend.services.synthetic_prompt import _extract_tech_stack

    assert _extract_tech_stack(BLUEPRINT_LACUNA) == []  # antes: ['🟢']


def test_stack_heading_sem_acento_e_stack_solto_na_linha():
    from backend.services.synthetic_prompt import _extract_tech_stack

    # antes: ['Variável', 'Obrigatoria', 'Padrao', 'Descricao']
    assert _extract_tech_stack(BLUEPRINT_ANTIGO) == ["Python 3.11", "FastAPI"]


def test_padroes_de_linha_unica_nao_atravessam_quebra_de_linha():
    from backend.services.synthetic_prompt import _extract_tech_stack

    md = ("## Visão Geral\n\n**Stack:**\n\n- item de outra lista\n\n"
          "## Stack Tecnológico\n\nVer README.\n\nObservação: nada aqui é stack.\n")
    assert _extract_tech_stack(md) == []


def test_padroes_de_linha_unica_continuam_funcionando():
    from backend.services.synthetic_prompt import _extract_tech_stack

    assert _extract_tech_stack("Intro\n\nTech Stack: Python, Redis / Celery\n") == \
        ["Python", "Redis", "Celery"]
    assert _extract_tech_stack("**Stack:** Go, gRPC e PostgreSQL\n") == \
        ["Go", "gRPC", "PostgreSQL"]


# ---------------------------------------------------------------------------
# generate_quick + endpoint
# ---------------------------------------------------------------------------

def test_prompt_quick_lista_a_stack_real(tmp_path: Path):
    from backend.services.synthetic_prompt import generate_quick

    bp = tmp_path / "Blueprint_Reversa_demo-app.md"
    bp.write_text(BLUEPRINT_WRITER, encoding="utf-8")

    result = generate_quick(bp, "demo-app")

    assert "## Stack obrigatória\n- " + ", ".join(STACK_WRITER_TOP8) in result.prompt
    assert "python_ast" not in result.prompt
    assert "tech_stack" in result.sections_used


def test_prompt_quick_sem_stack_omite_a_secao(tmp_path: Path):
    from backend.services.synthetic_prompt import generate_quick

    bp = tmp_path / "Blueprint_Reversa_lista-curada.md"
    bp.write_text(BLUEPRINT_LACUNA, encoding="utf-8")

    result = generate_quick(bp, "lista-curada")

    assert "Stack obrigatória" not in result.prompt
    assert "tech_stack" not in result.sections_used


def test_endpoint_synthetic_prompt_quick_usa_a_stack_da_tabela():
    from backend.app import app
    from backend.reversa_orchestrator import get_default_orchestrator

    repo = "_etapa2_rf_prompt_stack"
    pasta = get_default_orchestrator().sdd_base / repo
    pasta.mkdir(parents=True, exist_ok=True)
    (pasta / f"Blueprint_Reversa_{repo}.md").write_text(BLUEPRINT_WRITER, encoding="utf-8")
    try:
        r = TestClient(app).get(f"/api/reversa/synthetic_prompt/{repo}?mode=quick")
    finally:
        shutil.rmtree(pasta, ignore_errors=True)

    assert r.status_code == 200, r.text
    prompt = r.json()["prompt"]
    assert "- " + ", ".join(STACK_WRITER_TOP8) in prompt
    assert "python_ast" not in prompt


# ---------------------------------------------------------------------------
# Corpus: Blueprints reais de amostra (_reversa_sdd/ na raiz do projeto)
# ---------------------------------------------------------------------------

_SDD_REAL = Path(__file__).resolve().parents[2] / "_reversa_sdd"
_BLUEPRINTS_REAIS = sorted(_SDD_REAL.glob("*/Blueprint_Reversa_*.md")) if _SDD_REAL.is_dir() else []
_LINHA_STACK_WRITER = re.compile(r"^\| Stack \| (.+?) \| - \| - \| 🟡 \|$")


def _stack_esperada(md: str) -> list[str]:
    """Tecnologias da §2 no formato fixo do writer (`| Stack | X | - | - | 🟡 |`)."""
    linhas = md.splitlines()
    inicio = next(i for i, l in enumerate(linhas)
                  if re.match(r"^#{1,6}\s+.*stack\s+tecnol[óo]gico", l, re.IGNORECASE))
    esperada: list[str] = []
    for linha in linhas[inicio + 1:]:
        if re.match(r"^#{1,6}\s", linha):
            break
        m = _LINHA_STACK_WRITER.match(linha.strip())
        if m and m.group(1) not in esperada:
            esperada.append(m.group(1))
    return esperada[:8]


@pytest.mark.skipif(not _BLUEPRINTS_REAIS, reason="sem Blueprints reais de amostra em _reversa_sdd/")
@pytest.mark.parametrize("blueprint", _BLUEPRINTS_REAIS, ids=lambda p: p.name)
def test_stack_dos_blueprints_reais_bate_com_a_tabela(blueprint: Path):
    from backend.services.synthetic_prompt import _extract_tech_stack

    md = blueprint.read_text(encoding="utf-8", errors="ignore")
    if not re.search(r"^#{1,6}\s+.*stack\s+tecnol[óo]gico", md, re.IGNORECASE | re.MULTILINE):
        pytest.skip("Blueprint sem a seção Stack Tecnológico do writer")

    assert _extract_tech_stack(md) == _stack_esperada(md)
