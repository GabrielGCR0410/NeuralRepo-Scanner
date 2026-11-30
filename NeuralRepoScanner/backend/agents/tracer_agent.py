import re

from ._helpers import _RE_ARQUIVO_CITADO
from .entity_grounding import _sem_acentos, _tokens as _tokens_de_nome

# Título Markdown (qualquer nível) e item de lista com o 1º termo (letra Unicode
# inicial; crase/negrito em volta descartados) — agents-b#14.
_RE_TITULO_MD = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$")
_RE_BULLET_TERMO = re.compile(r"^[-*+]\s+[*_`]*([^\W\d_][\w-]*)")
_TITULO_DE_PAPEIS = ("papeis", "papel", "roles", "perfis", "perfil")


class TracerAgent:
    """
    Fase intermediária (Sprint 27, Bloco 1) — Matriz de Rastreabilidade.

    Cruza requisitos do projeto (regras de negócio, entidades, padrões de
    permissão) com `arquivo:linha` específico via knowledge graph (AST).

    Não usa LLM — heurístico determinístico baseado em matching de tokens
    (palavras-chave significativas extraídas do requisito vs nomes de
    módulos/classes/funções no grafo). Roda em <500ms típico.

    Saída principal: `traceability_matrix_md` (tabela Markdown) com links
    clicáveis quando `repo_url` permite — usa `enrich_fontes()` (Sprint 18).

    Cada linha da matriz: `| Requisito | Tipo | Evidências (arquivo:linha) |`
    """

    # Stop-words descartadas no extrator de tokens — sem semântica para matching
    _STOP_PT = {
        "que", "para", "com", "uma", "este", "esta", "deve", "pode", "ser", "tem",
        "como", "quando", "onde", "porque", "porém", "mas", "sobre", "entre",
        "todo", "toda", "todos", "todas", "cada", "qualquer", "algum", "alguma",
        "novo", "nova", "novos", "novas", "outro", "outra", "outros", "outras",
        "feito", "feita", "usar", "usado", "usada", "via", "pelo", "pela", "pelos",
        "pelas", "está", "estão", "são", "foi", "será", "havia", "havia",
        "sistema", "usuario", "usuário", "usuarios", "usuários", "dado", "dados",
    }
    # Etapa 3 (agents-b#2): vocabulário da CITAÇÃO que o prompt do Archaeologist
    # pede ('(arquivo: x.py, linha 3)') — não é conteúdo da regra; casava
    # ler_arquivo/contar_linha e cobria regra alucinada.
    _STOP_CITACAO = {"arquivo", "arquivos", "linha", "linhas", "file", "files", "line", "lines"}
    # Tokens da prosa são comparados SEM acento (agents-b#3): o código quase nunca
    # tem acento ('configuracao'), a regra em PT-BR tem ('configuração').
    _STOP_SEM_ACENTO = frozenset(_sem_acentos(w) for w in _STOP_PT | _STOP_CITACAO)

    def __init__(
        self,
        scout: dict,
        archaeologist: dict,
        detective: dict = None,
        repo_url: str = "",
        url_pattern: str = "",
        default_branch: str = "main",
    ):
        self.scout = scout or {}
        self.archaeologist = archaeologist or {}
        self.detective = detective or {}
        self.repo_url = repo_url or ""
        self.url_pattern = url_pattern or ""
        self.default_branch = default_branch or "main"

    def run(self) -> dict:
        graph_dict = self.scout.get("_graph") or {}
        nodes = graph_dict.get("nodes", []) if isinstance(graph_dict, dict) else []

        # Indexa nodes por tokens normalizados do nome (para matching rápido)
        # node_index: {token: [(arquivo, linha, nome, tipo), ...]}
        # path_index: MESMA estrutura, mas indexada pelos tokens do CAMINHO do
        # arquivo. Em bundle minificado o nome do símbolo é `$Hn`/`kKA` (não casa
        # domínio), mas o NOME do diretório/arquivo (`mcp-runtime`, `chunk_$ZodCheck.js`)
        # é o mapa de domínio honesto. Usado como âncora FALLBACK em `_match` —
        # entidades como `MCP`/`ZodSchema` deixam de ser órfãs sem afrouxar a
        # precisão do match por nome (nem a defesa anti-fantasma: palavras de
        # e-commerce não aparecem em caminhos reais).
        node_index: dict[str, list[tuple]] = {}
        path_index: dict[str, list[tuple]] = {}
        # Índices para NOMES (entidades e papéis RBAC), com o tokenizador do
        # grounding (entity_grounding._tokens: sem acento, com formas singulares e
        # SEM as stop-words de prosa). agents-b#3: com o tokenizador de prosa,
        # 'Usuario'/'Sistema'/'Dados' viravam conjunto vazio de tokens e a entidade
        # era órfã mesmo com a classe no grafo — enquanto o Writer a ancorava.
        nome_index: dict[str, list[tuple]] = {}
        nome_path_index: dict[str, list[tuple]] = {}
        modulos_por_arquivo: dict[str, tuple] = {}
        for n in nodes:
            tipo = n.get("tipo", "")
            if tipo not in ("module", "class", "function", "method"):
                continue
            nome = (n.get("nome") or "").strip()
            arquivo = n.get("arquivo", "")
            linha = n.get("linha") or n.get("linha_inicio") or 1
            ev_tuple = (arquivo, int(linha), nome, tipo)
            for tok in self._tokens(nome):
                node_index.setdefault(tok, []).append(ev_tuple)
            for tok in self._tokens(arquivo):
                path_index.setdefault(tok, []).append(ev_tuple)
            for tok in _tokens_de_nome(nome):
                nome_index.setdefault(tok, []).append(ev_tuple)
            for tok in _tokens_de_nome(arquivo):
                nome_path_index.setdefault(tok, []).append(ev_tuple)
            if tipo == "module" and arquivo:
                modulos_por_arquivo.setdefault(self._norm_caminho(arquivo), (arquivo, nome))

        rows: list[dict] = []

        # 1) Regras de negócio → matching por tokens
        for regra in (self.archaeologist.get("regras_negocio") or [])[:30]:
            if not regra or not isinstance(regra, str):
                continue
            # agents-b#2: a citação ('(arquivo: loja/cupom.py, linha 3)') sai do
            # texto antes do matching — 'arquivo'/'linha' e o diretório citado
            # cobriam regra alucinada. O arquivo citado vale como evidência só se
            # EXISTE no grafo (checagem separada, na linha citada).
            texto_regra, citacoes = self._separar_citacoes(regra)
            evidencias = self._evidencias_citadas(citacoes, modulos_por_arquivo)
            ja = {(e["arquivo"], e["linha"]) for e in evidencias}
            for ev in self._match(texto_regra, node_index, path_index):
                if len(evidencias) >= 5:
                    break
                if (ev["arquivo"], ev["linha"]) not in ja:
                    evidencias.append(ev)
            rows.append({
                "requisito": regra[:200],
                "tipo": "Regra de Negócio",
                "evidencias": evidencias,
            })

        # 2) Entidades de domínio → cada entidade busca o próprio nome no grafo
        for ent in (self.archaeologist.get("entidades") or [])[:20]:
            nome = ent.get("nome", "") if isinstance(ent, dict) else str(ent)
            if not nome:
                continue
            evidencias = self._match(nome, nome_index, nome_path_index, tokenizar=_tokens_de_nome)
            rows.append({
                "requisito": f"Entidade: {nome}",
                "tipo": "Entidade",
                "evidencias": evidencias,
            })

        # 3) RBAC: quando há permissões inferidas, busca termos como "role", "permission", "auth"
        perms_md = self.detective.get("permissions_md", "") or ""
        if perms_md.strip():
            # Extrai os papéis da seção de papéis do markdown (agents-b#14)
            termos_rbac = self._extrair_termos_rbac(perms_md)
            for termo in termos_rbac[:8]:
                # papel é NOME (identificador), não prosa: mesmo tokenizador das entidades
                evidencias = self._match(termo, nome_index, nome_path_index, tokenizar=_tokens_de_nome)
                rows.append({
                    "requisito": f"RBAC: {termo}",
                    "tipo": "Permissão",
                    "evidencias": evidencias,
                })

        # Enriquece com link clicável (Sprint 18) quando temos repo_url
        from backend.url_patterns import link_para
        for row in rows:
            for ev in row["evidencias"]:
                if self.repo_url and ev.get("arquivo"):
                    ev["link"] = link_para(
                        self.repo_url, ev["arquivo"], ev.get("linha", 1),
                        pattern=self.url_pattern or None, branch=self.default_branch,
                    )
                else:
                    ev["link"] = ""

        traceability_md = self._render_markdown(rows)
        cobertos = sum(1 for r in rows if r["evidencias"])
        return {
            "traceability_matrix_md": traceability_md,
            "total_requisitos": len(rows),
            "requisitos_cobertos": cobertos,
            "requisitos_orfaos": len(rows) - cobertos,
            "rows": rows,
        }

    # ---------------------------- helpers -----------------------------

    def _tokens(self, texto: str) -> list[str]:
        """Quebra texto em tokens minúsculos, descarta stop-words e tokens <3 chars.

        Trata camelCase e snake_case: `get_user_role` → ["get", "user", "role"];
        `AuctionStateMachine` → ["auction", "state", "machine"]. Compara sem
        acento (agents-b#3): 'configuração' casa `validar_configuracao`.
        """
        if not texto:
            return []
        # Quebra camelCase: insere espaço antes de maiúsculas seguidas de minúscula
        s = re.sub(r"([a-z])([A-Z])", r"\1 \2", _sem_acentos(texto))
        # Quebra por separadores comuns
        toks = re.split(r"[\s_\-\./\\:,;()\[\]{}]+", s.lower())
        return [t for t in toks if len(t) >= 3 and t not in self._STOP_SEM_ACENTO and not t.isdigit()]

    @staticmethod
    def _norm_caminho(caminho) -> str:
        return re.sub(r"^(?:\./)+", "", str(caminho or "").replace("\\", "/")).lstrip("/")

    @staticmethod
    def _separar_citacoes(regra: str) -> tuple[str, list[tuple[str, int | None]]]:
        """(texto da regra SEM as citações de arquivo, [(caminho, linha|None), ...])."""
        citacoes = [(m.group(1), int(m.group(2)) if m.group(2) else None)
                    for m in _RE_ARQUIVO_CITADO.finditer(regra)]
        return _RE_ARQUIVO_CITADO.sub(" ", regra), citacoes

    def _evidencias_citadas(self, citacoes, modulos_por_arquivo: dict) -> list[dict]:
        """Evidência para cada arquivo citado que EXISTE no grafo (caminho igual ou
        sufixo único), na linha citada. Citação de arquivo inexistente não conta."""
        evidencias: list[dict] = []
        for caminho, linha in citacoes:
            alvo = self._norm_caminho(caminho)
            achado = modulos_por_arquivo.get(alvo)
            if achado is None:
                candidatos = [v for k, v in modulos_por_arquivo.items() if k.endswith("/" + alvo)]
                achado = candidatos[0] if len(candidatos) == 1 else None
            if achado and all(e["arquivo"] != achado[0] for e in evidencias):
                evidencias.append({"arquivo": achado[0], "linha": linha or 1, "nome": achado[1],
                                   "tipo": "module", "matches": 1, "via": "citacao"})
        return evidencias

    def _match(self, requisito: str, node_index: dict[str, list[tuple]],
               path_index: dict[str, list[tuple]] | None = None,
               tokenizar=None) -> list[dict]:
        """Para um requisito, busca nodes cujos tokens batem com tokens do requisito.

        Limita a 5 evidências por requisito (evita ruído). Prioriza nodes com
        múltiplas tokens em comum. Match por NOME de símbolo é o primário (alta
        precisão); se nada casa e há `path_index`, cai para match por CAMINHO de
        arquivo (`via="caminho"`) — recupera entidades cujo nome de domínio só
        aparece no nome do diretório/arquivo (caso típico de bundle minificado).
        `tokenizar` tem de ser o MESMO usado para montar os índices.
        """
        tokens_req = set((tokenizar or self._tokens)(requisito))
        if not tokens_req:
            return []

        def _coletar(idx: dict[str, list[tuple]]) -> dict[tuple, int]:
            cand: dict[tuple, int] = {}
            for tok in tokens_req:
                for ev in idx.get(tok, []):
                    cand[ev] = cand.get(ev, 0) + 1
            return cand

        candidatos = _coletar(node_index)
        via = "simbolo"
        if not candidatos and path_index:
            candidatos = _coletar(path_index)
            via = "caminho"
        if not candidatos:
            return []
        # Ordena por contagem desc, retorna top 5
        top = sorted(candidatos.items(), key=lambda x: (-x[1], x[0][0]))[:5]
        return [
            {"arquivo": arq, "linha": lin, "nome": nome, "tipo": tipo, "matches": cnt, "via": via}
            for (arq, lin, nome, tipo), cnt in top
        ]

    def _extrair_termos_rbac(self, perms_md: str) -> list[str]:
        """Heurística mínima: extrai os nomes de papel dos bullets do markdown.

        agents-b#14: só os bullets da seção de PAPÉIS ('## Papéis de Usuário', o
        formato que o prompt do Detective pede; um markdown sem título nenhum é
        lido inteiro como lista de papéis) — antes TODO bullet virava papel
        ('JWT' de 'Mecanismo de Autenticação'). O termo aceita letras Unicode (o
        `[A-Za-z]` cortava 'Sessão' em 'Sess') e descarta crase/negrito em volta
        ('`viewer`' era perdido).
        """
        linhas = perms_md.split("\n")
        tem_titulo = any(_RE_TITULO_MD.match(l) for l in linhas)
        na_secao_de_papeis = not tem_titulo
        termos = []
        for linha in linhas:
            titulo = _RE_TITULO_MD.match(linha)
            if titulo:
                texto = _sem_acentos(titulo.group(1)).lower()
                na_secao_de_papeis = any(k in texto for k in _TITULO_DE_PAPEIS)
                continue
            if not na_secao_de_papeis:
                continue
            m = _RE_BULLET_TERMO.match(linha.strip())
            if m:
                t = m.group(1)
                if len(t) >= 3 and _sem_acentos(t).lower() not in {"role", "user", "name", "acao", "papel"}:
                    termos.append(t)
        # Dedup preservando ordem
        seen = set()
        out = []
        for t in termos:
            if t not in seen:
                seen.add(t)
                out.append(t)
        return out

    def _render_markdown(self, rows: list[dict]) -> str:
        if not rows:
            return ("## Matriz de Rastreabilidade\n\n"
                    "🔴 LACUNA — nenhum requisito foi cruzado com código "
                    "(Archaeologist sem regras/entidades, ou knowledge graph vazio).\n")
        lines = [
            "## Matriz de Rastreabilidade",
            "",
            "Cruza requisitos do sistema com `arquivo:linha` específico do código.",
            "",
            "| Requisito | Tipo | Evidências |",
            "|---|---|---|",
        ]
        for r in rows:
            req = r["requisito"].replace("|", "\\|")
            tipo = r["tipo"]
            if r["evidencias"]:
                evs_str = "<br/>".join(
                    self._format_evidencia(ev) for ev in r["evidencias"]
                )
            else:
                evs_str = "🔴 LACUNA — sem evidência no código"
            lines.append(f"| {req} | {tipo} | {evs_str} |")
        return "\n".join(lines)

    def _format_evidencia(self, ev: dict) -> str:
        arq = ev.get("arquivo", "?")
        lin = ev.get("linha", 1)
        nome = ev.get("nome", "")
        link = ev.get("link", "")
        label = f"`{arq}:{lin}`" + (f" ({nome})" if nome else "")
        out = f"[{label}]({link})" if link else label
        # Transparência: âncora por nome de diretório/arquivo é evidência mais fraca
        # que por símbolo — sinaliza para o leitor não tratar como match exato.
        if ev.get("via") == "caminho":
            out += " _(por caminho)_"
        return out
