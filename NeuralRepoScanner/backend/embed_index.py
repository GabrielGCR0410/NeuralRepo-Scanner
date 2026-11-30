"""Índice de embeddings para busca SEMÂNTICA de repositórios (Sprint 45).

Busca por SIGNIFICADO (intenção do usuário), não por substring. Cada repositório
é representado por um vetor (embedding) de "nome + descrição + tags"; a busca
embeda a consulta e ordena por similaridade de cosseno. Assim "criar IDE" acha o
VS Code mesmo sem essas palavras literais na descrição.

100% local (air-gapped): usa o endpoint /api/embeddings do Ollama com o modelo
`EMBED_MODEL` (default `nomic-embed-text`). Se o modelo não estiver instalado em
nenhum host, build/search retornam vazio e o chamador cai no modo léxico — sem
quebrar nada.

Persistência: `_workspaces/.embed_index/embeddings.json`
  { model, dim, built_at, items: [ {url, nome, fonte, vec:[...float]} ] }
"""
from __future__ import annotations

import json
import logging
import math
import threading
import time
from dataclasses import dataclass, asdict
from pathlib import Path

import requests

from backend import hosts_sem_resposta
from backend.config import EMBED_MODEL, OLLAMA_REMOTO_URL, OLLAMA_LOCAL_URL

logger = logging.getLogger(__name__)

from backend.config import APP_ROOT as _APP_ROOT, WORKSPACE_BASE as _CFG_WORKSPACE_BASE

_PROJECT_ROOT = _APP_ROOT
_INDEX_DIR = _CFG_WORKSPACE_BASE / ".embed_index"
_INDEX_PATH = _INDEX_DIR / "embeddings.json"

# Prefixos de tarefa do nomic-embed-text (OBRIGATÓRIOS p/ boa recuperação NELE):
# documentos levam "search_document: " e a consulta "search_query: ". Outros
# modelos (ex.: bge-m3) NÃO usam esses prefixos — enviá-los viraria texto literal
# no embedding —, então só aplicamos quando o modelo é da família nomic.
_DOC_PREFIX = "search_document: "
_QUERY_PREFIX = "search_query: "


def _is_nomic(model: str | None) -> bool:
    return "nomic" in (model or "").lower()


def _doc_input(text: str, model: str | None) -> str:
    return (_DOC_PREFIX + text) if _is_nomic(model) else text


def _query_input(text: str, model: str | None) -> str:
    return (_QUERY_PREFIX + text) if _is_nomic(model) else text

# Cache, POR MODELO, do host que o tem (evita /api/tags a cada chamada):
# {modelo normalizado: (host, instante)}. search#19: antes era UM host para qualquer
# modelo — com o índice de um modelo e o EMBED_MODEL trocado para outro (em outro
# host), a query ia para o host do EMBED_MODEL, levava 404 e a busca semântica virava
# léxica em silêncio.
_host_cache: dict[str, tuple[str, float]] = {}
_HOST_TTL = 60.0
# Sobe a cada troca de host pela aba Conexões. Uma busca que começou antes da
# troca não grava no cache o host que acabou de sair.
_host_cache_geracao = 0


def limpar_cache_de_hosts() -> None:
    """Esquece os hosts guardados (a aba Conexões chama ao trocar de host)."""
    global _host_cache_geracao
    _host_cache_geracao += 1
    _host_cache.clear()


@dataclass
class EmbedStats:
    total_items: int
    dim: int
    model: str
    built_at_iso: str | None
    index_size_bytes: int
    model_disponivel: bool
    host: str | None

    def to_dict(self) -> dict:
        return asdict(self)


def _embed_hosts() -> list[str]:
    return [h for h in (OLLAMA_REMOTO_URL, OLLAMA_LOCAL_URL) if h]


def _modelo_bate(nome: str, alvo: str) -> bool:
    n = nome.lower()
    a = alvo.lower()
    return n == a or n.split(":")[0] == a.split(":")[0]


