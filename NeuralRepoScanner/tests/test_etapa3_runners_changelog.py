"""Etapa 3 (runners) — CHANGELOG.md do check_updates vai para a pasta de artefatos CERTA.

Achado: app-core#11.

BUG: check_updates_runner gravava o CHANGELOG em `Path(sdd_base) / repo.nome`, e
`repo.nome` vem do LLM ('repositorio'). A pasta de artefatos é derivada da URL
(identidade do pipeline). Resultado:
  - pasta errada: 28 de 542 repos do banco real têm nome != pasta (ex.: rapidsai/node
    salvo como 'node-rapids') — o CHANGELOG nunca era gravado para eles; homônimos
    (`widgets` x `widgets__bob`, identidade da etapa 2) podiam receber o CHANGELOG do
    outro repo;
  - escape de caminho: nome '..' gravava CHANGELOG.md na raiz do projeto; nome absoluto,
    em qualquer diretório existente (o conteúdo são mensagens de commit do atacante).

FIX: a pasta vem da identidade Reversa do repo (basename de `reversa_artifacts_dir`;
senão `resolver_identidade(url)` do orquestrador; senão `_safe_repo_name(url)`) e
`_escrever_changelog` só grava numa pasta que seja filha DIRETA de sdd_base.
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

COMMITS = ["c1: feat alpha", "c2: fix beta"]


@pytest.fixture
def banco(tmp_path, monkeypatch):
    import backend.database as db_mod
    engine = create_engine(f"sqlite:///{tmp_path / 'cl.db'}", connect_args={"check_same_thread": False})
    db_mod.Base.metadata.create_all(bind=engine)
    sessao = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(db_mod, "SessionLocal", sessao)
    return sessao


@pytest.fixture
def orquestrador(tmp_path, monkeypatch):
    """Orquestrador REAL (resolver_identidade de verdade) sobre um sdd_base temporário."""
    import backend.reversa_orchestrator as ro
    orch = ro.ReversaOrchestrator(workspace_dir=tmp_path / "ws", sdd_base=tmp_path / "raiz" / "sdd",
                                  state_base=tmp_path / "state")
    monkeypatch.setattr(ro, "get_default_orchestrator", lambda: orch)
    return orch


@pytest.fixture
def externos(monkeypatch):
    import backend.app as app_mod
    import backend.config as cfg
    monkeypatch.setattr(cfg, "AUTO_REVERSA", False)
    monkeypatch.setattr(app_mod, "get_latest_commit", lambda url: "sha-novo")
    monkeypatch.setattr(app_mod, "get_commits_since", lambda url, prev: list(COMMITS))
    monkeypatch.setattr(app_mod, "read_local_context", lambda base_path=None: "ctx")
    monkeypatch.setattr(app_mod, "analyze_updates", lambda nome, commits, ctx: {
        "data": {"resumo_mudancas": "x", "impacto_nos_projetos": "y", "acao_recomendada": "z"}})
    return app_mod


def _add(sessao, **kw):
    import backend.database as db_mod
    db = sessao()
    try:
        db.add(db_mod.RepositorioAnalisado(hash_ultimo_commit="sha-antigo", **kw))
        db.commit()
    finally:
        db.close()


def _rodar(app_mod):
    from backend.state import active_tasks
    tid = f"t-etapa3-cl-{uuid.uuid4().hex[:8]}"
    try:
        app_mod.check_updates_runner(tid)
        return dict(active_tasks[tid])
    finally:
        active_tasks.pop(tid, None)


def test_changelog_vai_para_a_pasta_da_url_mesmo_com_nome_do_llm_diferente(banco, orquestrador, externos):
    (orquestrador.sdd_base / "node").mkdir(parents=True)
    _add(banco, url="https://github.com/rapidsai/node", nome="node-rapids")

    assert _rodar(externos)["status"] == "completed"

    cl = orquestrador.sdd_base / "node" / "CHANGELOG.md"
    assert cl.exists(), "CHANGELOG não gravado na pasta de artefatos do repo"
    assert "c1: feat alpha" in cl.read_text(encoding="utf-8")
    assert not (orquestrador.sdd_base / "node-rapids").exists()


def test_changelog_de_homonimo_vai_para_a_pasta_do_proprio_repo(banco, orquestrador, externos):
    """bob/widgets tem a pasta `widgets__bob` (identidade da etapa 2); `widgets` é da alice."""
    (orquestrador.sdd_base / "widgets").mkdir(parents=True)
    (orquestrador.sdd_base / "widgets__bob").mkdir()
    _add(banco, url="https://github.com/bob/widgets", nome="widgets",
         reversa_artifacts_dir=str(orquestrador.sdd_base / "widgets__bob"))

    _rodar(externos)

    assert (orquestrador.sdd_base / "widgets__bob" / "CHANGELOG.md").exists()
    assert not (orquestrador.sdd_base / "widgets" / "CHANGELOG.md").exists(), \
        "commits do bob gravados no CHANGELOG da alice"


def test_changelog_de_homonimo_sem_reversa_nao_usa_a_pasta_do_outro(banco, orquestrador, externos):
    """Sem reversa_artifacts_dir, a identidade vem do orquestrador: a pasta `widgets`
    pertence à alice (manifest), então bob/widgets (sem RE ainda) não grava nada."""
    import json
    pasta_alice = orquestrador.sdd_base / "widgets"
    pasta_alice.mkdir(parents=True)
    (pasta_alice / "manifest.json").write_text(
        json.dumps({"source": {"source_url": "https://github.com/alice/widgets"}}), encoding="utf-8")
    _add(banco, url="https://github.com/bob/widgets", nome="widgets")

    _rodar(externos)

    assert not (pasta_alice / "CHANGELOG.md").exists()


@pytest.mark.parametrize("nome_llm", ["..", "ABSOLUTO"])
def test_nome_do_llm_nunca_leva_o_changelog_para_fora_de_sdd_base(banco, orquestrador, externos, tmp_path, nome_llm):
    alvo_fora = tmp_path / "fora"
    alvo_fora.mkdir()
    nome = str(alvo_fora) if nome_llm == "ABSOLUTO" else nome_llm
    _add(banco, url="https://github.com/acme/escape", nome=nome)

    _rodar(externos)

    raiz = orquestrador.sdd_base.parent  # pai de sdd_base ('..')
    assert not (raiz / "CHANGELOG.md").exists(), "CHANGELOG gravado FORA de sdd_base via '..'"
    assert not (alvo_fora / "CHANGELOG.md").exists(), "CHANGELOG gravado num diretório absoluto"


@pytest.mark.parametrize("nome", ["..", ".", "a/../..", "sub/dir"])
def test_escrever_changelog_so_grava_em_filha_direta_de_sdd_base(tmp_path, nome):
    from backend.app import _escrever_changelog
    sdd = tmp_path / "sdd"
    (sdd / "sub" / "dir").mkdir(parents=True)
    assert _escrever_changelog(sdd, nome, COMMITS) is False
    assert not (tmp_path / "CHANGELOG.md").exists()
    assert not (sdd / "CHANGELOG.md").exists()
    assert not (sdd / "sub" / "dir" / "CHANGELOG.md").exists()


def test_escrever_changelog_caminho_absoluto_e_recusado(tmp_path):
    from backend.app import _escrever_changelog
    sdd = tmp_path / "sdd"
    sdd.mkdir()
    outro = tmp_path / "outro"
    outro.mkdir()
    assert _escrever_changelog(sdd, str(outro), COMMITS) is False
    assert not (outro / "CHANGELOG.md").exists()
