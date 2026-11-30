"""Índice trigram para busca regex cross-repo nos Blueprints (Sprint 16).

Inspirado em "Regular Expression Matching with a Trigram Index" (Russ Cox)
e no motor Hound da Etsy. Adaptado para volumes pequenos (376+ Blueprints,
não milhões de linhas), priorizando simplicidade sobre máxima performance.

Estrutura em disco (em `<project_root>/_workspaces/.trigram_index/`):
- `index.json` — { "trigrama": [doc_id1, doc_id2, ...] }
- `docs.json`  — { doc_id: {path, repo_name, fonte, size, indexed_at} }

Para cada doc, extraímos:
- Todos os trigramas alfanuméricos minúsculos do conteúdo
- Path, nome do repo, fonte (cruzando com RepositorioAnalisado.fonte)

Para uma busca regex:
1. Extrai os literais alfanuméricos de 3+ chars do padrão (pela árvore do parser)
2. Calcula intersecção dos sets de doc_ids dos trigramas envolvidos → candidatos
3. Roda `re.finditer` apenas nos candidatos
4. Aplica filtro opcional por fonte (`github | huggingface | local`)

Quando a regex não tem literal de 3+ chars (ex: `.*`), o índice cai em
full-scan dos docs (ainda rápido para algumas centenas de arquivos).
"""
from __future__ import annotations

import datetime
import json
import logging
import os
import re
import threading
import time
# `concurrent.futures.TimeoutError` é, em Python 3.8+, um ALIAS do builtin
# `TimeoutError` — que é exatamente a exceção que `regex.finditer(timeout=)`
# levanta. Reexportamos sob este nome para que os chamadores capturem um único
# símbolo, independentemente do motor (regex nativo ou fallback por thread).
from concurrent.futures import TimeoutError as FutureTimeoutError
from dataclasses import dataclass, asdict
from pathlib import Path

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------
# M-5 (ReDoS): hardening contra regex catastrófica vinda do cliente.
#   1. Tamanho máximo do padrão. Padrões patológicos (`(a+)+$`, aninhamentos
#      explosivos) costumam ser curtos, mas o cap barra a maioria dos vetores e
#      é defesa em profundidade barata. Endpoints rejeitam com HTTP 400; aqui
#      a função levanta ValueError antes de compilar.
#   2. Teto de TEMPO por documento/campo. O motor `re` da stdlib NÃO libera o
#      GIL durante o matching, então uma thread rodando regex catastrófica
#      STARVA a main thread — um `join(timeout)` retorna mas o processo não
#      progride nem encerra. A solução robusta e portável (inclusive Windows,
#      onde `signal.alarm` não funciona em thread) é o pacote `regex`, que
#      LIBERA o GIL e expõe um `timeout=` NATIVO. Usamos `regex` como motor
#      primário; se ele não estiver instalado (air-gapped sem o wheel), caímos
#      para `re` com timeout best-effort por thread daemon (não bloqueia o
#      encerramento, mas pode não interromper a regex de fato — degradação
#      consciente; no ambiente alvo o `regex` está presente).
# ---------------------------------------------------------------------
try:  # motor primário: suporta timeout= nativo e libera o GIL
    import regex as _regex_engine  # type: ignore
    _HAS_REGEX = True
except Exception:  # pragma: no cover - ambiente sem o wheel 'regex'
    _regex_engine = None
    _HAS_REGEX = False

MAX_PATTERN_LEN = 200
REGEX_TIMEOUT_S = 2.0
# search#4: prazo da BUSCA inteira (todos os Blueprints + campos do banco). Só com o
# teto por documento/campo, um padrão catastrófico curto custava REGEX_TIMEOUT_S × nº
# de documentos (minutos) e prendia um worker do servidor.
REGEX_PRAZO_TOTAL_S = 5.0

_MSG_REGEX_LENTA = ("Padrão regex excedeu o tempo limite da busca (proteção anti-ReDoS). "
                    "Simplifique a expressão — evite quantificadores aninhados como (a+)+.")


class PatternTooLongError(ValueError):
    """Padrão regex excede MAX_PATTERN_LEN — barrado por M-5 (anti-ReDoS)."""


class PatternTimeoutError(ValueError):
    """Padrão regex estourou o tempo da busca — barrado por M-5 (anti-ReDoS).

    Subclasse de ValueError como PatternTooLongError: os endpoints respondem 400.
    """


_agora = time.monotonic  # relógio dos prazos (substituível nos testes)


def prazo_da_busca_regex() -> float:
    """Prazo (relógio monotônico) de uma busca regex que começa agora (search#4)."""
    return _agora() + REGEX_PRAZO_TOTAL_S


def _tempo_restante(prazo: float) -> float:
    """Timeout do próximo documento/campo: o menor entre o teto por item e o que resta
    do prazo da busca. Levanta PatternTimeoutError se o prazo já acabou (search#4)."""
    restante = prazo - _agora()
    if restante <= 0:
        raise PatternTimeoutError(_MSG_REGEX_LENTA)
    return min(REGEX_TIMEOUT_S, restante)


def _validar_tamanho_pattern(pattern: str) -> None:
    """Levanta PatternTooLongError se o padrão exceder o cap (M-5)."""
    if pattern is not None and len(pattern) > MAX_PATTERN_LEN:
        raise PatternTooLongError(
            f"Padrão regex com {len(pattern)} caracteres excede o limite de "
            f"{MAX_PATTERN_LEN} (proteção anti-ReDoS)."
        )


def _compile_timeoutable(pattern: str):
    """Compila `pattern` no motor que suporta timeout nativo (`regex`).

    Devolve `(compiled, usa_timeout_nativo)`. Com `regex` disponível, devolve o
    padrão compilado pelo `regex` (que aceita `finditer/search(timeout=)`). Sem
    ele, cai para `re.compile` e sinaliza que o timeout terá de ser por thread.

    IMPORTANTE: `regex.error` NÃO é subclasse de `re.error`. Para preservar o
    contrato histórico (chamadores e endpoints fazem `except re.error`/`raise
    re.error`), um padrão inválido compilado pelo `regex` é RE-LANÇADO como
    `re.error`. Assim a troca de motor é transparente para quem trata erro de
    regex inválida.
    """
    if _HAS_REGEX:
        try:
            return _regex_engine.compile(pattern), True
        except _regex_engine.error as e:
            # Normaliza para re.error (contrato dos chamadores/endpoints).
            raise re.error(str(e)) from e
    return re.compile(pattern), False


