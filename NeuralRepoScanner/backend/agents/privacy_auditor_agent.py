"""PrivacyAuditorAgent — §21 Inventário de Dados Pessoais do Blueprint v2.1 (Sprint 46, Bloco B).

Híbrido (decisão do usuário 1+3):
  - Base DETERMINÍSTICA garantida: detecção de PII por TOKEN (trata snake_case,
    camelCase e acentos) sobre entidades/atributos e o dicionário de dados,
    montando a tabela LGPD/GDPR. Sempre presente, sem LLM.
  - Enriquecimento LLM opcional: sugere finalidade provável por categoria.
    Se o LLM falhar, mantém-se o determinístico com campos "🔴 a confirmar".

Consumido pelo WriterAgent na §21 via `arts["privacy_audit"]["privacy_md"]`.
"""
from __future__ import annotations

import logging

from ._helpers import _call_ollama_text, MODELO_ANALISE, _pii_tokens, _atributos_do_dicionario

logger = logging.getLogger(__name__)

# Match por TOKEN exato (não substring — evita "idade" ⊂ "quantidade").
_PII_EXATO = {
    "email": ("E-mail", "Comum"), "mail": ("E-mail", "Comum"),
    "cpf": ("CPF", "Comum"), "cnpj": ("CNPJ", "Comum"), "rg": ("RG", "Comum"),
    "nome": ("Nome", "Comum"), "name": ("Nome", "Comum"), "sobrenome": ("Nome", "Comum"),
    "telefone": ("Telefone", "Comum"), "phone": ("Telefone", "Comum"), "celular": ("Telefone", "Comum"),
    "endereco": ("Endereço", "Comum"), "address": ("Endereço", "Comum"),
    "senha": ("Credencial", "Comum"), "password": ("Credencial", "Comum"),
    "nascimento": ("Data de nascimento", "Comum"), "birth": ("Data de nascimento", "Comum"),
    "birthdate": ("Data de nascimento", "Comum"),
    "idade": ("Idade", "Comum"), "age": ("Idade", "Comum"),
    "genero": ("Gênero", "Sensível"), "gender": ("Gênero", "Sensível"),
    "raca": ("Raça/etnia", "Sensível"), "etnia": ("Raça/etnia", "Sensível"),
    "cartao": ("Cartão/pagamento", "Comum"), "card": ("Cartão/pagamento", "Comum"),
    "ip": ("Endereço IP", "Comum"),
    "latitude": ("Geolocalização", "Comum"), "longitude": ("Geolocalização", "Comum"),
}
# Match por PREFIXO de token (termos longos, sem risco de falso positivo).
_PII_PREFIXO = {
    "biometr": ("Biometria", "Sensível"),
    "religi": ("Religião", "Sensível"),
    "saude": ("Saúde", "Sensível"),
    "geoloc": ("Geolocalização", "Comum"),
}


