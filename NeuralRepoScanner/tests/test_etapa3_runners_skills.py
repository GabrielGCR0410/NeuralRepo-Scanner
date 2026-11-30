"""Etapa 3 (runners) — skills: descoberta no portfólio real e persistência robusta.

Achados:
- data-routers#3: get_skills_dirs só olhava `<proj>/skills` e scan_all_skills só os
  `*.md` soltos ali. No portfólio real as skills vivem em `<proj>/.agent/skills/<nome>/
  SKILL.md` (3667 arquivos), `<proj>/skills/<nome>/SKILL.md` e `<proj>/<sub>/skills/*.md`
  — POST /api/skills/scan sempre respondia 'Nenhuma skill encontrada'. O projeto também
  era o segmento antes de 'skills' ('.agent'), não o projeto do portfólio.
- data-routers#11: um valor ruim do LLM ("skill": null, seguro em lista, nivel_risco em
  dict) derrubava /api/skills/scan e /api/skills/update_all com 500 e o commit ÚNICO no
  fim perdia TODAS as skills do lote, inclusive as analisadas corretamente.
- data-routers#12 (regressão; corrigido na etapa 2 como app-core#2): um documento com
  vários '# Skill:' no scan de projetos só gravava o 1º (UNIQUE em skills.caminho).
"""
from __future__ import annotations

import time
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


@pytest.fixture
def banco(tmp_path, monkeypatch):
    import backend.database as db_mod
    engine = create_engine(f"sqlite:///{tmp_path / 'skills.db'}", connect_args={"check_same_thread": False})
    db_mod.Base.metadata.create_all(bind=engine)
    sessao = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(db_mod, "SessionLocal", sessao)
    return sessao


@pytest.fixture
def client():
    from backend.app import app
    return TestClient(app)


def _skills_no_banco(sessao) -> dict:
    import backend.database as db_mod
    db = sessao()
    try:
        return {s.caminho: s for s in db.query(db_mod.SkillAnalisada).all()}
    finally:
        db.close()


_CORPO = "Esta skill descreve um procedimento detalhado, com passos, exemplos e cuidados. " * 3


# ---------------------------------------------------------------------------
# data-routers#3 — layouts reais do portfólio
# ---------------------------------------------------------------------------

@pytest.fixture
def portfolio(tmp_path, monkeypatch):
    import backend.config as cfg
    raiz = tmp_path / "portfolio"
    arquivos = {
        "Proj A/.agent/skills/api-patterns/SKILL.md": "# API patterns\n" + _CORPO,
        "Proj A/.agent/skills/doc_writer.md": "# Doc\n" + _CORPO,
        "Proj B/skills/demo-skill/SKILL.md": "# Demo\n" + _CORPO,
        "Proj C/skills/flat_ok.md": "# Flat\n" + _CORPO,
        "IA Juridica/IAJuridica_v1/skills/ACAO_POSSESSORIA.md": "# Ação\n" + _CORPO,
        # não são skills do usuário: dependências e fundo demais
        "Proj D/node_modules/pacote/skills/lixo.md": "# Lixo\n" + _CORPO,
        "Proj E/a/b/c/d/e/skills/fundo.md": "# Fundo\n" + _CORPO,
        # README solto numa subpasta de skill não é skill
        "Proj B/skills/demo-skill/README.md": "leia-me",
    }
    for rel, texto in arquivos.items():
        p = raiz / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(texto, encoding="utf-8")
    monkeypatch.setattr(cfg, "PROJECTS_PATH", str(raiz))
    return raiz


_ESPERADAS = sorted([
    ("IA Juridica", "Acao Possessoria"),
    ("Proj A", "api-patterns"),
    ("Proj A", "Doc Writer"),
    ("Proj B", "demo-skill"),
    ("Proj C", "Flat Ok"),
])


def test_scan_all_skills_encontra_os_layouts_do_portfolio(portfolio):
    from backend.skills_scanner import scan_all_skills
    achadas = scan_all_skills()
    assert sorted((s["projeto"], s["nome"]) for s in achadas) == _ESPERADAS
    for s in achadas:
        assert s["conteudo"].strip(), s
        assert s["caminho"].startswith(str(portfolio))


