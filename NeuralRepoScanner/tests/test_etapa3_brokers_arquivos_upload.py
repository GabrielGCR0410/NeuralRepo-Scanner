"""Etapa 3 (brokers_arquivos) — vcs-sources#11: workspaces de upload colidiam.

Bug: `_safe_archive_name` trocava todo caractere fora de [A-Za-z0-9_.-] por '_'
e cortava '._-' das bordas, então 'a b.zip' e 'a_b.zip' davam a MESMA pasta e
qualquer nome todo não-latino ('日本語.zip', '中文.zip', '....zip') virava
'anonymous'. `prepare_upload_workspace` então apagava (rmtree) `upload_<slug>`
sem olhar se uma análise ainda lia aquela pasta: o scan anterior perdia os
arquivos no meio e passava a ler os do upload novo (mesma pasta, mesma
identidade Reversa/checkpoint).

Correção (archive_handler): slug ÚNICO por nome — sufixo com o hash do nome
original sempre que o saneamento perde informação (nome já seguro não muda: as
pastas upload_<nome> existentes continuam valendo) — e reserva do workspace para
a task que o analisa: enquanto ela estiver pendente/rodando, um novo upload com o
mesmo nome é recusado (`WorkspaceEmUsoError`) em vez de apagar a pasta. Quem
registra a reserva é o endpoint de upload (pedido cruzado em routers/reversa.py).
"""
from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import backend.archive_handler as ah


# ---------------------------------------------------------------------
# Slug único por nome
# ---------------------------------------------------------------------
@pytest.mark.parametrize("a,b", [
    ("日本語.zip", "中文.zip"),
    ("a b.zip", "a_b.zip"),
    ("....zip", "日本語.zip"),
    ("ação.zip", "acao.zip"),
    ("x" * 90 + "1.zip", "x" * 90 + "2.zip"),
])
def test_nomes_diferentes_nunca_dividem_workspace(tmp_path, a, b):
    assert ah._safe_archive_name(a) != ah._safe_archive_name(b)
    assert ah.prepare_upload_workspace(a, tmp_path) != ah.prepare_upload_workspace(b, tmp_path)


@pytest.mark.parametrize("nome,slug", [
    ("Repo.zip", "Repo"),
    ("test_project.zip", "test_project"),
    ("meu-app_v1.2.zip", "meu-app_v1.2"),
    ("", "anonymous"),
])
def test_nome_ja_seguro_mantem_o_slug_de_antes(nome, slug):
    assert ah._safe_archive_name(nome) == slug


@pytest.mark.parametrize("nome", ["日本語.zip", "a b.zip", "....zip", "../../etc/x y.zip", "C:\\fakepath\\ação.zip"])
def test_slug_e_seguro_e_estavel(nome):
    slug = ah._safe_archive_name(nome)
    assert slug == ah._safe_archive_name(nome)   # mesmo nome -> mesma pasta (reset intencional)
    assert slug and len(slug) <= 90
    assert all(c.isascii() and (c.isalnum() or c in "_.-") for c in slug)
    assert not slug.startswith((".", "-", "_"))


def test_reenvio_do_mesmo_nome_reseta_o_workspace(tmp_path):
    alvo = ah.prepare_upload_workspace("日本語.zip", tmp_path)
    (alvo / "velho.py").write_text("x", encoding="utf-8")

    de_novo = ah.prepare_upload_workspace("日本語.zip", tmp_path)

    assert de_novo == alvo and not any(de_novo.iterdir())


# ---------------------------------------------------------------------
# Workspace reservado por uma análise em andamento
# ---------------------------------------------------------------------
@pytest.fixture
def task_ativa():
    from backend.state import active_tasks

    tid = "task-upload-vcs11"
    active_tasks[tid] = {"status": "running", "progress": 40, "message": "Reversa: ...",
                         "result": None, "error": None}
    yield tid, active_tasks
    active_tasks.pop(tid, None)


def test_upload_nao_apaga_workspace_de_analise_em_andamento(tmp_path, task_ativa):
    tid, tasks = task_ativa
    alvo = ah.prepare_upload_workspace("projeto.zip", tmp_path)
    (alvo / "projeto_A.py").write_text("print('A')", encoding="utf-8")
    ah.reservar_workspace(alvo, tid)

    with pytest.raises(ah.WorkspaceEmUsoError):
        ah.prepare_upload_workspace("projeto.zip", tmp_path)
    assert (alvo / "projeto_A.py").read_text(encoding="utf-8") == "print('A')"

    # Terminada a análise, o reenvio volta a resetar a pasta.
    tasks[tid].update({"status": "completed", "progress": 100})
    assert ah.prepare_upload_workspace("projeto.zip", tmp_path) == alvo
    assert not any(alvo.iterdir())


def test_reserva_de_task_que_sumiu_nao_trava_o_nome(tmp_path):
    alvo = ah.prepare_upload_workspace("projeto.zip", tmp_path)
    ah.reservar_workspace(alvo, "task-que-nao-existe")

    assert ah.prepare_upload_workspace("projeto.zip", tmp_path) == alvo


# ---------------------------------------------------------------------
# Ponta a ponta pelo endpoint (scan em background trocado por stub)
# ---------------------------------------------------------------------
def _zip_com(nome_arquivo: str, conteudo: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(nome_arquivo, conteudo)
    return buf.getvalue()


def test_endpoint_uploads_com_nomes_nao_latinos_nao_se_misturam(tmp_path, monkeypatch):
    import types

    import backend.app as app_module
    import backend.reversa_orchestrator as ro

    monkeypatch.setattr(ro, "get_default_orchestrator", lambda: types.SimpleNamespace(workspace_dir=tmp_path))
    monkeypatch.setattr(app_module, "_local_scan_runner", lambda *a, **k: None)
    client = TestClient(app_module.app)

    r1 = client.post("/api/reversa/upload_archive",
                     files={"file": ("日本語.zip", _zip_com("projeto_A.py", "A"), "application/zip")})
    r2 = client.post("/api/reversa/upload_archive",
                     files={"file": ("中文.zip", _zip_com("projeto_B.py", "B"), "application/zip")})

    assert r1.status_code == 200 and r2.status_code == 200, (r1.text, r2.text)
    d1, d2 = Path(r1.json()["extracted_dir"]), Path(r2.json()["extracted_dir"])
    assert d1 != d2
    assert sorted(p.name for p in d1.iterdir()) == ["projeto_A.py"]
    assert sorted(p.name for p in d2.iterdir()) == ["projeto_B.py"]
