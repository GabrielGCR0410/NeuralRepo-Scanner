"""Etapa 2 (brokers_arquivos) — vcs-sources#0 e vcs-sources#1.

Bug: `file_parser._eh_url_de_arquivo` era um `endswith()` puro sobre a URL
inteira com ~50 extensões (.cpp, .js, .md, .sh...). Repositórios legítimos
cujo NOME termina em algo parecido com extensão (ggml-org/llama.cpp,
ggerganov/whisper.cpp, vercel/next.js, mrdoob/three.js, chartjs/Chart.js,
google-labs-code/design.md) eram tratados como "URL de arquivo":

  * vcs-sources#0 — `POST /api/history/cleanup {"delete": true}` APAGAVA essas
    linhas do histórico (hard delete, com todos os artefatos Reversa);
  * vcs-sources#1 — `find_repo_urls` (upload de documento, scan de projetos,
    roadmap) DESCARTAVA esses repos em silêncio; um documento só com eles
    virava 404 em `/api/analyze_file`.

Intenção preservada (Blueprint, POST /api/history/cleanup): URLs que apontam
para um ARQUIVO dentro do repositório (`.../repo/blob/main/README.md`,
`raw.githubusercontent.com/...`) continuam sinalizadas. Só a raiz do
repositório (`host/owner/repo`; `huggingface.co/datasets|spaces/owner/nome`;
namespace GitLab com subgrupos) deixa de ser confundida com arquivo.
"""
from __future__ import annotations

from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient


# Raízes de repositório REAIS cujo nome termina numa "extensão" da lista.
_RAIZES_COM_CARA_DE_ARQUIVO = [
    "https://github.com/ggml-org/llama.cpp",
    "https://github.com/ggerganov/whisper.cpp",
    "https://github.com/vercel/next.js",
    "https://github.com/mrdoob/three.js",
    "https://github.com/chartjs/Chart.js",
    "https://github.com/google-labs-code/design.md",
    "https://github.com/acmesh-official/acme.sh",
    "https://github.com/ggml-org/llama.cpp/",          # barra final
    "https://github.com/ggml-org/llama.cpp.git",       # sufixo .git
    "https://huggingface.co/ggml-org/whisper.cpp",     # modelo HF
    "https://huggingface.co/datasets/owner/corpus.json",  # dataset HF (raiz tem 3 segmentos)
    "https://huggingface.co/spaces/owner/demo.py",        # Space HF
    "https://gitlab.com/grupo/subgrupo/next.js",       # GitLab com subgrupo
]

# URLs que REALMENTE apontam para um arquivo (o que a limpeza quer achar).
_URLS_DE_ARQUIVO = [
    "https://github.com/org/repo/blob/main/README.md",
    "https://github.com/ggml-org/llama.cpp/blob/master/src/llama.cpp",
    "https://github.com/org/repo/raw/main/install.sh",
    "https://raw.githubusercontent.com/org/repo/main/setup.py",
    "https://huggingface.co/org/model/blob/main/config.json",
    "https://huggingface.co/datasets/org/ds/blob/main/train.csv",
    "https://gitlab.com/grupo/sub/proj/-/blob/main/app.py",
    "https://bitbucket.org/org/repo/src/main/docs/guia.md",
]


# ---------------------------------------------------------------------
# Unidade — _eh_url_de_arquivo
# ---------------------------------------------------------------------
@pytest.mark.parametrize("url", _RAIZES_COM_CARA_DE_ARQUIVO)
def test_raiz_de_repositorio_nunca_e_url_de_arquivo(url):
    """Raiz de repositório (mesmo com nome 'llama.cpp') NÃO é arquivo."""
    from backend.file_parser import _eh_url_de_arquivo

    assert _eh_url_de_arquivo(url) is False


@pytest.mark.parametrize("url", _URLS_DE_ARQUIVO)
def test_url_que_passa_da_raiz_e_termina_em_extensao_e_arquivo(url):
    """Link para arquivo DENTRO do repositório continua sendo detectado."""
    from backend.file_parser import _eh_url_de_arquivo

    assert _eh_url_de_arquivo(url) is True


@pytest.mark.parametrize("url", ["", "   ", "nao e url", "https://github.com/org/repo/issues"])
def test_entradas_sem_extensao_nao_sao_arquivo(url):
    from backend.file_parser import _eh_url_de_arquivo

    assert _eh_url_de_arquivo(url) is False


# ---------------------------------------------------------------------
# vcs-sources#1 — find_repo_urls não descarta repos com nome "llama.cpp"
# ---------------------------------------------------------------------
def test_find_repo_urls_mantem_repos_com_nome_de_extensao():
    """Corpus da sonda do verificador: os 6 repos precisam sair na lista."""
    from backend.file_parser import find_repo_urls

    texto = """
    Ferramentas de IA que usamos:
    - https://github.com/ggml-org/llama.cpp
    - https://github.com/ggerganov/whisper.cpp.
    - Front: https://github.com/vercel/next.js, https://github.com/mrdoob/three.js
    - Gráficos (https://github.com/chartjs/Chart.js)
    - Spec: https://github.com/google-labs-code/design.md
    - https://github.com/psf/requests
    - Arquivo: https://github.com/x/y/blob/main/README.md
    """
    urls = find_repo_urls(texto)

    for esperado in (
        "https://github.com/ggml-org/llama.cpp",
        "https://github.com/ggerganov/whisper.cpp",
        "https://github.com/vercel/next.js",
        "https://github.com/mrdoob/three.js",
        "https://github.com/chartjs/Chart.js",
        "https://github.com/google-labs-code/design.md",
        "https://github.com/psf/requests",
        # Link para arquivo continua contribuindo com o repo dono (comportamento
        # anterior preservado) — a URL do ARQUIVO em si nunca é devolvida.
        "https://github.com/x/y",
    ):
        assert esperado in urls, (esperado, urls)
    assert not any(u.endswith("README.md") for u in urls), urls


