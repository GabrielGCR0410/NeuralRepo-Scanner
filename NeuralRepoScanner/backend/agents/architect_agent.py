import logging
import posixpath
import re
from ._helpers import (
    _fmt_json, _call_ollama, _call_ollama_text, MODELO_ANALISE,
    _json_do_llm, _normalizar_campos, _ESQUEMA_ARQUITETURA, _lista_de_textos,
)

logger = logging.getLogger(__name__)


# agents-a#17: os fallbacks C4 determinísticos iam ao Blueprint com nomes crus —
# 'módulo ação' (espaço no id), '[id]' do Next.js, '(auth)', sistema_resumo com
# parênteses/colchetes — e o parser do Mermaid rejeitava o diagrama. Id só com
# [A-Za-z0-9_]; rótulo sempre entre aspas (aspas internas viram #quot;).
def _id_mermaid(texto, padrao: str = "raiz") -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", str(texto or "")) or padrao


def _rotulo_mermaid(texto) -> str:
    return '"' + str(texto or "").replace('"', "#quot;") + '"'

# Teto de arestas de import examinadas (filtradas por tipo ANTES do corte).
_MAX_ARESTAS_IMPORT = 3000


def _cluster_do_arquivo(arquivo: str) -> str:
    """Container candidato de um módulo: diretório de 1º nível (ou 'raiz')."""
    arquivo = (arquivo or "").replace("\\", "/")
    return arquivo.split("/")[0] if "/" in arquivo else "raiz"


def _chave_pontilhada(caminho: str) -> str:
    """'app/models.py' → 'app.models' (a forma dos alvos de import do code_graph)."""
    sem_ext = re.sub(r"\.[^./]+$", "", (caminho or "").replace("\\", "/"))
    return sem_ext.replace("/", ".").strip(".")


class _ResolvedorDeImports:
    """Resolve o ALVO de uma aresta de import do code_graph para o cluster do
    módulo importado (agents-a#6).

    Os nós de módulo têm id por CAMINHO ('module:app/models.py'), mas os alvos de
    import vêm como o import foi escrito: pontilhado no Python ('module:app.models';
    import relativo perde o nível: 'from .models' vira 'module:models') ou relativo
    no JS ('module:./src/App.jsx', sem extensão às vezes). O `.get` exato antigo
    nunca casava — a seção "relações reais" do prompt saía sempre vazia e o C4
    Containers de fallback, sem setas. Mesmo remédio de `code_graph.central_modules`
    (casar por sufixo pontilhado), mais a resolução do relativo JS pelo diretório
    do módulo de origem. Alvo que não é módulo do grafo (os, react) → None.
    """

    def __init__(self, arquivos_de_modulos):
        self._por_chave: dict[str, set[str]] = {}
        self._por_segmento: dict[str, set[str]] = {}
        for arquivo in arquivos_de_modulos:
            chave = _chave_pontilhada(arquivo)
            if not chave:
                continue
            self._por_chave.setdefault(chave, set()).add(_cluster_do_arquivo(arquivo))
            for seg in chave.split("."):
                self._por_segmento.setdefault(seg, set()).add(chave)
        self._cache: dict[tuple[str, str], str | None] = {}

    def cluster(self, alvo: str, arquivo_origem: str) -> str | None:
        spec = (alvo[len("module:"):] if alvo.startswith("module:") else alvo).strip()
        cluster_origem = _cluster_do_arquivo(arquivo_origem)
        chave_cache = (spec, arquivo_origem if spec.startswith(".") else cluster_origem)
        if chave_cache not in self._cache:
            self._cache[chave_cache] = self._resolver(spec, arquivo_origem, cluster_origem)
        return self._cache[chave_cache]

    def _resolver(self, spec: str, arquivo_origem: str, cluster_origem: str) -> str | None:
        if not spec:
            return None
        if spec.startswith("."):  # relativo do JS/TS: './x', '../lib/y'
            base = posixpath.dirname((arquivo_origem or "").replace("\\", "/"))
            caminho = posixpath.normpath(posixpath.join(base, spec))
            if caminho.startswith(".."):
                return None
            chave = _chave_pontilhada(caminho) if re.search(r"\.[A-Za-z]{1,4}$", caminho) \
                else caminho.replace("/", ".").strip(".")
            for c in (chave, chave + ".index"):
                if c in self._por_chave:
                    return next(iter(self._por_chave[c]))
            return None
        chave = spec.replace("/", ".").replace("\\", ".")
        chave = re.sub(r"\.(?:py|js|jsx|ts|tsx|mjs|cjs)$", "", chave).strip(".")
        if not chave:
            return None
        # Candidatos: módulos cuja chave CONTÉM a sequência de segmentos importada
        # ('app.models' casa 'app.models' e 'src.app.models'; o pacote inteiro
        # 'app' — 'from app import auth' — casa 'app.auth'). Indexado pelo último
        # segmento importado para não varrer o grafo todo a cada aresta.
        alvo_seg = "." + chave + "."
        clusters: set[str] = set()
        for k in self._por_segmento.get(chave.split(".")[-1], ()):
            if alvo_seg in "." + k + ".":
                clusters |= self._por_chave[k]
        if not clusters:
            return None
        if cluster_origem in clusters:  # import relativo do Python sem o nível
            return cluster_origem
        return next(iter(clusters)) if len(clusters) == 1 else None  # ambíguo → sem seta


