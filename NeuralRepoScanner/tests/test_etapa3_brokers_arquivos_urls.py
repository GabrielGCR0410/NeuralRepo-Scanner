"""Etapa 3 (brokers_arquivos) — URLs de repositório: extração, roteamento e limpeza.

Achados cobertos (todos com rede mockada — nenhum GitHub/GitLab/HF real):

  * vcs-sources#4 — `find_repo_urls` devolvia, para cada dataset/Space do HF
    (`huggingface.co/datasets/<dono>/<nome>`), também o item espúrio
    `huggingface.co/datasets/<dono>`: o runner consultava o HF por um recurso
    que não existe e gerava um item de erro.
  * vcs-sources#5 — `_extract_docx` só lia `doc.paragraphs`: URL dentro de
    TABELA (o jeito comum de listar repositórios no Word) nunca era achada e
    `/api/analyze_file` respondia 404.
  * vcs-sources#6 — `http://github.com/...`, `https://www.github.com/...` e
    host com maiúsculas eram aceitos por `find_repo_urls`, mas
    `get_repo_details` respondia "Provedor de repositório não suportado" e
    `get_latest_commit`/`get_commits_since` consultavam `repos/http://commits`.
  * vcs-sources#7 — projeto GitLab em SUBGRUPO
    (`gitlab.com/grupo/sub/.../projeto`) era truncado para os 2 primeiros
    segmentos, tanto na extração quanto na API (consultava o GRUPO).
  * data-routers#2 — `POST /api/history/cleanup {"delete": true}` é um hard
    delete: tem de remover SÓ o que a limpeza quer (URL de arquivo, sub-página,
    URL vazia). O gatilho original (llama.cpp/design.md) foi fechado na etapa 2;
    restava o teste de sub-página por POSIÇÃO FIXA, que apagava dataset/Space
    do HF e projeto de subgrupo do GitLab chamados 'security', 'projects'...
"""
from __future__ import annotations

import io
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient


# ---------------------------------------------------------------------
# vcs-sources#4 — item espúrio 'huggingface.co/datasets/<dono>'
# ---------------------------------------------------------------------
def test_dataset_e_space_do_hf_nao_geram_item_do_dono():
    from backend.file_parser import find_repo_urls

    texto = (
        "dados https://huggingface.co/datasets/rajpurkar/squad e o space "
        "https://huggingface.co/spaces/gradio/hello_world; modelo "
        "https://huggingface.co/bert-base/uncased e o dataset canônico "
        "https://huggingface.co/datasets/squad."
    )

    assert find_repo_urls(texto) == [
        "https://huggingface.co/bert-base/uncased",
        "https://huggingface.co/datasets/rajpurkar/squad",
        "https://huggingface.co/datasets/squad",
        "https://huggingface.co/spaces/gradio/hello_world",
    ]


def test_subpagina_do_hf_nao_vira_recurso():
    """'datasets/squad/viewer' é o dataset canônico 'squad' + sub-página, e
    '.../rajpurkar/squad/tree/main' é o dataset 'rajpurkar/squad'."""
    from backend.file_parser import find_repo_urls

    texto = (
        "https://huggingface.co/datasets/squad/viewer e "
        "https://huggingface.co/datasets/rajpurkar/squad/tree/main"
    )

    assert find_repo_urls(texto) == [
        "https://huggingface.co/datasets/rajpurkar/squad",
        "https://huggingface.co/datasets/squad",
    ]


def test_analyze_file_nao_manda_o_dono_do_dataset_para_o_runner():
    from backend.app import app

    payload = (
        b"Recursos: https://huggingface.co/datasets/rajpurkar/squad e "
        b"https://huggingface.co/spaces/gradio/hello_world\n"
    )
    with patch("backend.app.analyze_file_runner", lambda *a, **k: None):
        r = TestClient(app).post("/api/analyze_file", files={"file": ("hf.txt", payload, "text/plain")})

    assert r.status_code == 200, r.text
    assert r.json()["urls"] == [
        "https://huggingface.co/datasets/rajpurkar/squad",
        "https://huggingface.co/spaces/gradio/hello_world",
    ]


# ---------------------------------------------------------------------
# vcs-sources#5 — DOCX: tabelas (e cabeçalho/rodapé) também são texto
# ---------------------------------------------------------------------
def _docx_com_url_na_tabela() -> bytes:
    from docx import Document

    doc = Document()
    doc.add_paragraph("Lista de repositórios abaixo:")
    tabela = doc.add_table(rows=2, cols=2)
    tabela.cell(0, 0).text = "requests"
    tabela.cell(0, 1).text = "https://github.com/psf/requests"
    # Células mescladas repetem o mesmo objeto em row.cells: não duplica texto.
    mescla = tabela.cell(1, 0).merge(tabela.cell(1, 1))
    mescla.text = "httpx https://github.com/encode/httpx"
    # Tabela aninhada numa célula.
    interna = tabela.cell(0, 0).add_table(rows=1, cols=1)
    interna.cell(0, 0).text = "https://github.com/pallets/flask"
    doc.sections[0].footer.paragraphs[0].text = "Rodapé: https://github.com/tiangolo/fastapi"
    bio = io.BytesIO()
    doc.save(bio)
    return bio.getvalue()


