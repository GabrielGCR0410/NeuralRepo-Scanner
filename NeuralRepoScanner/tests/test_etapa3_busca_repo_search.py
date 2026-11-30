"""Etapa 3 (busca) — busca unificada (`services/repo_search.search_repos`) x Blueprints.

Usa os Blueprints REAIS de amostra (`_reversa_sdd/` da instalação) num índice trigram
em tmp e compara com uma busca BRUTA nos arquivos (sem falso-negativo).

search#7: no modo texto o lado dos Blueprints usava `re.escape(q)` — frase exata e
com a MESMA caixa —, ao contrário do lado do banco (sem caixa, por termo).
"""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend import trigram_index as ti
from backend.services import repo_search as RS


def _sdd_real() -> Path:
    from backend.config import APP_ROOT
    return Path(APP_ROOT) / "_reversa_sdd"


pytestmark = pytest.mark.skipif(not any(_sdd_real().glob("*/Blueprint_Reversa_*.md")),
                                reason="sem Blueprints reais de amostra nesta instalação")


class _Row:
    def __init__(self, **kw):
        d = dict(id=None, url="", nome="", descricao="", observacoes_seguranca="",
                 aplicabilidade="", cuidados="", tags="", fonte="github",
                 seguro="Sim", nivel_risco="Baixo", sdd_spec_md="",
                 c4_mermaid_diagram="", reversa_artifacts_dir="", domain_md="",
                 reconstruction_plan_md="")
        d.update(kw)
        for k, v in d.items():
            setattr(self, k, v)


class _Session:
    def __init__(self, rows):
        self._rows = rows

    def query(self, _m):
        rows = self._rows

        class _Q:
            def all(self_):
                return rows

            def filter(self_, *_a, **_k):
                return self_

            def first(self_):
                return rows[0] if rows else None
        return _Q()

    def close(self):
        pass


def _dirs_com_blueprint(sdd: Path) -> list[str]:
    return sorted({bp.parent.name for bp in sdd.glob("*/Blueprint_Reversa_*.md")})


def _linhas_para_todos(sdd: Path) -> list[_Row]:
    """Uma linha no banco por Blueprint, com o MESMO nome da pasta (sem texto que case)."""
    return [_Row(id=i, url=f"https://github.com/x/{d}", nome=d)
            for i, d in enumerate(_dirs_com_blueprint(sdd), 1)]


def _bruto_texto(sdd: Path, query: str) -> set[str]:
    """Busca bruta: pastas com algum Blueprint que contém TODOS os termos (sem caixa)."""
    termos = query.lower().split()
    return {bp.parent.name for bp in sdd.glob("*/Blueprint_Reversa_*.md")
            if all(t in bp.read_text(encoding="utf-8", errors="ignore").lower() for t in termos)}


@pytest.fixture
def indice_real(tmp_path, monkeypatch):
    """Índice trigram (tmp) dos Blueprints reais, como índice PADRÃO da busca."""
    sdd = _sdd_real()
    idx = tmp_path / "idx_real"
    monkeypatch.setattr(ti, "_fonte_por_repo", lambda _nome: "github")
    ti.build_trigram_index(sdd_base=sdd, index_dir=idx)
    monkeypatch.setattr(ti, "_DEFAULT_INDEX_DIR", idx)
    monkeypatch.setattr(ti, "_DEFAULT_SDD_BASE", sdd)
    monkeypatch.setattr("backend.embed_index.model_disponivel", lambda *a, **k: False)
    monkeypatch.setattr("backend.llm_analyzer._call_llm_with_fallback",
                        lambda *a, **k: {"success": False, "error": "mock"})
    return sdd, idx


def _com_blueprint(out: dict) -> set[str]:
    return {r["nome"] for r in out["results"] if r.get("blueprint")}


# ---------------------------------------------------------------------------
# search#7 — texto simples: sem caixa e por termo também no lado dos Blueprints
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("query", ["postgresql", "PostgreSQL", "fastapi", "sqlite fastapi",
                                   "docker compose", "Docker   COMPOSE", "react typescript"])
