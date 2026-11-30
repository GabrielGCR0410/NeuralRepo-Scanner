"""Busca unificada de repositórios (Sprint 44).

Antes, a aba Busca só varria os Blueprints (índice trigram) — ou seja, só
aparecia o que já tinha Engenharia Reversa. Aqui unimos DUAS fontes numa busca
só e marcamos o STATUS de cada repositório:

  1. Banco (`RepositorioAnalisado`) — TODOS os repos ESCANEADOS (nome, descrição,
     observações de segurança, aplicabilidade, tags, url). É a fonte primária e
     garante que repositórios sem Blueprint também apareçam.
  2. Blueprints (índice trigram) — conteúdo PROFUNDO dos documentos de
     Engenharia Reversa; quando casa, anexa um trecho `arquivo:linha` ao
     repositório e confirma o status "reversa".

Melhorias de qualidade: aceita TEXTO SIMPLES (default; faz match case-insensitive
multi-campo com ranking por relevância) e, opcionalmente, REGEX (modo avançado,
preservando o comportamento antigo sobre o conteúdo dos Blueprints).
"""
from __future__ import annotations

import logging
import re
from urllib.parse import quote

logger = logging.getLogger(__name__)

# Campos do repo pesquisados em texto simples, com peso de relevância (nome
# pesa mais que descrição, que pesa mais que observações...). Um match no nome
# deve sempre ranquear acima de um match só no corpo.
_CAMPOS_PESO: tuple[tuple[str, int], ...] = (
    ("nome", 50),
    ("tags", 30),
    ("descricao", 25),
    ("aplicabilidade", 18),
    ("observacoes_seguranca", 12),
    ("cuidados", 8),
    ("url", 10),
)


def _tem_reversa(row) -> bool:
    """True se o repositório já tem artefatos de Engenharia Reversa.

    Critério robusto: qualquer um dos artefatos principais preenchido
    (SDD, C4 ou o diretório de artefatos Reversa). Não depende de um único
    campo de status que pode variar de valor entre versões.
    """
    for campo in ("sdd_spec_md", "c4_mermaid_diagram", "reversa_artifacts_dir",
                  "domain_md", "reconstruction_plan_md"):
        v = getattr(row, campo, None)
        if v and str(v).strip():
            return True
    return False


def _pasta_de_artefatos(row) -> str:
    """Nome (minúsculo) da pasta de artefatos da Reversa gravada na linha, ou ''."""
    caminho = str(getattr(row, "reversa_artifacts_dir", "") or "").strip().rstrip("/\\")
    return re.split(r"[/\\]", caminho)[-1].lower() if caminho else ""


def _mapa_blueprint_para_linhas(rows):
    """Devolve f(nome_da_pasta_do_blueprint) -> linhas do banco daquele repo (search#8).

    O vínculo exato é a pasta de artefatos da Reversa (`reversa_artifacts_dir`) — que
    também separa homônimos (`<repo>__<dono>`, etapa 2). Sem ela, só o nome EXATO (sem
    caixa), excluindo linhas cuja pasta é OUTRA; entre homônimos, ficam as que já têm
    Reversa ou, se nenhuma tiver, todas (linha duplicada do mesmo repo). Antes valia
    substring de nome: o Blueprint do programa local 'Claude' ia para 'bcherny-claude'
    e, entre nomes repetidos, a ÚLTIMA linha levava o Blueprint.
    """
    por_pasta: dict[str, list] = {}
    por_nome: dict[str, list] = {}
    for r in rows:
        pasta = _pasta_de_artefatos(r)
        if pasta:
            por_pasta.setdefault(pasta, []).append(r)
        if r.nome:
            por_nome.setdefault(r.nome.strip().lower(), []).append(r)

    def _linhas(nome_pasta: str) -> list:
        chave = (nome_pasta or "").strip().lower()
        if chave in por_pasta:
            return por_pasta[chave]
        candidatas = [r for r in por_nome.get(chave, []) if _pasta_de_artefatos(r) in ("", chave)]
        return [r for r in candidatas if _tem_reversa(r)] or candidatas

    return _linhas


