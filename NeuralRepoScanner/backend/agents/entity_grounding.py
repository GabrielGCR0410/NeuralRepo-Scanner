"""Sprint 51 — Grounding de entidades de domínio contra o knowledge graph (AST).

Combate as entidades-fantasma: quando o Archaeologist não extrai entidades reais
(`entidades: []`), o LLM, ao receber uma lista vazia mas a instrução de gerar um
"ERD completo", preenche o vácuo com o ERD genérico de loja virtual que decorou
no treino (`Usuario/Produto/Categoria/Pedido`). A defesa é determinística e sem
LLM: uma entidade só é considerada "ancorada" se o nome casar com um símbolo real
(classe/módulo/função/método) presente no knowledge graph.

Estende a filosofia do Verifier/Tracer (Sprint 49) da auditoria-DEPOIS para a
prevenção-ANTES da escrita. Reaproveita o mesmo estilo de tokenização do
`TracerAgent` (camelCase/snake_case → tokens), mas SEM a stop-word "usuario"
(que o Tracer descarta e que aqui PRECISA casar quando a entidade se chama assim).

Regressão zero: quando o grafo está indisponível (parser falhou / sem nós), NÃO
há como validar — o helper faz pass-through das entidades como vieram e sinaliza
`graph_indisponivel=True`; o gate de lista-vazia dos agentes age sozinho.
"""
from __future__ import annotations

import re
import unicodedata

# Tokens estruturais sem valor de matching entidade↔símbolo (ruído comum em nomes
# de modelo/DTO). NÃO inclui "usuario"/"user": esses precisam casar quando a
# entidade tem esse nome.
_STOP = {
    "the", "and", "for", "com", "dos", "das", "model", "models", "entity",
    "entities", "table", "tables", "schema", "schemas", "base", "abstract",
    "dto", "vo", "dao",
}


def _stem(tok: str) -> str:
    """Normaliza plural→singular simples (within-language): `users`→`user`,
    `produtos`→`produto`. Não tenta tradução cross-idioma."""
    return tok[:-1] if tok.endswith("s") and len(tok) > 3 else tok


def _formas(tok: str) -> set[str]:
    """O token e suas formas singulares candidatas (Etapa 3, agents-a#5).

    O `_stem` sozinho deforma os DOIS lados de modo diferente em plural com -es
    ('addresses'→'addresse' × 'address'→'addres'; 'heroes'→'heroe') e no -ões do
    PT ('configuracoes'→'configuracoe'). Guardando o próprio token e as formas
    candidatas nos dois lados (entidade e símbolo), basta uma forma em comum."""
    formas = {tok, _stem(tok)}
    if len(tok) > 4 and tok.endswith("es"):
        formas.add(tok[:-2])             # addresses → address, heroes → hero
    if len(tok) > 4 and tok.endswith("oes"):
        formas.add(tok[:-3] + "ao")      # configuracoes → configuracao (PT: -ões)
    return formas


def _sem_acentos(texto: str) -> str:
    """'Configuração' → 'Configuracao': NFD sem marcas combinantes (como
    `_helpers._pii_tokens`). Identificador de código quase nunca tem acento, mas
    o LLM, instruído em PT-BR, devolve 'Usuário'/'Sessão' (agents-a#5)."""
    s = unicodedata.normalize("NFD", texto)
    return "".join(c for c in s if unicodedata.category(c) != "Mn")


def _tokens(texto) -> set[str]:
    """Quebra camelCase/snake_case em tokens minúsculos significativos.

    `get_user_role` → {get, user, role}; `AuctionState` → {auction, state}.
    Remove acentos (antes de quebrar o camelCase); descarta stop-words, dígitos e
    tokens < 3 chars; cada token entra com suas formas singulares (`_formas`).
    """
    if not texto:
        return set()
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", _sem_acentos(str(texto)))
    toks = re.split(r"[\s_\-./\\:,;()\[\]{}]+", s.lower())
    saida: set[str] = set()
    for t in toks:
        if len(t) >= 3 and t not in _STOP and not t.isdigit():
            saida |= _formas(t)
    return saida


def _node_index(graph_dict: dict, *, por_caminho: bool = False) -> dict:
    """Indexa nós estruturais do grafo por token → lista de referências.

    `por_caminho=False` (default): indexa pelo token do NOME do símbolo (alta
    precisão). `por_caminho=True`: indexa pelo token do CAMINHO do arquivo — em
    bundle minificado o nome do símbolo é `$Hn`/`kKA` (não casa domínio), mas o
    nome do diretório/arquivo (`mcp-runtime`, `chunk_$ZodCheck.js`) é sinal de
    domínio. Usado como índice de FALLBACK em `ground_entidades`.
    """
    nodes = graph_dict.get("nodes", []) if isinstance(graph_dict, dict) else []
    idx: dict[str, list[dict]] = {}
    for n in nodes:
        if not isinstance(n, dict) or n.get("tipo") not in ("module", "class", "function", "method"):
            continue
        nome = (n.get("nome") or "").strip()
        if not nome:
            continue
        ref = {
            "arquivo": n.get("arquivo", ""),
            "linha": int(n.get("linha") or n.get("linha_inicio") or 1),
            "nome": nome,
            "tipo": n.get("tipo"),
        }
        fonte = (n.get("arquivo") or "") if por_caminho else nome
        for tok in _tokens(fonte):
            idx.setdefault(tok, []).append(ref)
    return idx


