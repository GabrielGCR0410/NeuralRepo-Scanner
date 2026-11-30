"""Testes de regressão — hardening da busca (Grupo SEARCH).

Cobre dois achados de segurança/robustez:

M-5 (ReDoS via regex do cliente)
--------------------------------
1. Cap de tamanho do padrão: `len(pattern) > 200` é barrado ANTES de compilar
   (PatternTooLongError na função; HTTP 400 nos endpoints).
2. Teto de tempo por documento: um padrão catastrófico (`(a+)+$`) sobre um
   documento grande NÃO trava a busca — é abortado por timeout e (etapa 3,
   search#4) a busca inteira é abortada com PatternTimeoutError (HTTP 400), em
   vez de pular só aquele doc e seguir pagando o teto em cada documento.

M-19 (índice trigram sem atomicidade)
-------------------------------------
As gravações de index.json/docs.json passam por tempfile + os.replace (reuso de
radar_integrator._escrita_atomica). Provamos que a escrita é atômica e que uma
falha no meio da escrita não corrompe o arquivo já existente.

Tudo determinístico e air-gapped: nenhuma chamada de rede, sem servidor :8003,
timeouts pequenos para não alongar a suíte.
"""
import json
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from backend.trigram_index import (
    MAX_PATTERN_LEN,
    REGEX_TIMEOUT_S,
    FutureTimeoutError,
    PatternTooLongError,
    _compile_timeoutable,
    _finditer_com_timeout,
    _search_com_timeout,
    _validar_tamanho_pattern,
    build_trigram_index,
    search_index,
    update_index_for_repo,
)


def _rx(pattern: str):
    """Compila no MESMO motor que a produção usa (regex nativo c/ timeout).

    Garante que os testes de timeout exercitem o caminho real — passar um
    `re.compile` cru cairia no fallback por thread, que tem semântica diferente.
    """
    compiled, _ = _compile_timeoutable(pattern)
    return compiled


# ---------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------

def _make_blueprint(sdd_base: Path, repo: str, content: str) -> Path:
    d = sdd_base / repo
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"Blueprint_Reversa_{repo}.md"
    f.write_text(content, encoding="utf-8")
    return f


# Documento grande SEM o caractere final que a âncora exige: força o
# backtracking catastrófico de `(a+)+$` (todas as partições de 'a' falham no '!').
# Tamanho generoso para estourar o timeout MESMO no motor `regex` (que é bem mais
# resistente a backtracking que o `re` da stdlib): 5000 'a's levam segundos.
_CATASTROPHIC_DOC = "a" * 5000 + "!"

# Padrão clássico de ReDoS. Curto (< 200) de propósito: o cap NÃO o pega, então
# a defesa que tem de agir é o TETO DE TEMPO.
_CATASTROPHIC_PATTERN = r"(a+)+$"


@pytest.fixture
def index_dir(tmp_path: Path) -> Path:
    return tmp_path / "trigram_index"


@pytest.fixture
def sdd_catastrofico(tmp_path: Path) -> Path:
    """sdd_base com um Blueprint cujo conteúdo dispara backtracking exponencial."""
    base = tmp_path / "_reversa_sdd"
    base.mkdir()
    # Conteúdo precisa ter trigramas que casem o literal extraído do padrão para
    # virar candidato; mas como `(a+)+$` tem metachars, o search cai em full-scan
    # e visita este doc de qualquer forma.
    _make_blueprint(base, "repo-evil", "# Blueprint\n" + _CATASTROPHIC_DOC + "\n")
    return base


# ---------------------------------------------------------------------
# M-5 — Cap de tamanho do padrão
# ---------------------------------------------------------------------

def test_validar_tamanho_pattern_aceita_ate_o_limite():
    """Padrão exatamente no limite (200) é aceito; 201 é barrado."""
    _validar_tamanho_pattern("a" * MAX_PATTERN_LEN)  # não levanta
    with pytest.raises(PatternTooLongError):
        _validar_tamanho_pattern("a" * (MAX_PATTERN_LEN + 1))


def test_search_index_barra_pattern_longo(sdd_catastrofico: Path, index_dir: Path):
    """search_index levanta PatternTooLongError para padrão > 200 chars (M-5)."""
    build_trigram_index(sdd_base=sdd_catastrofico, index_dir=index_dir)
    pattern = "a" * (MAX_PATTERN_LEN + 50)
    with pytest.raises(PatternTooLongError):
        search_index(pattern, index_dir=index_dir)


