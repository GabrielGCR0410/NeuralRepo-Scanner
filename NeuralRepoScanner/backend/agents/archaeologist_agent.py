import logging
import os
import re
from collections import Counter
from pathlib import Path
from ._helpers import (
    _coletar_arquivos,
    _montar_contexto,
    _fmt_json,
    _MAX_CHARS_CONTEXTO,
    _call_ollama,
    _call_ollama_text,
    _json_do_llm,
    _normalizar_campos,
    _ESQUEMA_DOMINIO,
    MODELO_ANALISE,
    _EXTS_CODIGO,
    path_within_root,
    prune_walk_dirs,
)
# M-17 (anti prompt-injection): o código-fonte, o grafo e o resumo do sistema vêm
# de um repositório sob auditoria (fonte não confiável) e são interpolados no
# prompt da Call A. Envolvê-los em blocos demarcados + instrução de defesa impede
# que conteúdo hostil ("ignore as instruções") forje a estrutura/regras retornadas.
from backend.llm_analyzer import _wrap_untrusted, _INJECTION_DEFENSE

logger = logging.getLogger(__name__)

# Abertura do bloco mermaid da Call B, tolerando caixa e espaço ('```Mermaid').
_RE_FENCE_MERMAID = re.compile(r"```[ \t]*mermaid\b", re.IGNORECASE)

# Sprint 56 (it6): reserva de geração da Call A (JSON de domínio: módulos +
# regras + ADRs + entidades). Extraído para constante nomeada + testável; 2500
# truncava o JSON em apps com muitos módulos. 4096 dá folga para o domínio sem
# estourar a janela (prompt ~18.9k + 4096 < 0.85·32768). Ver test_num_ctx_budget.py.
ARCHAEOLOGIST_CALL_A_NUM_PREDICT = 4096

# Pastas sempre-ruído na contagem de cluster (não dependem do modo recuperado).
_BRAIN_IGNORE = {".git", "node_modules", "__pycache__", ".reversa", "venv", ".venv"}

# Etapa 3 (agents-a#7): pastas que NÃO são domínio do app — testes, documentação,
# exemplos, scripts de build e CI. `_coletar_arquivos` já as exclui da passada
# global; nas passadas extras elas viravam "cluster de feature" (quase todo repo
# comum tem >= 3 delas), "cérebro" (tests/ com 40+ arquivos) ou alvo da keyword
# (actions/upload-artifact no ci.yml): 3 Call A pesadas em vez de 1, com regras
# derivadas de teste/CI liderando o domínio. Podadas (comparação sem caixa).
_DIRS_NAO_DOMINIO = frozenset({
    "test", "tests", "__tests__", "spec", "specs", "e2e", "fixtures",
    "docs", "doc", "examples", "example", "samples", "sample", "benchmarks",
    "scripts", "ci", ".github", ".gitlab", ".circleci", "coverage",
})

# Mínimo de termos de domínio DISTINTOS num arquivo para a passada keyword: um
# termo solto repetido ('artifact' do upload-artifact do CI) não é a cola do app;
# o código agêntico real mistura vários (assistant + conversation + toolUse...).
_MIN_TERMOS_DISTINTOS = 2


def _podar_nao_dominio(dirs: list[str]) -> None:
    dirs[:] = [d for d in dirs if d.lower() not in _DIRS_NAO_DOMINIO]


def _brain_pass_enabled() -> bool:
    """Gate (default ON) da 2ª passada do Archaeologist no cérebro."""
    return os.environ.get("ENABLE_ARCHAEOLOGIST_BRAIN_PASS", "true").strip().lower() not in (
        "0", "false", "no", "off",
    )


def _brain_min_files() -> int:
    """Tamanho mínimo (arquivos de código) p/ um dir contar como 'cérebro' dominante."""
    try:
        return int(os.environ.get("ARCHAEOLOGIST_BRAIN_MIN_FILES", "40"))
    except ValueError:
        return 40