def test_extract_docx_le_celulas_de_tabela_e_rodape():
    from backend.file_parser import extract_text, find_repo_urls

    texto = extract_text("lista.docx", _docx_com_url_na_tabela())

    assert "Lista de repositórios abaixo:" in texto
    assert texto.count("https://github.com/encode/httpx") == 1
    assert find_repo_urls(texto) == [
        "https://github.com/encode/httpx",
        "https://github.com/pallets/flask",
        "https://github.com/psf/requests",
        "https://github.com/tiangolo/fastapi",
    ]


def test_extract_docx_respeita_o_teto_de_paragrafos_somando_tabelas(monkeypatch):
    import backend.file_parser as fp

    monkeypatch.setattr(fp, "_MAX_DOCX_PARAGRAPHS", 2)
    texto = fp.extract_text("lista.docx", _docx_com_url_na_tabela())
    assert len([p for p in texto.split("\n\n") if p.strip()]) <= 2


def test_analyze_file_com_docx_so_com_url_em_tabela_nao_e_404():
    from backend.app import app

    with patch("backend.app.analyze_file_runner", lambda *a, **k: None):
        r = TestClient(app).post(
            "/api/analyze_file",
            files={"file": (
                "tab.docx", _docx_com_url_na_tabela(),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )},
        )

    assert r.status_code == 200, r.text
    assert "https://github.com/psf/requests" in r.json()["urls"]


# ---------------------------------------------------------------------
# vcs-sources#6 — http://, www. e host com maiúsculas
# ---------------------------------------------------------------------
class _Resp:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self.ok = status_code == 200
        self.text = ""
        self.headers = {}

    def json(self):
        return self._payload


@pytest.fixture
def api_falsa(monkeypatch):
    """Grava as URLs pedidas e responde como GitHub/GitLab (sem rede)."""
    import backend.github_scanner as gs

    pedidas: list[str] = []

    def _fake(url, headers=None, max_retries=2, max_bytes=0):
        pedidas.append(url)
        if url.endswith("/commits?per_page=1") or url.endswith("/commits?per_page=20"):
            return _Resp(200, [{"sha": "NOVO", "commit": {"message": "feat: x"}},
                               {"sha": "VELHO", "commit": {"message": "chore: y"}}])
        if "/readme" in url or "/git/trees/" in url or "/repository/" in url:
            return _Resp(404)
        return _Resp(200, {"name": "proj", "description": "d", "default_branch": "main"})

    monkeypatch.setattr(gs, "_request_with_retry", _fake)
    return pedidas


@pytest.mark.parametrize("url", [
    "http://github.com/python/cpython",
    "https://www.github.com/python/cpython",
    "https://GitHub.com/python/cpython",
    "http://www.github.com/python/cpython/",
])
def test_get_repo_details_roteia_variantes_do_github(api_falsa, url):
    from backend.github_scanner import get_repo_details

    det = get_repo_details(url)

    assert "error" not in det, det
    assert api_falsa[0] == "https://api.github.com/repos/python/cpython"


@pytest.mark.parametrize("url", ["http://github.com/a/b", "https://www.github.com/a/b.git"])
def test_commits_de_variantes_do_github_consultam_owner_repo(api_falsa, url):
    from backend.github_scanner import get_commits_since, get_latest_commit

    assert get_latest_commit(url) == "NOVO"
    assert get_commits_since(url, "VELHO") == ["feat: x"]
    assert api_falsa == [
        "https://api.github.com/repos/a/b/commits?per_page=1",
        "https://api.github.com/repos/a/b/commits?per_page=20",
    ]


def test_find_repo_urls_devolve_a_forma_canonica():
    from backend.file_parser import find_repo_urls

    texto = (
        "antigo http://github.com/python/cpython, novo https://www.github.com/torvalds/linux "
        "e https://GitHub.com/psf/requests e https://www.github.com/torvalds/linux de novo"
    )

    assert find_repo_urls(texto) == [
        "https://github.com/psf/requests",
        "https://github.com/python/cpython",
        "https://github.com/torvalds/linux",
    ]


# ---------------------------------------------------------------------
# vcs-sources#7 — GitLab com subgrupos
# ---------------------------------------------------------------------
def test_find_repo_urls_mantem_o_caminho_completo_do_gitlab():
    from backend.file_parser import find_repo_urls

    texto = (
        "veja https://gitlab.com/gitlab-org/security-products/analyzers/semgrep, "
        "o arquivo https://gitlab.com/grupo/sub/proj/-/blob/main/app.py, "
        "o legado https://gitlab.com/grupo/outro/tree/master e "
        "https://gitlab.com/grupo/app.git"
    )

    assert find_repo_urls(texto) == [
        "https://gitlab.com/gitlab-org/security-products/analyzers/semgrep",
        "https://gitlab.com/grupo/app",
        "https://gitlab.com/grupo/outro",
        "https://gitlab.com/grupo/sub/proj",
    ]