def test_texto_nos_blueprints_sem_caixa_e_por_termo_igual_a_busca_bruta(indice_real, monkeypatch, query):
    sdd, _ = indice_real
    monkeypatch.setattr("backend.database.SessionLocal", lambda: _Session(_linhas_para_todos(sdd)))

    out = RS.search_repos(query, max_results=500, refine=False, semantic=False)

    esperado = _bruto_texto(sdd, query)
    assert esperado, f"consulta inútil: {query!r}"
    assert _com_blueprint(out) == esperado
    assert all(r["status"] == "reversa" for r in out["results"] if r["nome"] in esperado)


@pytest.mark.parametrize("query", [
    "postgresql", "JWT", "api_key", "c++", "node.js", "Next.js", "README.md", "claude-code",
    "configuração", "AUTENTICAÇÃO", "ç", "fastapi sqlite docker", "é", "a", "ServicoWindows",
])
def test_modo_texto_do_indice_sem_falso_negativo(indice_real, query):
    """search_index(texto=True): pré-filtro por trigramas nunca perde documento."""
    sdd, idx = indice_real
    hits = ti.search_index(query, max_results=None, index_dir=idx, texto=True)
    assert {h.repo_name for h in hits} == _bruto_texto(sdd, query)
    assert len(hits) == len({(h.repo_name, h.arquivo) for h in hits})  # um hit por documento


def test_caixa_da_consulta_nao_muda_o_resultado(indice_real, monkeypatch):
    sdd, _ = indice_real
    monkeypatch.setattr("backend.database.SessionLocal", lambda: _Session(_linhas_para_todos(sdd)))

    minusc = RS.search_repos("postgresql", max_results=500, refine=False, semantic=False)
    maiusc = RS.search_repos("PostgreSQL", max_results=500, refine=False, semantic=False)

    assert [r["nome"] for r in minusc["results"]] == [r["nome"] for r in maiusc["results"]]
    assert minusc["total_reversa"] == maiusc["total_reversa"] == len(_bruto_texto(sdd, "postgresql"))


def test_trecho_do_blueprint_aponta_a_linha_certa(indice_real, monkeypatch):
    """arquivo:linha do trecho = a linha real do arquivo, e o trecho MOSTRA o que casou
    (a frase, ou os termos) mesmo em parágrafo longo (janela em volta do termo)."""
    sdd, _ = indice_real
    monkeypatch.setattr("backend.database.SessionLocal", lambda: _Session(_linhas_para_todos(sdd)))

    for query in ("postgresql", "sqlite fastapi"):
        out = RS.search_repos(query, max_results=500, refine=False, semantic=False)
        termos = query.split()
        for r in out["results"]:
            bp = r["blueprint"]
            if not bp:
                continue
            linhas = (sdd / r["nome"] / bp["arquivo"]).read_text(encoding="utf-8").split("\n")
            assert bp["trecho"].strip("…") in linhas[bp["linha"] - 1], (r["nome"], bp)
            assert len(bp["trecho"].strip("…")) <= 200
            assert any(t in bp["trecho"].lower() for t in termos), (r["nome"], bp)
            if query in (sdd / r["nome"] / bp["arquivo"]).read_text(encoding="utf-8").lower():
                assert query in bp["trecho"].lower(), (r["nome"], bp)


def test_endpoint_repos_corpo_da_ui_consulta_minuscula(indice_real, monkeypatch):
    sdd, _ = indice_real
    monkeypatch.setattr("backend.database.SessionLocal", lambda: _Session(_linhas_para_todos(sdd)))
    from backend.app import app

    res = TestClient(app).post("/api/search/repos", json={
        "query": "postgresql", "max_results": 250,
        "fontes": ["github", "huggingface", "local"], "status": None, "regex": False,
    })

    assert res.status_code == 200
    assert _com_blueprint(res.json()) == _bruto_texto(sdd, "postgresql")


# ---------------------------------------------------------------------------
# search#9 — o teto do lado dos Blueprints é por DOCUMENTO, não por ocorrência
# ---------------------------------------------------------------------------

def _bruto_regex(sdd: Path, pattern: str) -> set[str]:
    rx, _ = ti._compile_timeoutable(pattern)
    return {bp.parent.name for bp in sdd.glob("*/Blueprint_Reversa_*.md")
            if rx.search(bp.read_text(encoding="utf-8", errors="ignore"))}


