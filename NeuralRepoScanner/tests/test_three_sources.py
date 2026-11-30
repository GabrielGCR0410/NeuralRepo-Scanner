"""Testes TDD para Sprint 20 — Cobertura Garantida das Três Fontes.

GitHub + Hugging Face + Local (incl. ZIP upload, Skills locais e HF).
"""
from __future__ import annotations

import io
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient


# ---------------------------------------------------------------------
# ZIP extraction
# ---------------------------------------------------------------------

def _make_zip(tmp_path: Path, members: dict[str, str]) -> Path:
    """Helper: cria um ZIP em tmp_path com membros {nome_relativo: conteúdo}."""
    zip_path = tmp_path / "test.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in members.items():
            zf.writestr(name, content)
    return zip_path


def test_extract_zip_normal(tmp_path: Path):
    from backend.archive_handler import extract_zip
    zip_path = _make_zip(tmp_path, {"a.txt": "hello", "sub/b.py": "x = 1"})
    dest = tmp_path / "out"
    result = extract_zip(zip_path, dest)
    assert len(result["extracted_files"]) == 2
    assert (dest / "a.txt").read_text() == "hello"
    assert (dest / "sub" / "b.py").read_text() == "x = 1"


def test_extract_zip_rejeita_zip_slip(tmp_path: Path):
    """Entrada com `..` deve ser pulada e listada em `skipped`."""
    from backend.archive_handler import extract_zip
    zip_path = _make_zip(tmp_path, {
        "ok.txt": "good",
        "../escape.txt": "BAD",
        "sub/../also_bad.txt": "BAD",
    })
    dest = tmp_path / "out"
    result = extract_zip(zip_path, dest)
    assert "ok.txt" in result["extracted_files"]
    skipped_names = {s["name"] for s in result["skipped"]}
    assert "../escape.txt" in skipped_names
    assert "sub/../also_bad.txt" in skipped_names


def test_extract_zip_path_absoluto_rejeitado(tmp_path: Path):
    """Paths absolutos (Unix-style ou Windows drive letter) são rejeitados."""
    from backend.archive_handler import extract_zip
    zip_path = _make_zip(tmp_path, {"/absolute/foo.txt": "x", "C:/foo.txt": "y"})
    dest = tmp_path / "out"
    result = extract_zip(zip_path, dest)
    assert result["extracted_files"] == []
    assert len(result["skipped"]) == 2


def test_extract_zip_arquivo_individual_limite(tmp_path: Path):
    """Arquivos maiores que max_file_bytes são pulados."""
    from backend.archive_handler import extract_zip
    zip_path = _make_zip(tmp_path, {"big.bin": "x" * 1000, "ok.txt": "small"})
    dest = tmp_path / "out"
    result = extract_zip(zip_path, dest, max_file_bytes=500)
    assert "ok.txt" in result["extracted_files"]
    assert "big.bin" not in result["extracted_files"]


def test_extract_zip_max_files_limite(tmp_path: Path):
    """ZIP com mais entradas que max_files deve levantar."""
    from backend.archive_handler import extract_zip
    members = {f"file_{i}.txt": "x" for i in range(20)}
    zip_path = _make_zip(tmp_path, members)
    dest = tmp_path / "out"
    with pytest.raises(ValueError, match="max_files"):
        extract_zip(zip_path, dest, max_files=10)


def test_extract_zip_arquivo_invalido(tmp_path: Path):
    """Arquivo que não é zip levanta exceção."""
    from backend.archive_handler import extract_zip
    fake = tmp_path / "notzip.zip"
    fake.write_text("not a zip", encoding="utf-8")
    with pytest.raises(ValueError, match="ZIP válido"):
        extract_zip(fake, tmp_path / "out")


# ---------------------------------------------------------------------
# Hugging Face Skill detection
# ---------------------------------------------------------------------

@patch("backend.hf_scanner.requests.get")
def test_detect_skill_hf_com_skill_md(mock_get):
    from backend.hf_scanner import detect_skill_hf
    mock_response = MagicMock()
    mock_response.ok = True
    mock_response.json.return_value = [
        {"type": "file", "path": "SKILL.md"},
        {"type": "file", "path": "README.md"},
    ]
    mock_get.return_value = mock_response

    result = detect_skill_hf("owner/skill", "models")
    assert result["is_skill"] is True
    assert "SKILL.md" in result["markers"]
    assert result["kind"] == "skill"


@patch("backend.hf_scanner.requests.get")
def test_detect_skill_hf_com_tool_json(mock_get):
    from backend.hf_scanner import detect_skill_hf
    mock_response = MagicMock()
    mock_response.ok = True
    mock_response.json.return_value = [
        {"type": "file", "path": "tool.json"},
        {"type": "file", "path": "model.bin"},
    ]
    mock_get.return_value = mock_response

    result = detect_skill_hf("owner/tool", "models")
    assert result["is_skill"] is True
    assert "tool.json" in result["markers"]
    assert result["kind"] == "tool"


@patch("backend.hf_scanner.requests.get")
def test_detect_skill_hf_sem_marcadores(mock_get):
    """Modelo HF comum (sem SKILL.md/tool.json) deve retornar is_skill=False."""
    from backend.hf_scanner import detect_skill_hf
    mock_response = MagicMock()
    mock_response.ok = True
    mock_response.json.return_value = [
        {"type": "file", "path": "config.json"},
        {"type": "file", "path": "model.safetensors"},
    ]
    mock_get.return_value = mock_response

    result = detect_skill_hf("owner/normal-model", "models")
    assert result["is_skill"] is False
    assert result["markers"] == []
    assert result["kind"] is None