def test_get_skill_by_path_usa_o_mesmo_nome_e_projeto_do_scan(portfolio):
    from backend.skills_scanner import get_skill_by_path, scan_all_skills
    for s in scan_all_skills():
        relida = get_skill_by_path(s["caminho"])
        assert (relida["nome"], relida["projeto"]) == (s["nome"], s["projeto"])


def test_post_skills_scan_analisa_as_skills_do_portfolio(client, banco, portfolio, monkeypatch):
    import backend.routers.skills as skills_mod
    analisadas: list = []
    monkeypatch.setattr(skills_mod, "read_local_context", lambda base_path=None: "ctx")
    monkeypatch.setattr(skills_mod, "analyze_skill", lambda sd, ctx: analisadas.append(sd["nome"]) or {
        "success": True, "data": {"skill": sd["nome"], "descricao_simplificada": "d"}})

    r = client.post("/api/skills/scan")
    assert r.status_code == 200, r.text
    assert r.json()["scanned"] == len(_ESPERADAS), r.json()
    assert sorted(analisadas) == sorted(n for _, n in _ESPERADAS)
    assert len(_skills_no_banco(banco)) == len(_ESPERADAS)


# ---------------------------------------------------------------------------
# data-routers#11 — valor ruim do LLM não derruba o lote
# ---------------------------------------------------------------------------

def _duas_skills(tmp_path) -> list[dict]:
    return [
        {"nome": "boa", "arquivo": "boa.md", "projeto": "P", "caminho": str(tmp_path / "boa.md"), "conteudo": _CORPO},
        {"nome": "ruim", "arquivo": "ruim.md", "projeto": "P", "caminho": str(tmp_path / "ruim.md"), "conteudo": _CORPO},
    ]


def _analise(ruim: dict):
    def _fake(sd, ctx):
        base = {"skill": sd["nome"], "projeto_origem": "P", "descricao_simplificada": f"desc {sd['nome']}",
                "seguro": "Sim", "nivel_risco": "Baixo", "observacoes_seguranca": "", "aplicabilidade": "",
                "cuidados_implementacao": ""}
        if sd["nome"] == "ruim":
            base.update(ruim)
        return {"success": True, "data": base}
    return _fake


_RUINS = [{"skill": None}, {"seguro": ["Sim"]}, {"nivel_risco": {"x": 1}}, {"projeto_origem": ["P", "Q"]}]


@pytest.mark.parametrize("ruim", _RUINS)
def test_scan_skills_valor_ruim_do_llm_nao_derruba_o_lote(client, banco, tmp_path, monkeypatch, ruim):
    import backend.routers.skills as skills_mod
    monkeypatch.setattr(skills_mod, "scan_all_skills", lambda: _duas_skills(tmp_path))
    monkeypatch.setattr(skills_mod, "read_local_context", lambda base_path=None: "ctx")
    monkeypatch.setattr(skills_mod, "analyze_skill", _analise(ruim))

    r = client.post("/api/skills/scan")
    assert r.status_code == 200, r.text
    salvas = _skills_no_banco(banco)
    assert str(tmp_path / "boa.md") in salvas, "a skill boa foi perdida junto com a ruim"
    ruim_salva = salvas.get(str(tmp_path / "ruim.md"))
    assert ruim_salva is not None and ruim_salva.nome, "valor coagível do LLM deveria ser gravado"
    assert all(isinstance(getattr(ruim_salva, c), str)
               for c in ("nome", "projeto", "seguro", "nivel_risco", "descricao"))


def test_scan_skills_falha_de_commit_isolada_por_skill(client, banco, tmp_path, monkeypatch):
    """Uma skill que não pode ser gravada vira erro SÓ dela; as outras ficam salvas."""
    import backend.routers.skills as skills_mod
    skills = _duas_skills(tmp_path)
    skills[1]["caminho"] = None  # NOT NULL em skills.caminho -> falha no commit
    skills.append({"nome": "terceira", "arquivo": "t.md", "projeto": "P",
                   "caminho": str(tmp_path / "t.md"), "conteudo": _CORPO})
    monkeypatch.setattr(skills_mod, "scan_all_skills", lambda: skills)
    monkeypatch.setattr(skills_mod, "read_local_context", lambda base_path=None: "ctx")
    monkeypatch.setattr(skills_mod, "analyze_skill", _analise({}))

    r = client.post("/api/skills/scan")
    assert r.status_code == 200, r.text
    corpo = r.json()
    assert corpo["scanned"] == 2
    assert [e["skill"] for e in corpo["errors"]] == ["ruim"]
    assert set(_skills_no_banco(banco)) == {str(tmp_path / "boa.md"), str(tmp_path / "t.md")}


