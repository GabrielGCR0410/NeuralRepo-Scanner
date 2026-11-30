"""Etapa 2 (runners) — varredura de projetos grava TODAS as skills (chave única por skill).

Achado: app-core#2 (o mesmo que data-routers#12, médio).

BUG: scan_projects_runner usava como chave `caminho = join(projeto, basename(arquivo))`,
mas SkillAnalisada.caminho é UNIQUE. Colidiam:
- vários blocos '# Skill:' no MESMO arquivo;
- o layout padrão skills/<a>/SKILL.md e skills/<b>/SKILL.md (mesmo basename).
A busca filtrava por caminho E nome == nome parseado, então errava e fazia INSERT →
IntegrityError UNIQUE. A entrada 'nova' era anexada ao resultado ANTES do commit, então
a skill que falhou aparecia como 'nova' E como erro. Uma re-varredura também falhava: o
nome gravado vem do LLM (data['skill']) e a busca usava o nome parseado. De brinde, no
modo 'todos' skills homônimas de projetos diferentes eram deduplicadas por nome.
"""
from __future__ import annotations

import time
import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

_CORPO = "Esta skill descreve um procedimento detalhado, com passos, exemplos e cuidados. " * 3


def _skill(nome: str) -> str:
    return f"# Skill: {nome}\n{_CORPO}\n"


@pytest.fixture
def banco(tmp_path, monkeypatch):
    import backend.database as db_mod
    engine = create_engine(f"sqlite:///{tmp_path / 'skills.db'}",
                           connect_args={"check_same_thread": False})
    db_mod.Base.metadata.create_all(bind=engine)
    sessao = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(db_mod, "SessionLocal", sessao)
    return sessao


@pytest.fixture
def portfolio(tmp_path, monkeypatch):
    import backend.app as app_mod
    raiz = tmp_path / "portfolio"
    arquivos = {
        # layout padrão: mesmo basename SKILL.md em subpastas diferentes
        "Proj_S/skills/revisor-juridico/SKILL.md": _skill("revisor-juridico"),
        "Proj_S/skills/tradutor-tecnico/SKILL.md": _skill("tradutor-tecnico"),
        # dois blocos '# Skill:' no mesmo arquivo
        "Proj_M/notas.md": _skill("Alpha") + _skill("Beta"),
        # skill homônima em OUTRO projeto (modo 'todos')
        "Proj_T/skills/revisor-juridico/SKILL.md": _skill("revisor-juridico"),
        # skill cuja persistência falha (o LLM devolve skill=None → NOT NULL)
        "Proj_Q/quebrada.md": _skill("Quebrada"),
    }
    for rel, texto in arquivos.items():
        p = raiz / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(texto, encoding="utf-8")
    monkeypatch.setattr(app_mod, "PROJECTS_PATH", str(raiz))
    return raiz


class _OrqFalso:
    def execute_full_pipeline(self, *a, **k):
        return {"status": "Sucesso"}


@pytest.fixture
def stubs(monkeypatch):
    import backend.app as app_mod
    import backend.reversa_orchestrator as orch_mod

    def _analyze_skill(skill, ctx, progress_callback=None):
        nome = skill["nome"]
        return {"data": {
            # nome devolvido pelo LLM ≠ nome parseado (caso real: a re-varredura
            # precisa achar o registro mesmo assim)
            "skill": None if nome == "Quebrada" else f"{nome} (LLM)",
            "projeto_origem": skill["projeto_origem"],
            "descricao_simplificada": "d", "aplicabilidade": "", "cuidados_implementacao": "",
        }}

    monkeypatch.setattr(app_mod, "analyze_skill", _analyze_skill)
    monkeypatch.setattr(app_mod, "read_local_context", lambda base_path=None: "ctx")
    monkeypatch.setattr(app_mod, "extract_projects_from_text", lambda texto: [])
    monkeypatch.setattr(app_mod, "update_project_radar", lambda **k: None)
    monkeypatch.setattr(orch_mod, "get_default_orchestrator", lambda: _OrqFalso())


