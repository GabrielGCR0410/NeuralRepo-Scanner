"""Regressão (etapa 3 / router_frontend) — identidade das pastas Reversa no router.

Achados cobertos:
  * reversa-router#1 — `POST /api/reversa/open_folder`: quando a pasta exata não
    existia, o fuzzy por SUBSTRING (`alvo in nome or nome in alvo`) abria no
    Explorer a pasta de OUTRO repositório (`node` para `foo/node-fetch`,
    `gitreverse` para `LoneWolfKing/GIT`) e respondia 200; um ARQUIVO com o nome
    exato na raiz do sdd dava 500 (NotADirectoryError no `iterdir`).
  * reversa-router#10 — artefatos de análises locais de pastas com espaço/acento
    ('Projeto Secretária') eram inalcançáveis: a allowlist de charset do router
    (`[A-Za-z0-9._-]`) devolvia 400 em artifacts/status/clarify/synthetic_prompt/
    pdf/rename... — inclusive no rename, o único jeito de consertar o nome.
  * reversa-router#9 (mesmo tema de frontend#3/live#1) — `accept_update` com
    `do_rename` usava `repo.nome` (nome de exibição escolhido pelo LLM) como
    ORIGEM do rename: 400 "origem inexistente" e `update_pendente` preso em True.
    O card do histórico ganha `POST /api/reversa/identity` para achar a pasta de
    artefatos de uma URL quando a linha não registra `reversa_artifacts_dir`.

`os.startfile` é sempre neutralizado (nunca abre o Explorer); o sdd_base é o
hermético (tmp) da sessão e cada pasta criada aqui é removida no teardown.
"""
from __future__ import annotations

import json
import os
import shutil
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

_BLUEPRINT = (
    "# Blueprint Reversa\n\n"
    "## 2. Stack Tecnológico Completo\n\n"
    "| Camada | Tecnologia | Versao | Proposito | Confianca |\n"
    "|--------|------------|--------|-----------|-----------|\n"
    "| Stack | Python 3.12 | - | - | 🟡 |\n"
) + ("Conteúdo de exemplo do Blueprint. " * 20)

_CLARIFICATIONS = {
    "clarifications": [
        {"id": "q1", "priority": "alta", "category": "negocio", "question": "Quem usa?",
         "context": "", "answer": ""},
        {"id": "q2", "priority": "media", "category": "dados", "question": "Qual banco?",
         "context": "", "answer": ""},
    ],
    "total": 2, "answered": 0, "pending": 2,
}


@pytest.fixture
def sdd(monkeypatch):
    """sdd_base hermético + fábrica de pastas de artefatos (removidas no teardown).

    `os.startfile` vira um spy: `sdd.abertas` lista o que o endpoint abriria.
    """
    from backend.reversa_orchestrator import get_default_orchestrator

    orch = get_default_orchestrator()
    orch.sdd_base.mkdir(parents=True, exist_ok=True)
    abertas: list[str] = []
    monkeypatch.setattr(os, "startfile", lambda p: abertas.append(str(p)), raising=False)
    criadas: list = []

    def criar(nome: str, fonte: str | None = None, blueprint: bool = True,
              clarifications: dict | None = None):
        pasta = orch.sdd_base / nome
        pasta.mkdir(parents=True, exist_ok=True)
        criadas.append(pasta)
        if fonte:
            (pasta / "manifest.json").write_text(
                json.dumps({"source": {"source_url": fonte}}), encoding="utf-8")
        if blueprint:
            (pasta / f"Blueprint_Reversa_{nome}.md").write_text(_BLUEPRINT, encoding="utf-8")
        if clarifications is not None:
            (pasta / "clarifications.json").write_text(
                json.dumps(clarifications, ensure_ascii=False), encoding="utf-8")
        return pasta

    def registrar(caminho):
        criadas.append(caminho)
        return caminho

    yield SimpleNamespace(orch=orch, base=orch.sdd_base, criar=criar,
                          registrar=registrar, abertas=abertas)
    for p in criadas:
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
        elif p.exists():
            p.unlink()


@pytest.fixture
def cliente():
    from backend.app import app

    return TestClient(app, raise_server_exceptions=False)


def _abrir(cliente, url: str, **extra):
    return cliente.post("/api/reversa/open_folder", json={"url": url, **extra})


# ---------------------------------------------------------------------------
# reversa-router#1 — open_folder não abre a pasta de outro repositório
# ---------------------------------------------------------------------------