def test_pattern_too_long_e_subclasse_de_value_error():
    """PatternTooLongError herda de ValueError (chamadores antigos que capturam
    ValueError continuam funcionando — sem quebra de contrato)."""
    assert issubclass(PatternTooLongError, ValueError)


# ---------------------------------------------------------------------
# M-5 — Teto de tempo por documento
# ---------------------------------------------------------------------

def test_finditer_com_timeout_aborta_padrao_catastrofico():
    """`(a+)+$` sobre doc grande estoura o timeout e levanta FutureTimeoutError."""
    rx = _rx(_CATASTROPHIC_PATTERN)
    with pytest.raises(FutureTimeoutError):
        _finditer_com_timeout(rx, _CATASTROPHIC_DOC, timeout=0.5)


def test_finditer_com_timeout_devolve_matches_quando_rapido():
    """Caminho feliz: regex simples devolve a lista de matches dentro do tempo."""
    rx = _rx(r"\d+")
    matches = _finditer_com_timeout(rx, "abc 123 def 456", timeout=REGEX_TIMEOUT_S)
    assert [m.group() for m in matches] == ["123", "456"]


def test_search_com_timeout_aborta_padrao_catastrofico():
    """`_search_com_timeout` (usado por repo_search) também aborta por timeout."""
    rx = _rx(_CATASTROPHIC_PATTERN)
    with pytest.raises(FutureTimeoutError):
        _search_com_timeout(rx, _CATASTROPHIC_DOC, timeout=0.5)


def test_search_com_timeout_caminho_feliz():
    rx = _rx(r"foo")
    assert _search_com_timeout(rx, "barfoobar", timeout=REGEX_TIMEOUT_S) is True
    assert _search_com_timeout(rx, "barbar", timeout=REGEX_TIMEOUT_S) is False


def test_search_index_aborta_busca_que_estoura_timeout(sdd_catastrofico: Path, index_dir: Path):
    """Busca catastrófica não trava: estoura o teto e é ABORTADA com
    PatternTimeoutError (ValueError → HTTP 400). Etapa 3 (search#4): antes o doc
    era descartado e a busca seguia, pagando o teto em cada documento."""
    from backend.trigram_index import PatternTimeoutError
    build_trigram_index(sdd_base=sdd_catastrofico, index_dir=index_dir)
    # Força timeout curto para o teste ser rápido e determinístico.
    with patch("backend.trigram_index.REGEX_TIMEOUT_S", 0.5):
        with pytest.raises(PatternTimeoutError):
            search_index(_CATASTROPHIC_PATTERN, index_dir=index_dir)


def test_search_index_normal_continua_funcionando(tmp_path: Path, index_dir: Path):
    """Regressão: padrões normais NÃO são afetados pelo teto de tempo."""
    base = tmp_path / "_reversa_sdd"
    base.mkdir()
    _make_blueprint(base, "repo-auth", "Sistema usa JWT para autenticação.")
    build_trigram_index(sdd_base=base, index_dir=index_dir)
    hits = search_index(r"JWT", index_dir=index_dir)
    assert any(h.repo_name == "repo-auth" for h in hits)


# ---------------------------------------------------------------------
# M-5 — Endpoints HTTP barram padrão longo com 400
# ---------------------------------------------------------------------

def test_endpoint_cross_repo_400_para_pattern_longo():
    from backend.app import app
    client = TestClient(app)
    res = client.post("/api/search/cross_repo",
                      json={"regex": "a" * (MAX_PATTERN_LEN + 1)})
    assert res.status_code == 400
    assert "anti-ReDoS" in res.json()["detail"] or "excede" in res.json()["detail"]


def test_endpoint_repos_400_para_regex_longa():
    from backend.app import app
    client = TestClient(app)
    res = client.post("/api/search/repos",
                      json={"query": "a" * (MAX_PATTERN_LEN + 1), "regex": True})
    assert res.status_code == 400