def _rodar_com_timeout(fn, timeout: float):
    """Fallback best-effort: roda `fn()` numa thread daemon sob teto de tempo.

    Usado SOMENTE quando o pacote `regex` não está instalado. Levanta
    FutureTimeoutError se a thread não terminar em `timeout`. A thread é daemon,
    então nunca bloqueia o encerramento do processo — mas, como o `re` não libera
    o GIL, ela pode não ceder o controle de imediato. É a melhor garantia
    portável na ausência do `regex` (no ambiente alvo o `regex` está presente).
    """
    box: dict = {}

    def _alvo():
        try:
            box["ok"] = fn()
        except BaseException as e:  # propaga erro real da regex ao chamador
            box["err"] = e

    th = threading.Thread(target=_alvo, daemon=True)
    th.start()
    th.join(timeout)
    if th.is_alive():
        raise FutureTimeoutError(f"regex excedeu {timeout}s")
    if "err" in box:
        raise box["err"]
    return box.get("ok")


def _finditer_com_timeout(rx, text: str, timeout: float = REGEX_TIMEOUT_S) -> list:
    """Roda `rx.finditer(text)` materializando os matches sob teto de tempo.

    Devolve a lista de match objects. Se a execução estourar `timeout`, levanta
    FutureTimeoutError (o chamador descarta aquele documento). Quando `rx` foi
    compilado pelo `regex`, usa o `timeout=` NATIVO (libera o GIL); senão,
    fallback por thread daemon.
    """
    if _HAS_REGEX and isinstance(rx, _regex_engine.Pattern):
        return list(rx.finditer(text, timeout=timeout))
    return _rodar_com_timeout(lambda: list(rx.finditer(text)), timeout)


def _primeiro_match_com_timeout(rx, text: str, timeout: float = REGEX_TIMEOUT_S):
    """Como `_search_com_timeout`, mas devolve o 1º match object (ou None)."""
    if _HAS_REGEX and isinstance(rx, _regex_engine.Pattern):
        return rx.search(text, timeout=timeout)
    return _rodar_com_timeout(lambda: rx.search(text), timeout)


def _search_com_timeout(rx, text: str, timeout: float = REGEX_TIMEOUT_S) -> bool:
    """Roda `rx.search(text)` sob teto de tempo; devolve True/False (match).

    Usado por repo_search._score_regex sobre campos curtos do banco. Levanta
    FutureTimeoutError se estourar `timeout` (o chamador trata como não-match).
    Usa o `timeout=` nativo do `regex` quando disponível.
    """
    if _HAS_REGEX and isinstance(rx, _regex_engine.Pattern):
        return rx.search(text, timeout=timeout) is not None
    return bool(_rodar_com_timeout(lambda: rx.search(text) is not None, timeout))


# M-19 (atomicidade): serializa as seções read-modify-write do índice e as
# gravações em disco. build/update e _save_index compartilham o MESMO lock para
# que duas escritas concorrentes não se intercalem nem corrompam os JSONs.
_INDEX_LOCK = threading.RLock()


# ---------------------------------------------------------------------
# Localização dos artefatos
# ---------------------------------------------------------------------

from backend.config import APP_ROOT as _APP_ROOT, SDD_BASE as _CFG_SDD_BASE, WORKSPACE_BASE as _CFG_WORKSPACE_BASE

_PROJECT_ROOT = _APP_ROOT  # raiz da instalação (pai da v1)
_DEFAULT_SDD_BASE = _CFG_SDD_BASE
_DEFAULT_INDEX_DIR = _CFG_WORKSPACE_BASE / ".trigram_index"

_BLUEPRINT_GLOB = "Blueprint_Reversa_*.md"
# search#15: rascunho parqueado pelo orquestrador (a versão MENOS completa, guardada
# para merge manual quando o Blueprint existente é preservado). Casa o glob acima, mas
# não é documento: indexado, virava um 2º doc do repo (hits duplicados e termos só do
# rascunho rejeitado apareciam como do repo).
_SUFIXO_RASCUNHO = ".candidate.md"
_TRIGRAM_RE = re.compile(r"[a-z0-9]+")
_MAX_FILE_BYTES = 2_000_000  # 2 MB por blueprint (suficiente)
# Formato do índice gravado em `meta.json` (search#5). 2 = caminhos relativos +
# `abs_path` (etapa 1) e fonte por pasta/nome exato ou 'local' (etapa 3); 3 = sem os
# rascunhos `.candidate.md` (etapa 4, search#15). Índice sem `meta.json` ou de versão
# menor foi gravado por código antigo e é reconstruído.
_VERSAO_INDICE = 3

# Literais do padrão (pré-filtro) vêm da ÁRVORE do parser de regex da stdlib, não
# de uma varredura textual — ver _literals_of_regex.
try:  # Python 3.11+
    from re import _constants as _sre_c, _parser as _sre_parser
except ImportError:  # pragma: no cover - Python < 3.11
    import sre_constants as _sre_c  # type: ignore
    import sre_parse as _sre_parser  # type: ignore

_ALNUM_ASCII = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")
_REPETICOES = tuple(
    op for op in (getattr(_sre_c, n, None) for n in ("MAX_REPEAT", "MIN_REPEAT", "POSSESSIVE_REPEAT"))
    if op is not None
)
_ATOMIC_GROUP = getattr(_sre_c, "ATOMIC_GROUP", None)
# Trechos em que o motor primário (`regex`) e o parser do `re` discordam sobre o
# que é texto literal. Com eles não extraímos literais (full scan, lado seguro):
# `{` (no `regex`, `(...){e<=1}` é busca aproximada), `[:` (classe POSIX dentro de
# set: `[a[:digit:]]`) e o que o `re` sinaliza como set aninhado/operação de sets.
_TRECHOS_SEM_LITERAIS = ("{", "[:", "[[", "--", "&&", "~~", "||")


@dataclass
class SearchHit:
    repo_name: str
    fonte: str  # 'github' | 'huggingface' | 'local' | 'unknown'
    arquivo: str  # nome do arquivo (Blueprint_Reversa_<repo>.md)
    linha: int
    trecho: str  # snippet com contexto

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class IndexStats:
    total_docs: int
    total_trigrams: int
    index_size_bytes: int
    docs_size_bytes: int
    last_rebuild_iso: str | None
    sdd_base: str
    index_dir: str
    # search#5: docs do índice cujo Blueprint não existe mais (a busca os pula).
    docs_ausentes: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------

def _trigrams_of(text: str) -> set[str]:
    """Devolve o conjunto de trigramas (3 chars) extraídos do texto.

    Quebra em tokens alfanuméricos minúsculos primeiro; depois desliza uma
    janela de tamanho 3 sobre cada token. Isso evita trigramas inúteis com
    espaços/pontuação misturados.
    """
    text_lower = text.lower()
    out: set[str] = set()
    for tok in _TRIGRAM_RE.findall(text_lower):
        if len(tok) < 3:
            continue
        for i in range(len(tok) - 2):
            tg = tok[i : i + 3]
            out.add(tg)
    return out