def host_com_modelo(model: str | None = None, use_cache: bool = True) -> str | None:
    """Devolve o 1º host (remoto, depois local) que tem o modelo de embedding.

    Resultado cacheado por modelo por _HOST_TTL. None se nenhum host tiver o modelo.
    """
    model = model or EMBED_MODEL
    chave = model.strip().lower()
    now = time.time()
    geracao = _host_cache_geracao
    cache = _host_cache.get(chave)
    # Host guardado que entrou em espera (caiu depois de achado) não vale: a
    # busca procura de novo e cai no próximo host que tem o modelo.
    if (use_cache and cache and (now - cache[1]) < _HOST_TTL
            and not hosts_sem_resposta.em_espera(cache[0])):
        return cache[0]
    achou = None
    for h in _embed_hosts():
        if hosts_sem_resposta.em_espera(h):
            continue
        inicio = hosts_sem_resposta.relogio()
        try:
            # connect curto (2s) detecta host morto rápido (ex.: host remoto
            # desligado) sem atrasar a busca; read generoso (20s) acomoda a
            # resposta grande de /api/tags de um host vivo.
            r = requests.get(f"{h}/api/tags", timeout=(2, 20))
            hosts_sem_resposta.registrar_resposta(h)
            if r.status_code == 200:
                nomes = [m.get("name", "") for m in r.json().get("models", [])]
                if any(_modelo_bate(n, model) for n in nomes):
                    achou = h
                    break
        except Exception as e:  # nosec B112 - host offline -> tenta o próximo
            hosts_sem_resposta.registrar_falha(h, e, hosts_sem_resposta.relogio() - inicio)
            logger.debug(f"host_com_modelo: {h} inacessível ({e})")
            continue
    # Só cacheia SUCESSO: um None transitório (timeout sob carga) não pode
    # envenenar o cache por _HOST_TTL e derrubar todos os embeds seguintes.
    if achou and geracao == _host_cache_geracao and achou in _embed_hosts():
        _host_cache[chave] = (achou, now)
    return achou


def model_disponivel(model: str | None = None) -> bool:
    return host_com_modelo(model) is not None


def embed_text(text: str, model: str | None = None, host: str | None = None) -> list[float] | None:
    """Embeda um texto via Ollama /api/embeddings. None em erro/sem modelo."""
    model = model or EMBED_MODEL
    if not (text or "").strip():
        return None
    host = host or host_com_modelo(model)
    if not host:
        return None
    try:
        r = requests.post(
            f"{host}/api/embeddings",
            json={"model": model, "prompt": text[:8000]},
            timeout=(5, 60),
        )
        if r.status_code != 200:
            logger.debug(f"embed_text HTTP {r.status_code} em {host}")
            return None
        vec = r.json().get("embedding")
        if isinstance(vec, list) and vec:
            return [float(x) for x in vec]
    except Exception as e:
        logger.debug(f"embed_text falhou em {host}: {e}")
    return None


def _texto_do_repo(row) -> str:
    """Texto representativo do repo p/ embedding (nome pesa 2x por repetição)."""
    nome = (getattr(row, "nome", "") or "").strip()
    desc = (getattr(row, "descricao", "") or "").strip()
    tags = (getattr(row, "tags", "") or "").strip()
    obs = (getattr(row, "observacoes_seguranca", "") or "").strip()
    partes = [nome, nome, desc]
    if tags:
        partes.append(f"Tags: {tags}")
    if obs:
        partes.append(obs[:300])
    return ". ".join(p for p in partes if p)


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = na = nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (math.sqrt(na) * math.sqrt(nb))


# search#20: serializa, no processo, as leituras e gravações do embeddings.json (e o
# read-modify-write do update_embed_for_repo). Com a gravação atômica abaixo, uma busca
# durante o rebuild lê o índice antigo OU o novo — antes lia o arquivo vazio/truncado
# e virava léxica em silêncio. Ler sob o lock também evita que o `os.replace` falhe no
# Windows por haver um leitor com o arquivo aberto.
_INDEX_LOCK = threading.RLock()


def _load_index() -> dict:
    with _INDEX_LOCK:
        if not _INDEX_PATH.exists():
            return {"model": "", "dim": 0, "built_at": None, "items": []}
        try:
            return json.loads(_INDEX_PATH.read_text(encoding="utf-8"))
        except Exception as e:
            logger.warning(f"_load_index falhou: {e}")
            return {"model": "", "dim": 0, "built_at": None, "items": []}


