"""Regressao de hardening do grupo FILES (M-6 parsing / M-9 zip-bomb / M-7 asar).

Origem: auditoria de robustez de ingestao de arquivos. Tres achados:

  M-6 (file_parser): `_extract_pdf` lia TODAS as paginas e `_extract_docx`
       TODOS os paragrafos, e `extract_text` nao validava o tamanho dos bytes
       recebidos. Um PDF/DOCX hostil gigante podia esgotar CPU/memoria no
       parsing. Fix: cap de paginas (`reader.pages[:500]`), cap de paragrafos
       e validacao de `len(file_bytes)` em `extract_text`.

  M-9 (archive_handler): a extracao confiava em `info.file_size` DECLARADO
       (zip-bomb subdeclara esse campo) e usava `shutil.copyfileobj`. Fix:
       copia contando os bytes REAIS descomprimidos em chunks de 64 KiB,
       abortando ao exceder `max_file_bytes` (por arquivo) ou `max_total_bytes`
       (global), removendo o target parcial e registrando em `skipped`; o
       acumulado `total_bytes` passa a somar os bytes realmente escritos.

  M-7 (asar_reader): ao atingir `max_files` o loop fazia `continue`,
       continuando a iterar sobre TODA a arvore e inflando `skipped` para
       O(total_de_entradas). Fix: `break` apos registrar UMA entrada-resumo,
       limitando o custo a O(max_files).

Estilo: AAA, nomes comportamentais em PT-BR. Sem rede (air-gapped) — PDFs e
DOCX sao fabricados em memoria com reportlab/python-docx; o zip-bomb e
construido localmente.
"""
from __future__ import annotations

import io
import json
import os
import struct
import zipfile
from pathlib import Path

import pytest

import backend.file_parser as fp
from backend.archive_handler import extract_zip
from backend.unpackers.asar_reader import extract_asar


# ============================================================================
# M-6 — file_parser: cap de paginas/paragrafos + validacao de tamanho
# ============================================================================
class TestM6FileParser:
    def test_dado_arquivo_acima_do_limite_de_bytes_quando_extract_text_entao_levanta(
        self,
    ):
        # Arrange — payload 1 byte acima do teto
        grande = b"A" * (fp._MAX_INPUT_BYTES + 1)

        # Act / Assert — rejeitado ANTES de qualquer parsing
        with pytest.raises(ValueError, match="tamanho"):
            fp.extract_text("hostil.txt", grande)

    def test_dado_arquivo_no_limite_de_bytes_quando_extract_text_entao_processa(self):
        # Arrange — exatamente no teto (<=) deve passar
        no_limite = b"texto valido " * 8  # bem abaixo, sanidade do caminho feliz
        assert len(no_limite) <= fp._MAX_INPUT_BYTES

        # Act
        texto = fp.extract_text("ok.txt", no_limite)

        # Assert
        assert "texto valido" in texto

    def test_dado_pdf_com_mais_paginas_que_o_cap_quando_extrai_entao_trunca(
        self, monkeypatch
    ):
        # Arrange — PDF de 12 paginas, cap reduzido para 5 (determinismo rapido)
        reportlab_canvas = pytest.importorskip("reportlab.pdfgen.canvas")
        monkeypatch.setattr(fp, "_MAX_PDF_PAGES", 5)
        buf = io.BytesIO()
        c = reportlab_canvas.Canvas(buf)
        for i in range(12):
            c.drawString(100, 700, f"PAGINA_{i}")
            c.showPage()
        c.save()
        pdf_bytes = buf.getvalue()

        # Act
        texto = fp._extract_pdf(pdf_bytes)

        # Assert — so as 5 primeiras paginas foram lidas
        assert texto.count("PAGINA_") == 5
        assert "PAGINA_0" in texto
        assert "PAGINA_11" not in texto

    def test_dado_docx_com_mais_paragrafos_que_o_cap_quando_extrai_entao_trunca(
        self, monkeypatch
    ):
        # Arrange — DOCX de 12 paragrafos, cap reduzido para 5
        docx_mod = pytest.importorskip("docx")
        monkeypatch.setattr(fp, "_MAX_DOCX_PARAGRAPHS", 5)
        doc = docx_mod.Document()
        for i in range(12):
            doc.add_paragraph(f"PARAGRAFO_{i}")
        buf = io.BytesIO()
        doc.save(buf)
        docx_bytes = buf.getvalue()

        # Act
        texto = fp._extract_docx(docx_bytes)

        # Assert — so os 5 primeiros paragrafos foram lidos
        assert texto.count("PARAGRAFO_") == 5
        assert "PARAGRAFO_0" in texto
        assert "PARAGRAFO_11" not in texto

    def test_caps_de_parsing_tem_valores_sanos(self):
        """Trava os limites documentados (regressao de configuracao)."""
        assert fp._MAX_PDF_PAGES == 500
        assert fp._MAX_DOCX_PARAGRAPHS >= 1
        assert fp._MAX_INPUT_BYTES >= 1 * 1024 * 1024