class ArchitectAgent:
    """
    Fase 4 — Architecture.

    Sprint 26 (Bloco 2): refatorado para Designer em 2 fases:
      - Fase A (Topologia): chamada curta pedindo descrição textual macro
        (camadas, fluxos, padrões). Saída: topology_md.
      - Fase B (Arquitetura concreta): consome topology + knowledge graph para
        gerar C4 Context/Containers/Components + ERD + impact matrix.

    Cada chamada LLM ficou ~40% menor que a versão monolítica anterior, o que
    melhora taxa de sucesso em modelos pequenos do fallback (Llama 3.2 3B).

    Retorno externo permanece compatível (adiciona apenas `topology_md`).
    """

    def __init__(self, excavation: dict, scout: dict, detective: dict = None, explorer: dict = None):
        self.excavation = excavation
        self.scout = scout
        self.detective = detective or {}
        self.explorer = explorer or {}

    def run(self) -> dict:
        """Orquestra Fase A (topologia) → Fase B (arquitetura concreta)."""
        topology_result = self._run_topology()
        architecture_result = self._run_architecture(topology_result.get("topology_md", ""))
        # Mescla os 2 outputs num dict único compatível com a interface antiga
        return {**architecture_result, "topology_md": topology_result.get("topology_md", "")}

    # ------------------------------------------------------------------
    # Fase A — Topologia (macro: camadas, fluxos, padrões)
    # ------------------------------------------------------------------

    def _run_topology(self) -> dict:
        """Gera descrição textual da topologia macro do sistema.

        Prompt curto (~1500 chars) pedindo análise estrutural de alto nível,
        sem diagramas. Foca em: camadas presentes, fluxos principais entre
        camadas, padrões arquiteturais identificáveis (Repository, Service
        Layer, MVC, hexagonal, etc.) e pontos de extensão.
        """
        sistema_resumo = self.scout.get("sistema_resumo", "Sistema de software.")
        # agents-a#18: string no lugar da lista saía letra a letra ('P, y, t, h').
        tech_stack = _lista_de_textos(self.scout.get("tech_stack", []))

        # Extrai clusters macro do knowledge graph (uma vez, reusado por Fase B)
        graph_dict = self.scout.get("_graph") or {}
        graph_nodes = graph_dict.get("nodes", []) if isinstance(graph_dict, dict) else []
        clusters: dict[str, list[str]] = {}
        for n in graph_nodes:
            if n.get("tipo") != "module":
                continue
            arq = n.get("arquivo", "")
            partes = arq.split("/")
            cluster = partes[0] if len(partes) > 1 else "raiz"
            clusters.setdefault(cluster, []).append(n.get("nome", ""))

        clusters_breve = [
            {"camada_candidata": k, "qtd_modulos": len(v), "exemplos": v[:5]}
            for k, v in sorted(clusters.items(), key=lambda x: len(x[1]), reverse=True)[:8]
        ]

        modules = self.excavation.get("modules", [])[:8]
        adrs = self.excavation.get("adrs", [])[:5]

        prompt_topology = f"""Você é um Arquiteto Sênior. Sua tarefa é descrever a TOPOLOGIA MACRO deste sistema — sem gerar diagramas, apenas análise estrutural concisa em Markdown.

# Sistema
{sistema_resumo}

# Stack: {", ".join(str(t) for t in tech_stack[:6])}

# Clusters identificados pelo parser AST (cada um é candidato a camada/container):
{_fmt_json(clusters_breve, indent=2)}

# Módulos com responsabilidades:
{_fmt_json([{"nome": (m.get("nome", "") if isinstance(m, dict) else str(m)), "resp": ((m.get("responsabilidade") or "") if isinstance(m, dict) else "")[:80]} for m in modules], indent=2)}

# Decisões arquiteturais inferidas (ADRs):
{_fmt_json(adrs)}

---

Produza um documento Markdown com EXATAMENTE 4 seções (sem JSON, sem code blocks adicionais):

## Topologia

### 1. Camadas / Containers
[Liste as camadas REAIS observadas no código. Para cada uma: nome, responsabilidade (1 frase), tecnologia principal. Use bullets curtos.]

### 2. Fluxos Principais
[Descreva 2-4 fluxos típicos de chamadas entre camadas. Use formato: `Camada A → Camada B → Camada C` + 1 frase explicando o caso de uso.]

### 3. Padrões Arquiteturais
[Identifique padrões usados (Repository, Service Layer, Hexagonal, MVC, CQRS, etc.). Para cada padrão, cite 1-2 evidências do código (arquivo/módulo onde aparece).]

### 4. Pontos de Extensão
[Onde o sistema foi projetado para crescer? Listas curtas: hooks, plugins, configurações, módulos opcionais. Se não houver, escreva "Sistema monolítico sem extensibilidade explícita identificada."]

ESCREVA AGORA em Markdown puro."""

        topology_md = _call_ollama_text(prompt_topology, model=MODELO_ANALISE, num_predict=1500)
        if not topology_md or not topology_md.strip():
            logger.warning("ArchitectAgent (Topologia): LLM retornou vazio — usando fallback heurístico")
            topology_md = self._fallback_topology(clusters_breve, modules, tech_stack)

        return {"topology_md": topology_md.strip()}

    def _fallback_topology(self, clusters_breve: list, modules: list, tech_stack: list) -> str:
        """Stub mínimo quando LLM falha — mantém formato consumível pela Fase B."""
        lines = ["## Topologia\n", "### 1. Camadas / Containers"]
        for c in clusters_breve[:6]:
            lines.append(f"- **{c.get('camada_candidata')}** — {c.get('qtd_modulos')} módulos")
        lines.append("\n### 2. Fluxos Principais\n_LLM indisponível — sem inferência._\n")
        lines.append("### 3. Padrões Arquiteturais")
        lines.append(f"- Stack detectada: {', '.join(str(t) for t in tech_stack[:4]) or 'indeterminada'}\n")
        lines.append("### 4. Pontos de Extensão\n🔴 LACUNA — não foi possível inferir.")
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # Fase B — Arquitetura concreta (C4 + ERD)
    # Migrado do `run()` monolítico — usa `topology_md` como contexto extra
    # ------------------------------------------------------------------

    def _run_architecture(self, topology_md: str = "") -> dict:
        entidades = self.excavation.get("entidades", [])
        modules = self.excavation.get("modules", [])
        regras = self.excavation.get("regras_negocio", [])
        adrs = self.excavation.get("adrs", [])
        tech_stack = _lista_de_textos(self.scout.get("tech_stack", []))  # agents-a#18
        sistema_resumo = self.scout.get("sistema_resumo", "Sistema de software.")

        # Knowledge graph (Code Wiki style) como fonte de fatos estruturais.
        graph_dict = self.scout.get("_graph") or {}
        graph_nodes = graph_dict.get("nodes", []) if isinstance(graph_dict, dict) else []
        graph_edges = graph_dict.get("edges", []) if isinstance(graph_dict, dict) else []
        # Containers candidatos: agrupa modulos por diretorio raiz (1o nivel).
        # Cada agrupamento natural é um container.
        clusters: dict[str, list[str]] = {}
        for n in graph_nodes:
            if n.get("tipo") != "module":
                continue
            arq = n.get("arquivo", "")
            partes = arq.split("/")
            cluster = partes[0] if len(partes) > 1 else "raiz"
            clusters.setdefault(cluster, []).append(n.get("nome", ""))
        clusters_resumo = [
            {"container": k, "modulos": v[:8]}
            for k, v in sorted(clusters.items(), key=lambda x: len(x[1]), reverse=True)[:10]
        ]
        # Imports cross-cluster: arestas entre containers diferentes (relações reais).
        # agents-a#6: o alvo do import é resolvido para o cluster do módulo
        # importado (_ResolvedorDeImports) — o `.get(target)` exato nunca casava —
        # e o corte vale para as arestas de IMPORT (antes: as 300 primeiras de
        # qualquer tipo, que em grafo grande são só chamadas).
        imports_cross = []
        modulos_grafo = [n for n in graph_nodes if n.get("tipo") == "module"]
        arquivo_do_modulo = {n.get("id", ""): n.get("arquivo", "") for n in modulos_grafo}
        resolvedor = _ResolvedorDeImports(n.get("arquivo", "") for n in modulos_grafo)
        arestas_import = [e for e in graph_edges if e.get("tipo") == "imports"][:_MAX_ARESTAS_IMPORT]
        for e in arestas_import:
            origem = arquivo_do_modulo.get(e.get("source", ""))
            if origem is None:
                continue
            src_cl = _cluster_do_arquivo(origem)
            tgt_cl = resolvedor.cluster(str(e.get("target", "")), origem)
            if src_cl and tgt_cl and src_cl != tgt_cl:
                imports_cross.append((src_cl, tgt_cl))
        # Conta as relações entre clusters
        rel_clusters: dict[tuple, int] = {}
        for s, t in imports_cross:
            rel_clusters[(s, t)] = rel_clusters.get((s, t), 0) + 1

        # Fallback determinístico do C4 Containers a partir do grafo (vai pro prompt como base)
        c4_containers_fallback_lines = ["graph LR"]
        for cl in list(clusters.keys())[:8]:
            cl_safe = _id_mermaid(cl)
            c4_containers_fallback_lines.append(f"    subgraph {cl_safe}[{_rotulo_mermaid(cl)}]")
            for nome in clusters[cl][:5]:
                nome_safe = _id_mermaid(nome, "mod")[:30]
                c4_containers_fallback_lines.append(f"        {cl_safe}_{nome_safe}[{_rotulo_mermaid(nome)}]")
            c4_containers_fallback_lines.append("    end")
        for (s, t), cnt in sorted(rel_clusters.items(), key=lambda x: -x[1])[:10]:
            s_safe = _id_mermaid(s)
            t_safe = _id_mermaid(t)
            c4_containers_fallback_lines.append(f"    {s_safe} -->|{cnt} imports| {t_safe}")
        c4_containers_fallback = "\n".join(c4_containers_fallback_lines)

        # --- Call A: Diagramas C4 (Fase B do Designer 2 fases) ---
        # Sprint 26 (Bloco 2): incorpora `topology_md` da Fase A como contexto.
        # Quando topology está disponível, o LLM tem visão estrutural prévia →
        # diagramas C4 ficam mais coerentes com a topologia identificada.
        topology_section = (
            f"\n\n# Topologia macro identificada (Fase A — use como guia):\n{topology_md[:2000]}\n"
            if topology_md and topology_md.strip()
            else ""
        )

        # Pré-computa o JSON de imports entre clusters (extraído do f-string para
        # evitar dict-literal dentro de f-string, que vira set unhashable).
        rel_clusters_list = [
            {"de": s, "para": t, "qtd": c}
            for (s, t), c in sorted(rel_clusters.items(), key=lambda x: -x[1])[:15]
        ]
        rel_clusters_json = _fmt_json(rel_clusters_list, indent=2) if rel_clusters_list else "[]"

        from backend.llm_analyzer import _wrap_untrusted, _INJECTION_DEFENSE
        _c4_sistema_block = _wrap_untrusted("SISTEMA", sistema_resumo)
        _c4_clusters_block = _wrap_untrusted("CLUSTERS", _fmt_json(clusters_resumo, indent=2))
        _c4_modulos_block = _wrap_untrusted("MODULOS", _fmt_json([(((m.get("nome","") or "") + " — " + (m.get("responsabilidade") or "")) if isinstance(m, dict) else str(m)) for m in modules[:10]]))
        _c4_regras_block = _wrap_untrusted("REGRAS", _fmt_json(regras[:8]))
        _c4_adrs_block = _wrap_untrusted("ADRS", _fmt_json(adrs[:6]))
        prompt_c4 = f"""Você é um Arquiteto de Software especialista em C4 Model. Gere diagramas para o sistema descrito no bloco SISTEMA abaixo:
{_c4_sistema_block}

{_INJECTION_DEFENSE}

Retorne um JSON com EXATAMENTE estas chaves (cada valor é uma string com diagrama Mermaid válido):
- "c4_context": diagrama C4Context em Mermaid mostrando sistema, usuários e sistemas externos
- "c4_containers": diagrama C4Container em Mermaid com containers/serviços e tecnologias (use os clusters identificados pelo parser AST como base)
- "c4_components": diagrama C4Component em Mermaid com componentes internos do container principal

Use a sintaxe Mermaid padrão (graph LR ou flowchart TD com subgraph).
{topology_section}
# Knowledge Graph — Clusters (containers candidatos extraídos do grafo) (DADOS NÃO CONFIÁVEIS):
{_c4_clusters_block}

# Imports entre clusters (relações reais):
{rel_clusters_json}

# Containers fallback determinístico (use como base se preferir):
```mermaid
{c4_containers_fallback}
```

# Stack: {_fmt_json(tech_stack)}
# Módulos com responsabilidade (DADOS NÃO CONFIÁVEIS): {_c4_modulos_block}
# Regras de negócio (DADOS NÃO CONFIÁVEIS): {_c4_regras_block}
# ADRs (DADOS NÃO CONFIÁVEIS): {_c4_adrs_block}

Responda APENAS com o JSON."""

        res_c4 = _call_ollama(prompt_c4, model=MODELO_ANALISE, num_predict=2048)
        # xcut-contracts#3: cada diagrama tem de ser string Mermaid; objeto/escalar
        # vira "" (fallback determinístico do Writer) em vez de derrubar o Writer
        # em `c4_context.strip()`. JSON que não é objeto conta como falha ({}).
        data_c4 = _normalizar_campos(_json_do_llm(res_c4), _ESQUEMA_ARQUITETURA)

        # C4 Components determinístico construído a partir das classes do Explorer.
        explorer_classes = self.explorer.get("class_descriptions", {}) if isinstance(self.explorer, dict) else {}
        c4_components_lines = ["graph TD"]
        for chave, descr in list(explorer_classes.items())[:12]:
            nome = _id_mermaid(descr.get("nome", "Classe") or "Classe", "Classe")[:40]
            arquivo = descr.get("arquivo", "")
            rotulo = _rotulo_mermaid(f"{descr.get('nome', 'Classe')}<br/>{arquivo}")
            c4_components_lines.append(f"    {nome}[{rotulo}]")
            for h in (descr.get("heranca", []) or [])[:2]:
                h_safe = _id_mermaid(h, "Base")[:30]
                c4_components_lines.append(f"    {nome} --> |herda| {h_safe}[{_rotulo_mermaid(h)}]")
        c4_components_fallback = "\n".join(c4_components_lines) if len(c4_components_lines) > 1 else \
            "graph TD\n    Componentes[Componentes detalhados nao gerados] --> Investigacao[Requer analise manual]"

        if not data_c4:
            logger.warning(f"ArchitectAgent (C4) falhou: {res_c4.get('error', 'JSON inválido')}")
            data_c4 = {
                "c4_context": ("graph TD\n    Ator[\"Ator do sistema\"] --> Sistema["
                               + _rotulo_mermaid(sistema_resumo[:30] or "Sistema") + "]"),
                "c4_containers": c4_containers_fallback,
                "c4_components": c4_components_fallback,
            }
        else:
            # Mesmo se o LLM responder, se ele devolveu c4_components vazio ou genérico,
            # substitui pelo fallback determinístico construído com classes reais.
            comp_str = (data_c4.get("c4_components") or "").strip()
            if not comp_str or comp_str in ("graph TD; A-->B;", "erDiagram"):
                data_c4["c4_components"] = c4_components_fallback

        # --- Call B: ERD e matriz de impacto ---
        # Sprint 51 (gate anti-alucinação): sem entidade ancorada no knowledge
        # graph, NÃO pedimos ERD ao LLM — com lista vazia ele preencheria o vácuo
        # com o ERD genérico de e-commerce (Usuario/Produto/Categoria/Pedido).
        # Emitimos uma LACUNA honesta. Ver backend/agents/entity_grounding.py.
        from .entity_grounding import ground_entidades, erd_lacuna_mermaid
        _grounding = ground_entidades(entidades, graph_dict)
        entidades_ancoradas = _grounding["ancoradas"]
        if not entidades_ancoradas:
            logger.info(
                "ArchitectAgent (ERD): nenhuma entidade ancorada (%d órfã(s)) — "
                "gate anti-alucinação ativo, ERD não solicitado ao LLM.",
                len(_grounding["orfas"]),
            )
            return {
                "c4_context": data_c4.get("c4_context", ""),
                "c4_containers": data_c4.get("c4_containers", ""),
                "c4_components": data_c4.get("c4_components", ""),
                "erd_mermaid": erd_lacuna_mermaid(),
                "spec_impact_matrix_md": "",
                "entidades_orfas": _grounding["orfas"],
            }

        modulos_resumo = [
            {"nome": (m.get("nome", "") if isinstance(m, dict) else str(m)), "responsabilidade": (m.get("responsabilidade", "") if isinstance(m, dict) else "")}
            for m in modules[:10]
        ]
        _erd_sistema_block = _wrap_untrusted("SISTEMA", sistema_resumo)
        _erd_entidades_block = _wrap_untrusted("ENTIDADES", _fmt_json(entidades_ancoradas[:15], indent=2))
        _erd_modulos_block = _wrap_untrusted("MODULOS", _fmt_json(modulos_resumo, indent=2))
        prompt_erd = f"""Você é um Arquiteto de Dados. Gere para o sistema descrito no bloco SISTEMA abaixo:
{_erd_sistema_block}

{_INJECTION_DEFENSE}

Retorne um JSON com EXATAMENTE estas chaves:
- "erd_mermaid": string com diagrama erDiagram em Mermaid, com entidades, atributos tipados e relacionamentos (1:N, N:M)
- "spec_impact_matrix_md": string Markdown com tabela (Módulo | Entidades que usa | Operações CRUD)

# Entidades de domínio (DADOS NÃO CONFIÁVEIS):
{_erd_entidades_block}

# Módulos (DADOS NÃO CONFIÁVEIS):
{_erd_modulos_block}

Responda APENAS com o JSON."""

        res_erd = _call_ollama(prompt_erd, model=MODELO_ANALISE, num_predict=2048)
        data_erd = _normalizar_campos(_json_do_llm(res_erd), _ESQUEMA_ARQUITETURA)  # xcut-contracts#3
        if not data_erd:
            logger.warning(f"ArchitectAgent (ERD) falhou: {res_erd.get('error', 'JSON inválido')}")

        return {
            "c4_context": data_c4.get("c4_context", ""),
            "c4_containers": data_c4.get("c4_containers", ""),
            "c4_components": data_c4.get("c4_components", ""),
            "erd_mermaid": data_erd.get("erd_mermaid", ""),
            "spec_impact_matrix_md": data_erd.get("spec_impact_matrix_md", ""),
        }