def _item_de_blueprint(nome_pasta: str, fonte: str, score: int) -> dict:
    """Resultado de um Blueprint SEM linha no banco (search#10), na forma dos demais.

    Sem `id` (a UI desabilita "Eng. Reversa", que precisa da linha); a `url` abre o
    Blueprint (export em PDF — a mesma rota do botão PDF do histórico).
    """
    local = fonte == "local"
    return {
        "id": None,
        "url": f"/api/reversa/blueprint/{quote(nome_pasta, safe='')}/pdf",
        "nome": nome_pasta,
        "descricao": ("Programa local com Engenharia Reversa" if local
                      else "Blueprint de Engenharia Reversa") + " (sem registro de scan no banco).",
        "fonte": fonte,
        "seguro": "Indeterminado",
        "nivel_risco": "Desconhecido",
        "status": "reversa",
        "score": score,
        "match_campos": ["blueprint"],
        "relevancia": None,
        "motivo": "",
        "blueprint": None,
    }


def _score_texto(row, termos: list[str], full_q: str) -> tuple[int, list[str]]:
    """Pontua um repositório contra a query em TEXTO SIMPLES.

    - Bônus forte quando a query inteira aparece num campo (match coeso).
    - Soma por termo: cada termo contribui com o peso do MELHOR campo em que
      aparece. Exige que TODOS os termos apareçam em algum campo (AND), senão
      o resultado é descartado (score 0) — evita ruído de match parcial.
    """
    valores = {nome: (getattr(row, nome, "") or "").lower() for nome, _ in _CAMPOS_PESO}
    score = 0
    campos: list[str] = []

    # Bônus: query completa coesa num campo (ex.: "pdf parser" inteiro no nome).
    if full_q:
        for nome, peso in _CAMPOS_PESO:
            if full_q in valores[nome]:
                score += peso * 2
                if nome not in campos:
                    campos.append(nome)
                break

    # Por termo: todos precisam casar em algum campo (AND).
    for t in termos:
        melhor = 0
        melhor_campo = None
        for nome, peso in _CAMPOS_PESO:
            if t in valores[nome] and peso > melhor:
                melhor = peso
                melhor_campo = nome
        if melhor == 0:
            return 0, []  # termo ausente -> descarta o repo (AND)
        score += melhor
        if melhor_campo and melhor_campo not in campos:
            campos.append(melhor_campo)
    return score, campos


def _score_regex(row, rx, prazo: float | None = None) -> tuple[int, list[str]]:
    """Pontua via REGEX (modo avançado) sobre os mesmos campos do repo.

    M-5 (anti-ReDoS) / search#4: cada `rx.search` roda sob o menor entre o teto por
    campo e o que resta do `prazo` da busca inteira (o mesmo prazo do lado dos
    Blueprints). O 1º estouro aborta a busca com PatternTimeoutError (ValueError →
    HTTP 400) — antes o campo era só ignorado e cada campo de cada repo tinha o seu
    próprio teto, então um padrão catastrófico prendia a requisição por minutos.
    """
    from backend.trigram_index import (
        _search_com_timeout, _tempo_restante, FutureTimeoutError, PatternTimeoutError,
        prazo_da_busca_regex, _MSG_REGEX_LENTA,
    )

    if prazo is None:
        prazo = prazo_da_busca_regex()
    score = 0
    campos: list[str] = []
    for nome, peso in _CAMPOS_PESO:
        val = getattr(row, nome, "") or ""
        if not val:
            continue
        try:
            matched = _search_com_timeout(rx, val, timeout=_tempo_restante(prazo))
        except FutureTimeoutError:
            logger.warning(
                "_score_regex: regex estourou o tempo no campo '%s' — busca abortada (M-5).",
                nome,
            )
            raise PatternTimeoutError(_MSG_REGEX_LENTA) from None
        if matched:
            score += peso
            campos.append(nome)
    return score, campos