@pytest.mark.parametrize("pattern", ["agent", "API", r"\bJWT\b", "Docker"])
def test_regex_comum_enriquece_todos_os_blueprints_que_casam(indice_real, monkeypatch, pattern):
    """Antes: max_results*4 OCORRÊNCIAS em ordem alfabética — poucos docs grandes
    esgotavam o orçamento e os demais nunca eram lidos ('agent': 11 de 29 docs)."""
    sdd, _ = indice_real
    monkeypatch.setattr("backend.database.SessionLocal", lambda: _Session(_linhas_para_todos(sdd)))

    out = RS.search_repos(pattern, regex=True, max_results=50, refine=False, semantic=False)

    esperado = _bruto_regex(sdd, pattern)
    assert len(esperado) <= 50
    assert _com_blueprint(out) == esperado


@pytest.mark.parametrize("regex", [False, True])
def test_blueprint_do_ultimo_repo_da_ordem_nao_fica_de_fora_com_max_pequeno(indice_real, monkeypatch, regex):
    """'reversa' aparece em TODO Blueprint; o do próprio repo 'reversa' é um dos últimos
    na ordem alfabética. Com 'Máx' pequeno o orçamento acabava antes dele."""
    sdd, _ = indice_real
    monkeypatch.setattr("backend.database.SessionLocal", lambda: _Session(_linhas_para_todos(sdd)))

    out = RS.search_repos("reversa", regex=regex, max_results=1, refine=False, semantic=False)

    topo = out["results"][0]
    assert topo["nome"] == "reversa"
    assert topo["status"] == "reversa"
    assert topo["blueprint"] and topo["blueprint"]["arquivo"] == "Blueprint_Reversa_reversa.md"


def test_search_index_um_por_doc_limita_por_documento(indice_real):
    sdd, idx = indice_real
    todos = ti.search_index("agent", max_results=None, index_dir=idx, um_por_doc=True)
    assert {h.repo_name for h in todos} == _bruto_regex(sdd, "agent")
    assert len(todos) == len({(h.repo_name, h.arquivo) for h in todos})   # 1 por documento

    cinco = ti.search_index("agent", max_results=5, index_dir=idx, um_por_doc=True)
    assert [(h.repo_name, h.linha) for h in cinco] == [(h.repo_name, h.linha) for h in todos[:5]]


# ---------------------------------------------------------------------------
# search#8 — Blueprint anexado ao repo ERRADO por casamento de substring de nome
# ---------------------------------------------------------------------------

def _pasta_do_trecho(bp: dict) -> str:
    nome = bp["arquivo"][len("Blueprint_Reversa_"):]
    return nome[: -len(".candidate.md")] if nome.endswith(".candidate.md") else nome[: -len(".md")]


def test_blueprint_de_programa_local_nao_vai_para_repo_de_nome_parecido(indice_real, monkeypatch):
    """'ServicoWindows' só existe no Blueprint do programa local 'Claude' (sem linha no
    banco); antes ele era anexado a 'bcherny-claude' ('claude' ⊂ 'bcherny-claude')."""
    sdd, _ = indice_real
    rows = [_Row(id=1, url="https://github.com/0xquinto/bcherny-claude", nome="bcherny-claude"),
            _Row(id=2, url="https://github.com/x/awesome-claude-plugins", nome="awesome-claude-plugins")]
    monkeypatch.setattr("backend.database.SessionLocal", lambda: _Session(rows))

    out = RS.search_repos("ServicoWindows", max_results=50, refine=False, semantic=False)

    assert not [r for r in out["results"] if r.get("id") in (1, 2)], out["results"]


def test_homonimos_desempatados_pela_pasta_de_artefatos(indice_real, monkeypatch):
    """Dois repos 'OpenManus' no banco; só um tem a pasta de artefatos da Reversa.
    Antes a ÚLTIMA linha com o nome levava o Blueprint (o fork errado)."""
    sdd, _ = indice_real
    rows = [_Row(id=104, url="https://github.com/FoundationAgents/OpenManus", nome="OpenManus",
                 reversa_artifacts_dir=str(sdd / "OpenManus"), sdd_spec_md="# SDD"),
            _Row(id=119, url="https://github.com/henryalps/OpenManus", nome="OpenManus")]
    monkeypatch.setattr("backend.database.SessionLocal", lambda: _Session(rows))

    out = RS.search_repos("openmanus", max_results=50, refine=False, semantic=False)

    por_id = {r["id"]: r for r in out["results"]}
    assert _pasta_do_trecho(por_id[104]["blueprint"]) == "OpenManus"
    assert por_id[119]["blueprint"] is None and por_id[119]["status"] == "escaneado"


