"""Sprint 42.B1 — Property-Based Testing.

Cobre módulos com domínio de entrada amplo via Hypothesis. Cada teste
declara INVARIANTES verificadas em ~100 inputs gerados automaticamente.

Módulos cobertos:
- backend.url_patterns: detecção, normalização, construção de link
- backend.file_parser: extração de URLs/skills de texto
- backend.trigram_index: trigramas, literais de regex

Invariantes típicas:
- Idempotência: f(f(x)) == f(x)
- Total: f sempre retorna (sem exceção) para qualquer input do domínio
- Range: f(x) cai num conjunto previsível
- Comutatividade/inclusão: propriedades específicas de busca
"""
from __future__ import annotations

import re

from hypothesis import given, strategies as st, settings, HealthCheck


# ===========================================================
# backend.url_patterns
# ===========================================================

# Domínio: URLs sintéticas de provedores conhecidos
_VALID_DOMAINS = ["github.com", "gitlab.com", "bitbucket.org", "huggingface.co",
                  "git.sr.ht", "codeberg.org", "gitee.com"]

_path_seg = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789-_", min_size=1, max_size=20)


@st.composite
def repo_urls(draw):
    domain = draw(st.sampled_from(_VALID_DOMAINS))
    owner = draw(_path_seg)
    repo = draw(_path_seg)
    return f"https://{domain}/{owner}/{repo}"


@st.composite
def repo_urls_with_suffix(draw):
    base = draw(repo_urls())
    suffix = draw(st.sampled_from(["", "/", ".git", "/tree/main", "/blob/main/x.py", "#frag", "?q=v"]))
    return base + suffix


@given(url=repo_urls())
def test_dado_url_canonica_quando_detect_provider_entao_retorna_provider_conhecido(url):
    """Invariante: toda URL de domínio conhecido produz provider não-None."""
    from backend.url_patterns import detect_provider
    p = detect_provider(url)
    assert p in {"github", "gitlab", "bitbucket", "huggingface",
                 "sourcehut", "codeberg", "gitee"}


@given(url=repo_urls_with_suffix())
def test_dado_url_qualquer_quando_normalize_entao_idempotente(url):
    """Invariante: _normalize_repo_url(f(x)) == f(x) (idempotência)."""
    from backend.url_patterns import _normalize_repo_url
    once = _normalize_repo_url(url)
    twice = _normalize_repo_url(once)
    assert once == twice


@given(url=repo_urls_with_suffix())
def test_dado_url_com_sufixos_quando_normalize_entao_sem_dotgit_nem_trailing(url):
    """Invariante: saída não termina em .git nem em /."""
    from backend.url_patterns import _normalize_repo_url
    norm = _normalize_repo_url(url)
    if norm:
        assert not norm.endswith(".git")
        assert not norm.endswith("/")
        assert "#" not in norm
        assert "?" not in norm


@given(url=repo_urls(), arquivo=_path_seg, linha=st.integers(min_value=1, max_value=100_000))
def test_dado_url_valida_e_arquivo_quando_link_para_entao_retorna_string_nao_vazia(url, arquivo, linha):
    """Invariante: URL conhecida + arquivo + linha sempre produz link."""
    from backend.url_patterns import link_para
    link = link_para(url, arquivo, linha)
    assert isinstance(link, str)
    assert link != ""
    assert arquivo in link
    assert str(linha) in link


@given(url=repo_urls(), arquivo=_path_seg, linha=st.integers(min_value=-1000, max_value=0))
def test_dado_linha_invalida_quando_link_para_entao_sanitiza_para_linha_1(url, arquivo, linha):
    """Invariante: linha ≤ 0 sempre vira 1 na URL final."""
    from backend.url_patterns import link_para
    link = link_para(url, arquivo, linha)
    # Não pode aparecer string de linha negativa ou zero no fragmento final
    # Mas o número 1 deve aparecer
    assert "#" in link
    fragment = link.split("#", 1)[1]
    # Apenas dígitos no fragmento (após L ou lines-)
    nums = re.findall(r"\d+", fragment)
    assert nums and int(nums[-1]) >= 1


@given(arquivo=_path_seg, linha=st.integers(min_value=1, max_value=1000))
def test_dado_url_invalida_quando_link_para_entao_retorna_vazio(arquivo, linha):
    """Invariante: URL com domínio desconhecido sempre retorna ''."""
    from backend.url_patterns import link_para
    assert link_para("https://exemplo-inexistente.test/x/y", arquivo, linha) == ""
    assert link_para("", arquivo, linha) == ""
    assert link_para("https://github.com/o/r", "", linha) == ""


@given(url=repo_urls(), arquivo_com_backslash=st.text(
    alphabet="abc\\/", min_size=1, max_size=20).filter(lambda s: "\\" in s or "/" in s))
def test_dado_path_com_backslash_quando_link_para_entao_converte_para_slash(url, arquivo_com_backslash):
    """Invariante: paths Windows-style ('\\') viram POSIX-style ('/')."""
    from backend.url_patterns import link_para
    link = link_para(url, arquivo_com_backslash, 1)
    # link não pode conter \ — todos devem ter virado /
    assert "\\" not in link


# ===========================================================
# backend.file_parser
# ===========================================================