class _PadraoSemLiterais(Exception):
    """Construção que invalida a extração de literais (ex.: IGNORECASE num grupo)."""


def _fechar_literal(saida: list[str], run: list[str]) -> None:
    if len(run) >= 3:
        saida.append("".join(run))
    run.clear()


def _coletar_literais(itens, saida: list[str], run: list[str] | None = None) -> None:
    """Acumula runs de nós LITERAL alfanuméricos ASCII consecutivos (3+ → literal).

    Grupos simples não consomem texto, então o run atravessa o grupo (`(JW)T` →
    `JWT`). Qualquer outro nó (classe, `.`, âncora `\\b`, `\\s`, backref,
    lookaround) e qualquer caractere fora de `[A-Za-z0-9]` (inclusive `_`) quebram
    o run. Alternativas e corpos de repetição são percorridos com run próprio;
    lookarounds e condicionais não geram literais.
    """
    proprio = run is None
    if run is None:
        run = []
    for op, av in itens:
        if op is _sre_c.LITERAL:
            ch = chr(av)
            if ch in _ALNUM_ASCII:
                run.append(ch)
            else:
                _fechar_literal(saida, run)
            continue
        if op is _sre_c.SUBPATTERN:
            _grupo, add_flags, _del_flags, sub = av
            if add_flags & re.IGNORECASE:
                raise _PadraoSemLiterais
            _coletar_literais(sub, saida, run)
            continue
        _fechar_literal(saida, run)
        if op is _sre_c.BRANCH:
            for alternativa in av[1]:
                _coletar_literais(alternativa, saida)
        elif op in _REPETICOES:
            _coletar_literais(av[2], saida)
        elif _ATOMIC_GROUP is not None and op is _ATOMIC_GROUP:
            _coletar_literais(av, saida)
    if proprio:
        _fechar_literal(saida, run)


def _literals_of_regex(pattern: str) -> list[str]:
    """Extrai os literais alfanuméricos (3+ chars) que o padrão casa LITERALMENTE.

    Os literais vêm da ÁRVORE do parser de regex (nós LITERAL consecutivos), não
    de uma varredura textual do padrão. O índice só guarda trigramas de tokens
    `[a-z0-9]+`, então um literal só serve ao pré-filtro se for feito desses
    caracteres e aparecer contíguo no texto casado. Por isso:
      * escapes não grudam no literal: `\\bJWT\\b` → `JWT` (não `bJWT`),
        `\\sFastAPI` → `FastAPI`, `\\x41PI` → `API`;
      * `_` e pontuação quebram o literal: `API_KEY` → `API`, `KEY` (um trigrama
        com `_` nunca existe no índice e zerava os candidatos);
      * conteúdo de classe não vira literal: `[TtJj]WT` → nada.

    Literais de alternativas/repetições também são listados (cada um isolado);
    quem decide se são OBRIGATÓRIOS é o `search_index` (full scan com `|?*+{}`).
    Devolve [] — full scan, o lado seguro — quando o padrão não parseia, liga
    IGNORECASE (o casamento sem caixa do Unicode aceita `ſ`/`ı`/`İ` como `s`/`i`,
    e o índice não normaliza esses caracteres) ou tem trecho que o motor `regex`
    lê diferente do `re` (_TRECHOS_SEM_LITERAIS).
    """
    if not pattern or any(t in pattern for t in _TRECHOS_SEM_LITERAIS):
        return []
    try:
        arvore = _sre_parser.parse(pattern)
        if arvore.state.flags & re.IGNORECASE:
            return []
        literais: list[str] = []
        _coletar_literais(arvore, literais)
        return literais
    except Exception:  # regex inválida, IGNORECASE num grupo, recursão... → full scan
        return []


# search#16: pré-filtro também para padrões com alternância/quantificador. Antes
# qualquer `|?*+{}` no padrão levava ao full scan (todo Blueprint lido e varrido:
# 'zzz|qqq' ~0,8 s em 376 docs). Agora os literais OBRIGATÓRIOS saem da árvore do
# parser em forma normal disjuntiva (FND): lista de alternativas, cada uma um conjunto
# de literais que o documento precisa conter TODOS — o documento é candidato se
# atende a ALGUMA alternativa. Na dúvida, menos exigência (mais candidatos): nunca
# falso-negativo.
_MAX_ALTERNATIVAS = 32
# Quantificador padrão (`{2}`, `{2,}`, `{2,5}`, `{,5}`): igual no `re` e no `regex`. Qualquer
# outra `{` (busca aproximada `{e<=1}` do `regex`, `\p{L}`...) desliga o pré-filtro.
_QUANTIFICADOR_PADRAO = re.compile(r"\{\d+(?:,\d*)?\}|\{,\d+\}")


def _fnd_e(a: list[frozenset], b: list[frozenset]) -> list[frozenset]:
    """AND de duas FNDs. Grande demais → fica só `a` (exige menos: lado seguro)."""
    produto = [x | y for x in a for y in b]
    return produto if len(produto) <= _MAX_ALTERNATIVAS else a


def _fnd_ou(alternativas: list[list[frozenset]]) -> list[frozenset]:
    """OR de FNDs. Se alguma alternativa não exige literal, o OR também não exige."""
    uniao = [x for alt in alternativas for x in alt]
    if not uniao or any(not x for x in uniao) or len(uniao) > _MAX_ALTERNATIVAS:
        return [frozenset()]
    return uniao


class _Requisitos:
    """Percorre uma sequência da árvore do parser acumulando a FND e o run corrente de
    caracteres LITERAL alfanuméricos ASCII (3+ viram literal, como em _coletar_literais)."""

    def __init__(self) -> None:
        self.fnd: list[frozenset] = [frozenset()]
        self.run: list[str] = []

    def fechar(self) -> None:
        if len(self.run) >= 3:
            self.fnd = _fnd_e(self.fnd, [frozenset({"".join(self.run)})])
        self.run.clear()

    def sequencia(self, itens) -> None:
        for op, av in itens:
            if op is _sre_c.LITERAL:
                if chr(av) in _ALNUM_ASCII:
                    self.run.append(chr(av))
                else:
                    self.fechar()
            elif op is _sre_c.SUBPATTERN:
                _grupo, add_flags, _del_flags, sub = av
                if add_flags & re.IGNORECASE:
                    raise _PadraoSemLiterais
                self.sequencia(sub)  # grupo não consome texto: o run o atravessa
            elif op in _REPETICOES:
                minimo, maximo, corpo = av
                corpo = list(corpo)
                if (1 <= minimo <= 64 and len(corpo) == 1 and corpo[0][0] is _sre_c.LITERAL
                        and chr(corpo[0][1]) in _ALNUM_ASCII):
                    # `x{2}yz` → 'xxyz'; `ab{2,4}cd` → 'abb' e 'bcd' (a última
                    # repetição encosta no que vem depois).
                    letra = chr(corpo[0][1])
                    self.run.extend(letra * minimo)
                    if maximo != minimo:
                        self.fechar()
                        self.run.append(letra)
                    continue
                self.fechar()
                if minimo >= 1:
                    self.fnd = _fnd_e(self.fnd, _fnd_de(corpo))
            elif op is _sre_c.BRANCH:
                self.fechar()
                self.fnd = _fnd_e(self.fnd, _fnd_ou([_fnd_de(alt) for alt in av[1]]))
            elif _ATOMIC_GROUP is not None and op is _ATOMIC_GROUP:
                self.fechar()
                self.fnd = _fnd_e(self.fnd, _fnd_de(av))
            else:
                # classe, `.`, âncora, lookaround, backref, condicional: não exige literal
                self.fechar()


