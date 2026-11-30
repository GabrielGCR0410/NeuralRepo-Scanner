import datetime
import logging
from ._helpers import _fmt_json, _call_ollama_text, MODELO_ANALISE, _pii_tokens, _atributos_do_dicionario
# M-16 (anti prompt-injection): entidades, regras, ADRs, resumo do sistema,
# dependências e inventário derivam do repositório sob auditoria (fonte não
# confiável) e são interpolados nos prompts do Writer. Envolvê-los em blocos
# demarcados + instrução de defesa impede que conteúdo hostil reescreva o
# Blueprint ou force afirmações falsas.
from backend.llm_analyzer import _wrap_untrusted, _INJECTION_DEFENSE

logger = logging.getLogger(__name__)


class WriterAgent:
    """
    Fase 5 — Generation (Blueprint Reversa v2.1).

    Gera o documento único Blueprint_Reversa_<Nome>.md seguindo a estrutura de
    **22 seções (0–21)** do `Roteiro_Blueprint_Reversa.md` v2.1 /
    `Blueprint_Reversa_TEMPLATE.md` (D:\\Projetos\\, READ-ONLY — apenas consultados).

    Cada seção é produzida por uma chamada curta ao LLM (com fallback
    determinístico) ou montada deterministicamente. As respostas do ClarifyAgent
    (quando o usuário respondeu) são costuradas na seção correspondente, marcadas
    🟢 (confirmado pelo usuário).

    Clarify é SEMPRE opcional: lacuna sem resposta permanece 🔴 LACUNA, tanto na
    primeira análise quanto nas reanálises. O pipeline nunca bloqueia por isso.

    Seções §20 (Modelo de Ameaças) e §21 (Inventário de Dados Pessoais) consomem
    os artefatos `security_audit` / `privacy_audit` (SecurityAuditorAgent /
    PrivacyAuditorAgent). Quando ausentes, a estrutura do template é mantida
    marcada 🔴 LACUNA.
    """

    # Mapa: category do ClarifyAgent -> rótulo da seção alvo (rastreabilidade na §16).
    _CLARIFY_SECAO = {
        "regras": "§7 Regras de Negócio",
        "estados": "§9 Máquinas de Estado",
        "rbac": "§10 Sistema de Permissões / RBAC",
        "dominio": "§0 Resumo de Referência",
        "topologia": "§4 Inventário de Módulos",
    }

    def __init__(self, scout: dict, excavation: dict, architecture: dict, detective: dict = None,
                 explorer: dict = None, extract_soul: dict = None, clarify: dict = None,
                 security_audit: dict = None, privacy_audit: dict = None,
                 tracer: dict = None, skill: dict = None):
        self.scout = scout
        self.excavation = excavation
        self.architecture = architecture
        self.detective = detective or {}
        self.explorer = explorer or {}
        # Sprint 26 (Bloco 1): consome a "Alma do Projeto" para abrir o Blueprint
        self.extract_soul = extract_soul or {}
        # Sprint 46: respostas do Clarify (opcionais) + audits de segurança/privacidade
        self.clarify = clarify or {}
        self.security_audit = security_audit or {}
        self.privacy_audit = privacy_audit or {}
        # Sprint 49 (Bloco 2): matriz do Tracer — órfão (requisito sem evidência
        # arquivo:linha no grafo) penaliza o §19 e gera disclaimer de fidelidade.
        self.tracer = tracer or {}
        # Sprint 60 (lacuna #5): manifesto da Skill (SkillManifestAgent). Vazio
        # em repositório comum — a §22 só é emitida quando `is_skill` é True.
        self.skill = skill or {}
        # Lookup {category: answer} apenas das clarifications RESPONDIDAS.
        self._clarify_respostas: dict[str, str] = {}
        clarifs = self.clarify.get("clarifications", []) if isinstance(self.clarify, dict) else []
        for c in clarifs:
            ans = (c.get("answer") or "").strip()
            if ans:
                self._clarify_respostas[c.get("category", "")] = ans

    def _bloco_usuario(self, category: str) -> str:
        """Se o usuário respondeu uma lacuna desta categoria via Clarify, devolve um
        bloco 🟢 autoritativo para prefixar a seção. Caso contrário, string vazia
        (responder é sempre opcional)."""
        ans = self._clarify_respostas.get(category, "")
        if not ans:
            return ""
        return f"> 🟢 **Confirmado pelo usuário (Clarify):** {ans}\n\n"

    @staticmethod
    def _ou_lacuna(conteudo: str, motivo: str) -> str:
        c = (conteudo or "").strip()
        return c if c else f"🔴 LACUNA — {motivo}"

    @staticmethod
    def _prompt_seguro(label: str, payload) -> str:
        """M-16: embrulha um payload não-confiável (entidades, regras, ADRs, etc.)
        em delimitadores com nonce (`_wrap_untrusted`) para uso nos prompts do
        Writer. KISS: aceita str ou objeto serializável — o que não for str passa
        por `_fmt_json` antes de demarcar."""
        body = payload if isinstance(payload, str) else _fmt_json(payload, indent=2)
        return _wrap_untrusted(label, body)

    def _safe_chunk(self, prompt: str, num_predict: int = 1500, fallback: str = "") -> str:
        """Chama Ollama em modo texto e devolve resposta ou fallback se falhar."""
        try:
            resp = _call_ollama_text(prompt, model=MODELO_ANALISE, num_predict=num_predict)
            return resp.strip() if resp and resp.strip() else fallback
        except Exception as e:
            logger.warning(f"WriterAgent: chunk falhou: {e}")
            return fallback

    def _format_explorer_descriptions(self, explorer_modules: dict, explorer_classes: dict) -> str:
        """Formata as descricoes do Explorer (Code Wiki style) como Markdown.
        Esta secao e deterministica — NAO depende de LLM extra alem das chamadas
        curtas que o Explorer ja fez. Garante conteudo no Blueprint mesmo quando
        a Secao detalhada falhar."""
        if not explorer_modules and not explorer_classes:
            return "🔴 LACUNA — Explorer nao gerou descricoes (knowledge graph indisponivel)."
        partes = []
        if explorer_modules:
            partes.append("**Modulos descritos:**\n")
            for arquivo, descr in explorer_modules.items():
                nome = descr.get("nome", arquivo)
                desc = descr.get("descricao", "")[:600]
                classes = ", ".join(descr.get("classes", [])[:6]) or "(nenhuma)"
                imports = ", ".join(descr.get("imports", [])[:5]) or "(nenhum)"
                partes.append(f"#### `{arquivo}` ({descr.get('linguagem', '?')})")
                partes.append(f"**Classes:** {classes}")
                partes.append(f"**Importa:** {imports}")
                partes.append(f"\n{desc}\n")
        if explorer_classes:
            partes.append("\n**Classes principais descritas:**\n")
            for chave, descr in explorer_classes.items():
                nome = descr.get("nome", chave)
                arquivo = descr.get("arquivo", "")
                heranca = ", ".join(descr.get("heranca", [])) or "(nenhuma)"
                metodos = ", ".join(descr.get("metodos", [])[:8]) or "(nao detectados)"
                desc = descr.get("descricao", "")[:500]
                partes.append(f"#### `{nome}` em `{arquivo}:{descr.get('linha', '?')}`")
                partes.append(f"**Heranca:** {heranca}")
                partes.append(f"**Metodos:** {metodos}")
                partes.append(f"\n{desc}\n")
        return "\n".join(partes)

    _TERMOS_PII = {
        "email", "mail", "cpf", "cnpj", "rg", "nome", "name", "sobrenome",
        "telefone", "phone", "celular", "endereco", "address", "senha", "password",
        "nascimento", "birth", "idade", "age", "genero", "gender", "raca", "etnia",
        "cartao", "card", "ip", "latitude", "longitude",
    }
    _PREFIXOS_PII = ("biometr", "religi", "saude", "geoloc")

    @classmethod
    def _detectar_pii(cls, entidades: list, data_dictionary_md: str) -> list[str]:
        """Heurística determinística de dados pessoais (LGPD §21), por TOKEN (não
        substring — 'quantidade' não casa 'idade'). Trata snake_case/camelCase/acentos."""
        partes: list[str] = []
        for e in entidades or []:
            if isinstance(e, dict):
                partes.append(str(e.get("nome", "")))
                for a in e.get("atributos", []) or []:
                    partes.append(str(a))
            else:
                partes.append(str(e))
        # agents-b#16: do dicionário só os nomes de atributo (não a prosa/cabeçalho).
        partes.append(_atributos_do_dicionario(data_dictionary_md))
        achados: set[str] = set()
        for tok in _pii_tokens(" ".join(partes)):
            if tok in cls._TERMOS_PII or any(tok.startswith(p) for p in cls._PREFIXOS_PII):
                achados.add(tok)
        return sorted(achados)

    def _inferir_tier(self, tem_rbac: bool, tem_pii: bool, tem_entidades: bool, n_modulos: int) -> tuple[str, str]:
        """Heurística conservadora de Tier (T1 protótipo → T4 crítico). Marcada
        🟡 INFERIDO — deve ser confirmada manualmente."""
        if tem_pii and tem_rbac:
            return "T3", "processa dados pessoais e tem controle de acesso"
        if tem_rbac or (tem_pii and tem_entidades):
            return "T2", "aplicação funcional com autenticação ou dados sensíveis"
        if tem_entidades or n_modulos > 15:
            return "T2", "aplicação com persistência ou base de código de porte médio"
        return "T1", "protótipo, utilitário ou biblioteca pequena"

    def run(self) -> dict:
        modules = [m if isinstance(m, dict) else {"nome": str(m)} for m in (self.excavation.get("modules") or [])]
        regras = self.excavation.get("regras_negocio", [])
        entidades = self.excavation.get("entidades", [])
        adrs = self.excavation.get("adrs", [])
        tech_stack = self.scout.get("tech_stack", [])
        sistema_resumo = self.scout.get("sistema_resumo") or ""
        dependencies_md = (self.scout.get("dependencies_md") or "")[:1500]
        inventory_md = (self.scout.get("inventory_md") or "")[:2500]
        c4_context = self.architecture.get("c4_context") or ""
        c4_containers = self.architecture.get("c4_containers") or ""
        c4_components = self.architecture.get("c4_components") or ""
        erd_mermaid = self.architecture.get("erd_mermaid") or ""
        spec_impact_matrix_md = self.architecture.get("spec_impact_matrix_md") or ""
        flowchart_mermaid = self.excavation.get("flowchart_mermaid", "")
        data_dictionary_md = self.excavation.get("data_dictionary_md", "")
        state_machines_md = self.detective.get("state_machines_md", "")
        permissions_md = self.detective.get("permissions_md", "")
        domain_md = self.detective.get("domain_md", "")
        git_adrs_md = self.detective.get("git_adrs_md", "")

        # Knowledge graph (Code Wiki) — usado para enriquecer secoes 3 e 4.
        graph_dict = self.scout.get("_graph") or {}
        graph_resumo_md_local = self.scout.get("_graph_resumo_md", "")
        graph_nodes_local = graph_dict.get("nodes", []) if isinstance(graph_dict, dict) else []
        graph_totais = graph_dict.get("totais", {}) if isinstance(graph_dict, dict) else {}

        # Sprint 51 (gate anti-alucinação): ancora as entidades contra o knowledge
        # graph UMA vez e reusa em §5, §16, §19. Entidade sem símbolo real no grafo
        # é órfã (possível alucinação) e NÃO entra nos prompts nem infla o score.
        from .entity_grounding import ground_entidades, lacuna_entidades_md
        _grounding = ground_entidades(entidades, graph_dict)
        entidades_ancoradas = _grounding["ancoradas"]
        entidades_orfas = _grounding["orfas"]

        # --- §0/§2: Resumo Executivo (prosa) ---
        prompt_resumo = f"""Voce e um Technical Writer. Escreva um Resumo Executivo Markdown (3 a 5 frases) para o sistema descrito abaixo.

{_INJECTION_DEFENSE}

Sistema: {self._prompt_seguro("SISTEMA", sistema_resumo)}
Stack: {_fmt_json(tech_stack)}
Modulos identificados: {_fmt_json([m.get('nome','') for m in modules[:8]])}
Regras de negocio principais: {self._prompt_seguro("REGRAS", regras[:5])}

O resumo deve responder, em prosa concisa: (a) o que o sistema faz, (b) para quem, (c) qual problema resolve, (d) qual a proposta de valor. Use a escala de confianca 🟢🟡🔴 ao fim de cada afirmacao quando houver duvida.

Escreva apenas o paragrafo, sem cabecalho."""
        secao_resumo = self._safe_chunk(prompt_resumo, num_predict=400, fallback=sistema_resumo or "Resumo nao gerado.")

        # --- §4: Inventario detalhado de modulos ---
        classes_por_arquivo: dict[str, list[str]] = {}
        funcoes_por_arquivo: dict[str, list[str]] = {}
        for n in graph_nodes_local:
            arq = n.get("arquivo", "")
            tipo = n.get("tipo", "")
            nome_n = n.get("nome", "")
            if not arq or not nome_n:
                continue
            if tipo == "class":
                classes_por_arquivo.setdefault(arq, []).append(nome_n)
            elif tipo in ("function", "method"):
                funcoes_por_arquivo.setdefault(arq, []).append(nome_n)

        explorer_modules = self.explorer.get("module_descriptions", {}) if isinstance(self.explorer, dict) else {}
        explorer_classes = self.explorer.get("class_descriptions", {}) if isinstance(self.explorer, dict) else {}

        modulos_para_writer = []
        for m in modules[:12]:
            nome = m.get("nome", "")
            arquivo = m.get("arquivo", "")
            classes_grafo = classes_por_arquivo.get(arquivo, [])[:6]
            funcs_grafo = funcoes_por_arquivo.get(arquivo, [])[:8]
            descricao_explorer = ""
            if arquivo and arquivo in explorer_modules:
                descricao_explorer = explorer_modules[arquivo].get("descricao", "")[:600]
            modulos_para_writer.append({
                "nome": nome,
                "arquivo": arquivo,
                "responsabilidade": m.get("responsabilidade", ""),
                "descricao_explorer": descricao_explorer,
                "funcoes_principais": m.get("funcoes_principais", [])[:5],
                "classes_no_grafo": classes_grafo,
                "funcoes_no_grafo": funcs_grafo,
            })

        arquivos_ja_incluidos = {m["arquivo"] for m in modulos_para_writer if m.get("arquivo")}
        for arquivo, descr in list(explorer_modules.items())[:8]:
            if arquivo in arquivos_ja_incluidos:
                continue
            modulos_para_writer.append({
                "nome": descr.get("nome", arquivo),
                "arquivo": arquivo,
                "responsabilidade": descr.get("descricao", "")[:300],
                "descricao_explorer": descr.get("descricao", "")[:600],
                "funcoes_principais": descr.get("funcoes", [])[:5],
                "classes_no_grafo": descr.get("classes", [])[:6],
                "funcoes_no_grafo": descr.get("funcoes", [])[:8],
            })

        _bloco_modulos = self._prompt_seguro("MODULOS", modulos_para_writer)
        _bloco_inventario = self._prompt_seguro("INVENTARIO", inventory_md[:1800])
        prompt_modulos = f"""Voce e um arquiteto. Para cada modulo abaixo, escreva uma sub-secao Markdown no formato:

### 4.x [Nome do modulo]
- **Arquivo:** [caminho do arquivo]
- **Responsabilidade:** [o que o modulo faz especificamente]
- **Classes principais:** [liste classes do knowledge graph]
- **Funcoes/Metodos chave:** [liste funcoes do knowledge graph]
- **Dependencias internas:** [outros modulos que ele importa]
- **Dependencias externas:** [bibliotecas]
- **Confianca:** 🟢/🟡/🔴

{_INJECTION_DEFENSE}

Use as CLASSES e FUNCOES do knowledge graph (parser AST) — elas sao fatos extraidos do codigo, nao invente.

Modulos com fatos do grafo:
{_bloco_modulos}

Inventario de arquivos do projeto:
{_bloco_inventario}

Escreva apenas as sub-secoes 4.1, 4.2, ... uma por modulo."""
        secao_modulos = self._safe_chunk(prompt_modulos, num_predict=2500, fallback="_Inventario de modulos nao gerado pelo LLM. Consulte os artefatos brutos do Archaeologist._")

        # --- §5.1: Entidades (Sprint 51: gate anti-alucinação) ---
        # Sem entidade ancorada no grafo, NÃO chamamos o LLM (evita o ERD/entidades
        # fantasma de e-commerce) — emitimos LACUNA honesta listando as órfãs.
        if not entidades_ancoradas:
            secao_entidades = lacuna_entidades_md(entidades_orfas)
        else:
            prompt_entidades = f"""Para cada entidade de dominio, escreva uma sub-secao no formato:

#### Entidade [Nome]
| Atributo | Tipo | Restricoes | Descricao | Confianca |
|----------|------|-----------|-----------|-----------|

{_INJECTION_DEFENSE}

Entidades:
{self._prompt_seguro("ENTIDADES", entidades_ancoradas[:10])}

Inclua tipo, restricoes (PK, FK, NOT NULL, UNIQUE) e descricao quando inferiveis. Use 🟢/🟡/🔴."""
            secao_entidades = self._safe_chunk(prompt_entidades, num_predict=1500, fallback=data_dictionary_md or "_Entidades nao geradas._")
            if entidades_orfas:
                secao_entidades += (
                    "\n\n> 🔴 Entidade(s) propostas pela IA sem evidência no código "
                    "foram descartadas (grounding): "
                    + ", ".join(f"`{o}`" for o in entidades_orfas) + ".\n"
                )

        # --- §7: Regras de negocio numeradas ---
        if regras:
            prompt_regras = f"""Reescreva a lista de regras de negocio abaixo em formato numerado e enriquecido. Para cada regra, adicione classificacao de confianca 🟢 CONFIRMADO / 🟡 INFERIDO / 🔴 LACUNA, e quando possivel cite o modulo onde a regra parece estar implementada.

{_INJECTION_DEFENSE}

Regras:
{self._prompt_seguro("REGRAS", regras)}

Modulos disponiveis:
{_fmt_json([m.get('nome','') for m in modules[:12]])}

Escreva apenas a lista numerada Markdown."""
            secao_regras = self._safe_chunk(prompt_regras, num_predict=1500, fallback="\n".join(f"{i+1}. 🟡 {r}" for i, r in enumerate(regras)))
        else:
            secao_regras = "🔴 LACUNA — Nenhuma regra de negocio extraida do codigo."

        # --- §8: ADRs com formato detalhado ---
        if adrs:
            prompt_adrs = f"""Para cada decisao arquitetural abaixo, escreva uma sub-secao ADR no formato:

### ADR-XXX: [Titulo]
- **Contexto:** ...
- **Decisao:** ...
- **Consequencias:** ...
- **Evidencia:** [arquivo:linha ou "inferido"]
- **Confianca:** 🟢/🟡/🔴

{_INJECTION_DEFENSE}

Decisoes brutas:
{self._prompt_seguro("ADRS", adrs)}"""
            secao_adrs = self._safe_chunk(prompt_adrs, num_predict=1500, fallback="\n".join(f"### ADR-{i+1:03d}: {a}\n- **Confianca:** 🟡" for i, a in enumerate(adrs)))
        else:
            secao_adrs = "🔴 LACUNA — Nenhuma ADR identificada."

        # --- §11.1/11.4/11.5: APIs e contratos ---
        prompt_apis = f"""Identifique endpoints REST/GraphQL, eventos/webhooks e integracoes externas a partir dos dados. Escreva tres sub-secoes (11.1, 11.4, 11.5).

11.1 — Tabela de endpoints:
| Metodo | Path | Descricao | Auth | Parametros | Resposta |

11.4 — Tabela de eventos/webhooks (se houver).

11.5 — Tabela de integracoes externas (sistemas terceiros, protocolos).

{_INJECTION_DEFENSE}

Modulos: {_fmt_json([m.get('nome','') + ': ' + m.get('responsabilidade','') for m in modules[:10]])}
Regras: {self._prompt_seguro("REGRAS", regras[:6])}
Stack: {_fmt_json(tech_stack)}

Use 🔴 LACUNA quando nao houver evidencia."""
        secao_apis = self._safe_chunk(prompt_apis, num_predict=1500, fallback="🔴 LACUNA — APIs nao identificadas automaticamente.")

        # --- §12: Variaveis de ambiente ---
        prompt_envs = f"""Liste variaveis de ambiente provaveis para este sistema com base na stack e nas dependencias. Formato:

| Variavel | Obrigatoria | Padrao | Descricao |

{_INJECTION_DEFENSE}

Stack: {_fmt_json(tech_stack)}
Dependencias:
{self._prompt_seguro("DEPENDENCIAS", dependencies_md[:1000])}

Marque com 🟡 INFERIDO toda env nao confirmada por evidencia direta."""
        secao_envs = self._safe_chunk(prompt_envs, num_predict=800, fallback="🔴 LACUNA — Sem evidencias diretas de variaveis de ambiente. Verifique .env.example, README ou config.")

        # --- §13: Dependencias enriquecidas ---
        prompt_deps = f"""Para cada dependencia critica abaixo, monte uma linha de tabela com Pacote, Versao, Camada, Papel no sistema, Alternativas conhecidas. Foque em ate 15 dependencias mais relevantes.

{_INJECTION_DEFENSE}

Dependencias brutas:
{self._prompt_seguro("DEPENDENCIAS", dependencies_md[:2500])}

Stack: {_fmt_json(tech_stack)}

Cabecalho:
| Pacote | Versao | Camada | Papel | Alternativas |"""
        secao_deps = self._safe_chunk(prompt_deps, num_predict=1500, fallback=dependencies_md or "🔴 LACUNA — Dependencias nao detectadas.")

        # --- §14: User stories ---
        prompt_stories = f"""Escreva 6 a 10 user stories em Markdown numerado, no formato:

1. **Como [ator]**, quero **[acao]** para **[objetivo]**.
   - Pre-condicoes: ...
   - Fluxo principal: ...
   - Criterios de aceite: ...

{_INJECTION_DEFENSE}

Sistema: {self._prompt_seguro("SISTEMA", sistema_resumo)}
Modulos: {_fmt_json([m.get('nome','') + ': ' + m.get('responsabilidade','') for m in modules[:10]])}
Regras: {self._prompt_seguro("REGRAS", regras[:6])}"""
        secao_stories = self._safe_chunk(prompt_stories, num_predict=1500, fallback="🔴 LACUNA — User stories nao geradas.")

        # --- §15: Procedimento de reconstrucao ---
        prompt_recon = f"""Escreva um procedimento de reconstrucao bottom-up em Markdown com estas sub-secoes:

### 15.1 Pre-requisitos
[runtimes, ferramentas, contas externas necessarias]

### 15.2 Setup do Ambiente
[1) clonar/criar projeto, 2) instalar dependencias, 3) configurar envs, 4) inicializar banco, 5) migrations]

### 15.3 Ordem de Implementacao (bottom-up)
| # | Camada | O que construir | Depende de | Criterio de aceite |

### 15.4 Marcos de Validacao
- [ ] ...

{_INJECTION_DEFENSE}

Sistema: {self._prompt_seguro("SISTEMA", sistema_resumo)}
Stack: {_fmt_json(tech_stack)}
Modulos (em ordem de prioridade): {_fmt_json([m.get('nome','') for m in modules[:12]])}
Entidades principais: {_fmt_json([e.get('nome', '') if isinstance(e, dict) else str(e) for e in entidades_ancoradas[:8]])}"""
        secao_recon = self._safe_chunk(prompt_recon, num_predict=2500, fallback="🔴 LACUNA — Procedimento de reconstrucao nao gerado.")

        # ============ Montagem determinística ============
        repo_name = self.scout.get("_repo_name", "") or sistema_resumo[:40]
        data_str = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")

        # Sinais para Tier + PII (Sprint 51: usa entidades ANCORADAS, não as órfãs)
        tem_rbac = bool((permissions_md or "").strip())
        pii_campos = self._detectar_pii(entidades_ancoradas, data_dictionary_md)
        tem_pii = bool(pii_campos)
        tier, tier_motivo = self._inferir_tier(tem_rbac, tem_pii, bool(entidades_ancoradas), len(modules))

        # §2: Stack
        stack_table = "| Camada | Tecnologia | Versao | Proposito | Confianca |\n|--------|------------|--------|-----------|-----------|\n"
        for t in tech_stack[:12]:
            stack_table += f"| Stack | {t} | - | - | 🟡 |\n"
        if not tech_stack:
            stack_table += "| - | 🔴 LACUNA — stack nao detectada | - | - | 🔴 |\n"

        # §16: Lacunas consolidadas (inclui clarifications pendentes).
        lacunas = []
        if not regras: lacunas.append(("Regras de negocio", "§7"))
        if not adrs: lacunas.append(("ADRs", "§8"))
        if not entidades_ancoradas: lacunas.append(("Entidades de dominio", "§5"))
        if not state_machines_md: lacunas.append(("Maquinas de estado", "§9"))
        if not permissions_md: lacunas.append(("Permissoes / RBAC", "§10"))
        if not c4_context: lacunas.append(("Diagrama C4 Contexto", "§6"))
        if not erd_mermaid: lacunas.append(("ERD", "§5.2"))
        secao_lacunas = "| Lacuna | Secao | Impacto | Como resolver |\n|--------|-------|---------|---------------|\n"
        for nome_l, sec_l in lacunas:
            secao_lacunas += f"| {nome_l} | {sec_l} | medio | Investigacao manual no codigo ou Clarify |\n"
        # Perguntas do Clarify ainda não respondidas (opcional responder).
        clarifs = self.clarify.get("clarifications", []) if isinstance(self.clarify, dict) else []
        pendentes = [c for c in clarifs if not (c.get("answer") or "").strip()]
        for c in pendentes:
            sec = self._CLARIFY_SECAO.get(c.get("category", ""), "varias")
            secao_lacunas += f"| Clarify ({c.get('priority','?')}): {c.get('question','')[:70]} | {sec} | {c.get('priority','?')} | Responder em /api/reversa/clarify (opcional) |\n"
        if not lacunas and not pendentes:
            secao_lacunas += "| Nenhuma lacuna critica detectada | - | - | - |\n"

        # §6: Diagramas com fallback inteligente
        c4_context_block = c4_context if c4_context.strip() else self._fallback_c4_context(modules)
        c4_containers_block = c4_containers if c4_containers.strip() else self._fallback_c4_containers(modules, tech_stack)
        c4_components_block = c4_components if c4_components.strip() else "graph TD\n    Componentes[Componentes detalhados nao gerados] --> Investigacao[Requer analise manual]"
        erd_block = erd_mermaid if erd_mermaid.strip() else self._fallback_erd(entidades_ancoradas)
        flowchart_block = flowchart_mermaid if flowchart_mermaid.strip() else "flowchart TD\n    Inicio --> Processamento --> Fim"

        # Sprint 51: o ERD só conta para o score quando há entidade ancorada E o
        # diagrama não é a LACUNA honesta do gate anti-alucinação.
        tem_erd_real = bool(entidades_ancoradas) and bool(erd_mermaid.strip()) \
            and "SEM_ENTIDADES_ANCORADAS" not in erd_mermaid

        # §19: Score (Sprint 51: entidades ancoradas, não as órfãs alucinadas)
        score = min(100, len(modules) * 7 + len(regras) * 4 + len(entidades_ancoradas) * 6
                    + (10 if state_machines_md else 0) + (8 if permissions_md else 0)
                    + (5 if tem_erd_real else 0) + (5 if c4_context.strip() else 0))

        # Sprint 49 (Bloco 2): rastreabilidade do Tracer no §19. Órfão = requisito
        # extraído pela IA SEM evidência arquivo:linha no knowledge graph (possível
        # alucinação): penaliza o score (mesma fórmula do Reviewer — consistência)
        # e gera disclaimer. Sem tracer (regressão zero) nada muda no §19.
        tracer_total = int(self.tracer.get("total_requisitos") or 0)
        tracer_cobertos = int(self.tracer.get("requisitos_cobertos") or 0)
        tracer_orfaos = int(self.tracer.get("requisitos_orfaos") or 0)
        score = max(0, score - min(30, tracer_orfaos * 3))
        linhas_rastreio = ""
        disclaimer_rastreio = ""
        if self.tracer:
            linhas_rastreio = (
                f"| Requisitos rastreados (Tracer) | {tracer_total} |\n"
                f"| Requisitos com evidência no código | {tracer_cobertos} |\n"
                f"| Requisitos sem evidência no código (órfãos) | {tracer_orfaos} |\n"
            )
            if tracer_orfaos > 0:
                disclaimer_rastreio = (
                    f"\n> 🔴 **Atenção (fidelidade):** {tracer_orfaos} requisito(s) extraído(s) "
                    "pela IA estão sem evidência no código (possível alucinação). Revise a "
                    "`traceability_matrix.md` antes de confiar neles.\n"
                )

        # §11.3: Tabela statusCode -> error code (template fixo determinístico)
        tabela_erros = (
            "| Status code | Error code (body) | Casos típicos |\n"
            "|-------------|-------------------|---------------|\n"
            "| 400 | `invalid_request` | Body malformado, validação falhou |\n"
            "| 401 | `unauthorized` | Sessão inválida, credenciais erradas |\n"
            "| 404 | `not_found` | Recurso não existe ou não pertence ao usuário |\n"
            "| 409 | `conflict` | Estado inconsistente, double-submit |\n"
            "| 413 | `payload_too_large` | Body acima do limite |\n"
            "| 422 | `validation_failed` | Operação semanticamente inválida |\n"
            "| 429 | `rate_limited` | Rate limit excedido |\n"
            "| 500 | `internal_error` | Erro inesperado (somente este) |\n"
            "| 503 | `<dominio>_unavailable` | Dependência externa indisponível |\n"
            "\n> 🟡 Tabela canônica padrão. Ajuste aos error codes reais do sistema quando confirmados.\n"
        )

        # §20: Modelo de Ameaças (do SecurityAuditorAgent, ou estrutura template em lacuna).
        threat_md = (self.security_audit.get("threat_model_md") if isinstance(self.security_audit, dict) else "") or ""
        secao_threat = self._ou_lacuna(
            threat_md,
            "Modelo de Ameaças não gerado. Aplicável a T3/T4 e a T2 com autenticação/input externo. "
            "Será preenchido pelo SecurityAuditorAgent (OWASP Top 10 + LLM Top 10).",
        )

        # §21: Inventário de Dados Pessoais (do PrivacyAuditorAgent, ou heurística PII).
        privacy_md = (self.privacy_audit.get("privacy_md") if isinstance(self.privacy_audit, dict) else "") or ""
        if not privacy_md.strip():
            if pii_campos:
                privacy_md = (
                    "> 🟡 Detecção heurística de dados pessoais (confirmar finalidade/base legal).\n\n"
                    # agents-b#18: as 7 colunas do TEMPLATE/Roteiro da §21 (com
                    # Compartilhamento e Categoria do titular).
                    "| Categoria de dado | Finalidade | Base legal | Retenção | Compartilhamento "
                    "| Categoria do titular | Sensibilidade |\n"
                    "|-------------------|------------|------------|----------|------------------"
                    "|----------------------|---------------|\n"
                    + "".join(f"| {campo} | 🔴 a confirmar | 🔴 a confirmar | 🔴 a confirmar | 🔴 a confirmar "
                              f"| 🔴 a confirmar | 🟡 a avaliar |\n" for campo in pii_campos)
                )
            else:
                privacy_md = "🔴 LACUNA — Nenhum dado pessoal detectado automaticamente. Confirmar se o sistema processa PII (LGPD/GDPR)."

        # §22 (Sprint 60, lacuna #5): Manifesto da Skill. Emitida SÓ quando o alvo
        # é uma Skill (HF ou local) — repositório comum não ganha seção vazia. O
        # conteúdo é 100% determinístico (SkillManifestAgent, sem LLM).
        secao_skill = ""
        if isinstance(self.skill, dict) and self.skill.get("is_skill") and self.skill.get("skill_md"):
            secao_skill = (
                "\n---\n\n## 22. Manifesto da Skill\n\n"
                "> Esta análise é de uma **Skill** (agente/ferramenta de IA), não de uma aplicação "
                "comum: o que define o comportamento não são módulos e entidades, e sim o manifesto, "
                "os prompts, os guardrails e o modelo de que ela depende.\n\n"
                f"{self.skill['skill_md'].strip()}\n"
            )

        # Sprint 26 (Bloco 1): "Alma do Projeto" abre o Blueprint quando disponível.
        soul_md = (self.extract_soul.get("soul_md") if isinstance(self.extract_soul, dict) else "") or ""
        soul_section = f"\n{soul_md.strip()}\n\n---\n\n" if soul_md.strip() else ""

        # §0: Resumo de Referência (cópia curta; sincroniza com o Context quando existir).
        bloco_dominio = self._bloco_usuario("dominio")
        resumo_ref = (
            bloco_dominio
            + f"- **O que é:** {sistema_resumo or '🔴 LACUNA'}\n"
            + f"- **Para quem / problema:** {self._ou_lacuna(domain_md.strip()[:300], 'consultar o Context do projeto')}\n"
            + f"- **Status atual:** Engenharia reversa automática (revisar lacunas antes de reconstruir)\n"
        )

        blueprint_md = f"""# Blueprint Reversa — {repo_name}
**Versão:** 2.1  |  **Data:** {data_str}  |  **Status:** Gerado pelo Reversa

> Documento técnico de referência para construção e reconstrução do sistema. Um agente de IA ou
> desenvolvedor deve conseguir recriar o sistema seguindo apenas este Blueprint.
> Marque cada afirmação: 🟢 CONFIRMADO no código / 🟡 INFERIDO / 🔴 LACUNA — desconhecido.
>
> **Para propósito, público-alvo e decisões estratégicas:** consulte o Context do projeto.
> **Nomenclatura:** este arquivo se chama `Blueprint_Reversa_{repo_name}.md`.

---
{soul_section}
## 0. Resumo de Referência

{resumo_ref}

---

## 1. Identidade do Sistema

| Campo | Valor |
|-------|-------|
| Nome | {repo_name} |
| Repositorio / Localização | {self.scout.get('_repo_url', 'N/A')} |
| Tipo | {tech_stack[0] if tech_stack else '🔴 LACUNA'} |
| Linguagens principais | {', '.join(str(t) for t in tech_stack[:5]) or '🔴 LACUNA'} |
| Total de arquivos | {self.scout.get('total_arquivos', '?')} |
| Data desta especificação | {data_str} |
| Tier do Projeto | 🟡 {tier} — INFERIDO ({tier_motivo}); confirmar por Regra 4(a.1) |

---

## 2. Stack Tecnológico Completo

{stack_table}

{secao_resumo}

---

## 3. Arquitetura de Diretórios

{self._ou_lacuna(inventory_md, 'Inventario nao gerado.')}

### 3.1 Sumário Estrutural (knowledge graph)

{self._ou_lacuna(graph_resumo_md_local, 'Knowledge graph nao construido.')}

**Totais extraidos pelo parser AST:** modulos={graph_totais.get('modulos', '?')}, classes={graph_totais.get('classes', '?')}, funcoes/metodos={graph_totais.get('funcoes', '?')}, imports={graph_totais.get('imports', '?')}, herancas={graph_totais.get('herancas', '?')}.

---

## 4. Inventário de Módulos

{self._bloco_usuario("topologia")}### 4.0 Descrições do Explorer (via knowledge graph)

{self._format_explorer_descriptions(explorer_modules, explorer_classes)}

### 4.1+ Inventário detalhado

{secao_modulos}

---

## 5. Modelo de Dados

### 5.1 Entidades

{secao_entidades}

### 5.2 Relacionamentos (ERD)

```mermaid
{erd_block}
```

### 5.3 Schema do Banco

{self._ou_lacuna(spec_impact_matrix_md, 'Schema/DDL nao identificado. Verificar migrations ou modelos ORM.')}

---

## 6. Diagramas de Arquitetura

### 6.1 C4 — Contexto

```mermaid
{c4_context_block}
```

### 6.2 C4 — Containers

```mermaid
{c4_containers_block}
```

### 6.3 C4 — Componentes

```mermaid
{c4_components_block}
```

### 6.4 Fluxograma Principal

```mermaid
{flowchart_block}
```

---

## 7. Regras de Negócio

{self._bloco_usuario("regras")}{secao_regras}

---

## 8. Decisões Arquiteturais (ADRs)

{secao_adrs}

---

## 9. Máquinas de Estado

{self._bloco_usuario("estados")}{self._ou_lacuna(state_machines_md, 'Nenhuma maquina de estado identificada.')}

---

## 10. Sistema de Permissões / RBAC

{self._bloco_usuario("rbac")}{self._ou_lacuna(permissions_md, 'Sistema de permissoes nao identificado.')}

---

## 11. APIs e Contratos

### 11.1 / 11.4 / 11.5 — Endpoints, Webhooks e Integrações

{secao_apis}

### 11.2 Tipos Request/Response Canônicos

🔴 LACUNA — Extrair do código os tipos canônicos (services devem importar destes; proibido redeclarar por módulo).

### 11.3 Tabela statusCode → error code

{tabela_erros}

---

## 12. Configuração e Variáveis de Ambiente

{secao_envs}

### 12.1 Constantes Cross-Sprint

🔴 LACUNA — Identificar valores usados em mais de um módulo (definir uma vez, importar nos consumidores).

---

## 13. Dependências Externas

{secao_deps}

---

## 14. Fluxos de Usuário

{secao_stories}

---

## 15. Procedimento de Reconstrução

{secao_recon}

---

## 16. Lacunas e Pontos de Atenção

{secao_lacunas}

---

## 17. Histórico de Decisões (do git)

{self._ou_lacuna(git_adrs_md or domain_md, 'Historico git nao analisado.')}

---

## 18. Critérios de Qualidade

- [ ] Cobertura de testes minima a definir
- [ ] Linter sem erros
- [ ] Documentacao atualizada (este Blueprint reflete o estado atual)
- [ ] Pipeline CI/CD verde
- [ ] Sem segredos commitados
- [ ] Logs estruturados e niveis configuraveis
- [ ] Tratamento de excecoes consistente

---

## 19. Score de Confiança

**Score Geral:** {score}/100

| Aspecto | Cobertura |
|---------|-----------|
| Modulos identificados | {len(modules)} |
| Regras de negocio | {len(regras)} |
| Entidades de dominio | {len(entidades_ancoradas)} |
| ADRs | {len(adrs)} |
| Maquinas de estado | {'sim' if state_machines_md else 'nao'} |
| Permissoes | {'sim' if permissions_md else 'nao'} |
| Diagrama C4 Contexto | {'sim' if c4_context.strip() else 'nao'} |
| ERD | {'sim' if tem_erd_real else 'nao'} |
{linhas_rastreio}{disclaimer_rastreio}
**Observação final:** Blueprint gerado automaticamente. Antes de reconstruir, revise as seções 🔴 LACUNA e, opcionalmente, responda as perguntas do Clarify para preencher o que não está no código.

---

## 20. Modelo de Ameaças

{secao_threat}

---

## 21. Inventário de Dados Pessoais

{privacy_md}
{secao_skill}"""

        return {
            "blueprint_md": blueprint_md,
            "sdd_md": blueprint_md,
            "openapi_md": secao_apis,
            "user_stories_md": secao_stories,
            "code_spec_matrix_md": spec_impact_matrix_md,
        }

    def _fallback_c4_context(self, modules: list) -> str:
        return "graph TD\n    Ator[Ator do sistema] --> Sistema[Sistema]\n    Sistema --> ServicoExterno[Servico Externo]"

    def _fallback_c4_containers(self, modules: list, tech_stack: list) -> str:
        linhas = ["graph LR", "    subgraph Sistema"]
        for i, m in enumerate(modules[:5]):
            nome = (m.get("nome", f"M{i}") if isinstance(m, dict) else str(m)).replace(" ", "_")
            linhas.append(f"        {nome}[{m.get('nome', f'Modulo {i}') if isinstance(m, dict) else m}]")
        linhas.append("    end")
        return "\n".join(linhas)

    def _fallback_erd(self, entidades: list) -> str:
        if not entidades:
            return "erDiagram\n    LACUNA{\n        string sem_entidades_identificadas\n    }"
        linhas = ["erDiagram"]
        for e in entidades[:8]:
            nome = (e.get("nome", "Entidade") if isinstance(e, dict) else str(e)).replace(" ", "_")
            linhas.append(f"    {nome.upper()} {{")
            atributos = e.get("atributos", []) if isinstance(e, dict) else []
            for a in atributos[:4]:
                linhas.append(f"        string {str(a).replace(' ', '_')[:30]}")
            if not atributos:
                linhas.append("        string id")
            linhas.append("    }")
        return "\n".join(linhas)