def test_find_repo_urls_mantem_dataset_hf_com_nome_pontuado():
    """O ramo de datasets/spaces do HF também não descarta nome com '.json'."""
    from backend.file_parser import find_repo_urls

    urls = find_repo_urls("Base: https://huggingface.co/datasets/owner/corpus.json")
    assert "https://huggingface.co/datasets/owner/corpus.json" in urls, urls


def test_analyze_file_aceita_documento_so_com_repos_de_nome_pontuado():
    """Documento só com llama.cpp/whisper.cpp/next.js não pode virar 404."""
    from backend.app import app

    payload = (
        b"Repos para avaliar:\n"
        b"https://github.com/ggml-org/llama.cpp\n"
        b"https://github.com/ggerganov/whisper.cpp\n"
        b"https://github.com/vercel/next.js\n"
    )
    # Runner em background neutralizado (sem LLM/rede/DB reais).
    with patch("backend.app.analyze_file_runner", lambda *a, **k: None):
        r = TestClient(app).post(
            "/api/analyze_file",
            files={"file": ("repos.txt", payload, "text/plain")},
        )

    assert r.status_code == 200, r.text
    urls = r.json()["urls"]
    assert set(urls) == {
        "https://github.com/ggml-org/llama.cpp",
        "https://github.com/ggerganov/whisper.cpp",
        "https://github.com/vercel/next.js",
    }


# ---------------------------------------------------------------------
# vcs-sources#0 — POST /api/history/cleanup não apaga repos legítimos
# ---------------------------------------------------------------------
@pytest.fixture
def db_isolado(monkeypatch, tmp_path):
    """SQLite temporário ligado ao app via dependency override (nunca o repos.db)."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from backend import database as db_module
    from backend.app import app

    engine = create_engine(
        f"sqlite:///{tmp_path / 'cleanup.db'}",
        connect_args={"check_same_thread": False},
    )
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


def _popular(Sessao, urls):
    from backend.database import RepositorioAnalisado

    db = Sessao()
    try:
        for i, url in enumerate(urls):
            db.add(RepositorioAnalisado(
                url=url,
                nome=(url.rstrip("/").rsplit("/", 1)[-1] or f"vazio{i}"),
                fonte="github",
                # Artefato Reversa que também morreria no hard delete.
                sdd_spec_md="# SDD de verdade",
            ))
        db.commit()
    finally:
        db.close()


_LEGITIMOS = [
    "https://github.com/ggml-org/llama.cpp",
    "https://github.com/google-labs-code/design.md",
    "https://github.com/vercel/next.js",
    "https://github.com/mrdoob/three.js",
    "https://github.com/ggerganov/whisper.cpp",
    "https://github.com/chartjs/Chart.js",
    "https://huggingface.co/datasets/owner/corpus.json",
    "https://gitlab.com/grupo/subgrupo/next.js",
    "https://github.com/psf/requests",
]

_LIXO = {
    "https://github.com/org/repo/blob/main/README.md": "url termina em extensao de arquivo",
    "https://raw.githubusercontent.com/org/repo/main/setup.py": "url termina em extensao de arquivo",
    "https://github.com/org/repo/issues": "url aponta para sub-pagina",
    "": "url vazia",
}


def test_cleanup_dry_run_so_lista_o_que_e_arquivo_ou_subpagina(db_isolado):
    from backend.app import app

    _popular(db_isolado, _LEGITIMOS + list(_LIXO))

    r = TestClient(app).post("/api/history/cleanup", json={"delete": False})
    assert r.status_code == 200
    corpo = r.json()
    achados = {s["url"]: s["motivo"] for s in corpo["suspeitas"]}

    assert achados == _LIXO
    assert corpo["removidos"] == 0


def test_cleanup_delete_preserva_repos_com_nome_de_extensao(db_isolado):
    """Gatilho do achado: delete=true com llama.cpp/design.md no banco."""
    from backend.app import app
    from backend.database import RepositorioAnalisado

    _popular(db_isolado, _LEGITIMOS + list(_LIXO))

    r = TestClient(app).post("/api/history/cleanup", json={"delete": True})
    assert r.status_code == 200
    assert r.json()["removidos"] == len(_LIXO)

    db = db_isolado()
    try:
        restantes = {row.url: row.sdd_spec_md for row in db.query(RepositorioAnalisado).all()}
    finally:
        db.close()
    assert set(restantes) == set(_LEGITIMOS)
    # Os artefatos das linhas legítimas continuam lá.
    assert all(v == "# SDD de verdade" for v in restantes.values())