# Sprint 57 (b.1 push → b.2): 3ª passada KEYWORD-TARGETED. Em cliente empacotado, a
# lógica de APLICAÇÃO (chat/agente/MCP) é fina e some entre as deps vendadas; amostrar
# por ordem/tamanho pega infraestrutura. Esta passada ranqueia arquivos pela DENSIDADE
# de termos de domínio e extrai deles — caçando a cola fina do app.
#
# (b.2) Os termos são ESPECÍFICOS/compostos, não genéricos. A 1ª versão usava palavras
# soltas (message/session/context/agent/tool) que, em bundle minificado, colidiam com
# vocabulário de infraestrutura (message→i18n FormattedMessage, session→Sentry,
# context→trace, agent→user-agent) e poluíam a saída (E2E Claude_kw: score 73 vs 91).
# Termos compostos do domínio agêntico/LLM (mcpServer, toolUse, assistantMessage,
# contentBlock, stopReason) NÃO colidem: validado em código real (mainView/mcp-runtime/
# coworkArtifact rankearam no topo; aboutWindow/Sentry caíram p/ zero). Como só casam
# onde o domínio existe de fato, em projeto não-agêntico a passada vira no-op (lista
# vazia → guard `if arquivos_kw`), sem falso-positivo. Override: ARCHAEOLOGIST_DOMAIN_KEYWORDS.
_DOMAIN_KEYWORDS_DEFAULT = (
    "conversation,assistant,artifact,completion,anthropic,"
    "mcpserver,mcp_server,tooluse,tool_use,toolcall,tool_call,toolresult,"
    "messageparam,assistantmessage,systemprompt,contentblock,stopreason,"
    "streamevent,agentloop,chatmessage"
)


def _keyword_pass_enabled() -> bool:
    return os.environ.get("ENABLE_ARCHAEOLOGIST_KEYWORD_PASS", "true").strip().lower() not in (
        "0", "false", "no", "off",
    )


def _keywords_dominio() -> list[str]:
    raw = os.environ.get("ARCHAEOLOGIST_DOMAIN_KEYWORDS", _DOMAIN_KEYWORDS_DEFAULT)
    return [k.strip().lower() for k in raw.split(",") if k.strip()]


# Sprint 57 (b.2 push): passada por CLUSTER NOMEADO. Em app empacotado (esbuild/Vite),
# os diretórios de feature mantêm o NOME semântico mesmo com o interior minificado
# (`mcp-runtime/`, `coworkArtifact/`, `transcript-search-worker/`, `main_window/`...) —
# é o mapa de domínio honesto. A passada-cérebro pega o cluster com MAIS arquivos
# (infra: HTTP/ajv/deps) e a keyword colide no vocabulário; esta amostra os clusters
# NOMEADOS, onde mora a lógica de aplicação (o host MCP, os painéis, as janelas).
_GENERIC_DIR_NAMES = frozenset({
    "index", "index.pre", "build", "dist", "out", "bin", "obj", "assets",
    "node_modules", "vendor", "chunks", "static", "public", "src", "lib",
    "dest", "target", ".vite", ".next", ".nuxt", "__pycache__", ".git",
    "resources", "venv", ".venv", "renderer",
})

# Árvores VENDIDAS (deps de terceiros) que NÃO são domínio do app: ainda que tenham
# subpastas com nome semântico (`resources/office365-mcp/pdf.worker`), são conectores/
# libs embarcados. Podadas no walk da passada por cluster para não virarem "feature" e
# fazer o LLM alucinar regras do app sobre código de terceiro (ex.: PDF.js).
_VENDOR_DIRS = frozenset({
    "resources", "node_modules", "vendor", "third_party", "third-party", "locales",
})


def _cluster_pass_enabled() -> bool:
    """Gate (default ON) da passada por cluster de feature nomeado."""
    return os.environ.get("ENABLE_ARCHAEOLOGIST_CLUSTER_PASS", "true").strip().lower() not in (
        "0", "false", "no", "off",
    )


