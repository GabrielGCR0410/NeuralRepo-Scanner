"""Etapa 4 (busca) — search#16: desempenho do `search_index` (meta da spec: < 200 ms
sobre 376+ Blueprints) sem abrir mão do "sem falso-negativo".

Antes: (1) o index.json era reparseado a CADA busca (~20 MB em 376 docs, 80-120 ms);
(2) qualquer `|?*+{}` no padrão desligava o pré-filtro por trigramas e TODOS os
Blueprints eram lidos e varridos ('zzz|qqq' ~0,8 s); (3) a linha de cada ocorrência
era contada do início do arquivo (quadrático: um padrão com muitas ocorrências estourava
o prazo anti-ReDoS da busca sem a regex ser lenta).

Aqui as propriedades são verificadas de forma determinística (quantas vezes o índice é
parseado, quantos Blueprints são lidos) e comparadas com a busca BRUTA nos Blueprints
reais de amostra e num corpus sintético.
"""
from __future__ import annotations

import re
import time
from collections import Counter
from pathlib import Path

import pytest
from hypothesis import given, settings, strategies as st

from backend import trigram_index as ti


def _sdd_real() -> Path:
    from backend.config import APP_ROOT
    return Path(APP_ROOT) / "_reversa_sdd"


def _blueprints(sdd: Path) -> list[Path]:
    return sorted(p for p in sdd.glob("*/Blueprint_Reversa_*.md") if not p.name.endswith(".candidate.md"))


def _bruto(sdd: Path, pattern: str) -> Counter:
    rx, _ = ti._compile_timeoutable(pattern)
    achados: Counter = Counter()
    for bp in _blueprints(sdd):
        texto = bp.read_text(encoding="utf-8", errors="ignore")
        for m in rx.finditer(texto):
            achados[(bp.parent.name, texto.count("\n", 0, m.start()) + 1)] += 1
    return achados


def _pelo_indice(idx: Path, pattern: str) -> Counter:
    return Counter((h.repo_name, h.linha) for h in ti.search_index(pattern, max_results=None, index_dir=idx))


_REAIS = bool(_blueprints(_sdd_real()))


@pytest.fixture(scope="module")
def indice_real(tmp_path_factory):
    if not _REAIS:
        pytest.skip("sem Blueprints reais de amostra nesta instalação")
    idx = tmp_path_factory.mktemp("idx_real_desempenho")
    original = ti._fonte_por_repo
    ti._fonte_por_repo = lambda _nome: "github"
    try:
        ti.build_trigram_index(sdd_base=_sdd_real(), index_dir=idx)
    finally:
        ti._fonte_por_repo = original
    return idx


@pytest.fixture
def prazo_folgado(monkeypatch):
    """Estes testes medem correção/trabalho feito, não o prazo anti-ReDoS."""
    monkeypatch.setattr(ti, "REGEX_PRAZO_TOTAL_S", 600.0)


