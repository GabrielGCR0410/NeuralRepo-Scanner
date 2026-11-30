"""Etapa 4 (brokers_arquivos) — local_surveyor / project_scanner (pastas em tmp).

Achados cobertos:

  * brokers#19 — `_detect_project_type` classificava como 'pipeline' (de
    dados) QUALQUER repo com `.github/workflows/` (CI) e qualquer caminho que
    contivesse a substring 'dags/' ('mydags/'), antes das checagens
    web/cli/library.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from backend.local_surveyor import survey_local_directory


def _arq(raiz: Path, rel: str, conteudo: str = "x") -> None:
    f = raiz / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(conteudo, encoding="utf-8")


_CI = ".github/workflows/ci.yml"


# ---------------------------------------------------------------------
# brokers#19 — CI não é pipeline de dados
# ---------------------------------------------------------------------
@pytest.mark.parametrize("arquivos,esperado", [
    ({"pyproject.toml": "[project]\nname='x'", "src/x/__init__.py": "", _CI: "on: push"}, "library"),
    ({"index.html": "<html>", "package.json": "{}", "src/app.js": "", _CI: "on: push"}, "web"),
    ({"main.go": "package main", _CI: "on: push"}, "cli"),
    ({"next.config.js": "", "package.json": "{}", _CI: "on: push"}, "web"),
    ({"setup.py": "", "mydags/x.py": ""}, "library"),
    ({"pyproject.toml": "[project]", "tests/fixtures/dags/d.py": ""}, "library"),
], ids=["lib+ci", "web+ci", "cli+ci", "nextjs+ci", "mydags", "dags-de-teste"])
def test_ci_e_substring_dags_nao_viram_pipeline(tmp_path, arquivos, esperado):
    for rel, conteudo in arquivos.items():
        _arq(tmp_path, rel, conteudo)
    assert survey_local_directory(tmp_path)["project_type"] == esperado


@pytest.mark.parametrize("arquivos", [
    {"airflow.cfg": "[core]", "dags/d.py": ""},
    {"dags/etl.py": "", "requirements.txt": "apache-airflow"},
    {"dagster.yaml": "", "pipelines/p.py": "", _CI: "on: push"},
    {"prefect.yaml": ""},
], ids=["airflow", "dags-na-raiz", "dagster+ci", "prefect"])
def test_pipeline_de_dados_continua_reconhecido(tmp_path, arquivos):
    for rel, conteudo in arquivos.items():
        _arq(tmp_path, rel, conteudo)
    assert survey_local_directory(tmp_path)["project_type"] == "pipeline"


# ---------------------------------------------------------------------
# Junction / symlink de diretório apontando para FORA da raiz
# ---------------------------------------------------------------------
def _redirecionar(link: Path, alvo: Path) -> None:
    """Junction (Windows, sem admin) ou symlink de diretório; pula se não der."""
    import os
    import subprocess

    if os.name == "nt":
        r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(alvo)],
                           capture_output=True, text=True)
        if r.returncode == 0 and link.exists():
            assert not os.path.islink(link)  # junction não acusa islink
            return
    try:
        os.symlink(alvo, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("sem suporte a junction/symlink de diretório")


@pytest.fixture
def raiz_com_junction(tmp_path):
    fora = tmp_path / "segredo_fora"
    _arq(fora, "vault/passwords.kdbx")
    _arq(fora, "id_rsa_backup.txt")
    raiz = tmp_path / "proj"
    _arq(raiz, "README.md", "# proj")
    _arq(raiz, "src/app.py", "print(1)")
    _redirecionar(raiz / "linked", fora)
    return raiz


def test_tree_summary_nao_lista_nomes_de_fora_da_raiz(raiz_com_junction):
    # brokers#18: o inventário já podava a junction (M-11); a árvore Markdown a
    # seguia com Path.iterdir() e listava nomes de arquivos de fora da raiz.
    s = survey_local_directory(raiz_com_junction)
    arvore = s["tree_summary_md"]
    assert "app.py" in arvore and "README.md" in arvore
    for nome in ("linked", "vault", "passwords.kdbx", "id_rsa_backup.txt"):
        assert nome not in arvore, arvore
    assert s["total_files"] == 2


# ---------------------------------------------------------------------
# brokers#20 — safe_local_path injetivo
# ---------------------------------------------------------------------
@pytest.mark.parametrize("a,b", [
    ("D:/Apps/Tool X", "D:/Apps/Tool_X"),
    ("D:/a/b", "D:/a_b"),
    ("D:/a b", "D:/a/b"),
    ("D:/Prog/Ação", "D:/Prog/Ao"),
    ("D:/Prog/Ação", "D:/Prog/Acao"),
    ("D:/x$y", "D:/xy"),
    ("/srv/a:b", "/srv/ab"),
])
def test_caminhos_distintos_nunca_dividem_o_token(a, b):
    from backend.local_surveyor import safe_local_path
    assert safe_local_path(a) != safe_local_path(b)


@pytest.mark.parametrize("caminho", [
    "D:/Apps/Tool X", "D:/Prog/Ação", "C:/Program Files/App", "D:/a_b", "x" * 300 + " y",
])
def test_token_continua_no_charset_seguro_e_deterministico(caminho):
    import re as _re

    from backend.local_surveyor import SAFE_LOCAL_PATH_MAX_LEN, safe_local_path
    t = safe_local_path(caminho)
    assert _re.fullmatch(r"[A-Za-z0-9_.-]+", t) and len(t) <= SAFE_LOCAL_PATH_MAX_LEN
    assert safe_local_path(caminho) == t
    assert safe_local_path(caminho.replace("/", "\\")) == t  # mesma pasta, mesmo token


@pytest.mark.parametrize("caminho,token", [
    ("D:/foo/bar", "D_foo_bar"),
    ("/home/user/proj", "home_user_proj"),
    ("./relative", "._relative"),
    ("simple", "simple"),
    ("", "anonymous"),
    ("D:/foo/../bar", "D_bar"),
])
def test_caminho_sem_ambiguidade_mantem_o_token_antigo(caminho, token):
    from backend.local_surveyor import safe_local_path
    assert safe_local_path(caminho) == token


# ---------------------------------------------------------------------
# brokers#17 — project_scanner não sai de PROJECTS_PATH por junction
# ---------------------------------------------------------------------
@pytest.fixture
def portfolio_com_junctions(tmp_path):
    fora = tmp_path / "fora"
    _arq(fora, "segredo.txt", "token=ghp_SEGREDO https://github.com/fora/vazou")
    base = tmp_path / "Projetos"
    _arq(base, "ProjA/README.md", "# A https://github.com/psf/requests")
    _redirecionar(base / "ProjA" / "vendor_link", fora)
    _redirecionar(base / "ProjLink", fora)
    return base


def test_read_project_files_nao_le_arquivo_fora_do_projeto(portfolio_com_junctions):
    from backend.project_scanner import read_project_files
    lidos = read_project_files(str(portfolio_com_junctions / "ProjA"))
    nomes = sorted(Path(f["caminho"]).name for f in lidos)
    assert nomes == ["README.md"]
    assert not any("SEGREDO" in f["texto"] for f in lidos)


def test_list_local_projects_nao_oferece_junction_para_fora(portfolio_com_junctions):
    from backend.project_scanner import list_local_projects
    assert list_local_projects(str(portfolio_com_junctions)) == ["ProjA"]


def test_scan_projects_recusa_projeto_que_e_junction(portfolio_com_junctions, monkeypatch):
    from fastapi.testclient import TestClient

    import backend.routers.projects as rp
    from backend.app import app

    monkeypatch.setattr(rp, "PROJECTS_PATH", str(portfolio_com_junctions))
    with TestClient(app) as c:
        r = c.post("/api/scan_projects", json={"project": "ProjLink"})
    assert r.status_code == 400