class PrivacyAuditorAgent:
    def __init__(self, archaeologist: dict, scout: dict = None):
        self.archaeologist = archaeologist or {}
        self.scout = scout or {}

    def _tokens(self) -> set[str]:
        # agents-b#8 (gate Sprint 51): só entidades ANCORADAS no knowledge graph,
        # como o Writer — a órfã (possível alucinação) punha no §21 PII que só
        # existia numa entidade que o próprio Blueprint diz ter descartado.
        # Sem grafo, ground_entidades devolve as entidades como vieram.
        from .entity_grounding import ground_entidades
        entidades = ground_entidades(self.archaeologist.get("entidades", []) or [],
                                     self.scout.get("_graph") or {})["ancoradas"]
        partes: list[str] = []
        for e in entidades:
            if isinstance(e, dict):
                partes.append(str(e.get("nome", "")))
                for a in e.get("atributos", []) or []:
                    partes.append(str(a))
            else:
                partes.append(str(e))
        # agents-b#16: do dicionário de dados (prosa livre do LLM) só os nomes de
        # atributo — o cabeçalho '| Nome |' e as descrições viravam PII.
        partes.append(_atributos_do_dicionario(self.archaeologist.get("data_dictionary_md", "") or ""))
        return _pii_tokens(" ".join(partes))

    def _categorias(self) -> list[tuple[str, str]]:
        achados: dict[str, str] = {}
        for tok in self._tokens():
            hit = _PII_EXATO.get(tok)
            if not hit:
                for pref, val in _PII_PREFIXO.items():
                    if tok.startswith(pref):
                        hit = val
                        break
            if hit:
                cat, sens = hit
                if cat not in achados or sens == "Sensível":
                    achados[cat] = sens
        return sorted(achados.items())

    def run(self) -> dict:
        categorias = self._categorias()
        if not categorias:
            return {"privacy_md": "🔴 LACUNA — Nenhum dado pessoal detectado automaticamente. "
                                  "Confirmar manualmente se o sistema processa PII (LGPD/GDPR).",
                    "tem_pii": False, "categorias": []}

        finalidades = self._finalidades_llm([c for c, _ in categorias])
        linhas = [
            "> 🟡 Inventário por detecção heurística de PII. Confirme finalidade, base legal e retenção.",
            "",
            # agents-b#18: as 7 colunas do TEMPLATE/Roteiro da §21 — Compartilhamento
            # e Categoria do titular (campos centrais da LGPD) faltavam.
            "| Categoria de dado | Finalidade | Base legal | Retenção | Compartilhamento "
            "| Categoria do titular | Sensibilidade |",
            "|-------------------|------------|------------|----------|------------------"
            "|----------------------|---------------|",
        ]
        for categoria, sens in categorias:
            # agents-b#17: '|' vindo do LLM partia a linha da tabela em mais colunas.
            fin = finalidades.get(categoria, "🔴 a confirmar").replace("|", "\\|")
            sens_icon = "🟠 Sensível" if sens == "Sensível" else "Comum"
            linhas.append(f"| {categoria} | {fin} | 🔴 a confirmar | 🔴 a confirmar | 🔴 a confirmar "
                          f"| 🔴 a confirmar | {sens_icon} |")
        linhas += [
            "",
            "### 21.1 Auditoria Periódica",
            "🔴 LACUNA — Definir cadência de auditoria de conformidade (T3/T4, Regra 29(k)).",
        ]
        return {"privacy_md": "\n".join(linhas), "tem_pii": True,
                "categorias": [c for c, _ in categorias]}

    def _finalidades_llm(self, categorias: list[str]) -> dict[str, str]:
        sistema = self.scout.get("sistema_resumo", "")
        if not sistema or not categorias:
            return {}
        prompt = (
            "Para cada categoria de dado pessoal abaixo, sugira em PT-BR uma finalidade "
            "PROVÁVEL (curta) no contexto do sistema. Formato 'Categoria: finalidade', uma por linha. "
            "Se incerto, escreva 'a confirmar'. Não invente bases legais.\n\n"
            f"Sistema: {sistema}\n"
            f"Categorias: {', '.join(categorias)}"
        )
        try:
            resp = _call_ollama_text(prompt, model=MODELO_ANALISE, num_predict=300)
        except Exception as e:
            logger.warning(f"PrivacyAuditorAgent: enriquecimento LLM falhou: {e}")
            return {}
        out: dict[str, str] = {}
        # agents-b#15: a categoria MAIS LONGA que casa vence e encerra a linha —
        # 'Endereço IP: ...' também contém 'Endereço' e sobrescrevia a finalidade dele.
        por_tamanho = sorted(categorias, key=len, reverse=True)
        for linha in (resp or "").splitlines():
            if ":" in linha:
                cat, _, fin = linha.partition(":")
                cat, fin = cat.strip().strip("|").strip(), fin.strip()
                if not fin:
                    continue
                for c in por_tamanho:
                    if c.lower() in cat.lower():
                        out[c] = fin[:80]
                        break
        return out
