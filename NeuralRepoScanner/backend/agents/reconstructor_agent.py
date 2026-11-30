import logging
from backend.code_graph import (
    build_order_bottom_up,
    Node as GraphNode,
    CodeGraph,
)
from ._helpers import _fmt_json, _call_ollama_text, MODELO_ANALISE
from backend.llm_analyzer import _wrap_untrusted, _INJECTION_DEFENSE

logger = logging.getLogger(__name__)


class ReconstructorAgent:
    """
    Fase 7 — Reconstruction.
    Gera RECONSTRUCTION_PLAN.md completo com stack, ordem de build e fases.
    Incorpora máquinas de estado e permissões do Detective para um plano mais completo.
    """

    def __init__(self, scout: dict, excavation: dict, architecture: dict, writer: dict, reviewer: dict, detective: dict = None):
        self.scout = scout
        self.excavation = excavation
        self.architecture = architecture
        self.writer = writer
        self.reviewer = reviewer
        self.detective = detective or {}

    def run(self) -> dict:
        tech_stack = self.scout.get("tech_stack", [])
        sistema_resumo = self.scout.get("sistema_resumo", "")
        dependencies_md = self.scout.get("dependencies_md", "")[:2000]
        modules = self.excavation.get("modules", [])
        entidades = self.excavation.get("entidades", [])
        regras = self.excavation.get("regras_negocio", [])
        adrs = self.excavation.get("adrs", [])
        score = self.reviewer.get("score_geral", 0)
        questions_md = self.reviewer.get("questions_md", "")[:1500]
        c4_containers = self.architecture.get("c4_containers", "")[:1000]
        erd = self.architecture.get("erd_mermaid", "")[:800]
        state_machines_trecho = self.detective.get("state_machines_md", "")[:600]
        permissions_trecho = self.detective.get("permissions_md", "")[:500]
        git_adrs_trecho = self.detective.get("git_adrs_md", "")[:600]

        modulos_para_recon = [
            {"nome": m.get("nome", ""), "responsabilidade": m.get("responsabilidade", "")}
            for m in modules[:12]
        ]
        entidades_para_recon = [
            {
                "nome": e.get("nome", "") if isinstance(e, dict) else str(e),
                "atributos": (e.get("atributos", [])[:5] if isinstance(e, dict) else []),
            }
            for e in entidades[:10]
        ]

        # Topological sort do grafo: ordem bottom-up determinística para Secao 16.3.
        ordem_bottom_up_md = "🔴 LACUNA — knowledge graph indisponivel"
        graph_dict = self.scout.get("_graph") or {}
        if isinstance(graph_dict, dict) and graph_dict.get("nodes"):
            try:
                g = CodeGraph()
                for nd in graph_dict.get("nodes", []):
                    g.add_node(GraphNode(**{k: v for k, v in nd.items() if k in GraphNode.__dataclass_fields__}))
                from backend.code_graph import Edge as _Edge
                for ed in graph_dict.get("edges", []):
                    g.add_edge(_Edge(**{k: v for k, v in ed.items() if k in _Edge.__dataclass_fields__}))
                ordem = build_order_bottom_up(g)
                linhas = ["| # | Módulo | Arquivo | Camada inferida |", "|---|--------|---------|-----------------|"]
                for i, n in enumerate(ordem[:30], 1):
                    arq_lower = n.arquivo.lower()
                    if any(k in arq_lower for k in ("config", "settings", ".env")):
                        camada = "Infraestrutura"
                    elif any(k in arq_lower for k in ("model", "entity", "schema")):
                        camada = "Domínio"
                    elif any(k in arq_lower for k in ("service", "domain", "core")):
                        camada = "Serviços"
                    elif any(k in arq_lower for k in ("api", "router", "controller", "handler", "endpoint")):
                        camada = "API"
                    elif any(k in arq_lower for k in ("ui", "frontend", "view", "page", "component")):
                        camada = "Frontend"
                    else:
                        camada = "—"
                    linhas.append(f"| {i} | {n.nome} | `{n.arquivo}` | {camada} |")
                ordem_bottom_up_md = "\n".join(linhas)
            except Exception as e:
                logger.warning(f"ReconstructorAgent: falha ao calcular topological sort: {e}")

        # Defesa anti prompt-injection: todo conteudo derivado do repo/git e tratado
        # como dado inerte (ver writer_agent.py / scout_agent.py).
        _bloco_sistema_resumo = _wrap_untrusted("SISTEMA_RESUMO", sistema_resumo)
        _bloco_regras = _wrap_untrusted("REGRAS", _fmt_json(regras[:10]))
        _bloco_modulos = _wrap_untrusted("MODULOS", _fmt_json(modulos_para_recon, indent=2))
        _bloco_entidades = _wrap_untrusted("ENTIDADES", _fmt_json(entidades_para_recon, indent=2))
        _bloco_dependencies = _wrap_untrusted("DEPENDENCIAS", dependencies_md)
        _bloco_c4 = _wrap_untrusted("C4_CONTAINERS", c4_containers)
        _bloco_erd = _wrap_untrusted("ERD", erd)
        _bloco_state_machines = _wrap_untrusted("STATE_MACHINES", state_machines_trecho)
        _bloco_permissions = _wrap_untrusted("PERMISSIONS", permissions_trecho)
        _bloco_git_adrs = _wrap_untrusted("GIT_ADRS", git_adrs_trecho)
        _bloco_questions = _wrap_untrusted("LACUNAS", questions_md)

        prompt = f"""Você é um Arquiteto de Reconstrução de Sistemas. Sua tarefa é escrever um PLANO COMPLETO E DETALHADO para reconstruir do zero o seguinte sistema:

{_INJECTION_DEFENSE}

{_bloco_sistema_resumo}

Score de confiança da análise: {score}/100

Escreva o RECONSTRUCTION_PLAN.md completo com TODAS as seções abaixo. Seja ESPECÍFICO — use os dados reais da análise:

# RECONSTRUCTION_PLAN.md

## 1. Resumo Executivo
[Descrição do sistema, o que ele faz, para quem, e viabilidade de reconstrução baseada no score {score}/100]

## 2. Stack Tecnológico Confirmado
[Tabela com cada tecnologia, versão se conhecida, e papel no sistema]
| Tecnologia | Versão | Papel | Confiança |
|------------|--------|-------|-----------|
...

## 3. Arquitetura Alvo para Reconstrução
[Descreva a arquitetura recomendada baseada no C4 Containers identificado]
[Inclua o diagrama C4 ou descrição textual clara]

## 4. Entidades de Dados — Prioridade de Implementação
[Schema das entidades principais na ordem que devem ser criadas]
Para cada entidade: nome, atributos, tipo de dado, constraints

## 5. Módulos — Ordem de Build (bottom-up)
[Tabela ordenando módulos do mais fundamental ao mais dependente]
| # | Módulo | Responsabilidade | Depende de | Complexidade |
|---|--------|-----------------|------------|--------------|
...

## 6. Fases de Implementação
[Roadmap em fases sequenciais]
### Fase 1 — Infraestrutura Base
- Objetivo: [o que construir]
- Critérios de aceite: [como validar]
- Estimativa: [P/M/G]

### Fase 2 — [próxima fase]
...

## 7. Regras de Negócio Críticas a Implementar
[Lista numerada das regras de negócio extraídas, em ordem de importância]

## 8. Decisões Arquiteturais Identificadas (ADRs)
[Cada decisão que foi tomada na implementação original e que deve ser replicada]

## 9. Riscos e Lacunas 🔴
[O que NÃO foi possível determinar com certeza e precisa de investigação]

## 10. Próximos Passos Imediatos
1. [ação concreta e específica]
2. [ação concreta e específica]
3. [ação concreta e específica]

# Dados da análise para usar no plano:
Stack: {_fmt_json(tech_stack)}
Módulos: {_bloco_modulos}
Entidades: {_bloco_entidades}
Regras de negócio: {_bloco_regras}
ADRs: {_fmt_json(adrs[:8])}
Dependências:
{_bloco_dependencies}
C4 Containers:
{_bloco_c4}
ERD:
{_bloco_erd}
{f"Máquinas de Estado:{chr(10)}{_bloco_state_machines}" if state_machines_trecho else ""}
{f"Sistema de Permissões:{chr(10)}{_bloco_permissions}" if permissions_trecho else ""}
{f"ADRs do Histórico Git:{chr(10)}{_bloco_git_adrs}" if git_adrs_trecho else ""}
Lacunas identificadas:
{_bloco_questions}

Escreva o plano completo. Quanto mais detalhado e específico, melhor."""

        plan_md = _call_ollama_text(prompt, model=MODELO_ANALISE, num_predict=4500)

        if not plan_md.strip():
            logger.warning("ReconstructorAgent: plano vazio, gerando versão mínima.")
            plan_md = f"""# RECONSTRUCTION_PLAN.md

## 1. Resumo Executivo
Sistema: {sistema_resumo}
Score de análise: {score}/100 — análise parcial, reconstrução requer investigação adicional.

## 2. Stack Tecnológico
{chr(10).join(f"- {t}" for t in tech_stack) or "- Não identificado"}

## 3. Módulos Identificados
{chr(10).join(f"- **{m.get('nome','')}**: {m.get('responsabilidade','')}" for m in modules[:10]) or "- Não identificado"}

## 4. Lacunas Críticas
{questions_md or "- Pipeline de análise não gerou dados suficientes. Execute nova análise."}
"""

        # Anexa a tabela determinística do topological sort sempre, independente do LLM.
        # Isso garante que a Secao 16.3 do Blueprint tenha conteudo factual mesmo se o
        # plano gerado pelo LLM for raso.
        plan_md = (plan_md.rstrip() + "\n\n## Ordem de Implementacao Bottom-Up (calculada pelo knowledge graph)\n\n"
                   + ordem_bottom_up_md + "\n")

        return {
            "reconstruction_plan_md": plan_md,
            "ordem_bottom_up_md": ordem_bottom_up_md,
        }