@pytest.fixture
def leituras(monkeypatch):
    """Conta as leituras de Blueprints (arquivos .md) feitas pela busca."""
    lidos: list[str] = []
    original = Path.read_text

    def _read_text(self, *a, **k):
        if self.suffix == ".md":
            lidos.append(self.name)
        return original(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", _read_text)
    return lidos


# ---------------------------------------------------------------------------
# (1) índice parseado uma vez, recarregado quando muda
# ---------------------------------------------------------------------------

def test_indice_nao_e_reparseado_a_cada_busca(tmp_path, monkeypatch):
    sdd = tmp_path / "sdd"
    for nome, texto in {"a": "usa JWT e OAuth", "b": "usa jsonwebtoken"}.items():
        (sdd / nome).mkdir(parents=True)
        (sdd / nome / f"Blueprint_Reversa_{nome}.md").write_text(f"# BP\n{texto}\n", encoding="utf-8")
    monkeypatch.setattr(ti, "_fonte_por_repo", lambda _nome: "github")
    idx = tmp_path / "idx"
    ti.build_trigram_index(sdd_base=sdd, index_dir=idx)

    cargas: list[Path] = []
    carregar = ti._load_index
    monkeypatch.setattr(ti, "_load_index", lambda d: cargas.append(Path(d)) or carregar(d))

    for p in ("JWT", "JWT|jsonwebtoken", "OAuth"):
        assert ti.search_index(p, index_dir=idx)
    assert ti.search_index("jsonwebtoken", index_dir=idx, texto=True)
    assert len(cargas) == 1                                   # antes: 1 por busca

    # O índice mudou (rebuild com um Blueprint novo): a próxima busca enxerga.
    (sdd / "c").mkdir()
    (sdd / "c" / "Blueprint_Reversa_c.md").write_text("# BP\nnovo JWT aqui\n", encoding="utf-8")
    ti.build_trigram_index(sdd_base=sdd, index_dir=idx)
    assert {h.repo_name for h in ti.search_index("JWT", index_dir=idx)} == {"a", "c"}


# ---------------------------------------------------------------------------
# (2) pré-filtro também com alternância/quantificador
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("pattern, esperado", [
    ("zzz|qqq", [{"zzz"}, {"qqq"}]),
    ("JWT|jsonwebtoken", [{"JWT"}, {"jsonwebtoken"}]),
    ("x{2}yz", [{"xxyz"}]),
    ("ab{2,4}cd", [{"abb", "bcd"}]),
    ("colou?r", [{"colo"}]),
    ("Docker(file)?", [{"Docker"}]),
    ("(?:foo|bar)baz", [{"foo", "baz"}, {"bar", "baz"}]),
    ("unique_marker_375?", [{"unique", "marker"}]),
    (r"\bFast(?:API)+\b", [{"Fast", "API"}]),
    ("(?:JWT)+token", [{"JWT", "token"}]),
    ("Blue(?:print)*s", [{"Blue"}]),
])
def test_literais_obrigatorios_em_forma_normal_disjuntiva(pattern, esperado):
    req = ti._requisitos_de_literais(pattern)
    assert req is not None
    assert sorted(sorted(alt) for alt in req) == sorted(sorted(alt) for alt in esperado)


@pytest.mark.parametrize("pattern", [
    "a.*b", "abc|.*", "(?i)fastapi", "(?i:abc)def", "x{e<=1}", "(abc){e<=1}def", r"\p{L}+abc",
    "[[:alpha:]]abc", "abc?", "(?:abc)?", "(?:abc)*", "a{0}bc", "(?=abc)", "abc|", r"\d\d", "", "(",
])
def test_sem_literal_obrigatorio_e_full_scan(pattern):
    """Sem literal obrigatório (ou com construção que o motor `regex` lê diferente do
    parser do `re`, ou IGNORECASE): None = full scan, o lado seguro."""
    assert ti._requisitos_de_literais(pattern) is None


@pytest.mark.parametrize("pattern", ["zzzqqq|qqqzzz", "x{2}yzq", "(?:foobar|barfoo)bazqux",
                                     "wxyz{2,3}kk", "unique_zqxw_999?"])
def test_padrao_sem_candidato_nao_le_nenhum_blueprint(indice_real, leituras, pattern):
    assert ti.search_index(pattern, max_results=None, index_dir=indice_real) == []
    assert leituras == []                                     # antes: todos os Blueprints lidos
    assert not _bruto(_sdd_real(), pattern)


@pytest.mark.parametrize("pattern", ["ServicoWindows?", "(?:Servico|Janela)Windows", "ServicoWindows|WindowControl",
                                     r"FastAPI(?:\s+\w+)?", "Dockerfile?s?"])
def test_padrao_com_quantificador_le_so_os_candidatos(indice_real, leituras, prazo_folgado, pattern):
    obtido = _pelo_indice(indice_real, pattern)
    lidos = set(leituras)
    assert obtido and obtido == _bruto(_sdd_real(), pattern)
    assert len(lidos) < len(_blueprints(_sdd_real()))


# ---------------------------------------------------------------------------
# Sem falso-negativo: índice == busca bruta (Blueprints reais e corpus sintético)
# ---------------------------------------------------------------------------

_PADROES_REAIS = [
    "JWT|jsonwebtoken", "OAuth2?", "colou?r", "Docker(?:file)?", "(?:Postgre|My)SQL", "API(?:_KEY)?",
    r"\bauth(?:entication|orization)?\b", "e{2}", "s{2,}", "x{2}yz", "(?:ab)+", "(?:Fast|Flask)API|Django",
    r"Reversa(?:_\w+)*", "[Tt]est(?:e|es|s)?", "config(?:uração|uration)", "node_modules?", "npm|yarn|pnpm",
    r"\d{4}-\d{2}", "https?://", r"README(?:\.md)?", r"(?:GET|POST)\s+/api", "(?>abc|def)ghi",
    "Blue(?:print)*s", "ta{1,3}b", "(?:ser)vi(?:c|ç)o", "Engenharia (?:Reversa|de Software)",
    "(?:mcp|MCP)(?:-server)?s?", "Tauri|Electron|Qt", r"(?:\w+)Agent\b",
]


@pytest.mark.parametrize("pattern", _PADROES_REAIS)
def test_blueprints_reais_indice_igual_a_busca_bruta(indice_real, prazo_folgado, pattern):
    assert _pelo_indice(indice_real, pattern) == _bruto(_sdd_real(), pattern)


_DOCS = {
    "r1": "color e colour\nxxyz aqui\nDockerfile pronto\nfoobaz e barbaz\n",
    "r2": "usa JWT\njsonwebtoken no login\nabcabcabc\ntaaab\n",
    "r3": "KEY_API=1\nAPI_KEY=2\nserviço e servico\nDocker compose\n",
    "r4": "nada de interessante\nxyz sozinho\ncolor\n",
    "r5": "FastAPI FastAPIAPI Flask\n\nfoo baz separados\neeee\n",
}
_PECAS = ["JWT", "API", "KEY", "abc", "color", "colou?r", "x{2}", "xyz", "yz", "(?:foo|bar)", "baz",
          "Docker", "(?:file)?", "a{1,3}", "t", "b", "|", "?", "*", "+", "{2}", "{1,2}", "(?:", ")",
          "_", r"\s", ".", "[a-z]", "(?:JWT|jsonwebtoken)", "e{3}", "serv(?:i|iç)o", "Fast", "(?:API)+"]


@pytest.fixture(scope="module")
def corpus_sintetico(tmp_path_factory):
    sdd = tmp_path_factory.mktemp("sdd_desempenho")
    for repo, texto in _DOCS.items():
        (sdd / repo).mkdir()
        (sdd / repo / f"Blueprint_Reversa_{repo}.md").write_text(texto, encoding="utf-8")
    idx = tmp_path_factory.mktemp("idx_desempenho")
    original = ti._fonte_por_repo
    ti._fonte_por_repo = lambda _nome: "github"
    try:
        ti.build_trigram_index(sdd_base=sdd, index_dir=idx)
    finally:
        ti._fonte_por_repo = original
    return sdd, idx


@settings(max_examples=300, deadline=None)
@given(pecas=st.lists(st.sampled_from(_PECAS), min_size=1, max_size=6))
def test_propriedade_quantificadores_nunca_perdem_match(corpus_sintetico, pecas):
    sdd, idx = corpus_sintetico
    pattern = "".join(pecas)
    try:
        ti._compile_timeoutable(pattern)
        re.compile(pattern)
    except re.error:
        return
    assert _pelo_indice(idx, pattern) == _bruto(sdd, pattern)


# ---------------------------------------------------------------------------
# (3) linha das ocorrências em tempo linear
# ---------------------------------------------------------------------------

def test_muitas_ocorrencias_num_blueprint_grande(tmp_path, monkeypatch):
    """~2,4 MB com 150 mil ocorrências: antes cada linha era contada do início do
    arquivo (quadrático, dezenas de segundos — estourava o prazo da busca)."""
    sdd = tmp_path / "sdd"
    (sdd / "grande").mkdir(parents=True)
    linhas = [f"item {i:06d} ok" for i in range(150_000)]
    (sdd / "grande" / "Blueprint_Reversa_grande.md").write_text("\n".join(linhas) + "\n", encoding="utf-8")
    monkeypatch.setattr(ti, "_fonte_por_repo", lambda _nome: "github")
    idx = tmp_path / "idx"
    ti.build_trigram_index(sdd_base=sdd, index_dir=idx)

    t0 = time.perf_counter()
    hits = ti.search_index(r"\bok\b", max_results=None, index_dir=idx)
    decorrido = time.perf_counter() - t0

    assert len(hits) == 150_000
    assert [h.linha for h in hits[:3]] == [1, 2, 3] and hits[-1].linha == 150_000
    assert all(h.trecho == linhas[h.linha - 1] for h in hits[::997])
    assert decorrido < 4.0, f"{decorrido:.1f}s"
