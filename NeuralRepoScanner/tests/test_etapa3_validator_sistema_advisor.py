"""Etapa 3 (validator_sistema) — regressões do advisor de tamanho (`backend/size_advisor.py`).

- services-misc#14: a URL que o próprio GitHub mostra ("https://github.com/o/r?tab=readme-
  ov-file", ou com "#readme") fazia o regex capturar "r?tab=readme-ov-file" como nome do
  repo. O "/languages" concatenado caía DENTRO da query (ou do fragmento, que nem vai
  para o servidor): a 2ª chamada buscava de novo /repos/o/r e as ~80 CHAVES do JSON do
  repo (id, node_id, archive_url...) viravam "linguagens" → modal de "repo complexo" com
  motivos sem sentido para um repo minúsculo.
- services-misc#13: o critério documentado é "profundidade MÉDIA de pastas > 5", mas o
  código usava a profundidade MÁXIMA de qualquer pasta (inclusive sem código) com ">= 5":
  todo projeto Maven/Gradle mínimo (src/main/java/com/acme = 5 níveis) ou qualquer repo
  com uma pasta funda de assets/docs era mandado para a nuvem paga.
"""
from __future__ import annotations

import json
import uuid
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

import backend.app
import backend.config
from backend import size_advisor as sa


@pytest.fixture(autouse=True)
def _sem_ranking_ao_vivo():
    """Quando recomenda nuvem o advisor busca o catálogo do OpenRouter AO VIVO: stub."""
    with patch("backend.openrouter_catalog.rank_models_for_task",
               return_value={"models": [], "usd_brl": 0.0, "fx_source": "stub"}):
        yield


# ----------------------------- services-misc#14 -----------------------------

# Objeto de repo "realista" da API do GitHub (chaves de verdade) de um repo de 120 KB.
_CHAVES_REPO = ("id node_id name full_name private owner html_url description fork url forks_url keys_url "
                "collaborators_url teams_url hooks_url issue_events_url events_url assignees_url branches_url "
                "tags_url blobs_url git_tags_url git_refs_url trees_url statuses_url languages_url "
                "stargazers_url contributors_url subscribers_url subscription_url commits_url size "
                "default_branch").split()


class _Resp:
    def __init__(self, corpo):
        self.status_code = 200
        self._corpo = corpo

    def json(self):
        return json.loads(json.dumps(self._corpo))


def _github_falso(caminhos: list):
    """`requests.get` falso que responde pelo que o SERVIDOR recebe: o caminho da URL,
    sem query nem fragmento (o `requests` nunca manda o "#..." e o "?..." não é caminho)."""
    def _get(url, **kwargs):
        caminho = urlsplit(url).path
        caminhos.append(caminho)
        if caminho.endswith("/languages"):
            return _Resp({"Python": 12345})
        corpo = {k: None for k in _CHAVES_REPO}
        corpo["size"] = 120
        return _Resp(corpo)
    return _get


@pytest.mark.parametrize("url", [
    "https://github.com/o/r?tab=readme-ov-file",
    "https://github.com/o/r#readme",
    "https://github.com/o/r.git?x=1",
    "https://github.com/o/r/?tab=readme-ov-file#readme",
    # controles (já funcionavam)
    "https://github.com/o/r",
    "https://github.com/o/r.git",
    "https://github.com/o/r/tree/main",
])
def test_url_copiada_do_github_consulta_o_repo_e_as_linguagens_certos(url):
    caminhos: list = []
    with patch("backend.size_advisor.requests.get", side_effect=_github_falso(caminhos)):
        r = sa.evaluate(url)

    assert caminhos == ["/repos/o/r", "/repos/o/r/languages"]
    assert r.metrics.languages == ["Python"]             # antes: ~30 chaves do JSON do repo
    assert r.recommend_cloud is False


def test_nome_de_repo_com_ponto_continua_inteiro():
    caminhos: list = []
    with patch("backend.size_advisor.requests.get", side_effect=_github_falso(caminhos)):
        sa.evaluate("https://github.com/o/meu.site.github.io?tab=readme-ov-file")
    assert caminhos == ["/repos/o/meu.site.github.io", "/repos/o/meu.site.github.io/languages"]