class ArchaeologistAgent:
    """
    Fase 2 — Excavation.
    Lê o código-fonte real (até ~22k chars) e extrai estrutura interna.
    Usa 2 chamadas separadas:
      - Call A (JSON): módulos, regras de negócio, ADRs, entidades
      - Call B (texto): data_dictionary_md + flowchart_mermaid

    Sprint 57 (b.1): quando há um CLUSTER dominante de módulos (ex.: o main process
    esbuild desempacotado, `.vite/build/index/` com 1000+ módulos), roda uma 2ª Call A
    focada NESSE cérebro e funde o domínio — senão, em apps com milhares de arquivos,
    a amostragem global pega só os chunks periféricos (aboutWindow) e perde o núcleo.
    """

    def __init__(self, repo_dir: Path, scout: dict):
        self.repo_dir = repo_dir
        self.scout = scout

    # ---------------------------------------------------------------------
    # Helpers (Sprint 57 b.1)
    # ---------------------------------------------------------------------
    # agents-a#0 (Regra 27c): os walkers das passadas extras podavam só por NOME;
    # no Windows o os.walk desce em junction (mklink /J, sem admin, islink=False)
    # e levava arquivos de OUTRA pasta (segredos inclusos) para o prompt da
    # Call A. Agora usam a mesma poda por realpath + guarda por arquivo dos
    # demais walkers (`prune_walk_dirs`/`path_within_root`).
    def _raiz_real(self) -> str:
        return os.path.realpath(self.repo_dir)

    def _identificar_cerebro(self) -> Path | None:
        """Diretório com o MAIOR número de arquivos de código (cluster dominante).

        Devolve `None` quando não há cluster claro (repo de fonte normal espalhado,
        ou a raiz é o maior) → sem 2ª passada (regressão zero). Conta por dir
        imediato; ignora pastas sempre-ruído."""
        contagem: Counter[str] = Counter()
        root_real = self._raiz_real()
        try:
            for root, dirs, files in os.walk(self.repo_dir):
                prune_walk_dirs(dirs, root, root_real, _BRAIN_IGNORE)
                _podar_nao_dominio(dirs)  # a#7: tests/ grande não é o "cérebro"
                n = sum(1 for f in files
                        if os.path.splitext(f)[1].lower() in _EXTS_CODIGO
                        and path_within_root(os.path.join(root, f), root_real))
                if n:
                    contagem[root] += n
        except OSError:
            return None
        if not contagem:
            return None
        melhor, n_melhor = contagem.most_common(1)[0]
        if n_melhor < _brain_min_files():
            return None
        if os.path.realpath(melhor) == os.path.realpath(str(self.repo_dir)):
            return None  # a própria raiz domina → a passada global já cobre
        return Path(melhor)

    def _identificar_arquivos_keyword(self, keywords: list[str], *, max_scan: int = 4000,
                                      max_read: int = 65536, top: int = 15) -> list[Path]:
        """Ranqueia arquivos de código pela DENSIDADE de termos de domínio (lê um
        trecho de cada) e devolve os top-N mais densos — onde mora a cola fina do
        app, mesmo afundada entre as deps. Best-effort; cap de scan p/ não estourar."""
        if not keywords:
            return []
        pontuados: list[tuple[int, Path]] = []
        scanned = 0
        root_real = self._raiz_real()
        min_distintos = min(_MIN_TERMOS_DISTINTOS, len(set(keywords)))  # a#7
        try:
            for root, dirs, files in os.walk(self.repo_dir):
                prune_walk_dirs(dirs, root, root_real, _BRAIN_IGNORE)
                _podar_nao_dominio(dirs)  # a#7: CI/testes/docs não são a cola do app
                for f in files:
                    if os.path.splitext(f)[1].lower() not in _EXTS_CODIGO:
                        continue
                    if scanned >= max_scan:
                        break
                    p = Path(root) / f
                    if not path_within_root(p, root_real):
                        continue
                    try:
                        txt = p.read_text(encoding="utf-8", errors="ignore")[:max_read].lower()
                    except OSError:
                        continue
                    scanned += 1
                    hits = sum(txt.count(k) for k in keywords)
                    distintos = sum(1 for k in set(keywords) if k in txt)
                    if hits > 0 and distintos >= min_distintos:
                        pontuados.append((hits, p))
                if scanned >= max_scan:
                    break
        except OSError:
            return []
        pontuados.sort(key=lambda t: t[0], reverse=True)
        return [p for _, p in pontuados[:top]]

    def _identificar_clusters_feature(self, excluir: set[str] | None = None,
                                      max_clusters: int = 12) -> list[Path]:
        """Diretórios de FEATURE com nome semântico (não genérico) que contêm código.

        Em bundle esbuild/Vite, os nomes de diretório são o mapa de domínio (sobrevivem
        à minificação do interior). Ignora nomes genéricos (`index`/`build`/`assets`/...)
        e a raiz; ranqueia por tamanho total de código (features mais ricas primeiro).
        Devolve `[]` quando não há clusters nomeados distintos (repo trivial)."""
        excluir = excluir or set()
        tamanho: Counter[str] = Counter()
        raiz_real = os.path.realpath(str(self.repo_dir))
        try:
            for root, dirs, files in os.walk(self.repo_dir):
                # poda sempre-ruído + árvores vendidas (resources/node_modules/...) →
                # conectores de terceiros não viram "cluster de feature"; e poda
                # por realpath (junction para fora da raiz não é cluster — a#0).
                prune_walk_dirs(dirs, root, raiz_real, _BRAIN_IGNORE)
                dirs[:] = [d for d in dirs if d.lower() not in _VENDOR_DIRS]
                _podar_nao_dominio(dirs)  # a#7: tests/docs/scripts/CI não são feature
                nome = os.path.basename(root).lower()
                if nome in _GENERIC_DIR_NAMES or len(nome) < 3:
                    continue
                if os.path.realpath(root) in excluir or os.path.realpath(root) == raiz_real:
                    continue
                sz = sum(os.path.getsize(os.path.join(root, f))
                         for f in files
                         if os.path.splitext(f)[1].lower() in _EXTS_CODIGO
                         and os.path.exists(os.path.join(root, f))
                         and path_within_root(os.path.join(root, f), raiz_real))
                if sz:
                    tamanho[root] += sz
        except OSError:
            return []
        return [Path(d) for d, _ in tamanho.most_common(max_clusters)]

    def _coletar_arquivos_clusters(self, clusters: list[Path],
                                   por_cluster: int = 6) -> list[Path]:
        """Amostra os maiores arquivos de código de CADA cluster (mais lógica primeiro),
        dando uma seção transversal das features do app. `_montar_contexto` trunca o
        total p/ caber na janela."""
        arquivos: list[Path] = []
        root_real = self._raiz_real()
        for c in clusters:
            try:
                locais = [Path(c) / f for f in os.listdir(c)
                          if os.path.splitext(f)[1].lower() in _EXTS_CODIGO
                          and os.path.isfile(Path(c) / f)
                          and path_within_root(Path(c) / f, root_real)]  # a#0
            except OSError:
                continue
            locais.sort(key=lambda p: p.stat().st_size if p.exists() else 0, reverse=True)
            arquivos.extend(locais[:por_cluster])
        return arquivos

    def _slices_grafo(self, graph_nodes: list, cerebro: Path | None = None):
        """Constrói os slices de módulos/classes do grafo (cap 20/25). Com `cerebro`,
        filtra para nós cujo `arquivo` está sob ele (foco no núcleo)."""
        nodes = graph_nodes
        if cerebro is not None:
            try:
                rel = str(Path(cerebro).relative_to(self.repo_dir)).replace("\\", "/")
            except ValueError:
                rel = ""
            if rel:
                nodes = [n for n in graph_nodes
                         if str(n.get("arquivo", "")).replace("\\", "/").startswith(rel)]
        modulos = [
            {"nome": n.get("nome", ""), "arquivo": n.get("arquivo", ""),
             "responsabilidade_inferida_pelo_grafo": ""}
            for n in nodes if n.get("tipo") == "module"
        ][:20]
        # agents-a#11: o nó do grafo (Node.to_dict) tem 'linha_inicio', não 'linha'
        # — toda classe ia ao prompt com "linha": 0 e o LLM citava arquivo:0.
        classes = [
            {"nome": n.get("nome", ""), "arquivo": n.get("arquivo", ""),
             "linha": n.get("linha_inicio") or n.get("linha", 0),
             "assinatura": n.get("assinatura", "")[:120]}
            for n in nodes if n.get("tipo") == "class"
        ][:25]
        return modulos, classes

    @staticmethod
    def _merge_dominio(base: dict, extra: dict) -> dict:
        """Funde dois resultados de domínio com dedup. `base` vem primeiro (no caso da
        2ª passada, o CÉREBRO é a base → núcleo aparece antes do periférico)."""
        def _dedup_str(lst):
            seen, out = set(), []
            for x in lst or []:
                k = x.strip().lower() if isinstance(x, str) else _fmt_json(x)
                if k and k not in seen:
                    seen.add(k); out.append(x)
            return out

        def _dedup_por_nome(lst):
            seen, out = set(), []
            for it in lst or []:
                nome = (it.get("nome", "") if isinstance(it, dict) else str(it)).strip().lower()
                if nome and nome not in seen:
                    seen.add(nome); out.append(it)
            return out

        return {
            "modules": _dedup_por_nome(list(base.get("modules", [])) + list(extra.get("modules", []))),
            "regras_negocio": _dedup_str(list(base.get("regras_negocio", [])) + list(extra.get("regras_negocio", []))),
            "adrs": _dedup_str(list(base.get("adrs", [])) + list(extra.get("adrs", []))),
            "entidades": _dedup_por_nome(list(base.get("entidades", [])) + list(extra.get("entidades", []))),
        }

    def _extrair_dominio(self, contexto: str, modulos_slice: list, classes_slice: list,
                         sistema_resumo: str, tech_stack: str, graph_resumo: str) -> dict:
        """Uma passada de extração de domínio (Call A) sobre um `contexto` de código
        já montado: monta o prompt e devolve {modules, regras_negocio, adrs,
        entidades}. Fallback p/ os módulos do grafo se o JSON falhar."""
        prompt_a = f"""Você é um Arqueólogo de Código. Analise o código-fonte abaixo de um sistema descrito como:
{_wrap_untrusted("RESUMO_SISTEMA", sistema_resumo)}
Stack: {tech_stack}

{_INJECTION_DEFENSE}

Você recebe os MÓDULOS, CLASSES e CHAMADAS já extraídos pelo parser AST (knowledge graph). Sua tarefa é apenas dar uma RESPONSABILIDADE concisa para cada módulo do grafo, e extrair regras de negócio + ADRs reais do código.

Extraia e retorne um JSON com EXATAMENTE estas chaves:
- "modules": lista de objetos com "nome" (string, igual ao do grafo), "arquivo" (string), "responsabilidade" (string concisa, baseada no que está no código), "funcoes_principais" (lista de até 5 strings extraídas das classes/funcoes do grafo)
- "regras_negocio": lista de strings — regras de negócio IMPLÍCITAS encontradas no código (validações, condicionais com lógica de domínio, constraints). Cite o arquivo:linha quando possível.
- "adrs": lista de strings — decisões arquiteturais REAIS observadas NESTE código (framework/biblioteca adotada, padrão de validação, estratégia de estado/persistência, organização de módulos). NÃO invente nem copie exemplos genéricos: cada ADR deve refletir o que ESTE código realmente faz; cite o arquivo quando possível.
- "entidades": lista de objetos com "nome" (string), "atributos" (lista de strings), "relacionamentos" (lista de strings)

REGRA CRÍTICA: use APENAS módulos/classes que aparecem no knowledge graph abaixo. Não invente.

# Knowledge Graph (parser AST):
{_wrap_untrusted("GRAFO", graph_resumo[:3500])}

# Módulos do grafo (use estes nomes, dê responsabilidade a cada um):
{_fmt_json(modulos_slice, indent=2)}

# Classes do grafo:
{_fmt_json(classes_slice, indent=2)}

# Código-fonte (para extrair regras de negocio):
{_wrap_untrusted("CODIGO_FONTE", contexto)}

Responda APENAS com o JSON."""

        res_a = _call_ollama(prompt_a, model=MODELO_ANALISE, num_predict=ARCHAEOLOGIST_CALL_A_NUM_PREDICT)
        # xcut-contracts#3: JSON que não é objeto conta como falha (vira {}).
        data_a = _json_do_llm(res_a)
        if not data_a:
            logger.warning(f"ArchaeologistAgent (Call A) falhou: {res_a.get('error', 'JSON inválido')}")
            data_a = {
                "modules": [{"nome": m["nome"], "arquivo": m["arquivo"],
                             "responsabilidade": f"Módulo identificado pelo parser AST em {m['arquivo']}",
                             "funcoes_principais": []} for m in modulos_slice[:10]],
                "regras_negocio": [],
                "adrs": [],
                "entidades": [],
            }
        # xcut-contracts#3: `null`/objeto/string nos campos de lista (e módulo ou
        # entidade como string) viram os tipos documentados acima ANTES de seguirem
        # para o merge das passadas e para as fases seguintes (Detective, Writer,
        # Reviewer...), que fatiam e iteram esses campos.
        return _normalizar_campos(data_a, _ESQUEMA_DOMINIO)

    # ---------------------------------------------------------------------
    def run(self) -> dict:
        sistema_resumo = self.scout.get("sistema_resumo", "")
        tech_stack = _fmt_json(self.scout.get("tech_stack", []))

        # Fatos estruturais do knowledge graph (nao confiamos no LLM p/ inferir módulos).
        graph_dict = self.scout.get("_graph") or {}
        graph_resumo = self.scout.get("_graph_resumo_md", "")
        graph_nodes = graph_dict.get("nodes", []) if isinstance(graph_dict, dict) else []

        # --- Passada GLOBAL (todo o repo) ---
        mod_slice, cls_slice = self._slices_grafo(graph_nodes)
        global_ctx = _montar_contexto(self.repo_dir, _coletar_arquivos(self.repo_dir),
                                      max_chars=_MAX_CHARS_CONTEXTO)
        data_a = self._extrair_dominio(global_ctx, mod_slice, cls_slice,
                                       sistema_resumo, tech_stack, graph_resumo)

        # --- Sprint 57 (b.1): 2ª passada no CÉREBRO (maior cluster de módulos) ---
        if _brain_pass_enabled():
            cerebro = self._identificar_cerebro()
            if cerebro is not None:
                try:
                    b_mod, b_cls = self._slices_grafo(graph_nodes, cerebro)
                    # a#0: `_coletar_arquivos(cerebro)` ancora a contenção no PRÓPRIO
                    # cérebro; a guarda final é a raiz ORIGINAL do repositório.
                    raiz_real = self._raiz_real()
                    arquivos_cerebro = [p for p in _coletar_arquivos(cerebro)
                                        if path_within_root(p, raiz_real)]
                    brain_ctx = _montar_contexto(cerebro, arquivos_cerebro,
                                                 max_chars=_MAX_CHARS_CONTEXTO)
                    data_brain = self._extrair_dominio(brain_ctx, b_mod, b_cls,
                                                       sistema_resumo, tech_stack, graph_resumo)
                    logger.info(
                        "Archaeologist: 2ª passada no cérebro %s (regras+%d, entidades+%d)",
                        cerebro, len(data_brain.get("regras_negocio", [])),
                        len(data_brain.get("entidades", [])),
                    )
                    # cérebro como BASE → núcleo aparece antes do periférico.
                    data_a = self._merge_dominio(data_brain, data_a)
                except Exception as exc:  # noqa: BLE001 — 2ª passada é best-effort.
                    logger.debug("Archaeologist 2ª passada (cérebro) falhou (ignorada): %s", exc)

        # --- Sprint 57 (b.1 push → b.2): 3ª passada KEYWORD-TARGETED (cola fina do app) ---
        # Termos específicos do domínio agêntico/LLM (ver _DOMAIN_KEYWORDS_DEFAULT): casam
        # mainView (chat) / mcp-runtime (MCP) / coworkArtifact (artifacts) mesmo afundados
        # entre as deps, sem a colisão de vocabulário da 1ª versão. Lidera o merge → o
        # domínio do app aparece antes do periférico.
        if _keyword_pass_enabled():
            try:
                arquivos_kw = self._identificar_arquivos_keyword(_keywords_dominio())
                if arquivos_kw:
                    kw_ctx = _montar_contexto(self.repo_dir, arquivos_kw, max_chars=_MAX_CHARS_CONTEXTO)
                    data_kw = self._extrair_dominio(kw_ctx, mod_slice, cls_slice,
                                                    sistema_resumo, tech_stack, graph_resumo)
                    logger.info(
                        "Archaeologist: 3ª passada keyword (%d arquivos densos; regras+%d, entidades+%d)",
                        len(arquivos_kw), len(data_kw.get("regras_negocio", [])),
                        len(data_kw.get("entidades", [])),
                    )
                    # cola do app LIDERA (base do merge final).
                    data_a = self._merge_dominio(data_kw, data_a)
            except Exception as exc:  # noqa: BLE001 — best-effort.
                logger.debug("Archaeologist 3ª passada (keyword) falhou (ignorada): %s", exc)

        # --- Sprint 57 (b.2 push): passada por CLUSTER NOMEADO (mapa de domínio do bundle) ---
        # Os nomes de diretório (mcp-runtime/coworkArtifact/main_window) são domínio honesto
        # que sobrevive à minificação; a passada-cérebro pega infra (mais arquivos) e a keyword
        # ainda colide no vocabulário (message→i18n, session→Sentry). Esta amostra os clusters
        # NOMEADOS e LIDERA o merge final → a lógica de aplicação aparece antes da infraestrutura.
        if _cluster_pass_enabled():
            try:
                clusters = self._identificar_clusters_feature()
                if len(clusters) >= 3:  # assinatura de app empacotado / monorepo (não dispara em repo trivial)
                    arquivos_cl = self._coletar_arquivos_clusters(clusters)
                    if arquivos_cl:
                        cl_ctx = _montar_contexto(self.repo_dir, arquivos_cl, max_chars=_MAX_CHARS_CONTEXTO)
                        data_cl = self._extrair_dominio(cl_ctx, mod_slice, cls_slice,
                                                        sistema_resumo, tech_stack, graph_resumo)
                        logger.info(
                            "Archaeologist: passada por cluster (%d clusters nomeados; regras+%d, entidades+%d)",
                            len(clusters), len(data_cl.get("regras_negocio", [])),
                            len(data_cl.get("entidades", [])),
                        )
                        # domínio dos clusters de feature LIDERA o merge final.
                        data_a = self._merge_dominio(data_cl, data_a)
            except Exception as exc:  # noqa: BLE001 — best-effort.
                logger.debug("Archaeologist passada por cluster falhou (ignorada): %s", exc)

        # --- Call B: Dicionário de dados e fluxograma (texto direto) ---
        entidades = data_a.get("entidades", [])
        modules = data_a.get("modules", [])

        prompt_b = f"""Você é um Arqueólogo de Código. Com base nos módulos e entidades identificadas neste sistema ("{sistema_resumo}"), produza:

1. Um DICIONÁRIO DE DADOS em Markdown com cada entidade, seus atributos e tipos inferidos.
Formato:
### NomeEntidade
| Atributo | Tipo | Descrição |
|----------|------|-----------|
| campo | string | o que representa |

2. Um FLUXOGRAMA MERMAID (flowchart TD) mostrando o fluxo principal do sistema entre os módulos.

# Módulos identificados:
{_fmt_json(modules[:12], indent=2)}

# Entidades identificadas:
{_fmt_json(entidades[:15], indent=2)}

Escreva diretamente o documento. Comece com "## Dicionário de Dados", depois "## Fluxograma Principal" com o bloco mermaid."""

        data_dict_text = _call_ollama_text(prompt_b, model=MODELO_ANALISE, num_predict=2000)

        flowchart = ""
        data_dict_md = data_dict_text
        # agents-a#16: o LLM também escreve '```Mermaid' / '``` mermaid' — o split
        # exato perdia o fluxograma e deixava o bloco no dicionário de dados.
        parts = _RE_FENCE_MERMAID.split(data_dict_text, maxsplit=1)
        if len(parts) == 2:
            data_dict_md = parts[0].strip()
            mermaid_block = parts[1].split("```", 1)[0].strip()
            flowchart = mermaid_block

        return {
            "modules": data_a.get("modules", []),
            "regras_negocio": data_a.get("regras_negocio", []),
            "adrs": data_a.get("adrs", []),
            "entidades": data_a.get("entidades", []),
            "flowchart_mermaid": flowchart,
            "data_dictionary_md": data_dict_md,
        }