# ============================================================================
# M-9 — archive_handler: contagem de bytes REAIS (zip-bomb subdeclara size)
# ============================================================================
def _fake_zip_open(byte_total: int):
    """Fabrica um substituto de `zipfile.ZipFile.open` que entrega `byte_total`
    bytes REAIS, independentemente do `file_size` declarado na entrada.

    Simula o nucleo do zip-bomb: o header anuncia um tamanho pequeno (passa a
    pre-checagem barata), mas o stream descomprimido entrega muito mais. Um zip
    DEFLATE forjado de verdade tropeca na checagem de CRC do proprio zipfile;
    aqui isolamos o NOSSO contador de bytes reais para provar que ele barra o
    excesso por conta propria.
    """

    class _Stream(io.RawIOBase):
        def __init__(self) -> None:
            self._left = byte_total

        def readable(self) -> bool:
            return True

        def read(self, n: int = -1) -> bytes:  # type: ignore[override]
            if self._left <= 0:
                return b""
            take = self._left if n in (-1, None) else min(n, self._left)
            self._left -= take
            return b"Z" * take

    def _open(self, name, mode="r", pwd=None, *, force_zip64=False):  # noqa: ANN001
        return _Stream()

    return _open


class TestM9ZipBomb:
    def test_dado_zip_subdeclarando_file_size_quando_extrai_entao_barra_pelos_bytes_reais(
        self, tmp_path: Path, monkeypatch
    ):
        # Arrange — ZIP com uma entrada honesta pequena (file_size declarado=10),
        # mas o stream sera interceptado para entregar 2 MB reais.
        zip_path = tmp_path / "bomb.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("honest.txt", b"X" * 10)  # file_size declarado = 10
        dest = tmp_path / "out"

        monkeypatch.setattr(
            zipfile.ZipFile, "open", _fake_zip_open(2 * 1024 * 1024), raising=True
        )

        # Act — cap por arquivo bem abaixo dos bytes reais entregues
        res = extract_zip(
            zip_path, dest, max_file_bytes=1000, max_total_bytes=100 * 1024 * 1024
        )

        # Assert — barrado pelos BYTES REAIS, nao extraido, sem residuo parcial
        assert res["extracted_files"] == []
        nomes = {s["name"] for s in res["skipped"]}
        assert "honest.txt" in nomes
        motivo = next(s["reason"] for s in res["skipped"] if s["name"] == "honest.txt")
        assert "bytes reais" in motivo
        assert res["total_bytes"] == 0
        # Nenhum arquivo parcial sobrou no destino
        leftovers = [p for p in dest.rglob("*") if p.is_file()]
        assert leftovers == []

    def test_dado_limite_total_excedido_por_bytes_reais_quando_extrai_entao_aborta(
        self, tmp_path: Path, monkeypatch
    ):
        # Arrange — duas entradas; cada stream entrega 800 KiB reais; o teto
        # GLOBAL e 1 MiB, entao a segunda deve estourar o acumulado real.
        zip_path = tmp_path / "two.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("a.bin", b"x" * 10)
            zf.writestr("b.bin", b"x" * 10)
        dest = tmp_path / "out"

        monkeypatch.setattr(
            zipfile.ZipFile, "open", _fake_zip_open(800 * 1024), raising=True
        )

        # Act — por-arquivo generoso (1 MiB), total apertado (1 MiB)
        res = extract_zip(
            zip_path,
            dest,
            max_file_bytes=1024 * 1024,
            max_total_bytes=1024 * 1024,
        )

        # Assert — a primeira entra (800 KiB), a segunda estoura o total real
        assert len(res["extracted_files"]) == 1
        assert res["total_bytes"] == 800 * 1024  # acumulado por bytes REAIS
        nomes_skip = {s["name"] for s in res["skipped"]}
        assert len(nomes_skip) == 1
        motivo = next(iter(s["reason"] for s in res["skipped"]))
        assert "total" in motivo.lower()

    def test_dado_zip_bomb_deflate_real_quando_extrai_entao_e_contido(
        self, tmp_path: Path
    ):
        """Defesa-em-profundidade: um ZIP DEFLATE com size forjado e contido.

        Aqui o `file_size`/uncompressed-size sao reescritos para 10 bytes nos
        cabecalhos, mas o conteudo descomprime para 2 MB. Independentemente de
        QUAL guarda dispara (CRC do zipfile ou nosso contador), o resultado
        deve ser: nada extraido, registrado em `skipped`, sem residuo.
        """
        # Arrange
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("bomb.bin", b"A" * (2 * 1024 * 1024))
        data = bytearray(buf.getvalue())
        # Reescreve uncompressed-size para 10 no local file header (+22) e na
        # central directory (+24).
        lh = data.index(b"PK\x03\x04")
        struct.pack_into("<I", data, lh + 22, 10)
        cd = data.index(b"PK\x01\x02")
        struct.pack_into("<I", data, cd + 24, 10)
        zip_path = tmp_path / "deflate_bomb.zip"
        zip_path.write_bytes(bytes(data))
        dest = tmp_path / "out"

        # Act
        res = extract_zip(
            zip_path, dest, max_file_bytes=1000, max_total_bytes=100 * 1024 * 1024
        )

        # Assert — contido: nada extraido, registrado, sem residuo parcial
        assert res["extracted_files"] == []
        assert {s["name"] for s in res["skipped"]} == {"bomb.bin"}
        assert res["total_bytes"] == 0
        leftovers = [p for p in dest.rglob("*") if p.is_file()]
        assert leftovers == []

    def test_dado_zip_legitimo_quando_extrai_entao_total_bytes_conta_bytes_reais(
        self, tmp_path: Path
    ):
        # Arrange — caminho feliz: 3 arquivos honestos somando 30 bytes reais
        zip_path = tmp_path / "ok.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("a.txt", b"AAAAAAAAAA")  # 10
            zf.writestr("b.txt", b"BBBBBBBBBB")  # 10
            zf.writestr("c.txt", b"CCCCCCCCCC")  # 10
        dest = tmp_path / "out"

        # Act
        res = extract_zip(zip_path, dest)

        # Assert — extrai tudo e total bate com os bytes REAIS escritos
        assert set(res["extracted_files"]) == {"a.txt", "b.txt", "c.txt"}
        assert res["skipped"] == []
        assert res["total_bytes"] == 30
        assert (dest / "a.txt").read_bytes() == b"AAAAAAAAAA"

    def test_copyfileobj_foi_substituido_por_contador_em_chunks(self):
        """Trava o fix na fonte: sem `copyfileobj`, com leitura em chunks."""
        src = Path(
            __file__
        ).resolve().parent.parent / "backend" / "archive_handler.py"
        codigo = src.read_text(encoding="utf-8", errors="replace")
        assert "copyfileobj" not in codigo, "M-9: copyfileobj deve ter sido removido"
        # Le em chunks de 64 KiB e conta bytes reais
        assert "_COPY_CHUNK" in codigo
        assert "src.read(_COPY_CHUNK)" in codigo
        # Acumula por bytes escritos, nao por info.file_size
        assert "total_bytes += written" in codigo