def test_endpoint_reversa_analyze_nao_abre_modal_de_complexo(monkeypatch):
    """Gatilho do achado pela UI: POST /api/reversa/analyze com a URL do GitHub com
    '?tab=readme-ov-file' devolvia o modal 'Repositório complexo' (task_id None)."""
    rodou: list = []
    monkeypatch.setattr(backend.app, "_reversa_url_runner", lambda *a, **k: rodou.append(a))
    from backend.state import active_tasks

    with patch("backend.size_advisor.requests.get", side_effect=_github_falso([])):
        r = TestClient(backend.app.app).post(
            "/api/reversa/analyze", json={"url": "https://github.com/o/r?tab=readme-ov-file"})

    corpo = r.json()
    try:
        assert r.status_code == 200, corpo
        assert "advisor" not in corpo
        assert corpo.get("task_id")                        # disparou (o runner é stub)
    finally:
        if corpo.get("task_id") in active_tasks:
            del active_tasks[corpo["task_id"]]


# ----------------------------- services-misc#13 -----------------------------

def _projeto(base: Path, arquivos: list[str]) -> Path:
    base.mkdir(parents=True, exist_ok=True)
    for rel in arquivos:
        p = base.joinpath(*rel.split("/"))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x = 1\n", encoding="utf-8")
    return base


@pytest.mark.parametrize("arquivos", [
    # Maven mínimo: src/main/java/com/acme = 5 níveis
    ["pom.xml", "src/main/java/com/acme/App.java", "src/test/java/com/acme/AppTest.java"],
    # 1 .py + pasta funda SEM código (docs/assets/img/icons/16 = 5 níveis)
    ["main.py", "docs/assets/img/icons/16/a.png"],
], ids=["maven_minimo", "pasta_funda_sem_codigo"])
def test_projeto_pequeno_nao_e_complexo_pela_profundidade(tmp_path, arquivos):
    r = sa.evaluate_local_path(_projeto(tmp_path / "p", arquivos))

    assert r.recommend_cloud is False, r.reasons           # antes: "Estrutura profunda (5 níveis)"
    assert not any("profund" in m.lower() for m in r.reasons)


def test_profundidade_media_so_conta_pastas_com_codigo(tmp_path):
    raiz = _projeto(tmp_path / "p", ["main.py", "src/main/java/com/acme/App.java",
                                     "docs/a/b/c/d/e/f/g/leiame.md"])
    m = sa.evaluate_local_path(raiz).metrics

    assert m.avg_depth == 2.5                               # (0 + 5) / 2 — a pasta de docs não conta
    assert m.max_depth == 5                                 # maior profundidade COM código


def test_estrutura_realmente_profunda_continua_recomendando_nuvem(tmp_path):
    raiz = _projeto(tmp_path / "p", [
        "src/main/java/com/acme/app/core/A.java",           # 7
        "src/main/java/com/acme/app/web/B.java",            # 7
        "src/main/java/com/acme/app/C.java",                # 6
    ])
    r = sa.evaluate_local_path(raiz)

    assert r.metrics.avg_depth == 6.7
    assert r.recommend_cloud is True
    assert any("profundidade média" in m for m in r.reasons)


def test_limiar_de_profundidade_e_estritamente_maior():
    """Critério documentado: média > 5 (não >= 5)."""
    assert sa._decide(sa.AdvisorMetrics(avg_depth=5.0)).recommend_cloud is False
    assert sa._decide(sa.AdvisorMetrics(avg_depth=5.1)).recommend_cloud is True
    # a profundidade MÁXIMA sozinha não decide mais
    assert sa._decide(sa.AdvisorMetrics(max_depth=9, avg_depth=2.0)).recommend_cloud is False


def test_endpoint_analyze_local_maven_minimo_nao_abre_modal(tmp_path, monkeypatch):
    """Gatilho do achado pela UI: POST /api/reversa/analyze_local num Maven de 2 arquivos
    devolvia 'Projeto local complexo — confirme a escolha de provider.'."""
    raiz = _projeto(tmp_path / f"maven-{uuid.uuid4().hex[:8]}",
                    ["pom.xml", "src/main/java/com/acme/App.java", "src/test/java/com/acme/AppTest.java"])
    monkeypatch.setattr(backend.config, "PROJECTS_PATH", str(tmp_path))
    monkeypatch.setattr(backend.app, "_reversa_local_runner", lambda *a, **k: None)
    from backend.state import active_tasks

    r = TestClient(backend.app.app).post("/api/reversa/analyze_local", json={"path": str(raiz)})

    corpo = r.json()
    try:
        assert r.status_code == 200, corpo
        assert "advisor" not in corpo
        assert corpo.get("task_id")
    finally:
        if corpo.get("task_id") in active_tasks:
            del active_tasks[corpo["task_id"]]