def _fnd_de(itens) -> list[frozenset]:
    req = _Requisitos()
    req.sequencia(itens)
    req.fechar()
    return req.fnd


def _requisitos_de_literais(pattern: str) -> list[frozenset] | None:
    """Literais que TODO match do padrão contém, em FND (search#16), ou None = full scan.

    `JWT|jsonwebtoken` → [{JWT}, {jsonwebtoken}]; `(?:foo|bar)baz` → [{foo, baz},
    {bar, baz}]; `colou?r` → [{colo}]; `x{2}yz` → [{xxyz}]. None quando alguma
    alternativa não exige literal de 3+ chars (`abc|.*`, `\\d\\d`), o padrão não parseia,
    liga IGNORECASE ou tem trecho que o motor `regex` lê diferente do `re` — os mesmos
    critérios de _literals_of_regex, com `{` aceita só como quantificador padrão.
    """
    if not pattern:
        return None
    sem_quantificador = _QUANTIFICADOR_PADRAO.sub("", pattern)
    if any(t in sem_quantificador for t in _TRECHOS_SEM_LITERAIS):
        return None
    try:
        arvore = _sre_parser.parse(pattern)
        if arvore.state.flags & re.IGNORECASE:
            return None
        fnd = _fnd_de(arvore)
    except Exception:  # regex inválida, IGNORECASE num grupo, recursão... → full scan
        return None
    if not fnd or any(not alternativa for alternativa in fnd):
        return None
    return fnd


def _docs_com_literal(trigrams: dict[str, list[str]], literal: str) -> set[str]:
    """Documentos que têm TODOS os trigramas do literal (o índice guarda minúsculas)."""
    ids: set[str] | None = None
    for i in range(len(literal) - 2):
        do_tg = set(trigrams.get(literal[i:i + 3].lower(), ()))
        ids = do_tg if ids is None else (ids & do_tg)
        if not ids:
            return set()
    return ids or set()


def _blueprints_da_pasta(repo_dir: Path) -> list[Path]:
    """Blueprints de uma pasta de artefatos, SEM os rascunhos `.candidate.md` (search#15)."""
    return sorted(bp for bp in repo_dir.glob(_BLUEPRINT_GLOB) if not bp.name.endswith(_SUFIXO_RASCUNHO))


def _doc_id(blueprint_path: Path) -> str:
    """Doc ID estável: nome do arquivo sem extensão."""
    return blueprint_path.stem  # ex: Blueprint_Reversa_aider-desk


def _read_blueprint(path: Path) -> str:
    try:
        if path.stat().st_size > _MAX_FILE_BYTES:
            return path.read_text(encoding="utf-8", errors="ignore")[:_MAX_FILE_BYTES]
        return path.read_text(encoding="utf-8", errors="ignore")
    except Exception as e:
        logger.warning(f"Falha ao ler {path}: {e}")
        return ""


def _fonte_por_repo(repo_name: str) -> str:
    """Fonte (RepositorioAnalisado.fonte) do repo dono da pasta `repo_name`.

    Dono = linha cuja pasta de artefatos da Reversa (`reversa_artifacts_dir`) é esta
    ou, sem ela, a de nome EXATO (sem caixa). Antes `nome.contains()` pegava a 1ª
    linha cujo nome CONTINHA o da pasta: o programa local 'Claude' virava 'github'
    por causa de 'bcherny-claude'. Sem linha no banco é programa LOCAL (a análise
    local não grava linha): 'local' — antes 'unknown', que nenhum filtro da aba Busca
    aceita (search#10). 'unknown' só se a consulta ao banco falhar.
    """
    try:
        from sqlalchemy import func, or_
        from backend.database import SessionLocal, RepositorioAnalisado
        pasta = RepositorioAnalisado.reversa_artifacts_dir
        db = SessionLocal()
        try:
            # 1) a linha dona da pasta de artefatos (`...\<repo_name>`, sem caixa);
            # `autoescape` trata `_`/`%` do nome como literais no LIKE.
            row = (db.query(RepositorioAnalisado)
                   .filter(or_(pasta.endswith("/" + repo_name, autoescape=True),
                               pasta.endswith("\\" + repo_name, autoescape=True)))
                   .first())
            if row is None:
                # 2) nome exato, sem caixa — e sem pasta própria (a de um homônimo
                # `<repo>__<dono>` é outra).
                row = (db.query(RepositorioAnalisado)
                       .filter(func.lower(RepositorioAnalisado.nome) == (repo_name or "").strip().lower(),
                               or_(pasta.is_(None), pasta == ""))
                       .first())
        finally:
            db.close()
    except Exception as e:
        logger.debug(f"_fonte_por_repo({repo_name}) falhou: {e}")
        return "unknown"
    if row is None:
        return "local"
    return row.fonte or "unknown"


def _fonte_pelo_manifest(pasta: Path) -> str | None:
    """Fonte registrada no `manifest.json` da pasta de artefatos (search#10).

    Desde a etapa 2 o manifest guarda `source.source_url`: a URL (github/Hugging
    Face) ou o CAMINHO local analisado — o dono da pasta, inclusive para Reversa por
    URL sem linha no banco. None quando o manifest não traz essa informação.
    """
    try:
        dados = json.loads((pasta / "manifest.json").read_text(encoding="utf-8"))
        origem = str(((dados or {}).get("source") or {}).get("source_url") or "").strip()
    except Exception:
        return None
    if not origem:
        return None
    remota = origem.lower().startswith("git@") or (
        re.match(r"(?i)[a-z][a-z0-9+.-]*://", origem) and not origem.lower().startswith("file://"))
    if not remota:
        return "local"
    return "huggingface" if "huggingface.co" in origem.lower() else "github"


def fonte_de_blueprint_sem_repo(nome_pasta: str) -> str:
    """Fonte de um Blueprint SEM linha no banco (search#10): a do manifest da pasta
    (Reversa por URL sem scan) ou, sem ela, 'local' (programa local)."""
    sdd_base_p, _ = _resolve_dirs(None, None)
    return _fonte_pelo_manifest(sdd_base_p / nome_pasta) or "local"


