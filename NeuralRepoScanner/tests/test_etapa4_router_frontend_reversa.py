"""Regressão (etapa 4 / router_frontend) — `backend/routers/reversa.py`.

Achados cobertos (severidade baixa):
  * reversa-router#14 — o validador de `repo_name` aceitava os nomes de dispositivo
    reservados do Windows (`CON`, `nul`, `aux.txt`, `COM1`...), que não são pastas;
    `.` e o ponto final (`x.`) já eram recusados desde a etapa 3.
  * reversa-router#18 — clarifications.json / code_graph.json com JSON válido mas
    formato inesperado davam 500; o clarifications.json corrompido, 404.
  * reversa-router#12 — export_diagrams: `fmt` sem allowlist ia para o `-o` do mmdc
    (escrita fora de diagrams/) e o endpoint não tinha `require_admin`.
  * reversa-router#15 — caminho com byte NUL: 500 em scan_local/analyze_local.
  * reversa-router#13 — raiz de drive (`C:\\`) autorizada/configurada não liberava
    nenhuma subpasta (prefixo `c:\\\\`).
  * reversa-router#16 — analyze_by_id / accept_update / analyze path-param sem
    dedup por URL; a rota path-param não validava a URL antes de criar a task.
  * reversa-router#11 — o chat ligava as fontes à 1ª linha cujo `nome` CONTINHA a
    pasta (links para outro repositório).
  * Já corrigidos em etapas anteriores (testes de confirmação): reversa-router#4 /
    xcut-contracts#14 (rename com `str.replace` global), reversa-router#5
    (`_workspaces` real aceito pelo sandbox), reversa-router#8 (re-upload do mesmo
    ZIP não apaga a pasta em análise).

O sdd_base / workspace / state são os do tmp da sessão (fixture autouse do
`tests/conftest.py`); `os.startfile` e os runners de background são neutralizados.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient


@pytest.fixture
def cliente():
    from backend.app import app

    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def sdd():
    """Fábrica de pastas de artefatos no sdd_base hermético (removidas no teardown)."""
    from backend.reversa_orchestrator import get_default_orchestrator

    orch = get_default_orchestrator()
    orch.sdd_base.mkdir(parents=True, exist_ok=True)
    criadas: list = []

    def criar(nome: str, arquivos: dict | None = None):
        pasta = orch.sdd_base / nome
        pasta.mkdir(parents=True, exist_ok=True)
        criadas.append(pasta)
        for rel, conteudo in (arquivos or {}).items():
            alvo = pasta / rel
            alvo.parent.mkdir(parents=True, exist_ok=True)
            alvo.write_text(conteudo, encoding="utf-8")
        return pasta

    yield SimpleNamespace(orch=orch, base=orch.sdd_base, criar=criar, criadas=criadas)
    for p in criadas:
        shutil.rmtree(p, ignore_errors=True)


# ---------------------------------------------------------------------------
# reversa-router#14 — nomes de dispositivo do Windows e o "." (%2E)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("nome", ["CON", "nul", "Aux", "PRN", "aux.txt", "COM1", "com9.log",
                                  "LPT1", "lpt9", "NUL.tar.gz", "COM¹"])
def test_validador_recusa_nomes_de_dispositivo_do_windows(nome):
    from backend.routers.reversa import _validate_repo_name_safe

    with pytest.raises(HTTPException) as ei:
        _validate_repo_name_safe(nome)  # antes: aceito (não é pasta no Windows)
    assert ei.value.status_code == 400


@pytest.mark.parametrize("nome", ["console", "CONTEXT", "nula", "auxiliar", "COM10", "LPT",
                                  "com-1", "prn_tools", "con_x.txt"])
def test_validador_aceita_nomes_que_so_comecam_como_dispositivo(nome):
    from backend.routers.reversa import _validate_repo_name_safe

    assert _validate_repo_name_safe(nome) == nome


def test_novo_nome_de_rename_tambem_recusa_dispositivo(sdd, cliente):
    sdd.criar("e4rfdev", {"Blueprint_Reversa_e4rfdev.md": "# Blueprint e4rfdev\n"})

    r = cliente.post("/api/reversa/rename/e4rfdev", json={"new_name": "CON"})

    assert r.status_code == 400, r.text
    assert (sdd.base / "e4rfdev").is_dir()


@pytest.mark.parametrize("rota, metodo", [
    ("/api/reversa/uninstall/%2E", "DELETE"),
    ("/api/reversa/export_diagrams/%2E", "POST"),
    ("/api/reversa/artifacts/%2E", "GET"),
    ("/api/reversa/uninstall/x%2E", "DELETE"),
])
def test_ponto_codificado_nao_alcanca_a_raiz_do_sdd(sdd, cliente, rota, metodo):
    """Já corrigido na etapa 3 (reversa-router#10): `.` e o ponto final são recusados
    antes de tocar o disco — `uninstall/%2E` apagava os arquivos da raiz do sdd."""
    sdd.base.mkdir(parents=True, exist_ok=True)
    marcador = sdd.base / "e4rf_RAIZ.json"
    marcador.write_text("{}", encoding="utf-8")
    try:
        r = cliente.request(metodo, rota)
        assert r.status_code in (400, 404), r.text
        assert marcador.exists()
        assert not (sdd.base / "diagrams").exists()
    finally:
        marcador.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# reversa-router#18 — clarifications.json / code_graph.json com formato inesperado
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("conteudo", [
    "[1, 2]",
    json.dumps({"clarifications": ["x"]}),
    json.dumps({"clarifications": {"q1": {"id": "q1"}}}),
    json.dumps({"clarifications": [{"id": ["q1"], "answer": ""}]}),
], ids=["lista", "itens_texto", "clarifications_dict", "id_nao_hashable"])
def test_clarify_post_com_formato_inesperado_devolve_422_legivel(sdd, cliente, conteudo):
    pasta = sdd.criar("e4rfclar", {"clarifications.json": conteudo})

    r = cliente.post("/api/reversa/clarify/e4rfclar", json={"answers": {"q1": "resposta"}})

    assert r.status_code == 422, r.text  # antes: 500 "Erro interno"
    assert "clarifications.json" in r.json()["detail"]
    assert (pasta / "clarifications.json").read_text(encoding="utf-8") == conteudo  # intacto


def test_clarify_post_com_json_corrompido_nao_vira_404(sdd, cliente):
    sdd.criar("e4rfclar2", {"clarifications.json": "{nao e json"})

    r = cliente.post("/api/reversa/clarify/e4rfclar2", json={"answers": {"q1": "x"}})

    assert r.status_code == 422, r.text  # antes: 404 "não encontrado" para um arquivo que existe
    assert "corrompido" in r.json()["detail"]


def test_clarify_post_sem_arquivo_continua_404(sdd, cliente):
    sdd.criar("e4rfclar3")

    r = cliente.post("/api/reversa/clarify/e4rfclar3", json={"answers": {"q1": "x"}})

    assert r.status_code == 404, r.text


def test_clarify_post_valido_continua_salvando(sdd, cliente):
    corpo = {"clarifications": [{"id": "q1", "question": "Quem usa?", "answer": ""}],
             "total": 1, "answered": 0, "pending": 1}
    pasta = sdd.criar("e4rfclar4", {"clarifications.json": json.dumps(corpo)})

    r = cliente.post("/api/reversa/clarify/e4rfclar4", json={"answers": {"q1": "Equipe"}})

    assert r.status_code == 200, r.text
    assert r.json()["answered"] == 1
    salvo = json.loads((pasta / "clarifications.json").read_text(encoding="utf-8"))
    assert salvo["clarifications"][0]["answer"] == "Equipe"


@pytest.fixture
def llm_mock(monkeypatch):
    import backend.llm_analyzer as llm

    perguntas = []

    def _resp(prompt, **_k):
        perguntas.append(prompt)
        return "Resposta do modelo."

    monkeypatch.setattr(llm, "_call_ollama_text", _resp)
    return perguntas


@pytest.mark.parametrize("grafo", [
    "[1, 2, 3]",
    json.dumps({"nodes": {"a": {"nome": "main", "arquivo": "main.py"}}}),
    json.dumps({"nodes": ["main", 3, None]}),
    json.dumps({"nodes": [{"nome": 7, "arquivo": None, "assinatura": ["x"], "docstring": {"a": 1}}]}),
    json.dumps("texto"),
], ids=["lista", "nodes_dict", "nodes_nao_dict", "campos_nao_texto", "string"])
def test_chat_com_grafo_de_formato_inesperado_responde_sem_grafo(sdd, cliente, llm_mock, grafo):
    sdd.criar("e4rfchat", {"code_graph.json": grafo,
                           "Blueprint_Reversa_e4rfchat.md": "# Blueprint e4rfchat\nmain faz tudo."})

    r = cliente.post("/api/reversa/chat/e4rfchat", json={"pergunta": "como funciona o main"})

    assert r.status_code == 200, r.text  # antes: 500 (AttributeError no filtro de nós)
    assert r.json()["resposta"] == "Resposta do modelo."
    assert llm_mock  # o LLM foi consultado com o Blueprint


def test_chat_com_grafo_valido_continua_citando_os_nos(sdd, cliente, llm_mock):
    grafo = {"nodes": [{"tipo": "func", "nome": "processar_main", "arquivo": "app/main.py",
                        "linha_inicio": 10, "assinatura": "def processar_main()"}]}
    sdd.criar("e4rfchat2", {"code_graph.json": json.dumps(grafo)})

    r = cliente.post("/api/reversa/chat/e4rfchat2", json={"pergunta": "o que faz processar_main"})

    assert r.status_code == 200, r.text
    assert r.json()["tem_grafo"] is True
    assert r.json()["fontes"][0]["arquivo"] == "app/main.py"
    assert "processar_main" in llm_mock[0]


# ---------------------------------------------------------------------------
# reversa-router#12 — export_diagrams: `fmt` na allowlist e gate de admin
# ---------------------------------------------------------------------------

_BLUEPRINT_MERMAID = "# Blueprint\n\n```mermaid\ngraph TD; A-->B\n```\n"


@pytest.fixture
def mmdc_falso(monkeypatch):
    """`mmdc` "instalado": registra o `-o` pedido (nada é gravado de verdade)."""
    import subprocess

    import backend.reversa_orchestrator as ro

    saidas = []
    monkeypatch.setattr(ro.shutil, "which", lambda nome, *a, **k: "mmdc-falso" if nome == "mmdc" else None)

    def _run(cmd, *a, **k):
        saidas.append(cmd[cmd.index("-o") + 1])
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(ro.subprocess, "run", _run)
    return saidas


@pytest.mark.parametrize("fmt", ["/../../../../E4RF_ESCAPOU.svg", "svg/../../x.svg", "svg\\..\\x.svg",
                                 "exe", "", "svg.", "md"])
def test_export_diagrams_recusa_fmt_fora_da_allowlist(sdd, cliente, mmdc_falso, fmt):
    pasta = sdd.criar("e4rfdiag", {"Blueprint_Reversa_e4rfdiag.md": _BLUEPRINT_MERMAID})

    r = cliente.post(f"/api/reversa/export_diagrams/e4rfdiag?fmt={quote(fmt)}")

    assert r.status_code == 400, r.text  # antes: 200 e o mmdc gravava fora de diagrams/
    assert mmdc_falso == []
    assert not (pasta / "diagrams").exists()


@pytest.mark.parametrize("fmt", ["svg", "png", "pdf", "SVG"])
def test_export_diagrams_aceita_os_formatos_do_mmdc(sdd, cliente, mmdc_falso, fmt):
    pasta = sdd.criar("e4rfdiag2", {"Blueprint_Reversa_e4rfdiag2.md": _BLUEPRINT_MERMAID})

    r = cliente.post(f"/api/reversa/export_diagrams/e4rfdiag2?fmt={fmt}")

    assert r.status_code == 200, r.text
    assert r.json()["status"] == "Sucesso"
    assert len(mmdc_falso) == 1
    saida = os.path.normpath(mmdc_falso[0])
    assert os.path.dirname(saida) == str(pasta / "diagrams")
    assert saida.endswith("." + fmt.lower())


def test_export_diagrams_sem_fmt_continua_svg(sdd, cliente, mmdc_falso):
    sdd.criar("e4rfdiag3", {"Blueprint_Reversa_e4rfdiag3.md": _BLUEPRINT_MERMAID})

    r = cliente.post("/api/reversa/export_diagrams/e4rfdiag3")

    assert r.status_code == 200, r.text
    assert mmdc_falso[0].endswith(".svg")


@pytest.mark.parametrize("cabecalhos, cliente_remoto", [
    ({"Origin": "http://atacante.example"}, False),
    ({"Sec-Fetch-Site": "cross-site"}, False),
    ({}, True),
], ids=["origin_cruzado", "sec_fetch_site_cruzado", "host_remoto"])
def test_export_diagrams_exige_admin(sdd, mmdc_falso, cabecalhos, cliente_remoto):
    """Único endpoint Reversa com efeito em disco sem `require_admin`: um POST
    só-query de outra origem (CSRF) ou de fora do loopback rodava o mmdc."""
    from backend.app import app

    pasta = sdd.criar("e4rfdiag4", {"Blueprint_Reversa_e4rfdiag4.md": _BLUEPRINT_MERMAID})
    c = TestClient(app, raise_server_exceptions=False,
                   client=("203.0.113.9", 50000) if cliente_remoto else ("testclient", 50000))

    r = c.post("/api/reversa/export_diagrams/e4rfdiag4", headers=cabecalhos)

    assert r.status_code == 403, r.text  # antes: 200
    assert mmdc_falso == []
    assert not (pasta / "diagrams").exists()


# ---------------------------------------------------------------------------
# reversa-router#15 — caminho com NUL → 400, não 500
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("rota", ["/api/reversa/scan_local", "/api/reversa/analyze_local"])
def test_caminho_com_nul_devolve_400(cliente, rota):
    r = cliente.post(rota, json={"path": "abc\u0000def"})

    assert r.status_code == 400, r.text  # antes: 500 (ValueError: embedded null character)
    assert r.json()["detail"] == "Path inválido."


def test_caminho_com_nul_dentro_do_projects_path_devolve_400(cliente):
    from backend.config import PROJECTS_PATH

    r = cliente.post("/api/reversa/scan_local", json={"path": os.path.join(PROJECTS_PATH, "a\u0000b")})

    assert r.status_code == 400, r.text


def test_projects_path_invalido_falha_fechado(monkeypatch, tmp_path):
    import backend.config as config
    from backend.routers.reversa import _validate_local_path

    monkeypatch.setattr(config, "PROJECTS_PATH", "D:\\proj\u0000etos")
    with pytest.raises(HTTPException) as ei:
        _validate_local_path(str(tmp_path))
    assert ei.value.status_code == 400  # antes: ValueError → 500


# ---------------------------------------------------------------------------
# reversa-router#13 — raiz de drive autorizada (C:\) libera as subpastas
# ---------------------------------------------------------------------------

@pytest.fixture
def roots_isolados():
    """Snapshot/restore das listas de roots mutáveis do router."""
    from backend.routers import reversa as r

    antes = (set(r._RUNTIME_ALLOWED_ROOTS), list(r._AUTHORIZE_DENYLIST), list(r._AUTHORIZE_CONTAINER_ROOTS))
    yield r
    r._RUNTIME_ALLOWED_ROOTS.clear()
    r._RUNTIME_ALLOWED_ROOTS.update(antes[0])
    r._AUTHORIZE_DENYLIST[:] = antes[1]
    r._AUTHORIZE_CONTAINER_ROOTS[:] = antes[2]


def _raiz_do_drive(caminho) -> str:
    from pathlib import Path

    return Path(caminho).resolve().anchor  # "C:\\" no Windows, "/" no POSIX


def _ancestral_autorizavel(tmp_path) -> str:
    """Ancestral de `tmp_path` que o authorize_path aceita em runtime.

    No Windows é a raiz do drive (`C:\\`), o cenário do reversa-router#13. No POSIX
    `/` é raiz-contêiner e o authorize_path a recusa por design (403, ver
    test_raiz_do_disco_posix_nao_e_autorizavel_em_runtime); o ancestral autorizável
    mais próximo é o próprio `tmp_path`.
    """
    return _raiz_do_drive(tmp_path) if sys.platform == "win32" else str(tmp_path)


@pytest.mark.skipif(sys.platform != "win32",
                    reason="só no Windows a raiz do drive é autorizável em runtime; no POSIX `/` é raiz-contêiner")
def test_raiz_de_drive_autorizada_libera_subpastas(roots_isolados, cliente, tmp_path):
    alvo = tmp_path / "e4rf_sub"
    alvo.mkdir()
    with pytest.raises(HTTPException):
        roots_isolados._validate_local_path(str(alvo))  # fora do sandbox

    r = cliente.post("/api/reversa/authorize_path", json={"path": _raiz_do_drive(tmp_path)})
    assert r.status_code == 200, r.text
    assert r.json()["authorized"] is True

    assert roots_isolados._validate_local_path(str(alvo)) == alvo.resolve()  # antes: 400


def test_raiz_de_drive_em_reversa_allowed_roots_libera_subpastas(roots_isolados, monkeypatch, tmp_path):
    import backend.config as config

    alvo = tmp_path / "e4rf_env"
    alvo.mkdir()
    monkeypatch.setattr(config, "REVERSA_ALLOWED_ROOTS", [_raiz_do_drive(tmp_path)])

    assert roots_isolados._validate_local_path(str(alvo)) == alvo.resolve()  # antes: 400


def test_raiz_de_drive_como_projects_path_libera_subpastas(roots_isolados, monkeypatch, tmp_path):
    import backend.config as config

    alvo = tmp_path / "e4rf_pp"
    alvo.mkdir()
    monkeypatch.setattr(config, "PROJECTS_PATH", _raiz_do_drive(tmp_path))

    assert roots_isolados._validate_local_path(str(alvo)) == alvo.resolve()  # antes: 400


@pytest.mark.skipif(sys.platform == "win32", reason="raiz do disco POSIX")
def test_raiz_do_disco_posix_nao_e_autorizavel_em_runtime(roots_isolados, cliente, tmp_path):
    """No POSIX, `/` é raiz-contêiner: autorizá-la liberaria o disco inteiro. O
    authorize_path recusa com 403, e as subpastas continuam fora do sandbox."""
    alvo = tmp_path / "e4rf_posix"
    alvo.mkdir()

    r = cliente.post("/api/reversa/authorize_path", json={"path": "/"})

    assert r.status_code == 403, r.text
    with pytest.raises(HTTPException) as ei:
        roots_isolados._validate_local_path(str(alvo))
    assert ei.value.status_code == 400


def test_raiz_de_drive_autorizada_nao_libera_pasta_critica(roots_isolados, cliente, tmp_path):
    """A denylist do authorize_path (pastas críticas do SO) continua valendo quando
    a pasta só é aceita por uma raiz autorizada em runtime que a CONTÉM.

    No POSIX a raiz autorizada é `tmp_path`, porque `/` não é autorizável (ver
    `_ancestral_autorizavel`); a regra testada é a mesma nas duas plataformas."""
    critica = tmp_path / "e4rf_Windows"
    (critica / "System32").mkdir(parents=True)
    roots_isolados._AUTHORIZE_DENYLIST[:] = [str(critica.resolve()).lower()]
    r = cliente.post("/api/reversa/authorize_path", json={"path": _ancestral_autorizavel(tmp_path)})
    assert r.status_code == 200, r.text

    for caminho in (critica, critica / "System32"):
        with pytest.raises(HTTPException) as ei:
            roots_isolados._validate_local_path(str(caminho))
        assert ei.value.status_code == 400
    assert cliente.post("/api/reversa/authorize_path", json={"path": str(critica)}).status_code == 403


def test_prefixo_sem_separador_continua_fora(roots_isolados, cliente, tmp_path):
    """Autorizar `...\\e4rfa` não libera o irmão `...\\e4rfab` (mesmo prefixo)."""
    a = tmp_path / "e4rfa"
    ab = tmp_path / "e4rfab"
    a.mkdir()
    ab.mkdir()
    assert cliente.post("/api/reversa/authorize_path", json={"path": str(a)}).status_code == 200

    assert roots_isolados._validate_local_path(str(a)) == a.resolve()
    with pytest.raises(HTTPException):
        roots_isolados._validate_local_path(str(ab))


# ---------------------------------------------------------------------------
# Banco isolado (rename / accept_update / analyze_by_id / chat)
# ---------------------------------------------------------------------------

@pytest.fixture
def banco(tmp_path, monkeypatch):
    """SQLite próprio do teste no lugar do `SessionLocal` (inclui o `get_db`)."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    import backend.database as db_module

    engine = create_engine(f"sqlite:///{tmp_path / 'e4rf.db'}", connect_args={"check_same_thread": False})
    db_module.Base.metadata.create_all(bind=engine)
    sessao = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(db_module, "SessionLocal", sessao)

    def inserir(**campos) -> int:
        db = sessao()
        try:
            r = db_module.RepositorioAnalisado(**campos)
            db.add(r)
            db.commit()
            return r.id
        finally:
            db.close()

    def linha(id_: int):
        db = sessao()
        try:
            return db.query(db_module.RepositorioAnalisado).filter_by(id=id_).first()
        finally:
            db.close()

    yield SimpleNamespace(inserir=inserir, linha=linha)
    engine.dispose()


# ---------------------------------------------------------------------------
# reversa-router#4 / xcut-contracts#14 — rename não faz `str.replace` global
# (já corrigido na etapa 3: DB em routers/reversa.py; Blueprint/manifest no
# orquestrador, reversa-orch#9)
# ---------------------------------------------------------------------------

def test_rename_do_cenario_real_reversa_para_reversa_sandeco(sdd, cliente, banco):
    """Linha 371 do banco real: pasta `reversa` dentro de `_reversa_sdd` (o pai contém o
    nome). Antes: caminho `_reversa-sandeco_sdd/reversa-sandeco` (inexistente), prosa e
    nomes de arquivo do Blueprint/manifest reescritos."""
    blueprint = ("# Blueprint Reversa — reversa\n\n## 1. Visão\n\n"
                 "O projeto reversa usa o pipeline de engenharia reversa (_reversa_sdd). "
                 "Veja reversa_orchestrator.py.\n")
    manifest = {"repo_name": "reversa", "source": {"source_url": "https://github.com/sandeco/reversa"},
                "files": {"reversa_notes.md": {"sha256": "abc"}, "Blueprint_Reversa_reversa.md": {}}}
    sdd.criar("reversa", {"Blueprint_Reversa_reversa.md": blueprint, "reversa_notes.md": "notas",
                          "manifest.json": json.dumps(manifest)})
    destino = sdd.base / "reversa-sandeco"
    sdd.criadas.append(destino)
    caminho_real = str(sdd.base.parent / "_reversa_sdd" / "reversa")
    rid = banco.inserir(url="https://github.com/sandeco/reversa", nome="reversa",
                        reversa_artifacts_dir=caminho_real)

    r = cliente.post("/api/reversa/rename/reversa", json={"new_name": "reversa-sandeco"})

    assert r.status_code == 200, r.text
    assert r.json()["db_rows_updated"] == 1
    assert banco.linha(rid).reversa_artifacts_dir == str(destino)  # não '_reversa-sandeco_sdd/...'
    texto = (destino / "Blueprint_Reversa_reversa-sandeco.md").read_text(encoding="utf-8")
    assert texto.startswith("# Blueprint Reversa — reversa-sandeco")  # a identidade no título
    assert "pipeline de engenharia reversa (_reversa_sdd)" in texto  # a prosa fica intacta
    assert "reversa_orchestrator.py" in texto
    novo_manifest = json.loads((destino / "manifest.json").read_text(encoding="utf-8"))
    assert "reversa_notes.md" in novo_manifest["files"]  # a entrada ainda aponta para um arquivo real
    assert (destino / "reversa_notes.md").exists()


def test_accept_update_com_rename_nao_corrompe_o_pai(sdd, banco, runners):
    from backend.app import app

    sdd.criar("reversa", {"Blueprint_Reversa_reversa.md": "# Blueprint reversa\n"})
    sdd.criadas.append(sdd.base / "sandeco-reversa")
    rid = banco.inserir(url="https://github.com/sandeco/reversa", nome="reversa", update_pendente=True,
                        reversa_artifacts_dir=str(sdd.base.parent / "_reversa_sdd" / "reversa"))

    r = TestClient(app).post(f"/api/reversa/accept_update/{rid}",
                             json={"accept": True, "do_rename": True, "new_name": "sandeco-reversa"})

    assert r.status_code == 200, r.text
    assert banco.linha(rid).reversa_artifacts_dir == str(sdd.base / "sandeco-reversa")


# ---------------------------------------------------------------------------
# reversa-router#5 — o `_workspaces` REAL do orquestrador é aceito (já corrigido
# na etapa 1: o root vem de `_WORKSPACE_BASE`, não de PROJECTS_PATH/Verificador_...)
# ---------------------------------------------------------------------------

def test_scan_local_aceita_a_pasta_extraida_pelo_upload(cliente, monkeypatch, tmp_path):
    import io
    import zipfile

    import backend.app as app_module
    import backend.config as config
    from backend.reversa_orchestrator import get_default_orchestrator
    from backend.state import active_tasks

    chamadas = []
    monkeypatch.setattr(app_module, "_local_scan_runner", lambda *a, **k: chamadas.append(a))
    monkeypatch.setattr(app_module, "_reversa_local_runner", lambda *a, **k: chamadas.append(a))
    # PROJECTS_PATH não contém o workspace (layout real: D:\Projetos x Desktop\...\_workspaces)
    monkeypatch.setattr(config, "PROJECTS_PATH", str(tmp_path / "portfolio"))
    (tmp_path / "portfolio").mkdir()
    ws = get_default_orchestrator().workspace_dir
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("main.py", "print('oi')")
    tasks = []
    try:
        up = cliente.post("/api/reversa/upload_archive",
                          files={"file": ("e4rf_meu.zip", buf.getvalue(), "application/zip")})
        assert up.status_code == 200, up.text
        tasks.append(up.json()["task_id"])
        extraido = up.json()["extracted_dir"]
        assert os.path.normcase(extraido).startswith(os.path.normcase(str(ws)))

        for rota in ("/api/reversa/scan_local", "/api/reversa/analyze_local"):
            r = cliente.post(rota, json={"path": extraido, "acknowledged_size_warning": True})
            assert r.status_code == 200, (rota, r.text)  # antes: 400 "Path fora do sandbox"
            if r.json().get("task_id"):
                tasks.append(r.json()["task_id"])
    finally:
        for tid in tasks:
            active_tasks.pop(tid, None)
        shutil.rmtree(ws / "upload_e4rf_meu", ignore_errors=True)


# ---------------------------------------------------------------------------
# reversa-router#8 — re-upload do mesmo nome não apaga a pasta em análise (já
# corrigido na etapa 3, vcs-sources#11: 409 antes do rmtree) — inclusive com um
# ZIP corrompido, que antes apagava a pasta e SÓ DEPOIS falhava com 400
# ---------------------------------------------------------------------------

def test_reupload_corrompido_com_scan_em_andamento_nao_apaga_a_pasta(cliente, monkeypatch):
    import io
    import zipfile

    import backend.app as app_module
    from backend.state import active_tasks

    monkeypatch.setattr(app_module, "_local_scan_runner", lambda *a, **k: None)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("main.py", "print('oi')")
    primeiro = cliente.post("/api/reversa/upload_archive",
                            files={"file": ("e4rf_dup.zip", buf.getvalue(), "application/zip")})
    assert primeiro.status_code == 200, primeiro.text
    tid = primeiro.json()["task_id"]
    pasta = primeiro.json()["extracted_dir"]
    try:
        active_tasks[tid].update({"status": "running"})

        segundo = cliente.post("/api/reversa/upload_archive",
                               files={"file": ("e4rf_dup.zip", b"isto nao e um zip", "application/zip")})

        assert segundo.status_code == 409, segundo.text
        assert os.path.exists(os.path.join(pasta, "main.py"))  # a pasta em uso continua intacta
    finally:
        active_tasks.pop(tid, None)
        shutil.rmtree(pasta, ignore_errors=True)


# ---------------------------------------------------------------------------
# reversa-router#16 — analyze_by_id / accept_update / analyze path-param
# deduplicam por URL e a rota path-param valida a URL antes de criar a task
# ---------------------------------------------------------------------------

@pytest.fixture
def runners(monkeypatch):
    """Runners Reversa trocados por espiões; limpa as tasks criadas."""
    import backend.app as app_module
    from backend.state import active_tasks

    antes = set(active_tasks.keys())
    chamadas = {"single": [], "url": []}
    monkeypatch.setattr(app_module, "_reversa_single_runner",
                        lambda *a, **k: chamadas["single"].append((a, k)))
    monkeypatch.setattr(app_module, "_reversa_url_runner", lambda *a, **k: chamadas["url"].append(a))
    yield SimpleNamespace(chamadas=chamadas, active_tasks=active_tasks)
    for tid in set(active_tasks.keys()) - antes:
        active_tasks.pop(tid, None)


def test_analyze_by_id_duas_vezes_reaproveita_a_task(banco, runners):
    from backend.app import app

    rid = banco.inserir(url="https://github.com/o/e4rfdup", nome="e4rfdup")
    c = TestClient(app)

    r1 = c.post(f"/api/reversa/analyze_by_id/{rid}")
    r2 = c.post(f"/api/reversa/analyze_by_id/{rid}")

    assert r1.status_code == 200 and r2.status_code == 200, (r1.text, r2.text)
    assert r2.json()["task_id"] == r1.json()["task_id"]  # antes: 2 tasks, 2 pipelines na mesma pasta
    assert r2.json().get("dedup") is True
    assert len(runners.chamadas["single"]) == 1


def test_analyze_by_id_com_reversa_por_url_em_andamento_reaproveita(banco, runners):
    """O /analyze (Reversa por URL) em andamento para a MESMA URL também conta."""
    from backend.app import app
    from backend.state import campos_de_alvo

    rid = banco.inserir(url="https://github.com/o/e4rfdup2", nome="e4rfdup2")
    runners.active_tasks["e4rf-rodando"] = {"status": "running", "progress": 10, "message": "",
                                            "result": None, "error": None,
                                            **campos_de_alvo("https://github.com/o/e4rfdup2.git", "reversa")}

    r = TestClient(app).post(f"/api/reversa/analyze_by_id/{rid}")

    assert r.status_code == 200, r.text
    assert r.json()["task_id"] == "e4rf-rodando"
    assert runners.chamadas["single"] == []


def test_analyze_by_id_nao_confunde_com_analise_rapida(banco, runners):
    from backend.app import app
    from backend.state import campos_de_alvo

    rid = banco.inserir(url="https://github.com/o/e4rfdup3", nome="e4rfdup3")
    runners.active_tasks["e4rf-rapida"] = {"status": "running", "progress": 10, "message": "",
                                           "result": None, "error": None,
                                           **campos_de_alvo("https://github.com/o/e4rfdup3", "analyze")}

    r = TestClient(app).post(f"/api/reversa/analyze_by_id/{rid}")

    assert r.status_code == 200, r.text
    assert r.json()["task_id"] != "e4rf-rapida"
    assert len(runners.chamadas["single"]) == 1


def test_accept_update_com_reversa_em_andamento_devolve_409_sem_mexer(sdd, banco, runners):
    from backend.app import app

    sdd.criar("e4rfacc", {"Blueprint_Reversa_e4rfacc.md": "# Blueprint e4rfacc\n"})
    rid = banco.inserir(url="https://github.com/o/e4rfacc", nome="e4rfacc", update_pendente=True,
                        reversa_artifacts_dir=str(sdd.base / "e4rfacc"))
    c = TestClient(app)
    primeira = c.post(f"/api/reversa/analyze_by_id/{rid}")
    assert primeira.status_code == 200, primeira.text

    r = c.post(f"/api/reversa/accept_update/{rid}",
               json={"accept": True, "do_rename": True, "new_name": "e4rfacc-v2"})

    assert r.status_code == 409, r.text  # antes: 200 e um 2º pipeline na mesma pasta/clone
    assert primeira.json()["task_id"] in r.json()["detail"]
    assert len(runners.chamadas["single"]) == 1
    assert (sdd.base / "e4rfacc").is_dir() and not (sdd.base / "e4rfacc-v2").exists()  # sem rename
    assert bool(banco.linha(rid).update_pendente) is True  # a decisão continua pendente


def test_recusar_update_com_reversa_em_andamento_continua_permitido(banco, runners):
    from backend.app import app

    rid = banco.inserir(url="https://github.com/o/e4rfrec", nome="e4rfrec", update_pendente=True)
    c = TestClient(app)
    assert c.post(f"/api/reversa/analyze_by_id/{rid}").status_code == 200

    r = c.post(f"/api/reversa/accept_update/{rid}", json={"accept": False})

    assert r.status_code == 200, r.text
    assert bool(banco.linha(rid).update_pendente) is False


@pytest.mark.parametrize("url", ["file:///C:/Windows/win.ini", "http://127.0.0.1:9000/x", "--upload-pack=x",
                                 "https://localhost/o/r"])
def test_analyze_path_param_valida_a_url_antes_de_criar_a_task(runners, url):
    from backend.app import app

    antes = set(runners.active_tasks.keys())
    r = TestClient(app).post("/api/reversa/analyze/o/r/cli/src", json={"url": url})

    assert r.status_code == 400, r.text  # antes: 200 e a task era criada (e falhava depois)
    assert runners.chamadas["url"] == []
    assert set(runners.active_tasks.keys()) == antes


def test_analyze_path_param_deduplica_por_url(runners):
    from backend.app import app

    c = TestClient(app)
    corpo = {"url": "https://github.com/o/e4rfpp"}
    r1 = c.post("/api/reversa/analyze/o/e4rfpp/cli/src", json=corpo)
    r2 = c.post("/api/reversa/analyze/o/e4rfpp/cli", json=corpo)
    r3 = c.post("/api/reversa/analyze", json={**corpo, "acknowledged_size_warning": True})

    assert r1.status_code == 200, r1.text
    assert r2.json()["task_id"] == r1.json()["task_id"] and r2.json().get("dedup") is True
    assert r3.json()["task_id"] == r1.json()["task_id"]  # o /analyze também vê a task path-param
    assert len(runners.chamadas["url"]) == 1
    assert runners.chamadas["url"][0][5] == "cli/src"  # focus_path da rota


# ---------------------------------------------------------------------------
# reversa-router#11 — links das fontes do chat vêm do repositório CERTO
# ---------------------------------------------------------------------------

_GRAFO_CHAT = {"nodes": [{"tipo": "func", "nome": "processar", "arquivo": "src/app.py", "linha_inicio": 7}]}


def _links(r) -> list[str]:
    assert r.status_code == 200, r.text
    return [f["link"] for f in r.json()["fontes"]]


def test_chat_usa_a_linha_da_pasta_e_nao_a_primeira_que_contem_o_nome(sdd, cliente, banco, llm_mock):
    sdd.criar("e4aider", {"code_graph.json": json.dumps(_GRAFO_CHAT)})
    banco.inserir(url="https://github.com/hotovo/e4aider-desk", nome="e4aider-desk")  # rowid menor
    banco.inserir(url="https://github.com/Aider-AI/e4aider", nome="Aider",
                  reversa_artifacts_dir=str(sdd.base / "e4aider"))

    links = _links(cliente.post("/api/reversa/chat/e4aider", json={"pergunta": "o que faz processar"}))

    assert links and all("github.com/Aider-AI/e4aider/" in l for l in links), links  # antes: hotovo/e4aider-desk


def test_chat_linha_legada_sem_pasta_casa_pela_url(sdd, cliente, banco, llm_mock):
    sdd.criar("e4skills", {"code_graph.json": json.dumps(_GRAFO_CHAT)})
    banco.inserir(url="https://github.com/ComposioHQ/awesome-claude-e4skills", nome="awesome-claude-e4skills")
    banco.inserir(url="https://github.com/anthropics/e4skills", nome="Skills oficiais")

    links = _links(cliente.post("/api/reversa/chat/e4skills", json={"pergunta": "o que faz processar"}))

    assert links and all("github.com/anthropics/e4skills/" in l for l in links), links


def test_chat_linha_legada_com_nome_igual_a_pasta(sdd, cliente, banco, llm_mock):
    """Linha legada cujo `nome` É a pasta (URL com outro nome): continua ligada — só o
    casamento por SUBSTRING (`nome` contém a pasta) saiu."""
    sdd.criar("e4pedidos", {"code_graph.json": json.dumps(_GRAFO_CHAT)})
    banco.inserir(url="https://github.com/o/e4pedidos-desk", nome="e4pedidos-desk")
    banco.inserir(url="https://gitlab.com/acme/sistema-de-pedidos", nome="e4pedidos")

    links = _links(cliente.post("/api/reversa/chat/e4pedidos", json={"pergunta": "o que faz processar"}))

    assert links and all(l.startswith("https://gitlab.com/acme/sistema-de-pedidos/") for l in links), links


def test_chat_sem_linha_correspondente_nao_inventa_link(sdd, cliente, banco, llm_mock):
    sdd.criar("e4transformers", {"code_graph.json": json.dumps(_GRAFO_CHAT)})
    banco.inserir(url="https://github.com/ArturTanona/e4transformers-for-lawyers",
                  nome="e4transformers-for-lawyers")

    links = _links(cliente.post("/api/reversa/chat/e4transformers", json={"pergunta": "o que faz processar"}))

    assert links == [""], links  # antes: link para outro repositório


def test_chat_com_duas_linhas_ambiguas_nao_escolhe_uma(sdd, cliente, banco, llm_mock):
    sdd.criar("e4ambig", {"code_graph.json": json.dumps(_GRAFO_CHAT)})
    banco.inserir(url="https://github.com/a/e4ambig", nome="e4ambig")
    banco.inserir(url="https://github.com/b/e4ambig", nome="e4ambig")

    links = _links(cliente.post("/api/reversa/chat/e4ambig", json={"pergunta": "o que faz processar"}))

    assert links == [""], links
