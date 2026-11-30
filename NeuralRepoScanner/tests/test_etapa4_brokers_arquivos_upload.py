"""Etapa 4 (brokers_arquivos) — upload de ZIP e leitura de documentos enviados.

Achados cobertos:

  * vcs-sources#20 — no Windows, a entrada 'ads.txt:stream' ia para um
    ALTERNATE DATA STREAM do NTFS (o scanner via 'ads.txt' com 0 byte: conteúdo
    escondido da análise) e 'nul' ia para o dispositivo NUL; as duas eram
    contadas em `extracted_files`/`total_bytes`. Agora vão para `skipped`.
"""
from __future__ import annotations

import io
import os
import zipfile

import pytest

import backend.archive_handler as ah


def _zip(tmp_path, entradas: dict) -> str:
    caminho = tmp_path / "up.zip"
    with zipfile.ZipFile(caminho, "w") as zf:
        for nome, dados in entradas.items():
            zf.writestr(nome, dados)
    return str(caminho)


# ---------------------------------------------------------------------
# vcs-sources#20 — ADS / dispositivos reservados do Windows
# ---------------------------------------------------------------------
@pytest.fixture
def como_windows(monkeypatch):
    """A regra vale no Windows (onde o NTFS/dispositivos existem); o teste a
    exercita em qualquer SO fixando a flag do módulo."""
    monkeypatch.setattr(ah, "_EM_WINDOWS", True, raising=False)


@pytest.mark.parametrize("nome", [
    "ads.txt:stream", "src/a.py:oculto", "nul", "NUL", "src/nul.py", "CON.txt",
    "docs/aux", "COM1", "lpt9.log", "x/CONOUT$",
])
def test_nome_invalido_no_windows_nao_e_seguro(como_windows, nome):
    assert ah._is_zip_safe_path(nome) is False


@pytest.mark.parametrize("nome", [
    "readme.txt", "src/null.py", "nullable.txt", "console.md", "com10.txt",
    "auxiliar/x.py", "a/b/c.txt", "lpt.txt",
])
def test_nome_comum_continua_seguro(como_windows, nome):
    assert ah._is_zip_safe_path(nome) is True


def test_extract_zip_pula_ads_e_nul_sem_contar_como_extraidos(tmp_path, como_windows):
    oculto = b"PAYLOAD-ESCONDIDO " * 30
    zp = _zip(tmp_path, {
        "readme.txt": b"ola",
        "ads.txt:stream": oculto,
        "nul": b"x" * 100,
        "src/ok.py": b"print(1)\n",
    })
    dest = tmp_path / "dest"
    res = ah.extract_zip(zp, dest)

    assert sorted(res["extracted_files"]) == ["readme.txt", "src/ok.py"]
    assert res["total_bytes"] == len(b"ola") + len(b"print(1)\n")
    pulados = {s["name"]: s["reason"] for s in res["skipped"]}
    assert set(pulados) == {"ads.txt:stream", "nul"}
    assert all("Windows" in motivo for motivo in pulados.values())
    # Nada foi escrito: nem 'ads.txt' (vazio) nem o stream escondido.
    assert not (dest / "ads.txt").exists()
    if os.name == "nt":
        with pytest.raises(OSError):
            open(str(dest / "ads.txt") + ":stream", "rb").close()


def test_zip_slip_mantem_o_motivo_original(tmp_path, como_windows):
    zp = _zip(tmp_path, {"../fora.txt": b"x", "C:/abs.txt": b"y", "ok.txt": b"z"})
    res = ah.extract_zip(zp, tmp_path / "dest")
    assert res["extracted_files"] == ["ok.txt"]
    assert {s["reason"] for s in res["skipped"]} == {"zip-slip ou path absoluto"}


def test_fora_do_windows_nomes_com_dois_pontos_sao_arquivos_comuns(monkeypatch):
    # Em Linux/Docker ':' e 'nul' são nomes comuns (como no ZipFile.extract).
    monkeypatch.setattr(ah, "_EM_WINDOWS", False, raising=False)
    assert ah._is_zip_safe_path("nul") is True
    assert ah._is_zip_safe_path("dir/a:b.txt") is True