def _resolve_dirs(sdd_base: Path | None, index_dir: Path | None) -> tuple[Path, Path]:
    return (
        Path(sdd_base) if sdd_base else _DEFAULT_SDD_BASE,
        Path(index_dir) if index_dir else _DEFAULT_INDEX_DIR,
    )


def _caminho_para_indice(bp: Path, sdd_base: Path) -> str:
    """Caminho do Blueprint como gravado no docs.json: RELATIVO ao sdd_base.

    Relativo sobrevive à instalação ser movida de pasta (antes o índice guardava
    caminhos absolutos e, após mover o projeto, a busca lia a cópia antiga ou
    descartava os docs em silêncio). Fora do sdd_base → absoluto (fallback).
    """
    try:
        return bp.resolve().relative_to(sdd_base.resolve()).as_posix()
    except ValueError:
        return str(bp)


def _resolver_caminho_doc(meta: dict, sdd_base: Path) -> Path:
    """Localiza o arquivo de um doc do índice.

    Aceita o formato novo (relativo ao sdd_base) e o legado (absoluto). Se o
    absoluto legado não existir mais (instalação movida), tenta
    `<sdd_base>/<repo_name>/<arquivo>` antes de desistir.
    """
    candidatos = _candidatos_do_doc(meta, sdd_base)
    for c in candidatos:
        if c.exists():
            return c
    return candidatos[0]


def _candidatos_do_doc(meta: dict, sdd_base: Path) -> list[Path]:
    """Onde o arquivo de um doc do índice pode estar, em ordem de preferência."""
    p = Path(meta.get("path", ""))
    candidatos: list[Path] = []
    if not p.is_absolute():
        candidatos.append(sdd_base / p)
    else:
        candidatos.append(p)
    # `abs_path`: onde o doc estava ao ser indexado — cobre índices montados com
    # um sdd_base próprio (ex.: tmp de teste) consultados sem passar o sdd_base.
    if meta.get("abs_path"):
        candidatos.append(Path(meta["abs_path"]))
    repo = meta.get("repo_name")
    if repo:
        candidatos.append(sdd_base / repo / p.name)
    return candidatos


# ---------------------------------------------------------------------
# Persistência
# ---------------------------------------------------------------------

def _load_index(index_dir: Path) -> tuple[dict[str, list[str]], dict[str, dict]]:
    """Lê (trigrams_index, docs_meta) do disco. Retorna dicts vazios se não existir."""
    idx_path = index_dir / "index.json"
    docs_path = index_dir / "docs.json"
    trigrams: dict[str, list[str]] = {}
    docs: dict[str, dict] = {}
    if idx_path.exists():
        try:
            trigrams = json.loads(idx_path.read_text(encoding="utf-8"))
        except Exception as e:
            logger.warning(f"Falha ao ler index.json: {e}")
    if docs_path.exists():
        try:
            docs = json.loads(docs_path.read_text(encoding="utf-8"))
        except Exception as e:
            logger.warning(f"Falha ao ler docs.json: {e}")
    return trigrams, docs


# search#16: índice já parseado, para as BUSCAS (o index.json de 376 docs tem ~20 MB e o
# json.loads custava 80-120 ms por requisição). Uma entrada só (o índice em uso); a
# assinatura (mtime, tamanho, inode) de index.json e docs.json a invalida — toda gravação
# é atômica (os.replace), então um índice regravado sempre muda a assinatura. Somente
# leitura: build/update (read-modify-write) usam _load_index direto.
_cache_busca: tuple = (None, None, {}, {})


def _assinatura_do_indice(index_dir: Path) -> tuple | None:
    try:
        a, b = (index_dir / "index.json").stat(), (index_dir / "docs.json").stat()
    except OSError:
        return None
    return (a.st_mtime_ns, a.st_size, a.st_ino, b.st_mtime_ns, b.st_size, b.st_ino)


def _load_index_para_busca(index_dir: Path) -> tuple[dict[str, list[str]], dict[str, dict]]:
    """Como _load_index, reaproveitando o índice parseado enquanto os arquivos não mudam."""
    global _cache_busca
    chave = str(index_dir)
    assinatura = _assinatura_do_indice(index_dir)
    if assinatura is not None and _cache_busca[:2] == (chave, assinatura):
        return _cache_busca[2], _cache_busca[3]
    trigrams, docs = _load_index(index_dir)
    # Só guarda se nada mudou durante a leitura (senão, a próxima busca relê).
    if assinatura is not None and assinatura == _assinatura_do_indice(index_dir):
        _cache_busca = (chave, assinatura, trigrams, docs)
    return trigrams, docs


def _save_index(index_dir: Path, trigrams: dict[str, list[str]], docs: dict[str, dict]) -> None:
    """Grava index.json e docs.json de forma ATÔMICA (M-19).

    Reusa `radar_integrator._escrita_atomica` (tempfile.mkstemp no mesmo
    diretório + os.replace) para que um crash no meio da escrita NUNCA deixe um
    JSON truncado/corrompido — o arquivo antigo permanece íntegro até o replace.
    Sob `_INDEX_LOCK` para serializar com as seções read-modify-write.
    """
    from backend.radar_integrator import _escrita_atomica

    with _INDEX_LOCK:
        index_dir.mkdir(parents=True, exist_ok=True)
        _escrita_atomica(
            str(index_dir / "index.json"),
            json.dumps(trigrams, ensure_ascii=False),
        )
        _escrita_atomica(
            str(index_dir / "docs.json"),
            json.dumps(docs, ensure_ascii=False, indent=2),
        )
        # Por último: só marca o formato atual depois que os dados foram gravados.
        _escrita_atomica(str(index_dir / "meta.json"), json.dumps({"versao": _VERSAO_INDICE}))


def _versao_do_indice(index_dir: Path) -> int:
    """Versão do formato gravada em `meta.json` (0 = ausente/ilegível: código antigo)."""
    try:
        return int(json.loads((index_dir / "meta.json").read_text(encoding="utf-8")).get("versao") or 0)
    except Exception:
        return 0


def _docs_ausentes(docs: dict[str, dict], sdd_base: Path) -> int:
    """Quantos docs do índice apontam para um Blueprint que não existe mais.

    Roda a cada busca no índice padrão (search#5): um `os.path.exists` por candidato,
    parando no 1º que existe (search#16 — antes eram dois `stat` por doc).
    """
    return sum(1 for meta in docs.values()
               if not any(os.path.exists(c) for c in _candidatos_do_doc(meta, sdd_base)))