def test_linhas_duplicadas_do_mesmo_repo_recebem_o_blueprint(indice_real, monkeypatch):
    """'anything-llm' está 2x no banco (URL com caixa diferente), sem pasta de
    artefatos: as duas linhas são o mesmo repo e ambas mostram o Blueprint."""
    sdd, _ = indice_real
    rows = [_Row(id=17, url="https://github.com/Mintplex-Labs/anything-llm", nome="anything-llm"),
            _Row(id=276, url="https://github.com/mintplex-labs/anything-llm", nome="anything-llm")]
    monkeypatch.setattr("backend.database.SessionLocal", lambda: _Session(rows))

    out = RS.search_repos("anything-llm", max_results=50, refine=False, semantic=False)

    por_id = {r["id"]: r for r in out["results"]}
    assert _pasta_do_trecho(por_id[17]["blueprint"]) == "anything-llm"
    assert _pasta_do_trecho(por_id[276]["blueprint"]) == "anything-llm"


@pytest.fixture
def indice_homonimos(tmp_path, monkeypatch):
    """Pastas de homônimos da etapa 2 (`<repo>__<dono>`) num sdd sintético."""
    sdd = tmp_path / "sdd"
    for pasta, texto in {"node__acme": "motor exclusivoacme", "node": "motor exclusivooutro"}.items():
        (sdd / pasta).mkdir(parents=True)
        (sdd / pasta / f"Blueprint_Reversa_{pasta}.md").write_text(f"# Blueprint\n{texto}\n", encoding="utf-8")
    idx = tmp_path / "idx"
    monkeypatch.setattr(ti, "_fonte_por_repo", lambda _nome: "github")
    ti.build_trigram_index(sdd_base=sdd, index_dir=idx)
    monkeypatch.setattr(ti, "_DEFAULT_INDEX_DIR", idx)
    monkeypatch.setattr(ti, "_DEFAULT_SDD_BASE", sdd)
    monkeypatch.setattr("backend.embed_index.model_disponivel", lambda *a, **k: False)
    rows = [_Row(id=1, url="https://github.com/acme/node", nome="node",
                 reversa_artifacts_dir=str(sdd / "node__acme"), sdd_spec_md="# SDD"),
            _Row(id=2, url="https://github.com/outro/node", nome="node")]
    monkeypatch.setattr("backend.database.SessionLocal", lambda: _Session(rows))
    return sdd


def test_pasta_de_homonimo_vai_para_o_repo_dono_da_pasta(indice_homonimos):
    out = RS.search_repos("exclusivoacme", max_results=50, refine=False, semantic=False)
    assert [(r["id"], _pasta_do_trecho(r["blueprint"])) for r in out["results"]] == [(1, "node__acme")]

    out = RS.search_repos("exclusivooutro", max_results=50, refine=False, semantic=False)
    assert [(r["id"], _pasta_do_trecho(r["blueprint"])) for r in out["results"]] == [(2, "node")]


def test_trecho_sempre_do_proprio_repo(indice_real, monkeypatch):
    """Invariante: todo trecho de Blueprint anexado a uma linha do banco é da pasta de
    artefatos dela ou da pasta com o MESMO nome (sem caixa)."""
    sdd, _ = indice_real
    rows = _linhas_para_todos(sdd) + [
        _Row(id=900, url="https://github.com/x/claude", nome="claude-code"),
        _Row(id=901, url="https://github.com/x/nemoclaw", nome="NemoClaw"),
        _Row(id=902, url="https://github.com/x/skills", nome="skills")]
    rows = [r for r in rows if r.nome not in ("Claude", "NeMo")]
    monkeypatch.setattr("backend.database.SessionLocal", lambda: _Session(rows))

    for query in ("agent", "API", "claude", "nemo", "skills"):
        out = RS.search_repos(query, max_results=500, refine=False, semantic=False)
        for r in out["results"]:
            if r.get("id") is not None and r["blueprint"]:
                assert _pasta_do_trecho(r["blueprint"]).lower() == r["nome"].lower(), (query, r["nome"], r["blueprint"])


