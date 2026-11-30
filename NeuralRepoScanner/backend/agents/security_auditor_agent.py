"""SecurityAuditorAgent — §20 Modelo de Ameaças do Blueprint v2.1 (Sprint 46, Bloco B).

Híbrido (decisão do usuário 1+3):
  - Base DETERMINÍSTICA garantida: checklist OWASP Top 10 2025 com aplicabilidade
    inferida dos sinais do código (auth, banco, API, dependências, dados pessoais,
    componente de IA) + OWASP LLM Top 10 quando há IA. Sempre presente, mesmo sem LLM.
  - Enriquecimento LLM opcional (failover/air-gapped): refina a prosa introdutória.
    Se o LLM falhar, o determinístico permanece — a seção nunca fica vazia.

Consumido pelo WriterAgent na §20 via `arts["security_audit"]["threat_model_md"]`.
"""
from __future__ import annotations

import logging

from ._helpers import _call_ollama_text, MODELO_ANALISE

logger = logging.getLogger(__name__)

# OWASP Top 10 2025 (rótulos do Blueprint_Reversa_TEMPLATE.md §20.1).
_OWASP_2025 = [
    ("A01", "Broken Access Control", "Autorização por objeto/recurso (anti-IDOR), deny-by-default"),
    ("A02", "Security Misconfiguration", "Hardening de config, secrets fora do código, headers seguros"),
    ("A03", "Software Supply Chain Failures", "Pin de versões, lockfile, varredura de dependências"),
    ("A04", "Cryptographic Failures", "TLS, hashing forte de senha, sem segredos em claro"),
    ("A05", "Injection", "Queries parametrizadas, validação/escape de input externo"),
    ("A06", "Insecure Design", "Modelagem de ameaças no design, limites de confiança claros"),
    ("A07", "Authentication Failures", "MFA/rate-limit, política de sessão e tokens"),
    ("A08", "Software and Data Integrity Failures", "Assinatura de artefatos, CI confiável, integridade de updates"),
    ("A09", "Security Logging and Alerting Failures", "Logs de segurança estruturados, alertas, sem PII em log"),
    ("A10", "Mishandling of Exceptional Conditions", "Tratamento de exceções consistente, fail-closed"),
]

# OWASP LLM Top 10 2025 (Blueprint_Reversa_TEMPLATE.md §20.2) — só quando há IA.
_LLM_TOP10 = [
    ("LLM01", "Prompt Injection", "Separar instrução de dado, sanitizar input do usuário"),
    ("LLM02", "Sensitive Information Disclosure", "Filtrar segredos/PII das respostas"),
    ("LLM03", "Supply Chain", "Origem confiável de modelos e pesos"),
    ("LLM04", "Data and Model Poisoning", "Validar dados de treino/contexto"),
    ("LLM05", "Improper Output Handling", "Tratar saída do modelo como não-confiável"),
    ("LLM06", "Excessive Agency", "Limitar ferramentas/escopo do agente"),
    ("LLM07", "System Prompt Leakage", "Não embutir segredos no system prompt"),
    ("LLM08", "Vector and Embedding Weaknesses", "Controle de acesso no índice vetorial"),
    ("LLM09", "Misinformation", "Marcar confiança, citar fontes"),
    ("LLM10", "Unbounded Consumption", "Limites de tokens/custo, timeout"),
]

_IA_SINAIS = (
    "ollama", "openai", "llm", "torch", "transformers", "langchain", "anthropic",
    "huggingface", "gpt", "embedding", "tensorflow", "pytorch", "genai", "gemini",
)


class SecurityAuditorAgent:
    def __init__(self, scout: dict, archaeologist: dict, detective: dict = None):
        self.scout = scout or {}
        self.archaeologist = archaeologist or {}
        self.detective = detective or {}

    def _sinais(self) -> dict:
        stack = " ".join(str(t) for t in self.scout.get("tech_stack", [])).lower()
        deps = (self.scout.get("dependencies_md", "") or "").lower()
        blob_ia = stack + " " + deps
        # agents-b#8: o sinal de banco conta só entidade ANCORADA no grafo (gate
        # Sprint 51, como o Writer); órfã é possível alucinação.
        from .entity_grounding import ground_entidades
        ancoradas = ground_entidades(self.archaeologist.get("entidades") or [],
                                     self.scout.get("_graph") or {})["ancoradas"]
        return {
            "auth": bool((self.detective.get("permissions_md") or "").strip()),
            "db": bool(ancoradas),
            "api": bool(self.archaeologist.get("modules")),
            "deps": bool((self.scout.get("dependencies_md") or "").strip()),
            "ia": any(s in blob_ia for s in _IA_SINAIS),
        }

    @staticmethod
    def _aplica(codigo: str, s: dict) -> bool:
        regras = {
            "A01": s["auth"], "A02": True, "A03": s["deps"],
            "A04": s["auth"] or s["db"], "A05": s["db"] or s["api"],
            "A06": True, "A07": s["auth"], "A08": s["deps"],
            "A09": True, "A10": True,
        }
        return regras.get(codigo, True)

    def run(self) -> dict:
        s = self._sinais()

        linhas = [
            "> 🟡 Checklist OWASP gerado por heurística a partir dos sinais do código "
            "(auth, banco, API, dependências, IA). Confirme os controles na implementação.",
            "",
            "### 20.1 OWASP Top 10 2025 — Checklist de Aplicabilidade",
            "",
            "| Risco | Aplica? | Controle previsto | Confiança |",
            "|-------|---------|-------------------|-----------|",
        ]
        for cod, nome, controle in _OWASP_2025:
            aplica = "sim" if self._aplica(cod, s) else "não"
            linhas.append(f"| {cod} {nome} | {aplica} | {controle} | 🟡 |")

        if s["ia"]:
            linhas += [
                "",
                "### 20.2 OWASP LLM Top 10 2025 (componente de IA detectado)",
                "",
                "| Risco | Aplica? | Controle previsto | Confiança |",
                "|-------|---------|-------------------|-----------|",
            ]
            for cod, nome, controle in _LLM_TOP10:
                linhas.append(f"| {cod} {nome} | sim | {controle} | 🟡 |")
        else:
            linhas += ["", "### 20.2 OWASP LLM Top 10 2025", "",
                       "🔴 LACUNA — nenhum componente de IA detectado na stack."]

        linhas += [
            "",
            "### 20.3 Resultados de Validação Adversarial",
            "",
            "🔴 LACUNA — Rodar validação adversarial pré-release (T3/T4, Regra 27(j)).",
        ]
        det_md = "\n".join(linhas)

        # Enriquecimento LLM opcional (prosa introdutória). Fallback = só o determinístico.
        intro = self._intro_llm(s)
        return {"threat_model_md": (intro + "\n\n" + det_md) if intro else det_md,
                "sinais": s}

    def _intro_llm(self, s: dict) -> str:
        sistema = self.scout.get("sistema_resumo", "")
        if not sistema:
            return ""
        prompt = (
            "Em 2-3 frases em PT-BR, resuma a superfície de ataque deste sistema para um "
            "Modelo de Ameaças. Seja específico e factual; não invente.\n\n"
            f"Sistema: {sistema}\n"
            f"Tem autenticação: {s['auth']}; banco: {s['db']}; API: {s['api']}; IA: {s['ia']}.\n"
            "Responda apenas o parágrafo."
        )
        try:
            resp = _call_ollama_text(prompt, model=MODELO_ANALISE, num_predict=250)
            return resp.strip() if resp and resp.strip() else ""
        except Exception as e:
            logger.warning(f"SecurityAuditorAgent: enriquecimento LLM falhou: {e}")
            return ""