def _rodar(app_mod, projeto="Todos"):
    from backend.state import active_tasks
    tid = f"t-etapa2-skills-{uuid.uuid4().hex[:8]}"
    try:
        app_mod.scan_projects_runner(tid, projeto)
        task = dict(active_tasks[tid])
    finally:
        info = active_tasks.pop(tid, None) or {}
        rtid = (info.get("result") or {}).get("reversa_task_id")
        if rtid:  # espera a Reversa em background (orquestrador falso) terminar
            fim = time.monotonic() + 10
            while time.monotonic() < fim and (active_tasks.get(rtid) or {}).get("status") == "running":
                time.sleep(0.05)
            active_tasks.pop(rtid, None)
    return task


def _skills_no_banco(sessao) -> list:
    import backend.database as db_mod
    db = sessao()
    try:
        return [(s.caminho, s.nome, s.projeto) for s in db.query(db_mod.SkillAnalisada).all()]
    finally:
        db.close()


_ESPERADAS = sorted(["revisor-juridico", "tradutor-tecnico", "Alpha", "Beta", "revisor-juridico"])


def test_scan_grava_todas_as_skills_e_so_reporta_as_gravadas(banco, portfolio, stubs):
    import backend.app as app_mod
    task = _rodar(app_mod)

    assert task["status"] == "completed", task.get("error")
    res = task["result"]
    assert sorted(s["nome"] for s in res["skills_analisadas"]) == _ESPERADAS
    assert all(s["acao"] == "nova" for s in res["skills_analisadas"])
    # A que falhou no commit aparece SÓ como erro (antes: também como 'nova').
    erros_skill = [e for e in res["errors"] if e["tipo"] == "skill"]
    assert [e["item"] for e in erros_skill] == ["Quebrada"], erros_skill

    no_banco = _skills_no_banco(banco)
    assert len(no_banco) == 5, no_banco
    assert len({c for c, _, _ in no_banco}) == 5  # chave única por skill
    projetos = sorted(p for _, _, p in no_banco)
    assert projetos == ["Proj_M", "Proj_M", "Proj_S", "Proj_S", "Proj_T"]


def test_rescan_reavalia_as_mesmas_skills_sem_duplicar_nem_falhar(banco, portfolio, stubs):
    import backend.app as app_mod
    _rodar(app_mod)
    task = _rodar(app_mod)

    res = task["result"]
    assert sorted(s["nome"] for s in res["skills_analisadas"]) == _ESPERADAS
    assert all(s["acao"] == "reavaliada" for s in res["skills_analisadas"]), res["skills_analisadas"]
    assert [e["item"] for e in res["errors"] if e["tipo"] == "skill"] == ["Quebrada"]
    assert len(_skills_no_banco(banco)) == 5


def test_repo_que_falha_no_commit_nao_e_reportado_como_analisado(banco, portfolio, stubs, monkeypatch):
    """Mesmo padrão no laço de repositórios: só entra em repos_analisados (e na fila da
    Reversa em background) o que foi de fato gravado."""
    import backend.app as app_mod
    (portfolio / "Proj_R").mkdir()
    (portfolio / "Proj_R" / "README.md").write_text(
        "Ver https://github.com/acme/semnome e https://github.com/acme/ok\n", encoding="utf-8")
    monkeypatch.setattr(app_mod, "get_repo_details", lambda url: {"name": url.rsplit("/", 1)[-1]})
    monkeypatch.setattr(app_mod, "analyze_repository", lambda details, ctx, **k: {"data": (
        {"repositorio": details["name"], "descricao_simplificada": "d"})})
    # Falha no commit do repo 'semnome' (NOT NULL). Etapa 3 (data-routers#10): a
    # resposta sem 'repositorio', usada antes como gatilho, deixou de falhar (o nome
    # cai para o da URL) — a falha agora é provocada direto na persistência.
    aplicar_original = app_mod._apply_repo_fields

    def _aplicar(target, data, fonte=None):
        aplicar_original(target, data, fonte=fonte)
        if target.url == "https://github.com/acme/semnome":
            target.nome = None

    monkeypatch.setattr(app_mod, "_apply_repo_fields", _aplicar)

    task = _rodar(app_mod, "Proj_R")

    res = task["result"]
    assert [r["url"] for r in res["repos_analisados"]] == ["https://github.com/acme/ok"]
    assert [e["item"] for e in res["errors"] if e["tipo"] == "repositorio"] == ["https://github.com/acme/semnome"]