def test_open_folder_nao_abre_pasta_cujo_nome_e_substring_do_repo(sdd, cliente):
    sdd.criar("e3rfnode", fonte="https://github.com/outro-owner/e3rfnode")

    r = _abrir(cliente, "https://github.com/foo/e3rfnode-fetch")

    assert r.status_code == 404, r.text  # antes: 200 abrindo `e3rfnode`
    assert sdd.abertas == []
    assert "e3rfnode" in r.json()["detail"]  # vira SUGESTÃO, sem abrir nada


def test_open_folder_nao_abre_pasta_que_contem_o_nome_do_repo(sdd, cliente):
    sdd.criar("e3rfgitreverse")

    r = _abrir(cliente, "https://github.com/LoneWolfKing/e3rfgit")

    assert r.status_code == 404, r.text  # antes: 200 abrindo `e3rfgitreverse`
    assert sdd.abertas == []
    assert "e3rfgitreverse" in r.json()["detail"]


def test_open_folder_nao_abre_variante_de_foco_de_outra_fonte(sdd, cliente):
    """`<repo>__<x>` só é a MESMA identidade se os artefatos forem da mesma fonte:
    `e3rfhom__bob` é o homônimo de bob, não uma análise focada de alice."""
    sdd.criar("e3rfhom__bob", fonte="https://github.com/bob/e3rfhom")

    r = _abrir(cliente, "https://github.com/alice/e3rfhom")

    assert r.status_code == 404, r.text  # antes: 200 abrindo a pasta de bob
    assert sdd.abertas == []


def test_open_folder_arquivo_com_o_nome_exato_na_raiz_devolve_404(sdd, cliente):
    arquivo = sdd.registrar(sdd.base / "e3rf_LEIAME.md")
    arquivo.write_text("não é pasta de artefatos", encoding="utf-8")

    r = _abrir(cliente, "https://github.com/x/e3rf_LEIAME.md")

    assert r.status_code == 404, r.text  # antes: 500 (NotADirectoryError)
    assert sdd.abertas == []


def test_open_folder_abre_a_pasta_exata(sdd, cliente):
    pasta = sdd.criar("e3rfexata", fonte="https://github.com/o/e3rfexata")

    r = _abrir(cliente, "https://github.com/o/e3rfexata")

    assert r.status_code == 200, r.text
    assert sdd.abertas == [str(pasta)]


def test_open_folder_abre_variante_de_foco_da_mesma_fonte(sdd, cliente):
    pasta = sdd.criar("e3rffoco__cli_src", fonte="https://github.com/o/e3rffoco")

    r = _abrir(cliente, "https://github.com/o/e3rffoco")

    assert r.status_code == 200, r.text
    assert sdd.abertas == [str(pasta)]


def test_open_folder_usa_a_pasta_informada_pelo_card(sdd, cliente):
    """O card conhece a pasta (basename de `reversa_artifacts_dir`) — ex.: depois de
    um rename, a pasta não é mais a identidade derivada da URL."""
    pasta = sdd.criar("e3rfrenomeado", fonte="https://github.com/o/e3rforiginal")

    r = _abrir(cliente, "https://github.com/o/e3rforiginal", repo_name="e3rfrenomeado")

    assert r.status_code == 200, r.text  # antes: 404 (o campo era ignorado)
    assert sdd.abertas == [str(pasta)]


def test_open_folder_recusa_repo_name_perigoso(sdd, cliente):
    r = _abrir(cliente, "https://github.com/o/x", repo_name="../fora")

    assert r.status_code == 400, r.text
    assert sdd.abertas == []


# ---------------------------------------------------------------------------
# POST /api/reversa/identity — a pasta de artefatos de uma URL (sem abrir nada)
# ---------------------------------------------------------------------------

def test_identity_resolve_homonimos_pela_fonte(sdd, cliente):
    sdd.criar("e3rfskills", fonte="https://github.com/outro-owner/e3rfskills")
    sdd.criar("e3rfskills__anthropics", fonte="https://github.com/anthropics/e3rfskills")

    r1 = cliente.post("/api/reversa/identity", json={"url": "https://github.com/anthropics/e3rfskills"})
    r2 = cliente.post("/api/reversa/identity", json={"url": "https://github.com/outro-owner/e3rfskills"})

    assert r1.status_code == 200, r1.text
    assert r1.json()["repo_name"] == "e3rfskills__anthropics"
    assert r1.json()["existe"] is True
    assert r2.json()["repo_name"] == "e3rfskills"
    assert sdd.abertas == []


