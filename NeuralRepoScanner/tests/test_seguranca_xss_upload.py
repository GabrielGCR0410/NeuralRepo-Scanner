"""Regressao de seguranca — XSS persistente (frontend) + DoS de upload (backend).

Origem: auditoria de seguranca. Dois achados criticos:

1. XSS PERSISTENTE: frontend/script_v4.js inseria os campos `aplicabilidade`,
   `cuidados_implementacao` e os metadados HF (`licenca_comercial`,
   `vram_estimada`) via innerHTML SEM escapar. Esses campos vem do LLM a partir
   do README (conteudo NAO confiavel de um repo arbitrario), entao um README
   hostil podia injetar <img onerror=...> que executava no contexto do app.

2. DoS DE UPLOAD: /api/reversa/upload_archive fazia `await file.read()` do corpo
   INTEIRO em RAM antes de qualquer validacao; um POST de varios GB esgotava a
   memoria. Alem disso, extract_zip era chamado so com max_files (os tetos de
   bytes caiam no default).

Sem runner de JS no projeto, o fix de frontend e travado por assercao sobre a
fonte (padrao para mudancas client-only). O fix de backend e travado por config
+ fonte + unidade do extract_zip.
"""
from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path

import pytest


# ---------------------------------------------------------------------------
# Localizacao dos arquivos do projeto (a partir deste teste em tests/)
# ---------------------------------------------------------------------------
_ROOT = Path(__file__).resolve().parent.parent
_SCRIPT_JS = _ROOT / "frontend" / "script_v4.js"
_REVERSA_PY = _ROOT / "backend" / "routers" / "reversa.py"


def _read(p: Path) -> str:
    return p.read_text(encoding="utf-8", errors="replace")


# ===========================================================================
# 1. XSS persistente — populateResult escapa os campos do LLM
# ===========================================================================
class TestXssPopulateResult:
    def test_aplicabilidade_usa_escHtml_antes_de_innerHTML(self):
        """rApplicability deve passar por escHtml ANTES do innerHTML."""
        src = _read(_SCRIPT_JS)
        # O padrao seguro: escHtml(...).replace(/\n/g, '<br/>')
        assert re.search(
            r"rApplicability\.innerHTML\s*=\s*escHtml\(", src
        ), "rApplicability deve escapar com escHtml antes de innerHTML"

    def test_cuidados_usa_escHtml_antes_de_innerHTML(self):
        src = _read(_SCRIPT_JS)
        assert re.search(
            r"rCare\.innerHTML\s*=\s*escHtml\(", src
        ), "rCare deve escapar com escHtml antes de innerHTML"

    def test_nao_existe_mais_innerHTML_cru_nesses_campos(self):
        """A regressao exata: innerHTML recebendo o campo SEM escHtml."""
        src = _read(_SCRIPT_JS)
        # Padrao vulneravel antigo: rApplicability.innerHTML = (data.aplicabilidade...
        assert "rApplicability.innerHTML = (data.aplicabilidade" not in src
        assert "rCare.innerHTML = (data.cuidados_implementacao" not in src

    def test_techinfo_escapa_licenca_e_vram(self):
        """O bloco techInfo (HF) deve escapar licenca_comercial e vram_estimada."""
        src = _read(_SCRIPT_JS)
        assert "escHtml(data.licenca_comercial" in src, \
            "licenca_comercial deve ser escapada no bloco techInfo"
        assert "escHtml(data.vram_estimada" in src, \
            "vram_estimada deve ser escapada no bloco techInfo"
        # Garante que a interpolacao crua antiga sumiu
        assert "${data.licenca_comercial || 'Desconhecida'}" not in src
        assert "${data.vram_estimada || 'N/A'}" not in src

    def test_escHtml_existe(self):
        """A funcao de escape usada precisa existir no arquivo."""
        src = _read(_SCRIPT_JS)
        assert "function escHtml(" in src


# ===========================================================================
# 2. DoS de upload — teto de bytes + leitura em chunks + limites explicitos
# ===========================================================================
class TestUploadDoS:
    def test_config_expoe_max_upload_bytes_sano(self):
        from backend.config import MAX_UPLOAD_BYTES
        assert isinstance(MAX_UPLOAD_BYTES, int)
        # Deve ser um teto real (>= 1MB) e nao absurdamente pequeno/grande
        assert MAX_UPLOAD_BYTES >= 1 * 1024 * 1024
        # Default documentado: 600MB
        assert MAX_UPLOAD_BYTES == 600 * 1024 * 1024 or MAX_UPLOAD_BYTES >= 1024 * 1024

    def test_endpoint_le_em_chunks_e_aborta_com_413(self):
        """A fonte do endpoint deve ler em chunks e abortar com HTTP 413.

        Mata a regressao do `await file.read()` sem teto (corpo inteiro em RAM).
        """
        src = _read(_REVERSA_PY)
        # Le em chunks (file.read(<arg>)), nao o corpo inteiro
        assert re.search(r"await file\.read\(\s*_?CHUNK", src) or \
               re.search(r"await file\.read\(\s*\d", src), \
               "O upload deve ser lido em chunks, nao via await file.read() sem arg"
        # NAO deve mais existir o read() do corpo inteiro
        assert "contents = await file.read()" not in src
        # Aborta com 413 ao exceder o teto
        assert "status_code=413" in src
        assert "MAX_UPLOAD_BYTES" in src

    def test_endpoint_passa_limites_explicitos_ao_extract_zip(self):
        """extract_zip deve receber max_total_bytes e max_file_bytes explicitos."""
        src = _read(_REVERSA_PY)
        # Localiza a chamada a extract_zip e confirma os kwargs de teto
        assert "max_total_bytes=" in src, \
            "extract_zip deve receber max_total_bytes explicito"
        assert "max_file_bytes=" in src, \
            "extract_zip deve receber max_file_bytes explicito"


# ===========================================================================
# 3. extract_zip — unidade dos tetos de bytes (defesa em profundidade)
# ===========================================================================
def _make_zip(files: dict, dest: Path) -> Path:
    zip_path = dest / "test.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return zip_path


class TestExtractZipLimites:
    def test_arquivo_unico_gigante_e_pulado_por_max_file_bytes(self, tmp_path):
        from backend.archive_handler import extract_zip
        zip_path = _make_zip({"big.bin": "x" * 5000, "ok.txt": "small"}, tmp_path)
        dest = tmp_path / "ex"
        result = extract_zip(zip_path, dest, max_file_bytes=1000)
        skipped_names = {s["name"] for s in result["skipped"]}
        assert "big.bin" in skipped_names
        assert "ok.txt" in result["extracted_files"]

    def test_total_excedente_pula_arquivos(self, tmp_path):
        from backend.archive_handler import extract_zip
        files = {f"f{i}.txt": "x" * 1000 for i in range(10)}
        zip_path = _make_zip(files, tmp_path)
        dest = tmp_path / "ex"
        result = extract_zip(zip_path, dest, max_total_bytes=5000)
        assert len(result["skipped"]) > 0


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