@pytest.mark.parametrize("url,projeto", [
    ("https://gitlab.com/gitlab-org/security-products/analyzers/semgrep",
     "gitlab-org%2Fsecurity-products%2Fanalyzers%2Fsemgrep"),
    ("https://gitlab.com/grupo/sub/proj/-/tree/main", "grupo%2Fsub%2Fproj"),
    ("https://www.gitlab.com/grupo/sub/proj.git", "grupo%2Fsub%2Fproj"),
    # '.git' só como SUFIXO: 'user.gitlab.io' não pode virar 'userlab.io'.
    ("https://gitlab.com/user/user.gitlab.io", "user%2Fuser.gitlab.io"),
    ("https://gitlab.com/grupo/proj", "grupo%2Fproj"),
])
def test_gitlab_consulta_o_projeto_e_nao_o_grupo(api_falsa, url, projeto):
    from backend.github_scanner import get_repo_details

    det = get_repo_details(url)

    assert "error" not in det, det
    assert api_falsa[0] == f"https://gitlab.com/api/v4/projects/{projeto}"


# ---------------------------------------------------------------------
# data-routers#2 — a limpeza só apaga o que ela pretende apagar
# ---------------------------------------------------------------------
@pytest.fixture
def db_isolado(tmp_path):
    """SQLite temporário ligado ao app via dependency override (nunca o repos.db)."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from backend import database as db_module
    from backend.app import app

    engine = create_engine(f"sqlite:///{tmp_path / 'cleanup.db'}",
                           connect_args={"check_same_thread": False})
    Sessao = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    db_module.Base.metadata.create_all(bind=engine)

    def _get_db():
        d = Sessao()
        try:
            yield d
        finally:
            d.close()

    app.dependency_overrides[db_module.get_db] = _get_db
    yield Sessao
    app.dependency_overrides.pop(db_module.get_db, None)
    engine.dispose()


# Recursos LEGÍTIMOS — nenhum pode sumir do histórico.
_LEGITIMOS = [
    "https://github.com/ggml-org/llama.cpp",
    "https://github.com/google-labs-code/design.md",
    "https://github.com/vercel/next.js",
    "https://github.com/psf/requests",
    "https://huggingface.co/datasets/owner/security",       # dataset chamado 'security'
    "https://huggingface.co/spaces/someone/projects",       # Space chamado 'projects'
    "https://huggingface.co/datasets/owner/releases",
    "https://huggingface.co/datasets/squad",                # dataset canônico
    "https://huggingface.co/owner/actions",                 # modelo chamado 'actions'
    "https://gitlab.com/gitlab-org/security/gitlab",        # subgrupo 'security'
    "https://gitlab.com/grupo/sub/security",                # projeto 'security' em subgrupo
    "https://gitlab.com/grupo/subgrupo/next.js",
]

# O que a limpeza QUER remover, com o motivo.
_LIXO = {
    "https://github.com/org/repo/blob/main/README.md": "url termina em extensao de arquivo",
    "https://raw.githubusercontent.com/org/repo/main/setup.py": "url termina em extensao de arquivo",
    "https://github.com/org/repo/issues": "url aponta para sub-pagina",
    "https://github.com/org/repo/tree/main": "url aponta para sub-pagina",
    "https://huggingface.co/datasets/owner/corpus/tree/main": "url aponta para sub-pagina",
    "https://gitlab.com/grupo/sub/proj/-/tree/main": "url aponta para sub-pagina",
    "": "url vazia",
}


def _popular(Sessao, urls):
    from backend.database import RepositorioAnalisado

    db = Sessao()
    try:
        for i, url in enumerate(urls):
            db.add(RepositorioAnalisado(
                url=url, nome=f"item{i}", fonte="github",
                tags="favorito", sdd_spec_md="# SDD de verdade",
            ))
        db.commit()
    finally:
        db.close()


def test_cleanup_dry_run_lista_exatamente_o_lixo(db_isolado):
    from backend.app import app

    _popular(db_isolado, _LEGITIMOS + list(_LIXO))

    r = TestClient(app).post("/api/history/cleanup", json={"delete": False})

    assert r.status_code == 200
    corpo = r.json()
    assert {s["url"]: s["motivo"] for s in corpo["suspeitas"]} == _LIXO
    assert corpo["removidos"] == 0


def test_cleanup_delete_remove_so_o_lixo_e_preserva_analise_e_tags(db_isolado):
    from backend.app import app
    from backend.database import RepositorioAnalisado

    _popular(db_isolado, _LEGITIMOS + list(_LIXO))

    r = TestClient(app).post("/api/history/cleanup", json={"delete": True})

    assert r.status_code == 200
    assert r.json()["removidos"] == len(_LIXO)
    db = db_isolado()
    try:
        restantes = {row.url: (row.tags, row.sdd_spec_md) for row in db.query(RepositorioAnalisado).all()}
    finally:
        db.close()
    assert set(restantes) == set(_LEGITIMOS)
    assert set(restantes.values()) == {("favorito", "# SDD de verdade")}

    # Segunda limpeza: nada mais a remover (idempotente).
    r2 = TestClient(app).post("/api/history/cleanup", json={"delete": True})
    assert r2.json()["removidos"] == 0