def test_identity_de_repo_sem_artefatos(sdd, cliente):
    r = cliente.post("/api/reversa/identity", json={"url": "https://github.com/novo/e3rfnadaaqui"})

    assert r.status_code == 200, r.text
    # (`pastas_similares` depende das pastas que outros testes deixaram no sdd hermético)
    assert r.json()["repo_name"] == "e3rfnadaaqui"
    assert r.json()["existe"] is False


# ---------------------------------------------------------------------------
# reversa-router#10 — pastas com espaço/acento são alcançáveis
# ---------------------------------------------------------------------------

_PASTA_LOCAL = "Projeto Secretária E3"
_ROTAS_GET = [
    "/api/reversa/artifacts/{nome}",
    "/api/reversa/status/{nome}",
    "/api/reversa/clarify/{nome}",
    "/api/reversa/synthetic_prompt/{nome}?mode=quick",
]


@pytest.mark.parametrize("rota", _ROTAS_GET)
def test_artefatos_de_pasta_local_com_espaco_e_acento_sao_alcancaveis(sdd, cliente, rota):
    sdd.criar(_PASTA_LOCAL, clarifications=_CLARIFICATIONS)

    r = cliente.get(rota.format(nome=quote(_PASTA_LOCAL)))

    assert r.status_code == 200, r.text  # antes: 400 "repo_name inválido"


def test_clarify_de_pasta_com_acento_devolve_as_perguntas(sdd, cliente):
    sdd.criar(_PASTA_LOCAL, clarifications=_CLARIFICATIONS)

    r = cliente.get(f"/api/reversa/clarify/{quote(_PASTA_LOCAL)}")

    assert r.status_code == 200, r.text
    assert r.json()["pending"] == 2


def test_pdf_de_pasta_com_acento(sdd, cliente):
    from backend.services.pdf_exporter import can_export

    if not can_export().get("any"):
        pytest.skip("nenhum backend de PDF instalado (weasyprint/reportlab)")
    sdd.criar(_PASTA_LOCAL)

    r = cliente.get(f"/api/reversa/blueprint/{quote(_PASTA_LOCAL)}/pdf")

    assert r.status_code == 200, r.text
    assert r.content.startswith(b"%PDF")


def test_rename_aceita_origem_com_acento_e_exige_destino_seguro(sdd, cliente):
    sdd.criar(_PASTA_LOCAL)
    destino = sdd.registrar(sdd.base / "projeto-secretaria-e3")

    ruim = cliente.post(f"/api/reversa/rename/{quote(_PASTA_LOCAL)}",
                        json={"new_name": "Outro Nome Com Espaço"})
    ok = cliente.post(f"/api/reversa/rename/{quote(_PASTA_LOCAL)}",
                      json={"new_name": "projeto-secretaria-e3"})

    assert ruim.status_code == 400, ruim.text  # nome NOVO continua na allowlist estrita
    assert ok.status_code == 200, ok.text  # antes: 400 na ORIGEM
    assert destino.is_dir()
    assert (destino / "Blueprint_Reversa_projeto-secretaria-e3.md").exists()


@pytest.mark.parametrize("nome", ["Projeto Secretária", "IA Anticorrupção", "Nexus IDE", "R&D (v2)"])
def test_validador_aceita_nomes_de_pasta_com_espaco_e_acento(nome):
    from backend.routers.reversa import _validate_repo_name_safe

    assert _validate_repo_name_safe(nome) == nome


@pytest.mark.parametrize("nome", [
    "", "   ", ".", "..", "a..b", "../x", "..\\x", "a/b", "a\\b", "C:x", "a:b", "x*", "x?",
    "x|y", "a<b", 'a"b', "nome.", "nome ", "a\x00b", "a\tb", "x" * 201,
])
def test_validador_continua_recusando_nomes_perigosos(nome):
    from backend.routers.reversa import _validate_repo_name_safe

    with pytest.raises(HTTPException) as ei:
        _validate_repo_name_safe(nome)
    assert ei.value.status_code == 400


# ---------------------------------------------------------------------------
# reversa-router#9 — accept_update renomeia a PASTA de artefatos
# ---------------------------------------------------------------------------

def _db_isolado(tmp_path, monkeypatch):
    import backend.database as db_module

    engine = create_engine(f"sqlite:///{tmp_path / 'e3rf.db'}",
                           connect_args={"check_same_thread": False})
    db_module.Base.metadata.create_all(bind=engine)
    sessao = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(db_module, "SessionLocal", sessao)
    return db_module, sessao


