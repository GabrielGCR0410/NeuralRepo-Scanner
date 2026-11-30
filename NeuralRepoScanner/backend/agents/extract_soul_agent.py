import json
import logging
from ._helpers import _call_ollama_text, _lista_de_textos, MODELO_ANALISE

logger = logging.getLogger(__name__)


class ExtractSoulAgent:
    """
    Fase 3.6 — Síntese da "Alma do Projeto" (Sprint 26, Bloco 1).

    Inspirado no `reversa-extract-soul` do projeto Reversa. Consome o output
    de Scout + Archaeologist + Detective + Explorer e produz UM documento
    curto (~500 palavras) que captura o DNA estratégico do sistema:
      1. Propósito — o que resolve, para quem
      2. Padrões macro — convenções repetidas no código
      3. Trade-offs assumidos — escolhas deliberadas com seus motivos
      4. Filosofia de design — por que cada peça foi escolhida
      5. DNA — 1 parágrafo síntese final

    Saída consumida por:
    - WriterAgent (abre o Blueprint com a "Alma do Projeto")
    - suggestion_engine.py (enriquece matching de aplicabilidade entre projetos)
    """

    def __init__(self, scout: dict, archaeologist: dict, detective: dict = None, explorer: dict = None):
        self.scout = scout or {}
        self.archaeologist = archaeologist or {}
        self.detective = detective or {}
        self.explorer = explorer or {}

    def run(self) -> dict:
        sistema_resumo = self.scout.get("sistema_resumo", "")
        # agents-a#18: tech_stack vem do LLM do Scout (ou de checkpoint antigo): string
        # saía letra a letra no fallback e item None/dict derrubava a fase (TypeError).
        tech_stack = _lista_de_textos(self.scout.get("tech_stack", []))
        inventory_md = (self.scout.get("inventory_md") or "")[:1200]
        deps_md = (self.scout.get("dependencies_md") or "")[:800]

        # Sinais do Archaeologist (regras de negócio + ADRs implícitos)
        regras = (self.archaeologist.get("regras_negocio") or [])[:8]
        adrs = (self.archaeologist.get("adrs") or [])[:6]

        # Sinais do Detective (decisões históricas, máquinas de estado, RBAC)
        domain_md = (self.detective.get("domain_md") or "")[:800]
        git_adrs_md = (self.detective.get("git_adrs_md") or "")[:600]
        state_machines_md = (self.detective.get("state_machines_md") or "")[:400]
        permissions_md = (self.detective.get("permissions_md") or "")[:400]
        todos_count = self.detective.get("todos_count", 0)

        # Padrões via Explorer (módulos centrais + classes)
        modulos = self.explorer.get("module_descriptions", {}) if isinstance(self.explorer, dict) else {}
        modulos_resumo = "; ".join(
            f"{arq}: {(info.get('descricao','') or '')[:80]}"
            for arq, info in list(modulos.items())[:8]
        ) or "(nenhum módulo descrito pelo Explorer)"

        from backend.llm_analyzer import _wrap_untrusted, _INJECTION_DEFENSE
        prompt = f"""Você é um arquiteto sênior fazendo a **síntese estratégica** de um sistema legado.
Sua tarefa NÃO é descrever o que ele faz tecnicamente (isso já está no SDD). Sua tarefa é
extrair a **ALMA** — propósito, padrões macro, trade-offs e filosofia.

{_INJECTION_DEFENSE}

# Resumo técnico já produzido pelos agentes anteriores
Sistema: {_wrap_untrusted("SISTEMA", sistema_resumo)}
Stack: {tech_stack}

## Inventário (trecho)
{_wrap_untrusted("INVENTARIO", inventory_md)}

## Dependências (trecho)
{_wrap_untrusted("DEPS", deps_md)}

## Regras de negócio extraídas
{_wrap_untrusted("REGRAS", json.dumps(regras, ensure_ascii=False)[:1000])}

## ADRs (decisões arquiteturais inferidas do código)
{_wrap_untrusted("ADRS", json.dumps(adrs, ensure_ascii=False)[:800])}

## Conhecimento implícito (Detective)
- Domínio: {_wrap_untrusted("DOMINIO", domain_md)}
- Histórico Git: {_wrap_untrusted("GIT_ADRS", git_adrs_md)}
- Máquinas de estado: {_wrap_untrusted("STATE_MACHINES", state_machines_md) if state_machines_md else '(nenhuma identificada)'}
- RBAC: {_wrap_untrusted("RBAC", permissions_md) if permissions_md else '(não identificado)'}
- TODOs/FIXMEs no código: {todos_count}

## Módulos centrais descritos
{_wrap_untrusted("MODULOS", modulos_resumo)}

---

# Sua resposta — formato OBRIGATÓRIO em Markdown puro (sem JSON), ~500 palavras:

## 🌟 Alma do Projeto

### 1. Propósito (3-4 frases)
[O que o sistema *realmente* resolve, para quem, qual dor mata. Não descreva tecnologia — descreva o PROBLEMA HUMANO ou DE NEGÓCIO sendo resolvido.]

### 2. Padrões Macro (3-5 bullets)
[Convenções e decisões REPETIDAS no código. Ex: "Usa repository pattern", "Sempre valida JWT no middleware", "Separa domain/application/infrastructure". Bullets curtos. Cite evidência: arquivo:padrão.]

### 3. Trade-offs Assumidos (2-4 bullets)
[Escolhas DELIBERADAS com seus motivos. Ex: "Escolheu MongoDB sobre PostgreSQL para velocidade de prototipagem", "Aceita acoplamento entre A e B pra simplificar Y". Não invente — só liste se houver evidência.]

### 4. Filosofia de Design (1 parágrafo)
[Por que cada peça grande foi escolhida. Que tipo de desenvolvedor projetou isso? Pragmático? Acadêmico? Conservador? Cite indicadores concretos.]

### 5. DNA Estratégico (1 parágrafo SINTÉTICO)
[Se você tivesse que descrever esse sistema em 1 parágrafo para alguém decidir se quer mantê-lo, evoluí-lo ou descartá-lo, o que você diria? Seja honesto sobre maturidade, riscos e potencial.]

---

ESCREVA AGORA o documento completo em Markdown puro. Sem JSON, sem code blocks adicionais, apenas Markdown."""

        soul_md = _call_ollama_text(prompt, model=MODELO_ANALISE, num_predict=1800)
        if not soul_md or not soul_md.strip():
            logger.warning("ExtractSoulAgent: LLM retornou vazio — gerando soul mínimo via heurística")
            soul_md = self._fallback_soul(sistema_resumo, tech_stack, regras)

        return {
            "soul_md": soul_md.strip(),
            "soul_status": "ok",
            "_signals_used": {
                "regras_count": len(regras),
                "adrs_count": len(adrs),
                "modulos_explorados": len(modulos),
                "tem_state_machines": bool(state_machines_md.strip()),
                "tem_rbac": bool(permissions_md.strip()),
            },
        }

    def _fallback_soul(self, sistema_resumo, tech_stack, regras) -> str:
        """Stub mínimo quando o LLM falha — preserva estrutura para o Writer consumir."""
        return (
            "## 🌟 Alma do Projeto\n\n"
            "### 1. Propósito\n"
            f"{sistema_resumo or 'Não foi possível sintetizar o propósito automaticamente.'}\n\n"
            "### 2. Padrões Macro\n"
            f"- Stack identificada: {', '.join(tech_stack) if tech_stack else 'não detectada'}\n\n"
            "### 3. Trade-offs Assumidos\n"
            "_LLM indisponível — sem inferência possível._\n\n"
            "### 4. Filosofia de Design\n"
            f"Sistema com {len(regras)} regras de negócio detectadas automaticamente. "
            "Análise mais profunda requer modelo LLM ativo.\n\n"
            "### 5. DNA Estratégico\n"
            "🔴 LACUNA — síntese estratégica não pôde ser gerada (LLM indisponível). "
            "Use o Blueprint completo para análise manual."
        )