def _motivo_para_reconstruir(docs: dict[str, dict], sdd_base: Path, index_dir: Path) -> str | None:
    """Por que o índice precisa ser reconstruído (search#5), ou None se está em dia."""
    if not docs:
        tem_blueprint = sdd_base.is_dir() and any(
            not bp.name.endswith(_SUFIXO_RASCUNHO) for bp in sdd_base.glob(f"*/{_BLUEPRINT_GLOB}"))
        return "índice ausente ou vazio" if tem_blueprint else None
    if _versao_do_indice(index_dir) < _VERSAO_INDICE:
        return "formato antigo"
    ausentes = _docs_ausentes(docs, sdd_base)
    if ausentes:
        return f"{ausentes} Blueprint(s) indexado(s) não existe(m) mais"
    return None


def _eh_indice_padrao(index_dir: str | Path | None) -> bool:
    if index_dir is None:
        return True
    try:
        return Path(index_dir).resolve() == Path(_DEFAULT_INDEX_DIR).resolve()
    except OSError:
        return False


def _carregar_para_busca(index_dir: str | Path | None) -> tuple[Path, dict[str, list[str]], dict[str, dict]]:
    """(sdd_base, trigramas, docs) para uma busca, reparando o índice PADRÃO.

    search#5: o índice padrão (o da aba Busca e do /cross_repo) é reconstruído na hora
    quando está ausente/vazio havendo Blueprints, foi gravado por código antigo ou
    aponta para Blueprints que não existem mais (apagados, renomeados, movidos) —
    antes esses documentos sumiam da busca em silêncio até alguém clicar em
    "Reconstruir". Um índice de OUTRO diretório (sdd_base próprio) não é tocado.
    """
    sdd_base_p, index_dir_p = _resolve_dirs(None, index_dir)
    trigrams, docs = _load_index_para_busca(index_dir_p)
    if _eh_indice_padrao(index_dir) and _motivo_para_reconstruir(docs, sdd_base_p, index_dir_p):
        with _INDEX_LOCK:  # re-checa sob o lock: outra busca pode ter reconstruído
            trigrams, docs = _load_index_para_busca(index_dir_p)
            motivo = _motivo_para_reconstruir(docs, sdd_base_p, index_dir_p)
            if motivo:
                logger.warning("Índice de busca desatualizado (%s): reconstruindo.", motivo)
                try:
                    build_trigram_index(sdd_base_p, index_dir_p)
                    trigrams, docs = _load_index_para_busca(index_dir_p)
                except Exception as e:  # nosec B110 - segue com o índice que houver
                    logger.warning("Falha ao reconstruir o índice de busca: %s", e)
    return sdd_base_p, trigrams, docs


# ---------------------------------------------------------------------
# Build / Update
# ---------------------------------------------------------------------