def _repo(sessao, db_module, **campos) -> int:
    db = sessao()
    try:
        r = db_module.RepositorioAnalisado(**campos)
        db.add(r)
        db.commit()
        return r.id
    finally:
        db.close()


def _cliente_admin() -> TestClient:
    from backend.app import app

    return TestClient(app)


def _sem_pipeline(monkeypatch):
    import backend.app as app_module
    from backend.state import active_tasks

    chamadas = []

    def _spy(*a, **k):
        # Etapa 4 (reversa-router#16): encerra a task como o runner real (o TestClient
        # o roda até o fim) — 'pending' para sempre travava o dedup por URL.
        chamadas.append((a, k))
        active_tasks.pop(a[0], None)

    monkeypatch.setattr(app_module, "_reversa_single_runner", _spy)
    return chamadas


@pytest.mark.parametrize("registra_pasta", [True, False], ids=["com_artifacts_dir", "linha_legada"])
def test_accept_update_renomeia_a_pasta_de_artefatos_nao_o_nome_de_exibicao(
        sdd, tmp_path, monkeypatch, registra_pasta):
    db_module, sessao = _db_isolado(tmp_path, monkeypatch)
    url = "https://github.com/rapidsai/e3rfnode9"
    pasta = sdd.criar("e3rfnode9", fonte=url)
    destino = sdd.registrar(sdd.base / "e3rfnode9-v2")
    rid = _repo(sessao, db_module, url=url, nome="node-rapids", update_pendente=True,
                reversa_artifacts_dir=str(pasta) if registra_pasta else "")
    chamadas = _sem_pipeline(monkeypatch)

    r = _cliente_admin().post(
        f"/api/reversa/accept_update/{rid}",
        json={"accept": True, "do_rename": True, "new_name": "e3rfnode9-v2"})

    assert r.status_code == 200, r.text  # antes: 400 "origem inexistente 'node-rapids'"
    assert r.json()["renamed_to"] == "e3rfnode9-v2"
    assert destino.is_dir() and not pasta.exists()
    assert len(chamadas) == 1
    db = sessao()
    try:
        linha = db.query(db_module.RepositorioAnalisado).filter_by(id=rid).first()
        assert bool(linha.update_pendente) is False
        assert linha.reversa_artifacts_dir == str(sdd.base / "e3rfnode9-v2")
    finally:
        db.close()


def test_accept_update_nao_corrompe_o_caminho_ao_renomear(sdd, tmp_path, monkeypatch):
    """O caminho novo é `sdd_base/<novo>` — antes um `str.replace(nome, novo)` sobre o
    caminho INTEIRO trocava também trechos do diretório-pai que continham o nome."""
    db_module, sessao = _db_isolado(tmp_path, monkeypatch)
    url = "https://github.com/o/e3rfa"
    pasta = sdd.criar("e3rfa", fonte=url)
    sdd.registrar(sdd.base / "e3rfb")
    caminho_legado = str(sdd.base.parent / "e3rfa_pai" / "e3rfa")  # pai também contém o nome
    rid = _repo(sessao, db_module, url=url, nome="e3rfa", update_pendente=True,
                reversa_artifacts_dir=caminho_legado)
    _sem_pipeline(monkeypatch)
    assert pasta.is_dir()

    r = _cliente_admin().post(
        f"/api/reversa/accept_update/{rid}",
        json={"accept": True, "do_rename": True, "new_name": "e3rfb"})

    assert r.status_code == 200, r.text
    db = sessao()
    try:
        linha = db.query(db_module.RepositorioAnalisado).filter_by(id=rid).first()
        assert linha.reversa_artifacts_dir == str(sdd.base / "e3rfb")
    finally:
        db.close()


# ---------------------------------------------------------------------------
# xcut-contracts#10 (pedido cruzado do orquestrador) — POST /rename atualiza as
# linhas pela PASTA de artefatos, não por `nome`
# ---------------------------------------------------------------------------

