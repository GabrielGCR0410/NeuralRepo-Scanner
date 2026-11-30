"""Etapa 4 (runners) — skills locais (achados baixos).

Achados:
- data-routers#21: `SKILLS_DIRS` (proxy de compatibilidade em config.py) guardava a
  lista de pastas da 1ª leitura para sempre — projeto criado depois não era visto até
  reiniciar. (O consumidor real, `scan_all_skills`, já passou a chamar
  `get_skills_dirs()` a cada varredura na etapa 3 — data-routers#3.)
- data-routers#22: `_extract_project_name` usava o PRIMEIRO segmento 'skills' do
  caminho: com um ancestral chamado 'skills' (`D:\\skills\\Proj\\skills`) o projeto
  virava 'D:'.
- data-routers#13: POST /api/skills/update_all nunca reavaliava skills importadas por
  'Escanear projeto' (caminho relativo `<proj>/<arquivo>#<skill>`) nem por 'Analisar
  arquivo' (`upload://...`): todas falhavam com 'Arquivo não encontrado no disco.'
"""
from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

_CORPO = "Esta skill descreve um procedimento detalhado, com passos, exemplos e cuidados. " * 3


@pytest.fixture
def banco(tmp_path, monkeypatch):
    import backend.database as db_mod
    engine = create_engine(f"sqlite:///{tmp_path / 'skills4.db'}", connect_args={"check_same_thread": False})
    db_mod.Base.metadata.create_all(bind=engine)
    sessao = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(db_mod, "SessionLocal", sessao)
    return sessao


@pytest.fixture
def client():
    from backend.app import app
    return TestClient(app)


@pytest.fixture
def portfolio(tmp_path, monkeypatch):
    import backend.app as app_mod
    import backend.config as cfg
    raiz = tmp_path / "portfolio"
    (raiz / "ProjA" / "skills").mkdir(parents=True)
    (raiz / "ProjA" / "skills" / "primeira.md").write_text("# Primeira\n" + _CORPO, encoding="utf-8")
    monkeypatch.setattr(cfg, "PROJECTS_PATH", str(raiz))
    monkeypatch.setattr(app_mod, "PROJECTS_PATH", str(raiz))
    return raiz


# ---------------------------------------------------------------------------
# data-routers#21 — projeto criado depois da 1ª varredura
# ---------------------------------------------------------------------------

def test_scan_de_skills_ve_projeto_criado_depois(client, banco, portfolio, monkeypatch):
    import backend.routers.skills as skills_mod
    analisadas: list = []
    monkeypatch.setattr(skills_mod, "read_local_context", lambda base_path=None: "ctx")
    monkeypatch.setattr(skills_mod, "analyze_skill", lambda sd, ctx: analisadas.append((sd["projeto"], sd["nome"])) or {
        "success": True, "data": {"skill": sd["nome"], "descricao_simplificada": "d"}})

    assert client.post("/api/skills/scan").json()["scanned"] == 1
    (portfolio / "ProjNovo" / "skills").mkdir(parents=True)
    (portfolio / "ProjNovo" / "skills" / "nova.md").write_text("# Nova\n" + _CORPO, encoding="utf-8")
    assert client.post("/api/skills/scan").json()["scanned"] == 2
    assert ("ProjNovo", "Nova") in analisadas


def test_skills_dirs_de_compatibilidade_nao_fica_velho(portfolio):
    from backend.config import SKILLS_DIRS
    assert any("ProjA" in d for d in SKILLS_DIRS)
    (portfolio / "ProjNovo" / "skills").mkdir(parents=True)
    assert any("ProjNovo" in d for d in SKILLS_DIRS), "SKILLS_DIRS guardou a lista da 1ª leitura"
    assert len(SKILLS_DIRS) == 2 and "ProjNovo" in os.path.basename(os.path.dirname(SKILLS_DIRS[1]))


# ---------------------------------------------------------------------------
# data-routers#22 — ancestral chamado 'skills'
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("caminho, esperado", [
    (r"D:\skills\Proj\skills", "Proj"),
    ("/srv/skills/Projetos/MeuProjeto/skills", "MeuProjeto"),
    (r"D:\Projetos\Proj\skills", "Proj"),
    (r"D:\Projetos\Proj\.agent\skills", "Proj"),
])
def test_extract_project_name_fora_de_projects_path_usa_o_ultimo_skills(portfolio, caminho, esperado):
    from backend.skills_scanner import _extract_project_name
    assert _extract_project_name(caminho) == esperado


def test_projects_path_com_ancestral_skills(tmp_path, monkeypatch):
    import backend.config as cfg
    from backend.skills_scanner import get_skill_by_path, scan_all_skills
    raiz = tmp_path / "skills" / "Projetos"
    (raiz / "MeuProjeto" / "skills").mkdir(parents=True)
    arquivo = raiz / "MeuProjeto" / "skills" / "deploy_seguro.md"
    arquivo.write_text("# Deploy\n" + _CORPO, encoding="utf-8")
    monkeypatch.setattr(cfg, "PROJECTS_PATH", str(raiz))
    assert [s["projeto"] for s in scan_all_skills()] == ["MeuProjeto"]
    assert get_skill_by_path(str(arquivo))["projeto"] == "MeuProjeto"


