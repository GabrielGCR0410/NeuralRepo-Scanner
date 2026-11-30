"""Testes TDD para Sprint 19 — Análise Profunda de Sistemas Locais."""
from __future__ import annotations

import textwrap
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.local_surveyor import safe_local_path, survey_local_directory


# ---------------------------------------------------------------------
# safe_local_path
# ---------------------------------------------------------------------

def _h(caminho: str) -> str:
    import hashlib
    return hashlib.sha1(caminho.encode("utf-8")).hexdigest()[:8]


# Etapa 4 (brokers#20): caminho com espaço/'_'/caractere removido ganha o sufixo
# de hash — 'D:/foo/bar baz' e 'a$b|c?d' davam o mesmo token de 'D:/foo/bar_baz'
# e 'D:/abcd'. Os demais exemplos continuam idênticos.
@pytest.mark.parametrize("inp,expected", [
    ("D:/foo/bar baz", "D_foo_bar_baz_" + _h("D:/foo/bar baz")),
    ("/home/user/proj", "home_user_proj"),
    ("./relative", "._relative"),
    ("simple", "simple"),
    ("", "anonymous"),
    ("a$b|c?d", "abcd_" + _h("a$b|c?d")),
])
def test_safe_local_path(inp, expected):
    assert safe_local_path(inp) == expected


# ---------------------------------------------------------------------
# Helpers para criar projetos sintéticos
# ---------------------------------------------------------------------

def _make_file(d: Path, rel: str, content: str = "") -> Path:
    f = d / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(content, encoding="utf-8")
    return f


# ---------------------------------------------------------------------
# Erros
# ---------------------------------------------------------------------

def test_survey_path_inexistente_retorna_erro(tmp_path: Path):
    result = survey_local_directory(tmp_path / "nao_existe")
    assert "error" in result
    assert "não existe" in result["error"] or "não é diretório" in result["error"]


def test_survey_arquivo_em_vez_de_dir_retorna_erro(tmp_path: Path):
    f = tmp_path / "arquivo.txt"
    f.write_text("x", encoding="utf-8")
    result = survey_local_directory(f)
    assert "error" in result


# ---------------------------------------------------------------------
# Auto-detecção de project_type
# ---------------------------------------------------------------------

def test_project_type_web(tmp_path: Path):
    """Projeto com index.html + package.json deve ser detectado como 'web'."""
    _make_file(tmp_path, "package.json", '{"name": "x"}')
    _make_file(tmp_path, "index.html", "<html></html>")
    _make_file(tmp_path, "src/app.js", "console.log(1)")
    assert survey_local_directory(tmp_path)["project_type"] == "web"


def test_project_type_skill(tmp_path: Path):
    """SKILL.md na raiz deve sinalizar 'skill'."""
    _make_file(tmp_path, "SKILL.md", "# Skill")
    _make_file(tmp_path, "tool.json", "{}")
    assert survey_local_directory(tmp_path)["project_type"] == "skill"


def test_project_type_mobile_android(tmp_path: Path):
    _make_file(tmp_path, "AndroidManifest.xml", "<manifest/>")
    assert survey_local_directory(tmp_path)["project_type"] == "mobile"


def test_project_type_pipeline(tmp_path: Path):
    """dags/ + airflow.cfg deve ser 'pipeline'."""
    _make_file(tmp_path, "airflow.cfg", "[core]")
    _make_file(tmp_path, "dags/sample_dag.py", "dag = ...")
    assert survey_local_directory(tmp_path)["project_type"] == "pipeline"


def test_project_type_documents(tmp_path: Path):
    """Pasta com 90%+ docs e <10% código deve virar 'documents'."""
    for i in range(8):
        _make_file(tmp_path, f"doc_{i}.md", "# Doc")
    # Zero arquivos de código
    result = survey_local_directory(tmp_path)
    assert result["project_type"] == "documents"


def test_project_type_library(tmp_path: Path):
    """pyproject.toml sem scripts deve ser 'library'."""
    _make_file(tmp_path, "pyproject.toml", "[project]\nname = 'mylib'")
    _make_file(tmp_path, "src/mylib/__init__.py", "")
    assert survey_local_directory(tmp_path)["project_type"] == "library"