# ---------------------------------------------------------------------------
# search#10 — fonte 'Local' nunca devolvia nada; Blueprint sem linha no banco sumia
# ---------------------------------------------------------------------------

_UI_FONTES = ["github", "huggingface", "local"]
_LOCAIS = ("Claude", "Claude_brain", "Claude_cluster", "Claude_e2e", "Claude_kw",
           "Claude_wakaru", "Claude_wakaru_ds")


def _linhas_como_no_banco_real(sdd: Path) -> list[_Row]:
    """Como o banco real: toda pasta com Blueprint tem linha (github), MENOS os
    programas locais `Claude*` — que só têm parecidos ('bcherny-claude')."""
    return [r for r in _linhas_para_todos(sdd) if r.nome not in _LOCAIS]


def test_blueprint_de_programa_local_vira_resultado_proprio(indice_real, monkeypatch):
    sdd, _ = indice_real
    monkeypatch.setattr("backend.database.SessionLocal", lambda: _Session(_linhas_como_no_banco_real(sdd)))

    out = RS.search_repos("ServicoWindows", max_results=50, fontes=_UI_FONTES, refine=False, semantic=False)

    assert [(r["nome"], r["fonte"], r["status"], r["id"]) for r in out["results"]] == [
        ("Claude", "local", "reversa", None)]
    item = out["results"][0]
    assert item["blueprint"]["arquivo"] == "Blueprint_Reversa_Claude.md"
    assert item["url"] == "/api/reversa/blueprint/Claude/pdf"
    assert out["total_reversa"] == 1


@pytest.mark.parametrize("fontes, esperado", [
    (["local"], ["Claude"]), (["github"], []), (["github", "huggingface"], []), (None, ["Claude"]),
])
def test_filtro_de_fonte_local(indice_real, monkeypatch, fontes, esperado):
    sdd, _ = indice_real
    monkeypatch.setattr("backend.database.SessionLocal", lambda: _Session(_linhas_como_no_banco_real(sdd)))

    out = RS.search_repos("ServicoWindows", max_results=50, fontes=fontes, refine=False, semantic=False)

    assert [r["nome"] for r in out["results"]] == esperado


@pytest.mark.parametrize("query", ["Empacotamento", "postgresql", "agent"])
def test_todo_blueprint_que_casa_aparece_com_ou_sem_linha_no_banco(indice_real, monkeypatch, query):
    sdd, _ = indice_real
    monkeypatch.setattr("backend.database.SessionLocal", lambda: _Session(_linhas_como_no_banco_real(sdd)))

    out = RS.search_repos(query, max_results=500, fontes=_UI_FONTES, refine=False, semantic=False)

    assert _com_blueprint(out) == _bruto_texto(sdd, query)
    locais = {r["nome"] for r in out["results"] if r["id"] is None}
    assert locais == _bruto_texto(sdd, query) & set(_LOCAIS)
    assert all(r["fonte"] == "local" for r in out["results"] if r["id"] is None)


def test_endpoint_repos_so_local(indice_real, monkeypatch):
    sdd, _ = indice_real
    monkeypatch.setattr("backend.database.SessionLocal", lambda: _Session(_linhas_como_no_banco_real(sdd)))
    from backend.app import app

    res = TestClient(app).post("/api/search/repos", json={
        "query": "Empacotamento", "max_results": 50, "fontes": ["local"], "status": None, "regex": False})

    assert res.status_code == 200
    body = res.json()
    assert {r["nome"] for r in body["results"]} == _bruto_texto(sdd, "Empacotamento") & set(_LOCAIS)
    assert body["total"] >= 1 and body["total"] == body["total_reversa"]


