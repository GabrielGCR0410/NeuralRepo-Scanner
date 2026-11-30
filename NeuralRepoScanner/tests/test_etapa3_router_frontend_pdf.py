"""Regressão (etapa 3 / router_frontend) — export de Blueprint em PDF (reportlab).

O fallback reportlab é o backend que roda de fato (WeasyPrint não está instalado).

Achados:
  * services-misc#11 — as fontes Type1 padrão (Helvetica/Courier, WinAnsi) não têm
    🟢/🟡/🔴: o reportlab desenhava os três como o MESMO "■" preto (glifo ausente)
    e os níveis de confiança do Blueprint (CONFIRMADO/INFERIDO/LACUNA — presentes
    em todo Blueprint real) ficavam indistinguíveis; ✅/❌/⚠ e as árvores de
    diretório (├──, └──) também viravam "■".
  * services-misc#22 — títulos (`#`, `##`, `###`) e o título do documento iam CRUS
    para o `Paragraph`: `List<T>` virava `List`, `<div>` sumia, `R&D` virava `R&D;`
    e um `<img src=URL>` num título era interpretado (o servidor buscava a URL).
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

pytest.importorskip("reportlab")

_SDD_REAL = Path(__file__).resolve().parents[2] / "_reversa_sdd"
_BLUEPRINTS_REAIS = sorted(_SDD_REAL.glob("*/Blueprint_Reversa_*.md")) if _SDD_REAL.is_dir() else []
_MARCADORES = ("\U0001F7E2", "\U0001F7E1", "\U0001F534")  # 🟢 🟡 🔴


def _exportar(md: str, destino: Path, titulo: str = "Blueprint Reversa — teste") -> Path:
    from backend.services.pdf_exporter import _export_reportlab

    res = _export_reportlab(md, destino, titulo)
    assert res["success"], res
    return destino


def _texto_pdf(pdf: Path) -> str:
    """Texto extraído com o PyPDF2 (dependência fixa do projeto)."""
    from PyPDF2 import PdfReader

    return "\n".join(p.extract_text() or "" for p in PdfReader(str(pdf)).pages)


def _spans(pdf: Path) -> list[tuple[str, str, int]]:
    fitz = pytest.importorskip("fitz")  # PyMuPDF: cor/fonte de cada trecho desenhado
    spans = []
    with fitz.open(str(pdf)) as doc:
        for page in doc:
            for bloco in page.get_text("dict")["blocks"]:
                for linha in bloco.get("lines", []):
                    for s in linha["spans"]:
                        spans.append((s["text"], s["font"], s["color"]))
    return spans


def _rgb(cor: int) -> tuple[int, int, int]:
    return (cor >> 16) & 0xFF, (cor >> 8) & 0xFF, cor & 0xFF


# ---------------------------------------------------------------------------
# services-misc#22 — títulos escapados
# ---------------------------------------------------------------------------

def test_titulos_mantem_texto_entre_sinais_de_menor_e_maior(tmp_path):
    md = ("# Visão <geral>\n\n"
          "## Classe List<T> e Map<K,V>\n\n"
          "### Uso de `<div>` no template\n\n"
          "## R&D\n\n"
          "Corpo com List<T> e <div> escapado.\n")

    texto = _texto_pdf(_exportar(md, tmp_path / "t.pdf"))

    assert "Classe List<T> e Map<K,V>" in texto  # antes: "Classe List e Map"
    assert "Uso de `<div>` no template" in texto  # antes: "Uso de `` no template"
    assert "Visão <geral>" in texto
    assert re.search(r"^R&D$", texto, re.M), texto  # antes: "R&D;"
    assert "Corpo com List<T> e <div> escapado." in texto


def test_titulo_do_documento_e_escapado(tmp_path):
    texto = _texto_pdf(_exportar("corpo\n", tmp_path / "t.pdf",
                                 titulo="Blueprint Reversa — R&D <app>"))

    assert "Blueprint Reversa — R&D <app>" in texto


def test_markup_num_titulo_nao_e_interpretado(tmp_path):
    """`<img src=...>` num título era markup ativo: o reportlab tentava buscar a URL
    (porta 9 = recusa → o export inteiro falhava). Agora é só texto."""
    md = '## <img src="http://127.0.0.1:9/logo.png" width="10" height="10"/> Logo\n\ncorpo\n'

    texto = _texto_pdf(_exportar(md, tmp_path / "t.pdf"))

    assert '<img src="http://127.0.0.1:9/logo.png" width="10" height="10"/> Logo' in texto


# ---------------------------------------------------------------------------
# services-misc#11 — marcadores de confiança, ícones e árvores sobrevivem
# ---------------------------------------------------------------------------

def test_transformacao_dos_marcadores_para_markup_colorido():
    from backend.services.pdf_exporter import _markup_paragrafo

    verde = _markup_paragrafo("\U0001F7E2 CONFIRMADO")
    amarelo = _markup_paragrafo("| \U0001F7E1 |")
    vermelho = _markup_paragrafo("\U0001F534 LACUNA")

    for markup in (verde, amarelo, vermelho):
        assert "●" in markup and "<font color=" in markup
        assert not any(m in markup for m in _MARCADORES)
    cores = {re.search(r'color="([^"]+)"', m).group(1) for m in (verde, amarelo, vermelho)}
    assert len(cores) == 3  # três níveis, três cores
    assert verde.endswith(" CONFIRMADO") and amarelo.startswith("| ") and amarelo.endswith(" |")


def test_transformacao_de_icones_arvores_e_invisiveis():
    from backend.services.pdf_exporter import _markup_paragrafo, _texto_preformatado

    ok, erro, aviso = (_markup_paragrafo(s) for s in ("✅ sim", "❌ não", "⚠️ Nota"))
    assert "✔" in ok and "✘" in erro and "(!)" in aviso
    assert "️" not in aviso and "⚠" not in aviso
    assert _markup_paragrafo("\U0001F50D Busca").strip() == "Busca"  # emoji sem glifo: some
    assert _texto_preformatado("├── app.py") == "|-- app.py"
    assert _texto_preformatado("└── models.py") == "`-- models.py"
    assert _texto_preformatado("│   └── x") == "|   `-- x"
    assert _texto_preformatado("\U0001F7E2 ok") == "[CONFIRMADO] ok"  # sem cor no bloco de código
    assert _texto_preformatado("a < b & c") == "a < b & c"  # Preformatted é literal


def test_pdf_desenha_os_tres_niveis_em_cores_distintas_e_sem_glifo_ausente(tmp_path):
    md = ("Marque cada afirmação: \U0001F7E2 CONFIRMADO no código / "
          "\U0001F7E1 INFERIDO / \U0001F534 LACUNA\n\n"
          "| Stack | FastAPI | - | - | \U0001F7E1 |\n"
          "- DATABASE_URL | ✅ | obrigatória\n"
          "- PYTHONPATH | ❌ | opcional\n"
          "> ⚠️ **Nota:** A → B\n")

    spans = _spans(_exportar(md, tmp_path / "t.pdf"))
    dingbats = [s for s in spans if "dingbat" in s[1].lower()]

    assert dingbats, spans
    # O glifo ausente do reportlab é um "■" ZapfDingbats na cor do texto (preto):
    # nenhum marcador pode cair nele.
    assert all(cor != 0 for _t, _f, cor in dingbats), dingbats
    r1, g1, b1 = _rgb(dingbats[0][2])  # 🟢
    r2, g2, b2 = _rgb(dingbats[1][2])  # 🟡
    r3, g3, b3 = _rgb(dingbats[2][2])  # 🔴
    assert g1 > r1 and g1 > b1
    assert r2 > b2 and g2 > b2
    assert r3 > g3 and r3 > b3
    assert len({dingbats[0][2], dingbats[1][2], dingbats[2][2]}) == 3


def test_arvore_de_diretorios_em_bloco_de_codigo_vira_ascii(tmp_path):
    md = "```\nsrc/\n├── app.py\n└── models.py\n```\n"

    texto = _texto_pdf(_exportar(md, tmp_path / "t.pdf"))

    assert "|-- app.py" in texto and "`-- models.py" in texto


@pytest.mark.skipif(not _BLUEPRINTS_REAIS, reason="sem Blueprints reais de amostra em _reversa_sdd/")
@pytest.mark.parametrize("blueprint", _BLUEPRINTS_REAIS, ids=lambda p: p.name)
def test_nenhum_marcador_dos_blueprints_reais_chega_cru_ao_reportlab(blueprint):
    """Toda linha fora de bloco de código com 🟢/🟡/🔴/✅/❌/⚠ sai com o glifo colorido."""
    from backend.services.pdf_exporter import _markup_paragrafo

    em_codigo = False
    for linha in blueprint.read_text(encoding="utf-8", errors="ignore").splitlines():
        if linha.startswith("```"):
            em_codigo = not em_codigo
            continue
        if em_codigo or not any(m in linha for m in _MARCADORES + ("✅", "❌", "⚠")):
            continue
        markup = _markup_paragrafo(linha)
        assert not any(m in markup for m in _MARCADORES + ("✅", "❌", "⚠", "️")), linha
        assert "<font color=" in markup, linha


@pytest.mark.skipif(not (_SDD_REAL / "aider" / "Blueprint_Reversa_aider.md").exists(),
                    reason="Blueprint real do aider ausente")
def test_blueprint_real_do_aider_exporta_com_marcadores_coloridos(tmp_path):
    md = (_SDD_REAL / "aider" / "Blueprint_Reversa_aider.md").read_text(encoding="utf-8")

    spans = _spans(_exportar(md, tmp_path / "aider.pdf", "Blueprint Reversa — aider"))
    dingbats = [s for s in spans if "dingbat" in s[1].lower()]

    assert dingbats
    assert all(cor != 0 for _t, _f, cor in dingbats)  # antes: todos "■" pretos
    assert len({cor for _t, _f, cor in dingbats}) >= 3