def test_project_type_mixed_quando_indeterminado(tmp_path: Path):
    """Pasta sem marcadores conhecidos cai em 'mixed'."""
    _make_file(tmp_path, "main.py", "print(1)")
    _make_file(tmp_path, "lib.py", "x = 1")
    assert survey_local_directory(tmp_path)["project_type"] in ("mixed", "library")


# ---------------------------------------------------------------------
# Inventário (assets, configs, schemas, docs, api specs)
# ---------------------------------------------------------------------

def test_detecta_assets_quando_incluir_assets_true(tmp_path: Path):
    _make_file(tmp_path, "logo.png", "PNG")
    _make_file(tmp_path, "video.mp4", "MP4")
    _make_file(tmp_path, "font.ttf", "TTF")
    _make_file(tmp_path, "favicon.ico", "ICO")
    result = survey_local_directory(tmp_path, incluir_assets=True)
    assets = result["assets"]
    assert "logo.png" in assets["images"] or any("logo.png" in p for p in assets["images"])
    assert any("video.mp4" in p for p in assets["videos"])
    assert any("font.ttf" in p for p in assets["fonts"])
    assert any("favicon.ico" in p for p in assets["icons"])  # icons separado


def test_pula_assets_quando_incluir_assets_false(tmp_path: Path):
    _make_file(tmp_path, "logo.png", "PNG")
    result = survey_local_directory(tmp_path, incluir_assets=False)
    # Quando False, todas as listas de assets ficam vazias
    for tipo, items in result["assets"].items():
        assert items == [], f"assets[{tipo}] deveria estar vazio, veio {items}"


def test_detecta_db_schemas(tmp_path: Path):
    _make_file(tmp_path, "schema.sql", "CREATE TABLE users;")
    _make_file(tmp_path, "prisma/schema.prisma", "model User {}")
    _make_file(tmp_path, "app/models.py", "class User: pass")
    _make_file(tmp_path, "migrations/0001_initial.sql", "ALTER ...")
    result = survey_local_directory(tmp_path)
    kinds = {d["kind"] for d in result["db_schemas"]}
    assert "sql" in kinds
    assert "prisma" in kinds
    assert "orm-python" in kinds


def test_detecta_api_specs(tmp_path: Path):
    _make_file(tmp_path, "openapi.yaml", "openapi: 3.0")
    _make_file(tmp_path, "schema.proto", "syntax = 'proto3'")
    _make_file(tmp_path, "api.graphql", "type Query {}")
    result = survey_local_directory(tmp_path)
    kinds = {a["kind"] for a in result["api_specs"]}
    assert "openapi" in kinds
    assert "protobuf" in kinds
    assert "graphql" in kinds


def test_detecta_configs(tmp_path: Path):
    _make_file(tmp_path, ".env", "FOO=bar")
    _make_file(tmp_path, ".env.local", "X=y")
    _make_file(tmp_path, "appsettings.Production.json", "{}")
    _make_file(tmp_path, "pyproject.toml", "[project]")
    result = survey_local_directory(tmp_path)
    paths = {c["path"] for c in result["configs"]}
    assert ".env" in paths
    assert ".env.local" in paths
    assert "appsettings.Production.json" in paths
    assert "pyproject.toml" in paths


def test_detecta_loose_docs_na_raiz_e_em_docs(tmp_path: Path):
    _make_file(tmp_path, "README.md", "# Hi")
    _make_file(tmp_path, "CHANGELOG.md", "## v1")
    _make_file(tmp_path, "docs/guide.rst", "Guide")
    _make_file(tmp_path, "src/inner.md", "should NOT be counted as loose doc")
    result = survey_local_directory(tmp_path)
    paths = {d["path"] for d in result["loose_docs"]}
    assert "README.md" in paths
    assert "CHANGELOG.md" in paths
    assert "docs/guide.rst" in paths
    # src/inner.md NÃO é loose doc (não está em raiz nem em docs/)
    assert "src/inner.md" not in paths


# ---------------------------------------------------------------------
# Contagem por linguagem
# ---------------------------------------------------------------------