@pytest.fixture
def banco_em_memoria(monkeypatch):
    """SQLite em memória com o schema real: as consultas SQL rodam de verdade."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    from backend.database import Base, RepositorioAnalisado

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    fabrica = sessionmaker(bind=engine)
    monkeypatch.setattr("backend.database.SessionLocal", fabrica)

    def _inserir(**kw):
        with fabrica() as s:
            s.add(RepositorioAnalisado(**kw))
            s.commit()
    yield _inserir
    engine.dispose()


def test_fonte_por_repo_pela_pasta_ou_nome_exato(banco_em_memoria):
    banco_em_memoria(url="https://github.com/0xquinto/bcherny-claude", nome="bcherny-claude", fonte="github")
    banco_em_memoria(url="https://huggingface.co/x/aider", nome="Aider", fonte="huggingface")
    banco_em_memoria(url="https://github.com/acme/node", nome="node", fonte="github",
                     reversa_artifacts_dir=r"C:\x\_reversa_sdd\node__acme")
    banco_em_memoria(url="https://huggingface.co/outro/node", nome="node", fonte="huggingface")
    banco_em_memoria(url="https://github.com/y/Claude_brainX", nome="ClaudeXbrain", fonte="github")

    assert ti._fonte_por_repo("Claude") == "local"            # não é 'bcherny-claude'
    assert ti._fonte_por_repo("Claude_brain") == "local"      # '_' não é curinga do LIKE
    assert ti._fonte_por_repo("aider") == "huggingface"       # nome exato, sem caixa
    assert ti._fonte_por_repo("node__acme") == "github"       # dono da pasta (homônimo)
    assert ti._fonte_por_repo("node") == "huggingface"        # o 'node' sem pasta própria
    assert ti._fonte_por_repo("bcherny-claude") == "github"


def test_indice_grava_fonte_local_para_blueprint_sem_linha_no_banco(tmp_path, banco_em_memoria):
    """_fonte_por_repo: nome EXATO (ou pasta de artefatos) — sem linha no banco é
    programa local. Antes `nome.contains()`: 'Claude' virava github ('bcherny-claude')
    e os demais 'unknown', que nenhum filtro da UI aceita."""
    sdd = _sdd_real()
    banco_em_memoria(url="https://github.com/0xquinto/bcherny-claude", nome="bcherny-claude", fonte="github")
    banco_em_memoria(url="https://huggingface.co/x/aider", nome="Aider", fonte="huggingface")
    idx = tmp_path / "idx"
    ti.build_trigram_index(sdd_base=sdd, index_dir=idx)

    _tg, docs = ti._load_index(idx)
    fonte = {m["repo_name"]: m["fonte"] for m in docs.values()}
    assert {fonte[n] for n in _LOCAIS} == {"local"}
    assert fonte["bcherny-claude"] == "github"
    assert fonte["aider"] == "huggingface"            # nome exato, sem caixa
    hits = ti.search_index("ServicoWindows", fontes=["local"], max_results=500, index_dir=idx)
    assert len(hits) == 12 and {h.repo_name for h in hits} == {"Claude"}


@pytest.mark.parametrize("source_url, fonte", [
    ("https://huggingface.co/org/modelo", "huggingface"),
    ("https://github.com/org/repo", "github"),
    ("C:\Programas\MeuApp", "local"),
    ("/opt/meu-app", "local"),
])
def test_fonte_pelo_manifest_do_blueprint(tmp_path, monkeypatch, source_url, fonte):
    """Desde a etapa 2 o manifest registra `source.source_url` (URL ou caminho): é o
    dono da pasta, inclusive para Reversa por URL sem linha no banco."""
    import json
    sdd = tmp_path / "sdd"
    (sdd / "meuapp").mkdir(parents=True)
    (sdd / "meuapp" / "Blueprint_Reversa_meuapp.md").write_text("# Blueprint\ntermoexclusivo\n", encoding="utf-8")
    (sdd / "meuapp" / "manifest.json").write_text(json.dumps({"source": {"source_url": source_url}}),
                                                  encoding="utf-8")
    monkeypatch.setattr("backend.database.SessionLocal", lambda: _Session([]))
    idx = tmp_path / "idx"
    ti.build_trigram_index(sdd_base=sdd, index_dir=idx)
    assert [m["fonte"] for m in ti._load_index(idx)[1].values()] == [fonte]

    monkeypatch.setattr(ti, "_DEFAULT_INDEX_DIR", idx)
    monkeypatch.setattr(ti, "_DEFAULT_SDD_BASE", sdd)
    out = RS.search_repos("termoexclusivo", fontes=_UI_FONTES, refine=False, semantic=False)
    assert [(r["nome"], r["fonte"]) for r in out["results"]] == [("meuapp", fonte)]