def _save_index(data: dict) -> None:
    """Grava o índice de forma ATÔMICA (search#20), como o índice trigram (M-19).

    `radar_integrator._escrita_atomica`: temporário no MESMO diretório + os.replace —
    antes o `write_text` truncava o arquivo (11 MB) e o reescrevia no lugar: uma busca
    no meio lia JSON vazio/parcial, e uma falha no meio (disco cheio, processo morto)
    deixava o índice truncado até o próximo rebuild.
    """
    from backend.radar_integrator import _escrita_atomica

    conteudo = json.dumps(data, ensure_ascii=False)
    with _INDEX_LOCK:
        _INDEX_PATH.parent.mkdir(parents=True, exist_ok=True)
        _escrita_atomica(str(_INDEX_PATH), conteudo)


def build_embed_index(built_at_iso: str | None = None) -> EmbedStats:
    """(Re)constrói o índice de embeddings a partir de TODOS os repos do banco.

    Embeda cada repo e persiste os vetores. Best-effort: repos que falharem o
    embedding são pulados. Se o modelo não estiver disponível, retorna stats
    vazio (model_disponivel=False) sem quebrar.
    """
    from backend.database import SessionLocal, RepositorioAnalisado

    model = EMBED_MODEL
    host = host_com_modelo(model, use_cache=False)
    if not host:
        logger.warning(f"build_embed_index: modelo '{model}' não está em nenhum host Ollama.")
        return EmbedStats(0, 0, model, None, 0, False, None)

    db = SessionLocal()
    try:
        rows = db.query(RepositorioAnalisado).all()
    finally:
        db.close()

    items: list[dict] = []
    dim = 0
    for r in rows:
        vec = embed_text(_doc_input(_texto_do_repo(r), model), model=model, host=host)
        if not vec:
            continue
        dim = len(vec)
        items.append({
            "url": r.url,
            "nome": r.nome or "",
            "fonte": (r.fonte or "unknown").lower(),
            "vec": vec,
        })

    data = {
        "model": model,
        "dim": dim,
        "built_at": built_at_iso,  # carimbado pelo chamador (Date.now indisponível aqui)
        "items": items,
    }
    _save_index(data)
    size = _INDEX_PATH.stat().st_size if _INDEX_PATH.exists() else 0
    logger.info(f"build_embed_index: {len(items)} repos embedados (dim={dim}) em {host}.")
    return EmbedStats(len(items), dim, model, built_at_iso, size, True, host)


def search_semantic(query: str, top_n: int = 30,
                    fontes: set[str] | None = None) -> list[tuple[str, float]]:
    """Retorna [(url, score_cosseno)] ordenado por similaridade à query.

    Lista vazia se o índice não existe ou o modelo/query não puderam ser
    embedados (chamador cai no modo léxico).
    """
    data = _load_index()
    items = data.get("items") or []
    if not items:
        return []
    _m = data.get("model") or EMBED_MODEL
    qvec = embed_text(_query_input(query, _m), model=_m)
    if not qvec:
        return []
    scored: list[tuple[str, float]] = []
    for it in items:
        if fontes and (it.get("fonte") or "unknown") not in fontes:
            continue
        s = _cosine(qvec, it.get("vec") or [])
        if s > 0:
            scored.append((it["url"], s))
    scored.sort(key=lambda x: -x[1])
    return scored[:top_n]