def test_code_files_by_lang(tmp_path: Path):
    _make_file(tmp_path, "a.py", "x")
    _make_file(tmp_path, "b.py", "x")
    _make_file(tmp_path, "c.ts", "x")
    _make_file(tmp_path, "d.go", "x")
    result = survey_local_directory(tmp_path)
    assert result["code_files_by_lang"]["python"] == 2
    assert result["code_files_by_lang"]["typescript"] == 1
    assert result["code_files_by_lang"]["go"] == 1


# ---------------------------------------------------------------------
# Tree summary + total_files + truncamento
# ---------------------------------------------------------------------

def test_tree_summary_inclui_root_e_arquivos(tmp_path: Path):
    _make_file(tmp_path, "README.md", "x")
    _make_file(tmp_path, "src/main.py", "x")
    result = survey_local_directory(tmp_path)
    tree = result["tree_summary_md"]
    assert "📁" in tree
    assert "README.md" in tree or "src" in tree


def test_total_files_e_total_size(tmp_path: Path):
    _make_file(tmp_path, "a.txt", "hello")
    _make_file(tmp_path, "b.txt", "world!")
    result = survey_local_directory(tmp_path)
    assert result["total_files"] == 2
    assert result["total_size_bytes"] >= len("hello") + len("world!")


def test_truncamento_quando_excede_max_files(tmp_path: Path):
    for i in range(15):
        _make_file(tmp_path, f"f_{i}.txt", "x")
    result = survey_local_directory(tmp_path, max_files=10)
    assert result["truncated"] is True
    assert result["total_files"] == 10


def test_ignora_dirs_padrao(tmp_path: Path):
    """node_modules e .git devem ser ignorados na varredura."""
    _make_file(tmp_path, "main.py", "x")
    _make_file(tmp_path, "node_modules/lib.js", "x" * 100)
    _make_file(tmp_path, ".git/config", "[core]")
    result = survey_local_directory(tmp_path)
    # Só `main.py` deve ter sido contado
    assert result["total_files"] == 1


# ---------------------------------------------------------------------
# VCS detectado (reusa Sprint 17)
# ---------------------------------------------------------------------

def test_vcs_detectado_git(tmp_path: Path):
    (tmp_path / ".git").mkdir()
    _make_file(tmp_path, "main.py", "x")
    result = survey_local_directory(tmp_path)
    assert result["vcs_detected"] == "git"


def test_vcs_detectado_none_sem_vcs(tmp_path: Path):
    _make_file(tmp_path, "main.py", "x")
    result = survey_local_directory(tmp_path)
    assert result["vcs_detected"] is None


# ---------------------------------------------------------------------
# Endpoint HTTP
# ---------------------------------------------------------------------

def test_endpoint_scan_local_aceita_path(tmp_path: Path, monkeypatch):
    """POST /api/reversa/scan_local com payload mínimo retorna 200 + task_id.

    Sprint 38: sandbox check exige path dentro de PROJECTS_PATH.
    """
    from backend.app import app
    monkeypatch.setattr("backend.config.PROJECTS_PATH", str(tmp_path))
    client = TestClient(app)
    res = client.post(
        "/api/reversa/scan_local",
        json={"path": str(tmp_path), "recursivo": True, "max_files": 100},
    )
    assert res.status_code == 200
    body = res.json()
    assert "task_id" in body
    assert body["path"] == str(tmp_path)


def test_endpoint_scan_local_path_invalido_retorna_400(tmp_path: Path):
    """Sprint 24 (Lote B3): path inexistente deve ser rejeitado SINCRONICAMENTE
    pelo endpoint com HTTP 400, sem agendar background task que falharia depois.
    """
    from backend.app import app
    client = TestClient(app)
    res = client.post(
        "/api/reversa/scan_local",
        json={"path": str(tmp_path / "inexistente"), "max_files": 10},
    )
    assert res.status_code == 400
    detail = res.json().get("detail", "")
    assert "não existe" in detail.lower() or "não é diretório" in detail.lower()


def test_endpoint_scan_local_path_vazio_retorna_400():
    """Sprint 24 (Lote B3): path vazio é rejeitado com 400."""
    from backend.app import app
    client = TestClient(app)
    res = client.post("/api/reversa/scan_local", json={"path": "", "max_files": 10})
    assert res.status_code == 400