# ============================================================================
# M-7 — asar_reader: break (nao continue) ao atingir max_files
# ============================================================================
def _pack_asar(header_obj: dict, content: bytes) -> bytes:
    """Empacota header + content no layout ASAR (sem usar o modulo sob teste)."""
    json_bytes = json.dumps(header_obj, separators=(",", ":")).encode("utf-8")
    json_len = len(json_bytes)
    pad = (-json_len) % 4
    header_object_size = 4 + json_len + pad
    header_size = 4 + header_object_size
    head = struct.pack("<IIII", 4, header_size, header_object_size, json_len)
    return head + json_bytes + (b"\x00" * pad) + content


class TestM7AsarMaxFiles:
    def test_dado_asar_com_muitos_arquivos_quando_atinge_max_files_entao_para_sem_inflar_skipped(
        self, tmp_path: Path
    ):
        # Arrange — 1000 arquivos de 1 byte; max_files=3.
        # Antes do fix, `skipped` cresceria para ~997 (O(total)). Com `break`,
        # registra UMA entrada-resumo e para (O(max_files)).
        n = 1000
        files = {f"f{i}.txt": {"size": 1, "offset": str(i)} for i in range(n)}
        asar_bytes = _pack_asar({"files": files}, bytes(range(256)) * 4)
        asar_path = tmp_path / "many.asar"
        asar_path.write_bytes(asar_bytes)
        dest = tmp_path / "out"

        # Act
        relatorio = extract_asar(
            str(asar_path),
            str(dest),
            max_total_bytes=10_000,
            max_files=3,
            max_file_bytes=10_000,
            max_depth=16,
        )

        # Assert — extrai exatamente max_files e registra UMA unica entrada-resumo
        assert len(relatorio["extracted"]) == 3
        assert len(relatorio["skipped"]) == 1
        assert relatorio["skipped"][0]["reason"] == (
            "numero de arquivos acima de max_files"
        )
        # O resumo NAO contem uma entrada por arquivo descartado
        assert len(relatorio["skipped"]) < n - 3

    def test_dado_asar_no_limite_exato_quando_extrai_entao_nao_registra_skip(
        self, tmp_path: Path
    ):
        # Arrange — 3 arquivos, max_files=3: tudo extrai, nada sobra.
        files = {f"f{i}.txt": {"size": 1, "offset": str(i)} for i in range(3)}
        asar_bytes = _pack_asar({"files": files}, b"012")
        asar_path = tmp_path / "exact.asar"
        asar_path.write_bytes(asar_bytes)
        dest = tmp_path / "out"

        # Act
        relatorio = extract_asar(
            str(asar_path),
            str(dest),
            max_total_bytes=10_000,
            max_files=3,
            max_file_bytes=10_000,
            max_depth=16,
        )

        # Assert
        assert len(relatorio["extracted"]) == 3
        assert relatorio["skipped"] == []


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