def _snippet(row, termos: list[str], full_q: str) -> str:
    """Trecho curto da descrição/segurança em volta do 1º termo encontrado."""
    for campo in ("descricao", "aplicabilidade", "observacoes_seguranca"):
        texto = (getattr(row, campo, "") or "").strip()
        if not texto:
            continue
        baixo = texto.lower()
        alvo = full_q if (full_q and full_q in baixo) else next((t for t in termos if t in baixo), "")
        if alvo:
            pos = baixo.find(alvo)
            ini = max(0, pos - 60)
            fim = min(len(texto), pos + len(alvo) + 120)
            prefixo = "…" if ini > 0 else ""
            sufixo = "…" if fim < len(texto) else ""
            return f"{prefixo}{texto[ini:fim].strip()}{sufixo}"
    # fallback: começo da descrição
    desc = (getattr(row, "descricao", "") or "").strip()
    return desc[:180] + ("…" if len(desc) > 180 else "")


def _escala_semantica(score: int, termos: list[str]) -> int:
    """Converte um score LÉXICO para a escala do modo semântico (cosseno x 1000).

    Usa a fração do maior score léxico possível para a query (a query inteira no
    nome + todos os termos no nome): nome exato → 1000 (topo); casamentos só em
    campos de menor peso ficam proporcionalmente abaixo.
    """
    peso_max = max(peso for _, peso in _CAMPOS_PESO)
    teto = peso_max * 2 + peso_max * max(1, len(termos))
    return int(round(1000 * min(1.0, score / teto)))


def _expand_query(query: str) -> str:
    """Expande a NECESSIDADE em termos/conceitos relacionados (1 chamada LLM) para
    melhorar a RECUPERAÇÃO semântica.

    Fecha a lacuna de intenção: "criar uma IDE" não casa o VS Code (descrito como
    "editor de código") porque criar≠ser. Expandindo para "...editor de código,
    IDE, ambiente de desenvolvimento, code editor, VS Code..." o vetor da busca
    se aproxima da região certa e o VS Code sobe. Em falha, devolve a query
    original (a busca nunca quebra por causa da expansão).
    """
    from backend.llm_analyzer import _call_llm_with_fallback
    prompt = (
        "O usuário procura FERRAMENTAS de software a partir de uma necessidade. "
        "Liste de 6 a 10 termos/conceitos RELACIONADOS (sinônimos, tecnologias, "
        "categorias e nomes de ferramentas conhecidas) que ajudem a encontrar "
        "ferramentas reaproveitáveis para essa necessidade. Misture PT-BR e EN. "
        "Responda APENAS os termos separados por vírgula, sem explicação.\n\n"
        f"Necessidade: {query}"
    )
    try:
        # local_model_hint: a busca roda nos modelos LOCAIS (Ollama). Sem isso, a
        # chain tentaria o OpenRouter primeiro (sem créditos -> HTTP 402, lento).
        resp = _call_llm_with_fallback(prompt, mode="text", num_predict=120,
                                       local_model_hint=True)
    except Exception as e:  # nosec B110 - expansão nunca derruba a busca
        logger.debug(f"_expand_query falhou ({e})")
        return query
    if not resp.get("success"):
        return query
    termos = (resp.get("text") or "").strip().replace("\n", " ")
    return (f"{query}. {termos}"[:1000]) if termos else query


def _texto_do_motivo(valor) -> str:
    """'motivo' do LLM como texto (search#17): modelos pequenos às vezes devolvem
    número, lista ou objeto — antes o `.strip()` levantava AttributeError no meio do
    refino. Número vira texto, lista vira itens separados por '; ', o resto some."""
    if isinstance(valor, str):
        return valor.strip()
    if isinstance(valor, (list, tuple)):
        return "; ".join(t for t in (_texto_do_motivo(v) for v in valor) if t)
    if isinstance(valor, (int, float)) and not isinstance(valor, bool):
        return str(valor)
    return ""