def test_route_local_target_default_orch_nao_polui_producao(tmp_path: Path, monkeypatch):
    """bug-to-test (2026-06-11): rodar `route_local_target` com o orquestrador
    DEFAULT não pode gravar no `_reversa_sdd` de PRODUÇÃO.

    Era a origem de ~109 pastas-lixo: `test_endpoint_scan_local_aceita_path`
    executava o BackgroundTask real do `scan_local` com o orquestrador default
    (cujo `sdd_base` = `_reversa_sdd` de produção), deixando uma pasta-lixo por
    run (uma por `--basetemp`). A fixture autouse `_isola_artefatos_reversa`
    (conftest) redireciona `sdd_base`/`workspace_dir`/`state_base` para um tmp —
    aqui provamos que a PRODUÇÃO fica intacta.
    """
    monkeypatch.setenv("ENABLE_DECOMPILERS", "false")  # pasta vazia -> Inventário direto (sem tool externa)
    import backend.reversa_orchestrator as ro
    from backend.unpackers.router import route_local_target
    from backend.local_surveyor import survey_local_directory

    prod_sdd = ro._PROJECT_ROOT / "_reversa_sdd"  # caminho REAL, independente do patch da fixture
    antes = {p.name for p in prod_sdd.iterdir()} if prod_sdd.exists() else set()

    orch = ro.get_default_orchestrator()
    survey = survey_local_directory(str(tmp_path))
    route_local_target(str(tmp_path), survey, orch, "blueprint_only")

    depois = {p.name for p in prod_sdd.iterdir()} if prod_sdd.exists() else set()
    novas = depois - antes
    assert not novas, f"route_local_target poluiu o _reversa_sdd de produção: {sorted(novas)}"


def test_endpoint_analyze_local_path_invalido_retorna_400():
    """Sprint 24 (Lote B3): mesma validação em /api/reversa/analyze_local."""
    from backend.app import app
    client = TestClient(app)
    res = client.post(
        "/api/reversa/analyze_local",
        json={"path": "/path/totalmente/inexistente/xpto", "doc_level": "completo"},
    )
    assert res.status_code == 400


def test_local_scan_runner_nao_quebra_se_task_some(monkeypatch):
    """Regressão: `_local_scan_runner` não levanta KeyError se a task sumir.

    Os *_runner rodam em thread daemon de background. Se um teste (ou o TTL de
    tasks finalizadas) remover a task de `active_tasks` antes de o thread
    escrever o status final, o antigo `active_tasks[task_id].update({...})`
    levantava `KeyError` dentro do thread — virando um
    `PytestUnhandledThreadExceptionWarning`. Com o guard `state.atualizar_task`,
    a escrita é silenciosamente ignorada quando a task já foi descartada.

    Aqui simulamos a remoção concorrente: `survey_local_directory` apaga a task
    e levanta, forçando o caminho do `except` (que era exatamente o site do
    KeyError reportado).
    """
    from backend import app
    from backend.state import active_tasks

    tid = "tid-scan-some-no-meio"

    def fake_survey(*args, **kwargs):
        active_tasks.pop(tid, None)  # remoção concorrente simulada
        raise RuntimeError("falha simulada no survey")

    monkeypatch.setattr(
        "backend.local_surveyor.survey_local_directory", fake_survey, raising=True
    )

    try:
        # Não deve levantar: o guard ignora a escrita quando a task sumiu.
        app._local_scan_runner(
            task_id=tid, path="qualquer", recursivo=False,
            doc_level="blueprint_only", incluir_assets=False, max_files=5,
        )
        # E o runner não recria a task que foi removida.
        assert tid not in active_tasks
    finally:
        # Higiene: a criação inicial persistiu uma linha no SQLite.
        active_tasks.pop(tid, None)
        try:
            from backend.database import SessionLocal, BackgroundTask
            db = SessionLocal()
            db.query(BackgroundTask).filter(BackgroundTask.task_id == tid).delete()
            db.commit()
            db.close()
        except Exception:
            pass