@patch("backend.hf_scanner.requests.get")
def test_detect_skill_hf_api_falha(mock_get):
    """Falha de rede vira is_skill=False sem levantar."""
    from backend.hf_scanner import detect_skill_hf
    mock_get.side_effect = Exception("Network unreachable")

    result = detect_skill_hf("owner/foo", "models")
    assert result["is_skill"] is False
    assert "error" in result


# ---------------------------------------------------------------------
# Local skill detection (via local_surveyor)
# ---------------------------------------------------------------------

def test_local_surveyor_marca_is_skill_quando_skill_md_presente(tmp_path: Path):
    """Pasta com SKILL.md na raiz deve retornar is_skill=True e fonte_sugerida=local_skill."""
    from backend.local_surveyor import survey_local_directory

    (tmp_path / "SKILL.md").write_text("# Skill", encoding="utf-8")
    (tmp_path / "tool.json").write_text("{}", encoding="utf-8")

    result = survey_local_directory(tmp_path)
    assert result["is_skill"] is True
    assert "SKILL.md" in result["skill_markers"]
    assert "tool.json" in result["skill_markers"]
    assert result["fonte_sugerida"] == "local_skill"


def test_local_surveyor_sem_skill_markers_marca_local(tmp_path: Path):
    """Pasta com apenas código Python comum não vira skill."""
    from backend.local_surveyor import survey_local_directory

    (tmp_path / "main.py").write_text("print(1)", encoding="utf-8")
    (tmp_path / "lib.py").write_text("x = 1", encoding="utf-8")

    result = survey_local_directory(tmp_path)
    assert result["is_skill"] is False
    assert result["skill_markers"] == []
    assert result["fonte_sugerida"] == "local"


# ---------------------------------------------------------------------
# Endpoint /api/reversa/upload_archive
# ---------------------------------------------------------------------

def test_endpoint_upload_archive_aceita_zip(tmp_path: Path, monkeypatch):
    """POST /api/reversa/upload_archive com .zip retorna 200 + task_id + extracted_files."""
    import threading

    import backend.app as app_module
    from backend.app import app

    # O endpoint dispara `_local_scan_runner` numa thread daemon. Este teste só
    # valida a resposta do upload: sem o stub, um pipeline Reversa REAL continuava
    # rodando após o teardown (gravava artefatos e, no fim da suíte, prendia o
    # processo por minutos esperando o executor). O stub registra a chamada.
    chamadas: list[tuple] = []
    rodou = threading.Event()

    def _runner_stub(*args, **kwargs):
        chamadas.append(args)
        rodou.set()

    monkeypatch.setattr(app_module, "_local_scan_runner", _runner_stub)
    client = TestClient(app)

    # Cria um ZIP minimo em memória
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("main.py", "print('hello')")
        zf.writestr("README.md", "# Test")
    buf.seek(0)

    res = client.post(
        "/api/reversa/upload_archive",
        files={"file": ("test_project.zip", buf.read(), "application/zip")},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert "task_id" in body
    assert body["extracted_files"] == 2
    assert body["total_bytes"] > 0
    assert "upload_test_project" in body["extracted_dir"]
    assert rodou.wait(5), "o upload deve disparar o survey local em background"
    assert chamadas[0][0] == body["task_id"]
    assert chamadas[0][1] == body["extracted_dir"]


def test_endpoint_upload_archive_rejeita_nao_zip():
    """Arquivo sem extensão .zip retorna 400."""
    from backend.app import app
    client = TestClient(app)
    res = client.post(
        "/api/reversa/upload_archive",
        files={"file": ("notazip.txt", b"text", "text/plain")},
    )
    assert res.status_code == 400
    assert "zip" in res.json()["detail"].lower()


def test_endpoint_upload_archive_zip_invalido():
    """Arquivo .zip mas com conteúdo inválido retorna 400."""
    from backend.app import app
    client = TestClient(app)
    res = client.post(
        "/api/reversa/upload_archive",
        files={"file": ("fake.zip", b"not a real zip", "application/zip")},
    )
    assert res.status_code == 400


# ---------------------------------------------------------------------
# find_repo_urls reconhece HF
# ---------------------------------------------------------------------

def test_find_repo_urls_reconhece_huggingface():
    """find_repo_urls deve achar URLs do Hugging Face em texto livre."""
    from backend.file_parser import find_repo_urls
    text = """
    Veja meu modelo: https://huggingface.co/owner/my-model
    E também esse: https://github.com/foo/bar
    """
    urls = find_repo_urls(text)
    assert any("huggingface.co/owner/my-model" in u for u in urls)
    assert any("github.com/foo/bar" in u for u in urls)


def test_find_repo_urls_descarta_paginas_institucionais_hf():
    """URLs como huggingface.co/docs/... não devem entrar."""
    from backend.file_parser import find_repo_urls
    text = "Veja https://huggingface.co/docs/transformers e https://huggingface.co/pricing"
    urls = find_repo_urls(text)
    assert all("/docs/" not in u and "/pricing" not in u for u in urls)