def _llm_refine(query: str, itens: dict, pool: int = 24) -> dict:
    """Reordena por relevância à INTENÇÃO e anexa 'motivo' (uma passada de LLM).

    Pega os `pool` melhores candidatos por score de recuperação, pede ao LLM uma
    nota 0-10 + motivo curto e reordena esse pool pelo blend cosseno-dominante
    (abaixo), sem descartar ninguém. Os itens FORA do pool (a cauda) não vão ao
    LLM: voltam intactos, na ordem original e sempre abaixo do pool — antes eram
    descartados e toda busca parava em `pool` resultados. Em qualquer falha (LLM
    indisponível ou resposta sem notas utilizáveis), devolve `itens` intacto (a
    busca nunca zera nem encolhe por causa do refino).
    """
    import json as _json
    from backend.llm_analyzer import _call_llm_with_fallback

    # Mesma ordem do corte final de search_repos (score, depois nome): o pool é
    # exatamente o topo que a busca mostraria sem o refino.
    cands = sorted(itens.values(), key=lambda x: (-x["score"], x["nome"].lower()))[:pool]
    if not cands:
        return itens
    catalogo = [{"i": i, "nome": c["nome"], "descricao": (c["descricao"] or "")[:200]}
                for i, c in enumerate(cands)]
    prompt = (
        "Você é um buscador de FERRAMENTAS de software. O usuário descreveu uma "
        "NECESSIDADE; sua tarefa é apontar quais ferramentas da lista ajudam a "
        "atendê-la.\n\n"
        f"NECESSIDADE: {query}\n\n"
        f"FERRAMENTAS (JSON): {_json.dumps(catalogo, ensure_ascii=False)}\n\n"
        "Para CADA ferramenta dê uma nota de 0 a 10 (0 = nada a ver; 10 = é "
        "exatamente o que resolve a necessidade) e um motivo curto em PT-BR (1 "
        "frase). Seja RIGOROSO: nota baixa se a ferramenta só compartilha palavras "
        "mas não serve ao objetivo. Responda APENAS um array JSON: "
        '[{"i":0,"relevancia":8,"motivo":"..."}]'
    )
    # local_model_hint: refino roda LOCAL (Ollama), evitando o OpenRouter sem crédito.
    resp = _call_llm_with_fallback(prompt, mode="json", num_predict=1000,
                                   local_model_hint=True)
    by_i: dict[int, dict] = {}
    if resp.get("success"):
        data = resp.get("data")
        if isinstance(data, dict):  # alguns modelos embrulham em {"resultados":[...]}
            data = next((v for v in data.values() if isinstance(v, list)), None)
        if isinstance(data, list):
            for d in data:
                if isinstance(d, dict) and "i" in d:
                    try:
                        by_i[int(d["i"])] = d
                    except (ValueError, TypeError):
                        continue
    if not by_i:
        return itens  # LLM falhou ou não deu nenhuma nota: nada muda

    # Blend COSSENO-DOMINANTE: a recuperação (embedding) é confiável; o LLM
    # apenas ANOTA o motivo e dá um nudge. NUNCA descartamos os melhores por uma
    # nota baixa de um modelo pequeno (foi o que sumia com o opendataloader-pdf).
    # score_final = 0.7*cosseno_norm + 0.3*(relevância/10), mantendo TODOS os
    # candidatos do pool (a cauda fica no fim, não some).
    # search#17: os valores novos são calculados PRIMEIRO e só gravados nos itens
    # depois do laço — um erro no meio (resposta inesperada do LLM) deixa `itens`
    # intacto, em vez de uma lista com parte dos scores reescalada e parte léxica.
    max_score = max((c["score"] for c in cands), default=1) or 1
    novos: list[tuple[dict, float | None, str, int]] = []
    for i, c in enumerate(cands):
        d = by_i.get(i)
        rel = None
        if d is not None:
            try:
                rel = max(0.0, min(10.0, float(d.get("relevancia", 0))))
            except (ValueError, TypeError):
                rel = None
        motivo = _texto_do_motivo(d.get("motivo")) if d else ""
        cos_norm = c["score"] / max_score                 # recuperação (confiável)
        rel_norm = (rel / 10.0) if rel is not None else 0.5  # nudge do LLM
        novos.append((c, round(rel, 1) if rel is not None else None, motivo,
                      int((cos_norm * 0.7 + rel_norm * 0.3) * 1000)))
    for c, relevancia, motivo, score in novos:
        c["relevancia"], c["motivo"], c["score"] = relevancia, motivo, score

    # A cauda (fora do pool) fica intacta e SEMPRE abaixo do pool: o blend muda a
    # escala dos scores do pool, então o pool é deslocado para cima do teto da cauda.
    no_pool = {id(c) for c in cands}
    cauda = [c for c in itens.values() if id(c) not in no_pool]
    if cauda:
        teto_cauda = max(c["score"] for c in cauda)
        piso_pool = min(c["score"] for c in cands)
        if piso_pool <= teto_cauda:
            for c in cands:
                c["score"] += teto_cauda - piso_pool + 1
    return itens