def _melhor_ancora(nome_entidade: str, idx: dict) -> dict | None:
    """Retorna o símbolo do grafo com mais tokens em comum com o nome da entidade,
    ou None se nenhum token casar (entidade órfã = possível alucinação)."""
    toks = _tokens(nome_entidade)
    if not toks:
        return None
    placar: dict[tuple, int] = {}
    refs: dict[tuple, dict] = {}
    for tok in toks:
        for ref in idx.get(tok, []):
            chave = (ref["arquivo"], ref["linha"], ref["nome"])
            placar[chave] = placar.get(chave, 0) + 1
            refs[chave] = ref
    if not placar:
        return None
    # Desempate determinístico: mais matches, depois nome mais curto (mais específico),
    # depois arquivo (ordem estável).
    melhor = max(placar.items(), key=lambda kv: (kv[1], -len(refs[kv[0]]["nome"]), kv[0][0]))[0]
    out = dict(refs[melhor])
    out["matches"] = placar[melhor]
    return out


def _nome_como_texto(valor) -> str:
    """'nome' de entidade que o LLM mandou fora do tipo (agents-a#10): número,
    lista (["Usuario"]) ou objeto ({"pt": "Pedido"}) vira texto. Antes o
    `.strip()` levantava AttributeError e derrubava a fase (Architect/Writer/
    DataMaster) — no Architect, com os diagramas C4 já gerados."""
    if isinstance(valor, dict):
        valor = list(valor.values())
    if isinstance(valor, (list, tuple)):
        return " ".join(_nome_como_texto(v) for v in valor if v is not None).strip()
    return "" if valor is None else str(valor)


def ground_entidades(entidades, graph_dict) -> dict:
    """Ancora entidades de domínio contra o knowledge graph.

    Retorna ``{"ancoradas": [...], "orfas": [nome, ...], "graph_indisponivel": bool}``.
    Cada entidade ancorada ganha a chave ``_ancora`` com ``{arquivo, linha, nome, tipo}``.
    Sem grafo utilizável → pass-through (regressão zero).
    """
    nodes_presentes = bool(isinstance(graph_dict, dict) and graph_dict.get("nodes"))
    if not nodes_presentes:
        return {"ancoradas": list(entidades or []), "orfas": [], "graph_indisponivel": True}

    idx = _node_index(graph_dict)
    idx_caminho: dict | None = None  # construído sob demanda (fallback)
    ancoradas: list = []
    orfas: list[str] = []
    for e in (entidades or []):
        nome = (e.get("nome", "") if isinstance(e, dict) else str(e)) or ""
        if not isinstance(nome, str):
            nome = _nome_como_texto(nome)
        ancora = _melhor_ancora(nome, idx)
        via = "simbolo"
        if not ancora:
            # Fallback: ancora pelo nome do diretório/arquivo (domínio sobrevive à
            # minificação no caminho, não no símbolo). Não afrouxa a defesa
            # anti-fantasma: nomes de e-commerce não aparecem em caminhos reais.
            if idx_caminho is None:
                idx_caminho = _node_index(graph_dict, por_caminho=True)
            ancora = _melhor_ancora(nome, idx_caminho)
            via = "caminho"
        if ancora:
            base = dict(e) if isinstance(e, dict) else {"nome": nome}
            ancora["via"] = via
            base["_ancora"] = ancora
            ancoradas.append(base)
        elif nome.strip():
            orfas.append(nome.strip())
    return {"ancoradas": ancoradas, "orfas": orfas, "graph_indisponivel": False}


def lacuna_entidades_md(orfas=None) -> str:
    """Texto honesto para a seção de entidades quando NÃO há entidade ancorada."""
    txt = (
        "🔴 LACUNA — nenhuma entidade de domínio ancorada no código analisado "
        "(nenhum modelo/classe de dados foi encontrado no knowledge graph). "
        "ERD/entidades não foram gerados pelo LLM para evitar alucinação."
    )
    orfas = [o for o in (orfas or []) if o]
    if orfas:
        txt += (
            "\n\n> A IA propôs entidade(s) sem evidência no código; foram "
            "descartadas para não poluir o Blueprint: "
            + ", ".join(f"`{o}`" for o in orfas) + "."
        )
    return txt


def erd_lacuna_mermaid() -> str:
    """Bloco Mermaid `erDiagram` honesto para o caso sem entidades ancoradas."""
    return (
        "erDiagram\n"
        "    SEM_ENTIDADES_ANCORADAS {\n"
        "        string lacuna\n"
        "    }"
    )