@pytest.mark.parametrize("ruim", _RUINS)
def test_update_all_skills_valor_ruim_nao_perde_o_lote(client, banco, tmp_path, monkeypatch, ruim):
    import backend.database as db_mod
    import backend.routers.skills as skills_mod
    skills = _duas_skills(tmp_path)
    db = banco()
    try:
        for s in skills:
            db.add(db_mod.SkillAnalisada(caminho=s["caminho"], nome=s["nome"], projeto="P", descricao="velha"))
        db.commit()
    finally:
        db.close()
    por_caminho = {s["caminho"]: s for s in skills}
    monkeypatch.setattr(skills_mod, "get_skill_by_path", lambda c: por_caminho.get(c))
    monkeypatch.setattr(skills_mod, "read_local_context", lambda base_path=None: "ctx")
    monkeypatch.setattr(skills_mod, "analyze_skill", _analise(ruim))

    r = client.post("/api/skills/update_all")
    assert r.status_code == 200, r.text
    salvas = _skills_no_banco(banco)
    assert salvas[str(tmp_path / "boa.md")].descricao == "desc boa", "a reavaliação boa foi perdida"
    assert salvas[str(tmp_path / "ruim.md")].nome  # nome nunca vira NULL


# ---------------------------------------------------------------------------
# data-routers#12 — vários '# Skill:' no mesmo documento (regressão)
# ---------------------------------------------------------------------------

def test_scan_projects_grava_todas_as_skills_de_um_documento(client, banco, tmp_path, monkeypatch):
    import backend.app as app_mod
    import backend.reversa_orchestrator as orch_mod
    import backend.routers.projects as proj_mod
    from backend.state import active_tasks

    raiz = tmp_path / "portfolio"
    (raiz / "P").mkdir(parents=True)
    (raiz / "P" / "skills_doc.md").write_text(
        f"# Skill: Alfa\n{_CORPO}\n\n# Skill: Beta\n{_CORPO}\n", encoding="utf-8")
    monkeypatch.setattr(proj_mod, "PROJECTS_PATH", str(raiz))
    monkeypatch.setattr(app_mod, "PROJECTS_PATH", str(raiz))
    monkeypatch.setattr(app_mod, "read_local_context", lambda base_path=None: "ctx")
    monkeypatch.setattr(app_mod, "extract_projects_from_text", lambda texto: [])
    monkeypatch.setattr(app_mod, "update_project_radar", lambda **k: None)
    monkeypatch.setattr(app_mod, "analyze_skill", lambda sk, ctx, progress_callback=None: {
        "success": True, "data": {"skill": sk["nome"], "descricao_simplificada": "d"}})

    class _Orq:
        def execute_full_pipeline(self, *a, **k):
            return {"status": "Erro", "error": "stub"}

    monkeypatch.setattr(orch_mod, "get_default_orchestrator", lambda: _Orq())

    for rodada, acao in ((1, "nova"), (2, "reavaliada")):
        r = client.post("/api/scan_projects", json={"project": "P"})
        assert r.status_code == 200, r.text
        tid = r.json()["task_id"]
        task = active_tasks.pop(tid)
        rtid = (task.get("result") or {}).get("reversa_task_id")
        if rtid:
            fim = time.monotonic() + 10
            while time.monotonic() < fim and (active_tasks.get(rtid) or {}).get("status") == "running":
                time.sleep(0.05)
            active_tasks.pop(rtid, None)
        res = task["result"]
        assert sorted((s["nome"], s["acao"]) for s in res["skills_analisadas"]) == [("Alfa", acao), ("Beta", acao)]
        assert [e for e in res["errors"] if e["tipo"] == "skill"] == [], res["errors"]

    assert sorted(s.nome for s in _skills_no_banco(banco).values()) == ["Alfa", "Beta"]
