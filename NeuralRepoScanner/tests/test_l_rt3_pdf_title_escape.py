"""L-RT-3 — Higiene contra HTML injection no titulo do PDF.

O `title` passado ao exportador vem de fora (nome de repo/Blueprint) e era
interpolado CRU em `<title>{title}</title>` e `<h1>{title}</h1>` no caminho
WeasyPrint. Embora a saida final seja PDF e `_no_external_fetch` bloqueie
recursos externos, escapamos por higiene.

Estes testes provam que a montagem do HTML em `_export_weasyprint` escapa o
title em ambos os pontos. Como o projeto e air-gapped e nem `weasyprint` nem
`markdown` estao instalados, injetamos stubs minimos em `sys.modules` para
exercitar o codigo real de montagem do HTML e capturar a string gerada — sem
exigir nenhuma dependencia externa nem gerar PDF de verdade.
"""
from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest

from backend.services import pdf_exporter


# Title malicioso vindo de fora: tenta fechar a tag <title> e injetar <script>.
TITLE_MALICIOSO = "</title><script>alert(1)</script>"


def _instalar_stubs(monkeypatch):
    """Injeta `markdown` e `weasyprint` falsos em sys.modules e devolve um
    coletor que captura a string HTML passada para `HTML(string=...)`.

    O stub nao gera PDF: `write_pdf` apenas registra que foi chamado. Assim o
    teste roda 100% offline, sem WeasyPrint/markdown instalados.
    """
    capturado = {"html": None}

    # Stub de `markdown`: devolve o texto como "corpo" sem conversao real.
    fake_markdown = types.ModuleType("markdown")

    def _markdown(text, extensions=None):  # noqa: ANN001 - assinatura espelha a real
        return f"<p>{text}</p>"

    fake_markdown.markdown = _markdown

    # Stub de `weasyprint`: HTML(string=...) guarda a string; write_pdf e no-op.
    fake_weasyprint = types.ModuleType("weasyprint")

    class _FakeHTML:
        def __init__(self, string=None, url_fetcher=None):  # noqa: ANN001
            capturado["html"] = string

        def write_pdf(self, _path):  # noqa: ANN001 - nao gera PDF de verdade
            return None

    def _default_url_fetcher(url, *args, **kwargs):  # noqa: ANN001
        return {}

    fake_weasyprint.HTML = _FakeHTML
    fake_weasyprint.default_url_fetcher = _default_url_fetcher

    monkeypatch.setitem(sys.modules, "markdown", fake_markdown)
    monkeypatch.setitem(sys.modules, "weasyprint", fake_weasyprint)
    return capturado


def test_export_weasyprint_escapa_title_malicioso(monkeypatch, tmp_path):
    """O HTML montado deve conter a forma escapada e NUNCA a tag <script> crua."""
    capturado = _instalar_stubs(monkeypatch)

    resultado = pdf_exporter._export_weasyprint(
        md_text="# Conteudo",
        output=Path(tmp_path) / "out.pdf",
        title=TITLE_MALICIOSO,
    )

    assert resultado["success"] is True
    assert resultado["backend"] == "weasyprint"

    html_gerado = capturado["html"]
    assert html_gerado is not None, "stub nao capturou a string HTML"

    # A forma escapada precisa estar presente...
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_gerado
    # ...e a tag crua proveniente do title NAO pode aparecer.
    assert "<script>alert(1)</script>" not in html_gerado
    # O title tambem nao pode reabrir/fechar a tag <title> da pagina.
    assert "</title><script>" not in html_gerado


def test_md_to_pdf_propaga_escape_no_caminho_weasyprint(monkeypatch, tmp_path):
    """md_to_pdf (entrada publica) tambem produz HTML escapado via WeasyPrint."""
    capturado = _instalar_stubs(monkeypatch)

    resultado = pdf_exporter.md_to_pdf(
        markdown_text="# Conteudo",
        output_path=Path(tmp_path) / "out.pdf",
        title=TITLE_MALICIOSO,
    )

    assert resultado["success"] is True
    assert resultado["backend"] == "weasyprint"

    html_gerado = capturado["html"]
    assert html_gerado is not None
    assert "&lt;script&gt;" in html_gerado
    assert "<script>alert(1)</script>" not in html_gerado


def test_title_seguro_preservado_intacto(monkeypatch, tmp_path):
    """Title legitimo (sem metacaracteres) deve passar inalterado — o escape
    nao pode corromper nomes normais de repo/Blueprint."""
    capturado = _instalar_stubs(monkeypatch)

    pdf_exporter._export_weasyprint(
        md_text="# Conteudo",
        output=Path(tmp_path) / "out.pdf",
        title="Blueprint Reversa meu-repo",
    )

    html_gerado = capturado["html"]
    assert "<title>Blueprint Reversa meu-repo</title>" in html_gerado
    assert "<h1>Blueprint Reversa meu-repo</h1>" in html_gerado