def test_endpoint_repos_texto_longo_nao_e_barrado(monkeypatch):
    """No modo TEXTO (regex=False), query longa NÃO é barrada por M-5 — não há
    risco de ReDoS porque a query vira substring/escapada. Não deve dar 400."""
    # Evita rede: desliga semântica/refino/expansão e isola o banco vazio.
    monkeypatch.setenv("LLM_PROVIDER_PIN", "ollama")
    from backend.app import app
    client = TestClient(app)
    res = client.post("/api/search/repos", json={
        "query": "x" * (MAX_PATTERN_LEN + 1),
        "regex": False, "semantic": False, "refine": False, "expand": False,
    })
    assert res.status_code == 200


# ---------------------------------------------------------------------
# M-19 — Atomicidade da gravação do índice
# ---------------------------------------------------------------------

def test_save_index_usa_escrita_atomica(tmp_path: Path, index_dir: Path):
    """`_save_index` delega para radar_integrator._escrita_atomica (temp+replace)."""
    base = tmp_path / "_reversa_sdd"
    base.mkdir()
    _make_blueprint(base, "repo-x", "conteudo qualquer com trigramas suficientes")
    with patch("backend.radar_integrator._escrita_atomica") as m_atomica:
        build_trigram_index(sdd_base=base, index_dir=index_dir)
    # index.json e docs.json gravados, ambos pela rotina atômica.
    destinos = {Path(c.args[0]).name for c in m_atomica.call_args_list}
    assert {"index.json", "docs.json"} <= destinos


def test_index_nao_corrompe_se_escrita_falha_no_meio(tmp_path: Path, index_dir: Path):
    """Se a gravação do NOVO índice falhar no meio, o index.json ANTERIOR
    permanece íntegro (não é truncado) — garantia do temp+replace (M-19)."""
    base = tmp_path / "_reversa_sdd"
    base.mkdir()
    _make_blueprint(base, "repo-a", "alpha bravo charlie delta echo foxtrot")
    # 1ª build: estado válido em disco.
    build_trigram_index(sdd_base=base, index_dir=index_dir)
    conteudo_bom = (index_dir / "index.json").read_text(encoding="utf-8")
    assert json.loads(conteudo_bom)  # JSON válido e não-vazio

    # 2ª build com falha simulada DENTRO da escrita atômica do index.json.
    _make_blueprint(base, "repo-b", "golf hotel india juliet kilo lima")
    real_atomica = None
    from backend import radar_integrator
    real_atomica = radar_integrator._escrita_atomica

    def _boom(path, content):
        if Path(path).name == "index.json":
            raise OSError("disco cheio (simulado)")
        return real_atomica(path, content)

    with patch("backend.radar_integrator._escrita_atomica", side_effect=_boom):
        with pytest.raises(OSError):
            build_trigram_index(sdd_base=base, index_dir=index_dir)

    # O index.json antigo NÃO foi corrompido nem truncado pela falha.
    conteudo_pos = (index_dir / "index.json").read_text(encoding="utf-8")
    assert conteudo_pos == conteudo_bom
    assert json.loads(conteudo_pos)  # ainda é JSON válido


def test_nao_sobra_arquivo_temporario_apos_build(tmp_path: Path, index_dir: Path):
    """Após um build bem-sucedido, não deve restar nenhum arquivo .tmp órfão."""
    base = tmp_path / "_reversa_sdd"
    base.mkdir()
    _make_blueprint(base, "repo-z", "mike november oscar papa quebec romeo")
    build_trigram_index(sdd_base=base, index_dir=index_dir)
    sobras = list(index_dir.glob("*.tmp")) + list(index_dir.glob(".radar_*"))
    assert sobras == []


def test_update_index_tambem_grava_atomico(tmp_path: Path, index_dir: Path):
    """update_index_for_repo também usa a escrita atômica (mesmo caminho)."""
    base = tmp_path / "_reversa_sdd"
    base.mkdir()
    _make_blueprint(base, "repo-q", "sierra tango uniform victor whiskey")
    build_trigram_index(sdd_base=base, index_dir=index_dir)
    _make_blueprint(base, "repo-q", "xray yankee zulu alpha bravo charlie")
    with patch("backend.radar_integrator._escrita_atomica") as m_atomica:
        update_index_for_repo("repo-q", sdd_base=base, index_dir=index_dir)
    destinos = {Path(c.args[0]).name for c in m_atomica.call_args_list}
    assert {"index.json", "docs.json"} <= destinos
