"""Etapa 4 (brokers_arquivos) — update_broker (varredura de startup; GitHub/LLM falsos).

Achados cobertos:

  * brokers#12 — repo cujo commit não se obtém (404, renomeado, privado)
    nunca era carimbado: sem ORDER BY e com limit(20), os MESMOS 20+ repos
    mortos voltavam primeiro em toda rodada e os saudáveis nunca eram
    verificados; e nada ia para `erros`.
  * brokers#13 — com o LLM fora, `analyze_skill` falhava e mesmo assim uma
    SkillAnalisada "stub" (seguro='Indeterminado', risco 'Desconhecido') era
    gravada e contada em `skills_novas`, sem erro — e, como o caminho passava a
    existir no banco, o broker nunca mais a analisava.
"""
from __future__ import annotations

import datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import backend.update_broker as ub
from backend.database import Base, RepositorioAnalisado, SkillAnalisada


@pytest.fixture
def sessao(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'upd.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    Sessao = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(ub, "SessionLocal", Sessao)
    monkeypatch.setattr(ub, "scan_all_skills", lambda: [])
    monkeypatch.setattr(ub, "read_local_context", lambda *a, **k: "")
    yield Sessao
    engine.dispose()


def _repos(Sessao, mortos: int, vivos: int) -> None:
    db = Sessao()
    for i in range(mortos):
        db.add(RepositorioAnalisado(url=f"https://github.com/morto/r{i}", nome=f"morto{i}", fonte="github"))
    for i in range(vivos):
        db.add(RepositorioAnalisado(url=f"https://github.com/vivo/r{i}", nome=f"vivo{i}", fonte="github",
                                    hash_ultimo_commit="SHA"))
    db.commit()
    db.close()


# ---------------------------------------------------------------------
# brokers#12 — repos mortos não monopolizam a rotação
# ---------------------------------------------------------------------
def test_repos_mortos_nao_impedem_a_verificacao_dos_vivos(sessao, monkeypatch):
    _repos(sessao, mortos=25, vivos=10)
    verificados = []
    monkeypatch.setattr(ub, "get_latest_commit",
                        lambda url: verificados.append(url) or (None if "/morto/" in url else "SHA"))

    erros = []
    for _ in range(2):
        erros += ub.update_repos_and_skills()["erros"]

    vivos = {u for u in verificados if "/vivo/" in u}
    assert len(vivos) == 10, "os repos saudáveis têm de entrar na rotação"
    assert len(set(verificados)) == 35 and len(verificados) == 35  # ninguém verificado duas vezes
    assert len(erros) == 25 and all("repo" in e and e["error"] for e in erros)


def test_falha_de_commit_carimba_a_tentativa_e_reporta(sessao, monkeypatch):
    _repos(sessao, mortos=1, vivos=0)
    monkeypatch.setattr(ub, "get_latest_commit", lambda url: None)
    res = ub.update_repos_and_skills()
    assert res["erros"] == [{"repo": "https://github.com/morto/r0",
                             "error": "Não foi possível obter o commit atual."}]
    db = sessao()
    try:
        assert db.query(RepositorioAnalisado).one().ultima_verificacao is not None
    finally:
        db.close()
    # Dentro do intervalo de 7 dias ele não volta.
    res2 = ub.update_repos_and_skills()
    assert res2["erros"] == [] and res2["preview"]["elegiveis"] == 0


def test_rotacao_comeca_pelos_nunca_verificados_e_mais_antigos(sessao, monkeypatch):
    agora = datetime.datetime.now(datetime.timezone.utc)
    db = sessao()
    for i in range(25):  # 25 elegíveis verificados há 30 dias, inseridos primeiro
        db.add(RepositorioAnalisado(url=f"https://github.com/antigo/r{i}", nome=f"a{i}", fonte="github",
                                    ultima_verificacao=agora - datetime.timedelta(days=30)))
    db.add(RepositorioAnalisado(url="https://github.com/novo/nunca", nome="nunca", fonte="github"))
    db.commit()
    db.close()
    verificados = []
    monkeypatch.setattr(ub, "get_latest_commit", lambda url: verificados.append(url) or "SHA")
    ub.update_repos_and_skills()
    assert verificados[0] == "https://github.com/novo/nunca"
    assert len(verificados) == 20


# ---------------------------------------------------------------------
# brokers#13 — falha da análise de skill não grava stub
# ---------------------------------------------------------------------
_SKILL = {"caminho": "Proj/skills/sk.md", "nome": "Sk", "projeto": "Proj", "conteudo": "x" * 200}


def test_llm_fora_nao_grava_stub_e_a_proxima_rodada_analisa(sessao, monkeypatch):
    monkeypatch.setattr(ub, "scan_all_skills", lambda: [dict(_SKILL)])
    llm = {"ok": False, "chamadas": 0}

    def _analisa(skill, ctx):
        llm["chamadas"] += 1
        if not llm["ok"]:
            return {"error": "LLM indisponível"}
        return {"success": True, "data": {"descricao_simplificada": "Resume PDFs", "seguro": "Sim",
                                          "nivel_risco": "Baixo"}}

    monkeypatch.setattr(ub, "analyze_skill", _analisa)

    r1 = ub.update_repos_and_skills()
    assert r1["skills_novas"] == 0
    assert r1["erros"] == [{"skill": "Proj/skills/sk.md", "error": "LLM indisponível"}]
    db = sessao()
    try:
        assert db.query(SkillAnalisada).count() == 0
    finally:
        db.close()

    llm["ok"] = True
    r2 = ub.update_repos_and_skills()
    assert r2["skills_novas"] == 1 and r2["erros"] == [] and llm["chamadas"] == 2
    db = sessao()
    try:
        sk = db.query(SkillAnalisada).one()
        assert (sk.descricao, sk.seguro, sk.nivel_risco) == ("Resume PDFs", "Sim", "Baixo")
    finally:
        db.close()