@given(st.text())
def test_dado_texto_qualquer_quando_find_repo_urls_entao_retorna_lista_unica(texto):
    """Invariante: saída sempre é lista e nunca tem duplicatas."""
    from backend.file_parser import find_repo_urls
    urls = find_repo_urls(texto)
    assert isinstance(urls, list)
    assert len(urls) == len(set(urls))


@given(repo_url=repo_urls())
def test_dado_texto_com_url_quando_find_repo_urls_entao_detecta(repo_url):
    """Invariante: texto contendo URL bem-formada de provider suportado deve ser detectado,
    EXCETO quando o `first_segment` está nos special_paths (Hypothesis descobriu isso).

    `file_parser.find_repo_urls` filtra intencionalmente URLs onde o primeiro
    segmento é uma página especial (orgs, login, join, marketplace, etc.) —
    essas não são URLs de repo de verdade, são páginas institucionais.

    Filtramos para GitHub/GitLab/Bitbucket/HF que são os providers que find_repo_urls cobre.
    """
    from backend.file_parser import find_repo_urls
    # find_repo_urls cobre apenas estes 4 domínios — ver regex em file_parser.py:57
    supported = ("github.com", "gitlab.com", "bitbucket.org", "huggingface.co")
    if not any(d in repo_url for d in supported):
        return  # outros providers ficam fora do escopo da função

    # Hypothesis: descobriu que `find_repo_urls` filtra URLs com first_segment
    # em special_paths. Excluímos dessa invariante (comportamento intencional do código).
    _github_special = {
        "orgs", "settings", "features", "marketplace", "explore",
        "topics", "sponsors", "login", "join", "codespaces",
    }
    _hf_special = {"docs", "blog", "pricing", "login", "join"}
    # Extrai first_segment (3º componente depois de https://domain/)
    parts = repo_url.split("/", 4)
    if len(parts) >= 4:
        first_segment = parts[3].lower()
        if "github.com" in repo_url and first_segment in _github_special:
            return  # filtrado intencionalmente
        if "huggingface.co" in repo_url and first_segment in _hf_special:
            return  # filtrado intencionalmente

    text = f"veja em {repo_url} para detalhes"
    urls = find_repo_urls(text)
    assert any(repo_url in u or u in repo_url for u in urls), (
        f"URL {repo_url} não foi detectada. Encontradas: {urls}"
    )


@given(st.lists(st.text(min_size=0, max_size=100), max_size=10))
def test_dado_lista_textos_quando_find_repo_urls_entao_idempotente(textos):
    """Invariante: rodar find_repo_urls duas vezes no mesmo input retorna o mesmo conjunto."""
    from backend.file_parser import find_repo_urls
    for t in textos:
        a = sorted(find_repo_urls(t))
        b = sorted(find_repo_urls(t))
        assert a == b


# ===========================================================
# backend.trigram_index — funções puras
# ===========================================================

@given(st.text())
def test_dado_texto_qualquer_quando_trigrams_of_entao_set_de_strs_de_3_chars(texto):
    """Invariante: todo trigrama tem exatamente 3 chars alfanuméricos lowercase."""
    from backend.trigram_index import _trigrams_of
    tgs = _trigrams_of(texto)
    assert isinstance(tgs, set)
    for tg in tgs:
        assert len(tg) == 3
        assert tg.isalnum()
        assert tg == tg.lower()


@given(st.text(min_size=3, max_size=200))
def test_dado_texto_quando_trigrams_of_chamado_2x_entao_mesmo_resultado(texto):
    """Invariante: função pura — mesmo input, mesmo output."""
    from backend.trigram_index import _trigrams_of
    assert _trigrams_of(texto) == _trigrams_of(texto)


@given(st.text())
def test_dado_texto_quando_trigrams_of_entao_subset_de_substrings_3_chars(texto):
    """Invariante: cada trigrama existe (em lowercase) como substring de algum token alnum."""
    from backend.trigram_index import _trigrams_of
    tgs = _trigrams_of(texto)
    text_lower = texto.lower()
    for tg in tgs:
        assert tg in text_lower


@given(st.text())
def test_dado_pattern_qualquer_quando_literals_of_regex_entao_lista_de_3plus_chars(pattern):
    """Invariante: cada literal tem ≥3 chars [A-Za-z0-9_]."""
    from backend.trigram_index import _literals_of_regex
    literals = _literals_of_regex(pattern)
    assert isinstance(literals, list)
    for lit in literals:
        assert len(lit) >= 3
        assert re.fullmatch(r"[A-Za-z0-9_]+", lit)


@given(st.text(alphabet="abcde", min_size=3, max_size=50))
@settings(suppress_health_check=[HealthCheck.filter_too_much])
def test_dado_texto_simples_lower_quando_trigrams_entao_min_n_menos_2_no_token(texto):
    """Invariante: texto sem espaços com n chars produz pelo menos n-2 trigramas DISTINTOS no caso PIOR — mas o número exato varia. Verificamos apenas que NÃO produz mais que `len - 2` trigramas para um token único (já que `set` dedupa).

    Garantia matemática: token de tamanho n produz EXATAMENTE n-2 trigramas
    sliding (mas dedupados pelo set). Então `|tgs| ≤ n - 2`.
    """
    from backend.trigram_index import _trigrams_of
    tgs = _trigrams_of(texto)
    assert len(tgs) <= len(texto) - 2
