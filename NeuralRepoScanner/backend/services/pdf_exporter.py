"""Export de Blueprint Reversa em PDF (Sprint 33.D).

Estratégia em camadas (degrada graciosamente):

1. **WeasyPrint** (preferido): renderiza Markdown→HTML→PDF com CSS rico,
   preserva diagramas Mermaid via tags `<pre class="mermaid">` (não renderiza
   o diagrama por padrão, mas mostra o código).

2. **markdown2 + reportlab** (fallback): converte MD em parágrafos simples
   sem CSS. Funciona mas a saída fica básica.

3. **Erro 501**: quando nenhuma dependência está disponível, retorna mensagem
   explicando como instalar (`pip install weasyprint` ou `pip install reportlab`).

Por que NÃO usamos puppeteer/playwright: já vimos que playwright só funciona
no E2E de testes manual; em produção air-gapped queremos algo sem Chrome.
"""
from __future__ import annotations

import html
import logging
import re
from pathlib import Path

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Etapa 3 (services-misc#11): glifos que as fontes Type1 padrão não têm
# ---------------------------------------------------------------------------
# O fallback reportlab usa Helvetica/Courier (WinAnsi). Um caractere fora delas que
# também não exista nas fontes Symbol/ZapfDingbats vira o glifo ausente — o MESMO
# "■" preto para tudo. Os marcadores de confiança 🟢 CONFIRMADO / 🟡 INFERIDO /
# 🔴 LACUNA (em todo Blueprint real) ficavam indistinguíveis. Cada marcador vira um
# glifo que o ZapfDingbats tem (●, ✔, ✘, ★, ■), na COR do emoji original.
_COR_VERDE = "#2e9e44"
_COR_AMARELA = "#e0a800"
_COR_VERMELHA = "#d0312d"

# emoji -> (markup colorido p/ Paragraph, texto p/ bloco de código — sem cor)
_MARCADORES_PDF: dict[str, tuple[str, str]] = {
    "\U0001F7E2": (f'<font color="{_COR_VERDE}">●</font>', "[CONFIRMADO]"),   # 🟢
    "\U0001F7E1": (f'<font color="{_COR_AMARELA}">●</font>', "[INFERIDO]"),   # 🟡
    "\U0001F534": (f'<font color="{_COR_VERMELHA}">●</font>', "[LACUNA]"),    # 🔴
    "\U0001F7E5": (f'<font color="{_COR_VERMELHA}">■</font>', "■"),      # 🟥
    "✅": (f'<font color="{_COR_VERDE}">✔</font>', "✔"),             # ✅
    "❌": (f'<font color="{_COR_VERMELHA}">✘</font>', "✘"),          # ❌
    "⚠": (f'<font color="{_COR_AMARELA}"><b>(!)</b></font>', "(!)"),          # ⚠
    "\U0001F31F": (f'<font color="{_COR_AMARELA}">★</font>', "★"),       # 🌟
}

# Árvores de diretório (├── └── │) em ASCII, no estilo do `tree` sem Unicode, e
# remoção dos invisíveis que acompanham emoji (seletores de variação, ZWJ).
_TABELA_PDF = str.maketrans({
    "├": "|", "└": "`", "│": "|", "─": "-",
    "┌": "+", "┐": "+", "┘": "+", "┬": "+", "┴": "+",
    "┼": "+", "┤": "+", "═": "=", "║": "|",
    "️": None, "︎": None, "‍": None,
})

# Pictogramas restantes (🔍 📚 🤝 ...): sem glifo em nenhuma fonte padrão — seriam
# um "■" sem significado; são decorativos e saem do PDF.
_RE_EMOJI_SEM_GLIFO = re.compile("[\U0001F000-\U0001FAFF]")


def _markup_paragrafo(texto: str) -> str:
    """Texto de UMA linha do Markdown → markup seguro para o `Paragraph` do reportlab.

    Escapa `&`, `<` e `>` (services-misc#22: o texto vira sempre TEXTO, nunca tag —
    `List<T>` não some e `<img src=URL>` não é buscado) e só então insere o markup
    dos marcadores coloridos.
    """
    s = html.escape(texto, quote=False).translate(_TABELA_PDF)
    for emoji, (markup, _texto) in _MARCADORES_PDF.items():
        s = s.replace(emoji, markup)
    return _RE_EMOJI_SEM_GLIFO.sub("", s)


def _texto_preformatado(texto: str) -> str:
    """Linha de bloco de código (`Preformatted`, literal, sem markup): mesmos
    glifos, com o nível de confiança por extenso no lugar da cor."""
    s = texto.translate(_TABELA_PDF)
    for emoji, (_markup, plano) in _MARCADORES_PDF.items():
        s = s.replace(emoji, plano)
    return _RE_EMOJI_SEM_GLIFO.sub("", s)


def can_export() -> dict:
    """Retorna quais bibliotecas estão disponíveis para export PDF."""
    available = {"weasyprint": False, "reportlab": False, "markdown": False}
    try:
        import weasyprint  # noqa: F401
        available["weasyprint"] = True
    except Exception:
        pass  # nosec B110 - feature detection: lib opcional, ausencia gera 501 estruturado
    try:
        import reportlab  # noqa: F401
        available["reportlab"] = True
    except Exception:
        pass  # nosec B110 - feature detection: fallback opcional
    try:
        import markdown  # noqa: F401
        available["markdown"] = True
    except Exception:
        pass  # nosec B110 - feature detection: dep de markdown opcional
    available["any"] = available["weasyprint"] or available["reportlab"]
    return available


def md_to_pdf(markdown_text: str, output_path: str | Path, title: str = "Blueprint") -> dict:
    """Converte Markdown para PDF, escolhendo o melhor backend disponível.

    Args:
        markdown_text: conteúdo Markdown do Blueprint
        output_path: onde salvar o .pdf
        title: título usado em metadata e cabeçalho

    Returns:
        {"success": bool, "path": str, "backend": str, "size_bytes": int, "error": str}
    """
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    # Etapa 4 (services-misc#21): a última falha de um backend INSTALADO. Antes toda
    # falha (PDF anterior aberto num leitor → PermissionError, erro de layout...)
    # terminava em "Nenhum backend PDF disponível. Instale: ..." — errado por
    # construção quando o backend existe. A instrução de instalar fica só para o
    # caso em que todos os backends deram ImportError.
    falha: tuple[str, Exception] | None = None

    # Tentativa 1: WeasyPrint (preferido)
    try:
        return _export_weasyprint(markdown_text, output, title)
    except ImportError:
        logger.debug("WeasyPrint indisponível, tentando reportlab")
    except Exception as e:
        logger.warning(f"WeasyPrint falhou: {e}")
        falha = ("WeasyPrint", e)

    # Tentativa 2: reportlab
    try:
        return _export_reportlab(markdown_text, output, title)
    except ImportError:
        pass
    except Exception as e:
        logger.warning(f"Reportlab falhou: {e}")
        falha = ("reportlab", e)

    if falha is not None:
        backend, exc = falha
        if isinstance(exc, PermissionError):
            erro = (f"Permissão negada ao gravar o PDF '{output.name}' — o arquivo pode estar aberto "
                    "em outro programa; feche-o e tente de novo.")
        else:
            erro = f"Falha ao gerar o PDF com {backend}: {type(exc).__name__}: {exc}"
        return {"success": False, "path": "", "backend": backend.lower(), "size_bytes": 0, "error": erro}

    return {
        "success": False,
        "path": "",
        "backend": "none",
        "size_bytes": 0,
        "error": "Nenhum backend PDF disponível. Instale: pip install weasyprint OU pip install reportlab markdown",
    }


def _export_weasyprint(md_text: str, output: Path, title: str) -> dict:
    """Renderiza via WeasyPrint (Markdown→HTML→PDF). Preserva blocos de código."""
    import markdown as md
    from weasyprint import HTML, default_url_fetcher

    def _no_external_fetch(url, *args, **kwargs):
        # Sprint sec: bloqueia SSRF + leitura de arquivo local. O Blueprint vem de
        # conteudo nao confiavel (repo/LLM) e pode conter <img src="file://...">,
        # <link href="http://...">, @import etc. Só permitimos data: URIs (self-contained).
        if not str(url).lower().startswith("data:"):
            raise ValueError(f"recurso externo bloqueado no export PDF: {url!r}")
        return default_url_fetcher(url, *args, **kwargs)

    html_body = md.markdown(md_text, extensions=["fenced_code", "tables", "toc"])
    css_inline = """
    body { font-family: 'Segoe UI', Arial, sans-serif; max-width: 760px; margin: auto;
           color: #222; line-height: 1.6; }
    h1, h2, h3 { color: #2c3e50; margin-top: 1.6em; }
    h1 { border-bottom: 2px solid #7eb6ff; padding-bottom: 6px; }
    h2 { border-bottom: 1px solid #ddd; padding-bottom: 4px; }
    pre { background: #f6f8fa; padding: 12px; border-radius: 4px; overflow: hidden;
          font-size: 12px; white-space: pre-wrap; word-break: break-word; }
    code { background: #f0f0f0; padding: 1px 6px; border-radius: 3px; font-size: 13px; }
    table { border-collapse: collapse; width: 100%; margin: 12px 0; }
    th, td { border: 1px solid #ddd; padding: 6px 10px; font-size: 13px; }
    th { background: #f3f5f7; }
    blockquote { border-left: 3px solid #7eb6ff; padding-left: 12px; color: #555; }
    a { color: #1a73e8; }
    """
    # Higiene anti-injecao: o title vem de fora (nome de repo/blueprint) e nao deve
    # ser interpolado cru no HTML. Escapa em ambos os pontos (<title> e <h1>).
    title_safe = html.escape(title)
    html_full = f"""<!DOCTYPE html>
<html><head>
<meta charset="utf-8"/>
<title>{title_safe}</title>
<style>{css_inline}</style>
</head><body>
<h1>{title_safe}</h1>
{html_body}
</body></html>"""
    HTML(string=html_full, url_fetcher=_no_external_fetch).write_pdf(str(output))
    return {
        "success": True,
        "path": str(output),
        "backend": "weasyprint",
        "size_bytes": output.stat().st_size if output.exists() else 0,
        "error": "",
    }


def _export_reportlab(md_text: str, output: Path, title: str) -> dict:
    """Fallback simples: reportlab com parsing mínimo do Markdown."""
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Preformatted
    from reportlab.lib.units import cm

    styles = getSampleStyleSheet()
    h1 = ParagraphStyle("h1", parent=styles["Heading1"], fontSize=18, spaceAfter=12)
    h2 = ParagraphStyle("h2", parent=styles["Heading2"], fontSize=14, spaceAfter=10)
    h3 = ParagraphStyle("h3", parent=styles["Heading3"], fontSize=12, spaceAfter=8)
    body = styles["BodyText"]
    code = ParagraphStyle("code", parent=styles["Code"], fontSize=9, fontName="Courier",
                           backColor="#f6f8fa", leftIndent=8, rightIndent=8)

    # Etapa 3 (services-misc#22): título e headings passam pelo MESMO escape do
    # corpo (`_markup_paragrafo`). Antes iam crus: o parser do Paragraph descartava
    # `<T>`/`<div>` como tags desconhecidas, trocava `R&D` por `R&D;` e INTERPRETAVA
    # markup vindo do repo/LLM — `<img src=URL>` num heading fazia o servidor buscar
    # a URL (o que o `_no_external_fetch` do caminho WeasyPrint já bloqueia).
    elements = [Paragraph(_markup_paragrafo(title), h1), Spacer(1, 0.3 * cm)]

    in_code = False
    code_buffer = []
    for line in md_text.splitlines():
        if line.startswith("```"):
            if in_code:
                # Fecha bloco
                elements.append(Preformatted("\n".join(map(_texto_preformatado, code_buffer)), code))
                code_buffer = []
                in_code = False
            else:
                in_code = True
            continue
        if in_code:
            code_buffer.append(line)
            continue
        # Markdown simples
        if line.startswith("# "):
            elements.append(Paragraph(_markup_paragrafo(line[2:].strip()), h1))
        elif line.startswith("## "):
            elements.append(Paragraph(_markup_paragrafo(line[3:].strip()), h2))
        elif line.startswith("### "):
            elements.append(Paragraph(_markup_paragrafo(line[4:].strip()), h3))
        elif line.strip():
            # Escape HTML antes de virar Paragraph (+ marcadores coloridos)
            elements.append(Paragraph(_markup_paragrafo(line), body))
            elements.append(Spacer(1, 0.1 * cm))
        else:
            elements.append(Spacer(1, 0.2 * cm))

    # Esvazia bloco de codigo pendente (fence aberta e nao fechada / MD truncado)
    if in_code and code_buffer:
        elements.append(Preformatted("\n".join(map(_texto_preformatado, code_buffer)), code))

    doc = SimpleDocTemplate(str(output), pagesize=A4,
                              rightMargin=2 * cm, leftMargin=2 * cm,
                              topMargin=2 * cm, bottomMargin=2 * cm)
    doc.build(elements)
    return {
        "success": True,
        "path": str(output),
        "backend": "reportlab",
        "size_bytes": output.stat().st_size if output.exists() else 0,
        "error": "",
    }