def update_embed_for_repo(url: str, built_at_iso: str | None = None) -> bool:
    """Re-embeda 1 repo e atualiza o índice in-place. True se atualizou.

    Usa o MESMO modelo do índice (é com ele que o `search_semantic` embeda a
    query): um vetor de outro modelo deixaria o repo "no índice" mas invisível à
    busca. Vetor com dimensão diferente da do índice é recusado (rode o rebuild).
    """
    from backend.database import SessionLocal, RepositorioAnalisado
    data = _load_index()
    model = data.get("model") or EMBED_MODEL
    host = host_com_modelo(model)
    if not host:
        return False
    db = SessionLocal()
    try:
        row = db.query(RepositorioAnalisado).filter(RepositorioAnalisado.url == url).first()
    finally:
        db.close()
    if not row:
        return False
    vec = embed_text(_doc_input(_texto_do_repo(row), model), model=model, host=host)
    if not vec:
        return False
    # search#20: relê e grava sob o lock — um rebuild/update concorrente pode ter
    # gravado o índice durante o embed (sem isso, a gravação dele se perdia).
    with _INDEX_LOCK:
        data = _load_index()
        if data.get("items") and (data.get("model") or EMBED_MODEL) != model:
            logger.warning("update_embed_for_repo: o índice foi reconstruído com outro modelo "
                           "durante o embed; repo não atualizado.")
            return False
        items = [it for it in (data.get("items") or []) if it.get("url") != url]
        dim_indice = int(data.get("dim") or 0)
        if items and dim_indice and len(vec) != dim_indice:
            logger.warning(f"update_embed_for_repo: vetor com {len(vec)} dims != índice "
                           f"({dim_indice}); reconstrua o índice de embeddings.")
            return False
        items.append({"url": row.url, "nome": row.nome or "",
                      "fonte": (row.fonte or "unknown").lower(), "vec": vec})
        data["items"] = items
        data["dim"] = len(vec)
        data["model"] = model
        if built_at_iso:
            data["built_at"] = built_at_iso
        _save_index(data)
    return True


def agendar_update_embed(url: str) -> threading.Thread | None:
    """Atualiza em SEGUNDO PLANO (thread daemon, best-effort) o vetor de um repo recém
    escaneado/reavaliado no índice de embeddings — para os pontos que gravam
    `RepositorioAnalisado` (app.py, roadmap_broker.py) chamarem depois do commit.

    Sem índice construído (ninguém clicou em "Reconstruir índices"), não faz nada: o
    índice não nasce com um repo só. Falha (Ollama fora, modelo ausente) só vai para o
    log — o `search_repos` já cobre pela via léxica o repo fora do índice (search#2).
    O read-modify-write do `update_embed_for_repo` é serializado com rebuilds e outros
    updates pelo `_INDEX_LOCK` (search#20).
    """
    if not url or not urls_indexadas():
        return None

    def _rodar() -> None:
        try:
            update_embed_for_repo(url)
        except Exception as e:  # nosec B110 - best-effort: nunca derruba quem gravou o repo
            logger.debug(f"agendar_update_embed({url}) falhou: {e}")

    t = threading.Thread(target=_rodar, name="embed-update", daemon=True)
    t.start()
    return t


# Cache das URLs do índice (search#2): o search_repos pergunta, a cada busca
# semântica, quais repos o índice enxerga; reparsear o embeddings.json (vários MB)
# toda vez dobraria o custo. A assinatura (caminho, mtime, tamanho) invalida o cache.
_urls_cache: tuple = (None, frozenset())


def urls_indexadas() -> frozenset[str]:
    """URLs dos repos presentes no índice de embeddings (vazio se não há índice).

    Repo do banco FORA deste conjunto é invisível à busca semântica (escaneado
    depois do último rebuild) — o `search_repos` cobre esses pela via léxica.
    """
    global _urls_cache
    try:
        st = _INDEX_PATH.stat()
    except OSError:
        return frozenset()
    assinatura = (str(_INDEX_PATH), st.st_mtime_ns, st.st_size)
    if _urls_cache[0] == assinatura:
        return _urls_cache[1]
    urls = frozenset(it.get("url") for it in (_load_index().get("items") or []) if it.get("url"))
    _urls_cache = (assinatura, urls)
    return urls


def get_embed_stats() -> EmbedStats:
    data = _load_index()
    items = data.get("items") or []
    size = _INDEX_PATH.stat().st_size if _INDEX_PATH.exists() else 0
    return EmbedStats(
        total_items=len(items),
        dim=int(data.get("dim") or 0),
        model=data.get("model") or EMBED_MODEL,
        built_at_iso=data.get("built_at"),
        index_size_bytes=size,
        model_disponivel=model_disponivel(),
        host=host_com_modelo(),
    )