def build_trigram_index(
    sdd_base: str | Path | None = None,
    index_dir: str | Path | None = None,
) -> IndexStats:
    """Reconstrói o índice trigram a partir de todos os Blueprint_Reversa_*.md.

    Persiste em `index_dir` (default: `_workspaces/.trigram_index/`).
    Retorna estatísticas do índice.
    """
    sdd_base_p, index_dir_p = _resolve_dirs(sdd_base, index_dir)
    if not sdd_base_p.exists():
        logger.warning(f"sdd_base não existe: {sdd_base_p}")
        index_dir_p.mkdir(parents=True, exist_ok=True)
        _save_index(index_dir_p, {}, {})
        return IndexStats(
            total_docs=0, total_trigrams=0, index_size_bytes=0, docs_size_bytes=0,
            last_rebuild_iso=datetime.datetime.now(datetime.timezone.utc).isoformat(),
            sdd_base=str(sdd_base_p), index_dir=str(index_dir_p),
        )

    # M-19: build inteiro (varredura → construção → gravação) sob o lock para
    # não intercalar com um update_index_for_repo concorrente.
    with _INDEX_LOCK:
        trigrams_set: dict[str, set[str]] = {}
        docs_meta: dict[str, dict] = {}

        for repo_dir in sorted(sdd_base_p.iterdir()):
            if not repo_dir.is_dir():
                continue
            fonte = None
            for bp in _blueprints_da_pasta(repo_dir):
                text = _read_blueprint(bp)
                if not text:
                    continue
                doc_id = _doc_id(bp)
                tgs = _trigrams_of(text)
                for tg in tgs:
                    trigrams_set.setdefault(tg, set()).add(doc_id)
                if fonte is None:  # uma vez por pasta (manifest > banco > 'local')
                    fonte = _fonte_pelo_manifest(repo_dir) or _fonte_por_repo(repo_dir.name)
                docs_meta[doc_id] = {
                    "path": _caminho_para_indice(bp, sdd_base_p),
                    "abs_path": str(bp),
                    "repo_name": repo_dir.name,
                    "fonte": fonte,
                    "size": bp.stat().st_size,
                    "indexed_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                }

        trigrams = {tg: sorted(ids) for tg, ids in trigrams_set.items()}
        _save_index(index_dir_p, trigrams, docs_meta)

    return IndexStats(
        total_docs=len(docs_meta),
        total_trigrams=len(trigrams),
        index_size_bytes=(index_dir_p / "index.json").stat().st_size if (index_dir_p / "index.json").exists() else 0,
        docs_size_bytes=(index_dir_p / "docs.json").stat().st_size if (index_dir_p / "docs.json").exists() else 0,
        last_rebuild_iso=datetime.datetime.now(datetime.timezone.utc).isoformat(),
        sdd_base=str(sdd_base_p),
        index_dir=str(index_dir_p),
    )


def update_index_for_repo(
    repo_name: str,
    sdd_base: str | Path | None = None,
    index_dir: str | Path | None = None,
) -> int:
    """Re-indexa apenas o Blueprint de um repositório específico.

    Estratégia:
    1. Remove o doc_id antigo de todos os trigramas do índice.
    2. Lê o Blueprint atual do repo.
    3. Adiciona o doc_id aos trigramas extraídos.

    Retorna o número de trigramas adicionados/atualizados. Retorna 0 se
    o Blueprint não existir.
    """
    sdd_base_p, index_dir_p = _resolve_dirs(sdd_base, index_dir)

    # M-19: load → modify → save sob o lock. Sem isso, dois updates concorrentes
    # (ou um update vs build) leem o mesmo estado e o último a gravar sobrescreve
    # as mudanças do outro (lost update) — ou pior, intercalam JSON corrompido.
    with _INDEX_LOCK:
        trigrams, docs = _load_index(index_dir_p)

        repo_dir = sdd_base_p / repo_name
        blueprints = _blueprints_da_pasta(repo_dir) if repo_dir.exists() else []

        # search#5: índice AUSENTE (ou gravado por código antigo) → reconstrução
        # COMPLETA. Antes nascia um índice só com este repo e todos os outros
        # Blueprints sumiam da busca até alguém clicar em "Reconstruir".
        if not docs or _versao_do_indice(index_dir_p) < _VERSAO_INDICE:
            build_trigram_index(sdd_base_p, index_dir_p)
            return sum(len(_trigrams_of(t)) for t in map(_read_blueprint, blueprints) if t)

        # search#5: entradas de OUTROS repos cujo Blueprint não existe mais (pasta
        # renomeada/apagada — o rename de identidade só reindexa o nome NOVO) saem.
        for old_id, meta in list(docs.items()):
            if meta.get("repo_name") != repo_name and not _resolver_caminho_doc(meta, sdd_base_p).exists():
                _remove_doc_from_index(trigrams, old_id)
                docs.pop(old_id, None)

        if not blueprints:
            # Repo sem Blueprint — remove qualquer entrada antiga.
            for old_id in list(docs.keys()):
                if docs[old_id].get("repo_name") == repo_name:
                    _remove_doc_from_index(trigrams, old_id)
                    docs.pop(old_id, None)
            _save_index(index_dir_p, trigrams, docs)
            return 0

        # Limpa entradas antigas do repo
        for old_id in list(docs.keys()):
            if docs[old_id].get("repo_name") == repo_name:
                _remove_doc_from_index(trigrams, old_id)
                docs.pop(old_id, None)

        fonte = _fonte_pelo_manifest(repo_dir) or _fonte_por_repo(repo_name)
        total_tgs = 0
        for bp in blueprints:
            text = _read_blueprint(bp)
            if not text:
                continue
            doc_id = _doc_id(bp)
            tgs = _trigrams_of(text)
            total_tgs += len(tgs)
            for tg in tgs:
                lst = trigrams.setdefault(tg, [])
                if doc_id not in lst:
                    lst.append(doc_id)
            docs[doc_id] = {
                "path": _caminho_para_indice(bp, sdd_base_p),
                "abs_path": str(bp),
                "repo_name": repo_name,
                "fonte": fonte,
                "size": bp.stat().st_size,
                "indexed_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            }

        _save_index(index_dir_p, trigrams, docs)
        return total_tgs


def _remove_doc_from_index(trigrams: dict[str, list[str]], doc_id: str) -> None:
    """Remove o doc_id de todas as listas de trigramas. Apaga trigramas que ficaram vazios."""
    vazios = []
    for tg, lst in trigrams.items():
        if doc_id in lst:
            lst.remove(doc_id)
            if not lst:
                vazios.append(tg)
    for tg in vazios:
        trigrams.pop(tg, None)


# ---------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------

def _filtrar_por_fonte(candidates: set[str], docs: dict[str, dict],
                       fontes: list[str] | None) -> set[str]:
    if not fontes:
        return candidates
    fontes_norm = {f.strip().lower() for f in fontes}
    return {cid for cid in candidates if docs.get(cid, {}).get("fonte", "").lower() in fontes_norm}


def _trecho_em_volta(linha: str, alvo: str, largura: int = 200) -> str:
    """A linha (até `largura` chars); se for maior, a janela em volta do `alvo`.

    Blueprints têm parágrafos inteiros numa linha: cortar só o começo escondia o
    termo que casou. Mesma janela do `_snippet` do banco (60 chars antes).
    """
    linha = linha.strip()
    if len(linha) <= largura:
        return linha
    pos = linha.lower().find(alvo) if alvo else -1
    if pos <= 60:
        return linha[:largura] + "…"
    ini = pos - 60
    return "…" + linha[ini:ini + largura] + ("…" if ini + largura < len(linha) else "")


def _buscar_texto(consulta: str, max_results: int | None, fontes: list[str] | None,
                  index_dir: str | Path | None) -> list[SearchHit]:
    """Busca em TEXTO SIMPLES (search#7): sem caixa, por termo, um hit por documento.

    O documento casa se contém TODOS os termos da consulta, em qualquer posição e
    sem distinção de maiúsculas — a mesma regra do lado do banco
    (repo_search._score_texto). O trecho é a 1ª linha com a consulta inteira ou,
    sem ela, a 1ª linha com mais termos.
    """
    termos = consulta.lower().split()
    if not termos:
        return []
    sdd_base_p, trigrams, docs = _carregar_para_busca(index_dir)
    if not docs:
        return []

    # Pré-filtro sem falso-negativo: o índice guarda os trigramas dos tokens
    # [a-z0-9]+ do texto em minúsculas, e um doc que contém o termo contém todos os
    # trigramas dele — interseção sobre os trigramas de TODOS os termos (AND).
    candidates = set(docs)
    for termo in termos:
        for tg in _trigrams_of(termo):
            candidates &= set(trigrams.get(tg, ()))
    # Blueprint indexado truncado (> _MAX_FILE_BYTES): a cauda não tem trigramas.
    candidates |= {cid for cid, meta in docs.items() if (meta.get("size") or 0) > _MAX_FILE_BYTES}
    candidates = _filtrar_por_fonte(candidates, docs, fontes)

    frase = " ".join(termos)
    hits: list[SearchHit] = []
    for cid in sorted(candidates):
        meta = docs.get(cid)
        if not meta:
            continue
        path = _resolver_caminho_doc(meta, sdd_base_p)
        if not path.exists():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue  # nosec B112 - arquivo ilegível, pula para o próximo doc
        baixo = text.lower()  # lower() nunca muda as quebras de linha
        if not all(t in baixo for t in termos):
            continue
        pos = baixo.find(frase)
        linhas_baixo = baixo.split("\n")
        if pos >= 0:
            idx_linha = baixo.count("\n", 0, pos)
        else:
            idx_linha = max(range(len(linhas_baixo)),
                            key=lambda i: (sum(t in linhas_baixo[i] for t in termos), -i))
        alvo = frase if frase in linhas_baixo[idx_linha] else next(
            (t for t in termos if t in linhas_baixo[idx_linha]), "")
        hits.append(SearchHit(
            repo_name=meta.get("repo_name", "?"),
            fonte=meta.get("fonte", "unknown"),
            arquivo=Path(meta["path"]).name,
            linha=idx_linha + 1,
            trecho=_trecho_em_volta(text.split("\n")[idx_linha], alvo),
        ))
        if max_results is not None and len(hits) >= max_results:
            break
    return hits


def search_index(
    pattern: str,
    max_results: int | None = 50,
    fontes: list[str] | None = None,
    index_dir: str | Path | None = None,
    *,
    texto: bool = False,
    um_por_doc: bool = False,
    prazo: float | None = None,
) -> list[SearchHit]:
    """Executa busca regex no índice trigram.

    Args:
        pattern: regex Python válida (ex: `JWT|jsonwebtoken`)
        max_results: máximo de hits retornados (None = sem teto)
        fontes: filtro opcional `['github', 'huggingface', 'local']`. None = todas.
        index_dir: diretório do índice (default automático)
        texto: `pattern` é TEXTO SIMPLES, não regex (modo padrão da aba Busca):
            casa sem distinção de maiúsculas e por TERMO — o documento precisa
            conter todos os termos — e rende um hit por documento (search#7).
        um_por_doc: só o 1º match de cada documento; `max_results` passa a contar
            DOCUMENTOS (search#9). Sem ele, um hit por ocorrência (cross_repo).
        prazo: prazo (relógio monotônico) da busca inteira, para dividi-lo com
            outras etapas da mesma requisição; None = REGEX_PRAZO_TOTAL_S a partir
            de agora (search#4).

    Retorna lista de `SearchHit` (repo, fonte, arquivo, linha, trecho).
    Levanta `re.error` se o pattern for inválido e `PatternTooLongError`
    (subclasse de ValueError) se o pattern exceder MAX_PATTERN_LEN (M-5).
    Levanta `PatternTimeoutError` (subclasse de ValueError) se a regex estourar
    REGEX_TIMEOUT_S num documento ou o prazo da busca acabar (M-5, search#4).
    """
    if texto:
        # Sem regex do cliente → sem risco de ReDoS: o cap de tamanho não se aplica.
        return _buscar_texto(pattern, max_results, fontes, index_dir)

    # M-5: barra padrões longos ANTES de compilar/rodar (defesa anti-ReDoS).
    _validar_tamanho_pattern(pattern)

    sdd_base_p, trigrams, docs = _carregar_para_busca(index_dir)

    if not docs:
        return []

    # Compila no motor com timeout nativo (`regex`); cai para `re` se ausente.
    # `regex.error` é subclasse de `re.error`, então um padrão inválido continua
    # sendo capturável por `except re.error` nos chamadores/endpoints.
    try:
        rx, _ = _compile_timeoutable(pattern)
    except re.error:
        raise

    # 1. Seleciona candidatos pelos literais OBRIGATÓRIOS do padrão, em FND (search#16):
    #    o doc precisa conter todos os literais de ALGUMA alternativa (`JWT|jsonwebtoken`
    #    → docs com 'jwt' OU com 'jsonwebtoken'; `colou?r` → docs com 'colo'). Antes
    #    qualquer `|?*+{}` levava ao full scan. Sem literal obrigatório → full scan
    #    (lado seguro, sem falso-negativo).
    requisitos = _requisitos_de_literais(pattern)
    if requisitos is None:
        candidates = set(docs.keys())
    else:
        candidates = set()
        for alternativa in requisitos:
            ids_alt: set[str] | None = None
            for lit in alternativa:
                ids_lit = _docs_com_literal(trigrams, lit)
                ids_alt = ids_lit if ids_alt is None else (ids_alt & ids_lit)
                if not ids_alt:
                    break
            candidates |= ids_alt or set()
        # Blueprint maior que _MAX_FILE_BYTES foi indexado TRUNCADO (_read_blueprint):
        # a cauda dele não tem trigramas no índice, mas a busca lê o arquivo inteiro.
        # Ele entra sempre como candidato (senão um match na cauda sumiria).
        candidates |= {cid for cid, meta in docs.items()
                       if (meta.get("size") or 0) > _MAX_FILE_BYTES}

    # 2. Aplica filtro por fonte
    candidates = _filtrar_por_fonte(candidates, docs, fontes)

    # 3. Roda regex real apenas nos candidatos, em ordem alfabética estável
    if prazo is None:
        prazo = prazo_da_busca_regex()
    hits: list[SearchHit] = []
    for cid in sorted(candidates):
        meta = docs.get(cid)
        if not meta:
            continue
        path = _resolver_caminho_doc(meta, sdd_base_p)
        if not path.exists():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue  # nosec B112 - arquivo com encoding ruim, pula para o proximo doc

        # M-5 / search#4: a regex roda sob o MENOR entre o teto por documento e o
        # que resta do prazo da busca inteira. O 1º estouro aborta a busca toda
        # (PatternTimeoutError → HTTP 400): antes só aquele doc era pulado e um
        # padrão catastrófico custava REGEX_TIMEOUT_S × nº de documentos.
        timeout = _tempo_restante(prazo)
        try:
            if um_por_doc:
                m1 = _primeiro_match_com_timeout(rx, text, timeout=timeout)
                matches = [m1] if m1 is not None else []
            else:
                matches = _finditer_com_timeout(rx, text, timeout=timeout)
        except FutureTimeoutError:
            logger.warning(
                "search_index: regex estourou %.1fs em %s — busca abortada (M-5).",
                timeout, meta.get("repo_name", cid),
            )
            raise PatternTimeoutError(_MSG_REGEX_LENTA) from None

        # search#16: a linha é contada a partir da ocorrência anterior (as ocorrências
        # vêm em ordem) — contar do início do arquivo a cada uma era quadrático.
        linha_num, pos_anterior = 1, 0
        for m in matches:
            line_start = text.rfind("\n", 0, m.start()) + 1
            line_end = text.find("\n", m.end())
            if line_end == -1:
                line_end = len(text)
            linha_num += text.count("\n", pos_anterior, m.start())
            pos_anterior = m.start()
            trecho = text[line_start:line_end].strip()[:200]
            hits.append(SearchHit(
                repo_name=meta.get("repo_name", "?"),
                fonte=meta.get("fonte", "unknown"),
                arquivo=Path(meta["path"]).name,
                linha=linha_num,
                trecho=trecho,
            ))
            if max_results is not None and len(hits) >= max_results:
                return hits

    return hits


# ---------------------------------------------------------------------
# Stats
# ---------------------------------------------------------------------

def get_index_stats(index_dir: str | Path | None = None) -> IndexStats:
    """Devolve estatísticas do índice (para `/api/search/index_stats`).

    `docs_ausentes` (search#5): documentos indexados cujo Blueprint não existe mais —
    antes contados em `total_docs` enquanto a busca os pulava em silêncio.
    """
    sdd_base_p, index_dir_p = _resolve_dirs(None, index_dir)
    trigrams, docs = _load_index(index_dir_p)
    idx_size = (index_dir_p / "index.json").stat().st_size if (index_dir_p / "index.json").exists() else 0
    docs_size = (index_dir_p / "docs.json").stat().st_size if (index_dir_p / "docs.json").exists() else 0
    # last_rebuild: max indexed_at dos docs (proxy razoável)
    last = None
    if docs:
        try:
            last = max(d.get("indexed_at", "") for d in docs.values()) or None
        except Exception:
            last = None
    return IndexStats(
        total_docs=len(docs),
        total_trigrams=len(trigrams),
        index_size_bytes=idx_size,
        docs_size_bytes=docs_size,
        last_rebuild_iso=last,
        sdd_base=str(_DEFAULT_SDD_BASE),
        index_dir=str(index_dir_p),
        docs_ausentes=_docs_ausentes(docs, sdd_base_p),
    )