# ---------------------------------------------------------------------------
# data-routers#13 — reavaliar skills importadas de documentos
# ---------------------------------------------------------------------------

def _gravar_skill(sessao, caminho: str, nome: str, projeto: str = "P") -> None:
    import backend.database as db_mod
    db = sessao()
    try:
        db.add(db_mod.SkillAnalisada(caminho=caminho, nome=nome, projeto=projeto, descricao="velha"))
        db.commit()
    finally:
        db.close()


def _skills(sessao) -> dict:
    import backend.database as db_mod
    db = sessao()
    try:
        return {s.caminho: (s.nome, s.descricao) for s in db.query(db_mod.SkillAnalisada).all()}
    finally:
        db.close()


@pytest.fixture
def llm_skill(monkeypatch):
    import backend.routers.skills as skills_mod
    vistas: list = []
    monkeypatch.setattr(skills_mod, "read_local_context", lambda base_path=None: "ctx")

    def _fake(sd, ctx):
        vistas.append(sd)
        return {"success": True, "data": {"skill": sd["nome"], "descricao_simplificada": f"nova: {sd['nome']}",
                                          "projeto_origem": sd.get("projeto")}}
    monkeypatch.setattr(skills_mod, "analyze_skill", _fake)
    return vistas


def test_update_all_reavalia_skill_do_scan_de_projetos(client, banco, portfolio, llm_skill):
    doc = portfolio / "ProjA" / "docs" / "skills_doc.md"
    doc.parent.mkdir(parents=True)
    doc.write_text(f"# Skill: Alfa\n{_CORPO}\n\n# Skill: Beta\n{_CORPO}\n", encoding="utf-8")
    chave = os.path.join("ProjA", "docs", "skills_doc.md") + "#Beta"  # formato do scan_projects_runner
    _gravar_skill(banco, chave, "Beta")

    r = client.post("/api/skills/update_all")
    assert r.status_code == 200, r.text
    corpo = r.json()
    assert corpo["updated"] == 1, corpo
    assert corpo["errors"] == []
    assert _skills(banco)[chave] == ("Beta", "nova: Beta")
    sd = llm_skill[0]
    assert sd["nome"] == "Beta" and sd["projeto"] == "ProjA"
    assert "# Skill: Beta" in sd["conteudo"] and "# Skill: Alfa" not in sd["conteudo"]


def test_update_all_skill_legada_do_scan_de_projetos(client, banco, portfolio, llm_skill):
    """Linhas antigas do scan_projects: '<proj>/<basename>' sem '#<skill>'."""
    (portfolio / "ProjA" / "skill_unica.md").write_text(f"# Skill: Gama\n{_CORPO}\n", encoding="utf-8")
    chave = os.path.join("ProjA", "skill_unica.md")
    _gravar_skill(banco, chave, "Gama")

    corpo = client.post("/api/skills/update_all").json()
    assert corpo["updated"] == 1 and corpo["errors"] == [], corpo
    assert _skills(banco)[chave][1] == "nova: Gama"


def test_update_all_skill_de_upload_nao_e_erro_de_arquivo(client, banco, portfolio, llm_skill):
    _gravar_skill(banco, "upload://doc.pdf/Alfa", "Alfa", projeto="Arquivo Enviado")

    corpo = client.post("/api/skills/update_all").json()
    assert corpo["updated"] == 0
    assert corpo["errors"] == [], "skill de documento enviado não é 'arquivo não encontrado'"
    assert [i["skill"] for i in corpo["nao_reavaliaveis"]] == ["Alfa"]
    assert "reenvie" in corpo["nao_reavaliaveis"][0]["motivo"].lower()
    assert "não são reavaliáveis" in corpo["message"] or "não é reavaliável" in corpo["message"]
    assert llm_skill == []


def test_update_all_skill_sumida_continua_erro_claro(client, banco, portfolio, llm_skill):
    _gravar_skill(banco, os.path.join("ProjA", "sumiu.md") + "#Delta", "Delta")
    _gravar_skill(banco, str(portfolio / "ProjA" / "skills" / "apagada.md"), "Apagada")
    (portfolio / "ProjA" / "mudou.md").write_text(f"# Skill: Outra\n{_CORPO}\n", encoding="utf-8")
    _gravar_skill(banco, os.path.join("ProjA", "mudou.md") + "#Epsilon", "Epsilon")

    corpo = client.post("/api/skills/update_all").json()
    erros = {e["skill"]: e["error"] for e in corpo["errors"]}
    assert erros["Delta"] == "Arquivo não encontrado no disco."
    assert erros["Apagada"] == "Arquivo não encontrado no disco."
    assert "Epsilon" in erros["Epsilon"] and "não foi encontrada" in erros["Epsilon"]
    assert llm_skill == []


def test_update_all_nao_le_fora_de_projects_path(client, banco, portfolio, llm_skill, tmp_path):
    fora = tmp_path / "fora.md"
    fora.write_text(f"# Skill: Fora\n{_CORPO}\n", encoding="utf-8")
    _gravar_skill(banco, os.path.join("..", "fora.md") + "#Fora", "Fora")

    corpo = client.post("/api/skills/update_all").json()
    assert corpo["updated"] == 0 and llm_skill == []