def test_rename_atualiza_as_linhas_da_pasta_e_nao_as_de_mesmo_nome(sdd, tmp_path, monkeypatch):
    db_module, sessao = _db_isolado(tmp_path, monkeypatch)
    pasta = sdd.criar("e3rfren", fonte="https://github.com/o/e3rfren")
    sdd.registrar(sdd.base / "e3rfren-v2")
    # A: nome de exibição do LLM ≠ pasta; caminho gravado com o pai contendo o nome.
    a = _repo(sessao, db_module, url="https://github.com/o/e3rfren", nome="node-rapids",
              reversa_artifacts_dir=str(sdd.base.parent / "e3rfren_x" / "e3rfren"))
    # B: linha legada sem pasta registrada, com o nome antigo (comportamento da Sprint 50).
    b = _repo(sessao, db_module, url="local://e3rfren", nome="e3rfren")
    # C: MESMO nome, mas os artefatos dela estão em OUTRA pasta — não é desta identidade.
    c = _repo(sessao, db_module, url="https://github.com/outro/e3rfren", nome="e3rfren",
              reversa_artifacts_dir=str(sdd.base / "e3rfren__outro"))
    assert pasta.is_dir()

    r = _cliente_admin().post("/api/reversa/rename/e3rfren", json={"new_name": "e3rfren-v2"})

    assert r.status_code == 200, r.text
    assert r.json()["db_rows_updated"] == 2
    db = sessao()
    try:
        linhas = {x.id: x for x in db.query(db_module.RepositorioAnalisado).all()}
        assert linhas[a].nome == "e3rfren-v2"  # antes: não era atualizada (nome ≠ pasta)
        assert linhas[a].reversa_artifacts_dir == str(sdd.base / "e3rfren-v2")
        assert linhas[b].nome == "e3rfren-v2"
        assert linhas[c].nome == "e3rfren"  # antes: renomeada por ter o mesmo nome
        assert linhas[c].reversa_artifacts_dir == str(sdd.base / "e3rfren__outro")
    finally:
        db.close()


# ---------------------------------------------------------------------------
# vcs-sources#11 (pedido cruzado do brokers_arquivos) — upload não apaga a pasta
# que um scan em andamento ainda lê
# ---------------------------------------------------------------------------

def _zip(arquivos: dict) -> bytes:
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for nome, conteudo in arquivos.items():
            zf.writestr(nome, conteudo)
    return buf.getvalue()


@pytest.fixture
def upload_isolado(monkeypatch):
    """Runner do scan neutralizado; limpa as tasks e as pastas de upload criadas."""
    import backend.app as app_module
    from backend.archive_handler import _safe_archive_name
    from backend.reversa_orchestrator import get_default_orchestrator
    from backend.state import active_tasks

    chamadas = []
    monkeypatch.setattr(app_module, "_local_scan_runner", lambda *a, **k: chamadas.append(a))
    orch = get_default_orchestrator()
    tasks: list[str] = []
    pasta = (orch.workspace_dir / f"upload_{_safe_archive_name('e3rf_projeto.zip')}").resolve()
    yield SimpleNamespace(chamadas=chamadas, tasks=tasks, pasta=pasta, active_tasks=active_tasks)
    for tid in tasks:
        active_tasks.pop(tid, None)
    shutil.rmtree(pasta, ignore_errors=True)


def _enviar(cliente, nome="e3rf_projeto.zip", arquivos=None):
    corpo = _zip(arquivos or {"main.py": "print('oi')"})
    return cliente.post("/api/reversa/upload_archive", files={"file": (nome, corpo, "application/zip")})


def test_upload_com_scan_em_andamento_no_mesmo_workspace_devolve_409(upload_isolado, cliente):
    primeiro = _enviar(cliente)
    assert primeiro.status_code == 200, primeiro.text
    tid = primeiro.json()["task_id"]
    upload_isolado.tasks.append(tid)
    # a task registra a pasta que o scan dela vai ler
    assert upload_isolado.active_tasks[tid].get("upload_dir") == primeiro.json()["extracted_dir"]
    upload_isolado.active_tasks[tid].update({"status": "running"})  # scan em andamento
    marcador = upload_isolado.pasta / "main.py"
    assert marcador.exists()

    segundo = _enviar(cliente, arquivos={"outro.py": "x = 1"})

    assert segundo.status_code == 409, segundo.text  # antes: 200 e a pasta em uso era apagada
    assert tid in segundo.json()["detail"]
    assert marcador.exists()  # a pasta que o scan lê continua intacta
    assert len(upload_isolado.chamadas) == 1


def test_upload_depois_do_scan_terminar_reaproveita_o_workspace(upload_isolado, cliente):
    primeiro = _enviar(cliente)
    tid = primeiro.json()["task_id"]
    upload_isolado.tasks.append(tid)
    upload_isolado.active_tasks[tid].update({"status": "completed"})

    segundo = _enviar(cliente, arquivos={"outro.py": "x = 1"})

    assert segundo.status_code == 200, segundo.text
    upload_isolado.tasks.append(segundo.json()["task_id"])
    assert (upload_isolado.pasta / "outro.py").exists()
    assert not (upload_isolado.pasta / "main.py").exists()  # reset incremental, como antes