def search_repos(query: str, max_results: int = 50,
                 fontes: list[str] | None = None,
                 status: str | None = None,
                 regex: bool = False,
                 semantic: bool = False,
                 refine: bool = False,
                 expand: bool = False) -> dict:
    """Busca unificada (banco + Blueprints) com status, ranking e modo semântico.

    Modos de recuperação:
      - semantic=True (e modelo de embedding disponível): recupera por SIGNIFICADO
        (embeddings + cosseno) — acha ferramentas pela INTENÇÃO, não por palavra.
        Repos FORA do índice de embeddings (escaneados depois do último rebuild)
        e o nome exato de qualquer repo entram pela via léxica, na mesma escala.
      - senão: recuperação LÉXICA (texto/substring multi-campo, ou regex).
    refine=True: uma passada de LLM reordena os melhores candidatos por relevância
    à intenção e anexa um 'motivo' (por que a ferramenta serve), sem descartar
    nenhum — `max_results` e o filtro de status continuam valendo.

    Returns {query, modo, regex, total, total_escaneados, total_reversa, results}.
    Cada result: {url, nome, descricao, fonte, seguro, nivel_risco, status, score,
    relevancia, motivo, match_campos, blueprint?}. Blueprint sem linha no banco
    (programa local) é um result com `id` None e `url` do Blueprint (search#10).
    Regex que estoura o prazo anti-ReDoS levanta PatternTimeoutError (ValueError).
    """
    from backend.database import SessionLocal, RepositorioAnalisado

    q = (query or "").strip()
    base = {"query": query, "modo": "lexico", "regex": regex, "total": 0,
            "total_escaneados": 0, "total_reversa": 0, "results": []}
    if not q:
        return base

    max_results = max(1, min(int(max_results or 50), 500))
    fontes_norm = {f.strip().lower() for f in fontes} if fontes else None
    termos = [t for t in q.lower().split() if t]
    full_q = q.lower()

    rx = None
    prazo = None
    if regex:
        # M-5 (anti-ReDoS): barra padrões longos antes de compilar. Reusa o cap,
        # a exceção e o motor com timeout nativo (`regex`) do trigram_index para
        # comportamento consistente entre os endpoints de busca.
        from backend.trigram_index import (
            _validar_tamanho_pattern, _compile_timeoutable, PatternTooLongError,
            prazo_da_busca_regex,
        )
        try:
            _validar_tamanho_pattern(q)
        except PatternTooLongError as e:
            raise ValueError(str(e))
        try:
            rx, _ = _compile_timeoutable(q)
        except re.error as e:
            raise ValueError(f"Regex inválida: {e}")
        # search#4: UM prazo para a busca inteira (campos do banco + Blueprints).
        prazo = prazo_da_busca_regex()

    db = SessionLocal()
    try:
        rows = db.query(RepositorioAnalisado).all()
    finally:
        db.close()

    linhas_por_url: dict[str, object] = {}
    for r in rows:
        fonte = (r.fonte or "unknown").lower()
        if fontes_norm and fonte not in fontes_norm:
            continue
        linhas_por_url[r.url] = r

    def _item_de(r, score: int, campos: list[str]) -> dict:
        return {
            "id": getattr(r, "id", None),
            "url": r.url,
            "nome": r.nome or "?",
            "descricao": _snippet(r, termos, full_q),
            "fonte": (r.fonte or "unknown").lower(),
            "seguro": r.seguro or "Indeterminado",
            "nivel_risco": r.nivel_risco or "Desconhecido",
            "status": "reversa" if _tem_reversa(r) else "escaneado",
            "score": score,
            "match_campos": campos,
            "relevancia": None,
            "motivo": "",
            "blueprint": None,
        }

    modo = "lexico"
    por_url: dict[str, dict] = {}
    indexadas: frozenset[str] = frozenset()  # URLs que o índice de embeddings enxerga

    # --- 1. Recuperação SEMÂNTICA (se pedida e o modelo estiver disponível) ---
    if semantic and not regex:
        try:
            from backend import embed_index
            if embed_index.model_disponivel():
                # Expansão de query (opcional): embeda a necessidade + conceitos
                # relacionados para melhorar o recall (fecha o caso "criar uma IDE").
                texto_busca = _expand_query(q) if expand else q
                sem = embed_index.search_semantic(
                    texto_busca, top_n=max(60, max_results * 3), fontes=fontes_norm)
                for url, cos in sem:
                    r = linhas_por_url.get(url)
                    if r is None:
                        continue
                    it = _item_de(r, int(round(cos * 1000)), ["semântico"])
                    it["relevancia_cos"] = round(cos, 4)
                    por_url[url] = it
                if por_url:
                    modo = "semantico"
                    indexadas = embed_index.urls_indexadas()
        except Exception as e:  # nosec B110 - semântica nunca derruba a busca
            logger.debug(f"search_repos: recuperação semântica falhou ({e})")

    # --- 1b. Recuperação LÉXICA (modo padrão ou fallback sem embeddings) ---
    if modo != "semantico":
        for r in rows:
            fonte = (r.fonte or "unknown").lower()
            if fontes_norm and fonte not in fontes_norm:
                continue
            if rx is not None:
                score, campos = _score_regex(r, rx, prazo)
            else:
                score, campos = _score_texto(r, termos, full_q)
            if score <= 0:
                continue
            por_url[r.url] = _item_de(r, score, campos)
    else:
        # --- 1c. Cobertura léxica no modo semântico ---
        # A semântica só enxerga o que está no índice de embeddings. Repo escaneado
        # depois do último rebuild (fora do índice) ficaria invisível — até pelo
        # nome exato. Para esses, e para o NOME EXATO de qualquer repo, entra o
        # score léxico convertido para a escala do semântico. Repos do índice com
        # match só no corpo continuam a critério da semântica (sem ruído de ctrl+F).
        for r in rows:
            fonte = (r.fonte or "unknown").lower()
            if fontes_norm and fonte not in fontes_norm:
                continue
            nome_exato = (r.nome or "").strip().lower() == full_q
            if r.url in indexadas and not nome_exato:
                continue
            score, campos = _score_texto(r, termos, full_q)
            if score <= 0:
                continue
            score = _escala_semantica(score, termos)
            alvo = por_url.get(r.url)
            if alvo is None:
                por_url[r.url] = _item_de(r, score, campos)
            elif score > alvo["score"]:
                alvo["score"] = score
                alvo["match_campos"] = alvo["match_campos"] + [
                    c for c in campos if c not in alvo["match_campos"]]

    # --- 2. Blueprints (conteúdo profundo): enriquece/cria e marca 'reversa' ---
    from backend.trigram_index import PatternTimeoutError, fonte_de_blueprint_sem_repo
    try:
        from backend.trigram_index import search_index
        # search#7: no modo texto, o lado dos Blueprints segue a MESMA regra do banco
        # (sem caixa, por termo). Antes `re.escape(q)` exigia a frase exata com a
        # mesma caixa: "postgresql" perdia os Blueprints que citam "PostgreSQL".
        # search#9: um hit (o trecho) por Blueprint e SEM teto — o antigo
        # `max_results * 4` contava OCORRÊNCIAS em ordem alfabética e, para termos
        # comuns, os primeiros docs esgotavam o orçamento: os demais Blueprints
        # nunca eram lidos. O corte em `max_results` acontece no fim, por score.
        # search#10: o filtro de fonte é aplicado abaixo, por hit (a fonte da linha
        # do banco, ou a do próprio Blueprint quando não há linha), e não pela fonte
        # gravada no índice — que pode estar desatualizada.
        hits = search_index(pattern=q, max_results=None, fontes=None,
                            texto=not regex, um_por_doc=True, prazo=prazo)
    except PatternTimeoutError:
        raise  # search#4: regex catastrófica aborta a busca inteira (HTTP 400)
    except Exception as e:  # nosec B110 - busca em blueprint nunca derruba a busca no banco
        logger.debug(f"search_repos: trigram falhou ({e})")
        hits = []

    linhas_do_blueprint = _mapa_blueprint_para_linhas(rows)

    for h in hits:
        alvos = []
        linhas = linhas_do_blueprint(h.repo_name)
        for r in linhas:
            if fontes_norm and (r.fonte or "unknown").lower() not in fontes_norm:
                continue
            alvo = por_url.get(r.url)
            if alvo is None:
                # No modo semântico NÃO criamos itens novos a partir do trigram para
                # repos do índice de embeddings (o ranking é por significado); só os
                # enriquecemos. Repo FORA do índice a semântica nunca traria: entra.
                if modo == "semantico":
                    if r.url in indexadas:
                        continue
                    alvo = _item_de(r, _escala_semantica(25, termos), ["blueprint"])
                else:
                    alvo = _item_de(r, 25, ["blueprint"])
                por_url[r.url] = alvo
            alvos.append(alvo)
        if not linhas:
            # search#10: Blueprint SEM linha no banco (programa local; Reversa por
            # URL sem scan) vira resultado próprio. Antes era descartado — a fonte
            # 'Local' da aba Busca nunca devolvia nada.
            fonte_bp = fonte_de_blueprint_sem_repo(h.repo_name)
            if fontes_norm and fonte_bp not in fontes_norm:
                continue
            chave = f"blueprint:{h.repo_name}"
            alvo = por_url.get(chave)
            if alvo is None:
                alvo = _item_de_blueprint(
                    h.repo_name, fonte_bp, _escala_semantica(25, termos) if modo == "semantico" else 25)
                por_url[chave] = alvo
            alvos.append(alvo)
        for alvo in alvos:
            alvo["status"] = "reversa"  # tem Blueprint indexado -> Eng. Reversa feita
            if alvo["blueprint"] is None:
                alvo["blueprint"] = {"arquivo": h.arquivo, "linha": h.linha, "trecho": h.trecho}
                if modo != "semantico":
                    alvo["score"] += 15

    # --- 3. Filtro de status ANTES do refino: o pool do LLM e o corte só veem
    #     itens do status pedido (filtrando depois, o filtro só enxergava o que
    #     sobrava do pool do refino).
    if status:
        por_url = {u: it for u, it in por_url.items() if it["status"] == status}

    # --- 4. Refino por LLM (relevância + motivo; mata o ruído de "ctrl+F") ---
    if refine and por_url:
        try:
            por_url = _llm_refine(q, por_url)
        except Exception as e:  # nosec B110 - refino nunca derruba a busca
            logger.debug(f"search_repos: refino LLM falhou ({e})")

    # --- 5. Ordenação e corte ---
    resultados = list(por_url.values())
    resultados.sort(key=lambda x: (-x["score"], x["nome"].lower()))
    resultados = resultados[:max_results]

    return {
        "query": query,
        "modo": modo,
        "regex": regex,
        "total": len(resultados),
        "total_escaneados": sum(1 for r in resultados if r["status"] == "escaneado"),
        "total_reversa": sum(1 for r in resultados if r["status"] == "reversa"),
        "results": resultados,
    }
