# -*- coding: utf-8 -*-
"""Diagramas vetoriais do relatório técnico (reportlab.graphics)."""
from __future__ import annotations

from reportlab.graphics.shapes import Drawing, Line, Polygon, Rect, String
from reportlab.lib import colors
from reportlab.lib.units import cm
from reportlab.pdfbase.pdfmetrics import stringWidth

FONTE = "Sans"
FONTE_B = "Sans-Bold"

TINTA = colors.HexColor("#1F2937")
BORDA = colors.HexColor("#475569")
AZUL = colors.HexColor("#DBEAFE")
AZUL_B = colors.HexColor("#1D4ED8")
VERDE = colors.HexColor("#DCFCE7")
VERDE_B = colors.HexColor("#15803D")
LARANJA = colors.HexColor("#FFEDD5")
LARANJA_B = colors.HexColor("#C2410C")
CINZA = colors.HexColor("#F1F5F9")
ROXO = colors.HexColor("#EDE9FE")
ROXO_B = colors.HexColor("#6D28D9")


def _quebrar(texto: str, fonte: str, tam: float, largura: float) -> list[str]:
    linhas: list[str] = []
    for bloco in texto.split("\n"):
        atual = ""
        for palavra in bloco.split():
            teste = f"{atual} {palavra}".strip()
            if stringWidth(teste, fonte, tam) <= largura:
                atual = teste
            else:
                if atual:
                    linhas.append(atual)
                atual = palavra
        linhas.append(atual)
    return linhas


def _caixa(d: Drawing, x, y, w, h, titulo, corpo="", fundo=CINZA, borda=BORDA,
           tam=6.6, tam_t=7.4, tracejada=False):
    r = Rect(x, y, w, h, rx=4, ry=4, fillColor=fundo, strokeColor=borda,
             strokeWidth=0.9)
    if tracejada:
        r.strokeDashArray = [3, 2]
    d.add(r)
    linhas_t = _quebrar(titulo, FONTE_B, tam_t, w - 8)
    linhas_c = _quebrar(corpo, FONTE, tam, w - 8) if corpo else []
    alt = len(linhas_t) * (tam_t + 1.6) + len(linhas_c) * (tam + 1.6)
    cy = y + h / 2 + alt / 2 - tam_t
    for ln in linhas_t:
        d.add(String(x + w / 2, cy, ln, fontName=FONTE_B, fontSize=tam_t,
                     fillColor=TINTA, textAnchor="middle"))
        cy -= tam_t + 1.6
    for ln in linhas_c:
        d.add(String(x + w / 2, cy, ln, fontName=FONTE, fontSize=tam,
                     fillColor=TINTA, textAnchor="middle"))
        cy -= tam + 1.6


def _seta(d: Drawing, x1, y1, x2, y2, cor=BORDA, rotulo="", tracejada=False,
          lado_rotulo=1, tam=6.0):
    ln = Line(x1, y1, x2, y2, strokeColor=cor, strokeWidth=0.9)
    if tracejada:
        ln.strokeDashArray = [3, 2]
    d.add(ln)
    import math
    ang = math.atan2(y2 - y1, x2 - x1)
    a, b = 5.2, 2.6
    p1 = (x2 - a * math.cos(ang) + b * math.sin(ang),
          y2 - a * math.sin(ang) - b * math.cos(ang))
    p2 = (x2 - a * math.cos(ang) - b * math.sin(ang),
          y2 - a * math.sin(ang) + b * math.cos(ang))
    d.add(Polygon([x2, y2, *p1, *p2], fillColor=cor, strokeColor=cor,
                  strokeWidth=0.5))
    if rotulo:
        mx, my = (x1 + x2) / 2, (y1 + y2) / 2
        if abs(x2 - x1) > abs(y2 - y1):
            d.add(String(mx, my + 3 * lado_rotulo if lado_rotulo > 0 else my - 8,
                         rotulo, fontName=FONTE, fontSize=tam, fillColor=cor,
                         textAnchor="middle"))
        else:
            d.add(String(mx + 4 * lado_rotulo, my - 2, rotulo, fontName=FONTE,
                         fontSize=tam, fillColor=cor,
                         textAnchor="start" if lado_rotulo > 0 else "end"))


def fluxo_de_dados(largura: float) -> Drawing:
    """Figura 1: fluxo de dados da análise rápida e do Pipeline Reversa."""
    W, H = largura, 9.3 * cm
    d = Drawing(W, H)
    col = (W - 2 * 0.55 * cm - 2) / 3
    gap = 0.55 * cm
    xs = [1, col + gap + 1, 2 * (col + gap) + 1]
    bh = 1.75 * cm
    ys = [H - bh - 1, H - 2 * bh - 0.75 * cm, H - 3 * bh - 1.5 * cm,
          H - 4 * bh - 2.25 * cm]

    # Linha 1: entrada, API, runner
    _caixa(d, xs[0], ys[0], col, bh, "1. Entrada",
           "URL (GitHub, GitLab, Bitbucket, Hugging Face), pasta local, "
           "upload de ZIP, .txt, .pdf ou .docx", fundo=AZUL, borda=AZUL_B)
    _caixa(d, xs[1], ys[0], col, bh, "2. API FastAPI (loopback)",
           "13 routers; Pydantic, require_admin, CORS, TrustedHost e CSP só da própria origem",
           fundo=AZUL, borda=AZUL_B)
    _caixa(d, xs[2], ys[0], col, bh, "3. Runner em thread",
           "devolve task_id; o navegador consulta o status a cada 0,5 s; "
           "estado espelhado no SQLite", fundo=AZUL, borda=AZUL_B)
    _seta(d, xs[0] + col, ys[0] + bh / 2, xs[1], ys[0] + bh / 2)
    _seta(d, xs[1] + col, ys[0] + bh / 2, xs[2], ys[0] + bh / 2)

    # Linha 2: coleta, regras, cadeia LLM
    _caixa(d, xs[2], ys[1], col, bh, "4. Coleta",
           "API REST dos hosts, clone VCS com guarda anti-SSRF, extração "
           "segura (zip-slip, zip-bomb)", fundo=CINZA)
    # Contêiner 5: as duas avaliações recebem o mesmo conteúdo coletado
    cx0, cx1 = xs[0], xs[1] + col
    d.add(Rect(cx0, ys[1] - 0.12 * cm, cx1 - cx0, bh + 0.24 * cm, rx=5, ry=5,
               fillColor=colors.white, strokeColor=BORDA, strokeWidth=0.7,
               strokeDashArray=[2, 2]))
    sub = (cx1 - cx0 - 3 * 0.18 * cm) / 2
    _caixa(d, cx0 + 0.18 * cm, ys[1], sub, bh, "5a. Regras determinísticas",
           "32 regras por regex e detectores Unicode sobre README e árvore "
           "de arquivos; licença classificada na coleta", fundo=VERDE, borda=VERDE_B)
    _caixa(d, cx0 + 2 * 0.18 * cm + sub, ys[1], sub, bh, "5b. Cadeia de LLM",
           "Ollama local com modelo GGUF quantizado; nuvem só com "
           "permissão explícita; conteúdo delimitado como não confiável",
           fundo=LARANJA, borda=LARANJA_B)
    _seta(d, xs[2] + col / 2, ys[0], xs[2] + col / 2, ys[1] + bh)
    _seta(d, xs[2], ys[1] + bh / 2, cx1 + 0.02, ys[1] + bh / 2)

    # Linha 3: merge, sqlite, brokers
    _caixa(d, xs[0], ys[2], col, bh, "6. Merge fail-closed",
           "achado HIGH ou CRITICAL das regras força \"inseguro\"; risco "
           "final = máximo entre LLM e regras", fundo=VERDE, borda=VERDE_B)
    _caixa(d, xs[1], ys[2], col, bh, "7. SQLite (repos.db)",
           "repositório, veredito, licença, modelo e provedor usados",
           fundo=CINZA)
    _caixa(d, xs[2], ys[2], col, bh, "8. Portfólio (PROJECTS_PATH)",
           "atualiza o Radar (.md) dos projetos citados; brokers de Roadmap "
           "e Radar rodam sob demanda", fundo=CINZA)
    _seta(d, xs[0] + col / 2, ys[1] - 0.12 * cm, xs[0] + col / 2, ys[2] + bh)
    _seta(d, xs[0] + col, ys[2] + bh / 2, xs[1], ys[2] + bh / 2)
    _seta(d, xs[1] + col, ys[2] + bh / 2, xs[2], ys[2] + bh / 2)

    # Linha 4: Pipeline Reversa (opcional)
    _caixa(d, xs[0], ys[3], col, bh, "9. Grafo de código (sem LLM)",
           "ast nativo (Python) e regex (demais linguagens): módulos, "
           "classes, funções, imports", fundo=ROXO, borda=ROXO_B, tracejada=True)
    _caixa(d, xs[1], ys[3], col, bh, "10. Pipeline Reversa",
           "19 unidades de agentes, com checkpoint por fase e três tetos de "
           "tempo", fundo=ROXO, borda=ROXO_B, tracejada=True)
    _caixa(d, xs[2], ys[3], col, bh, "11. Artefatos em disco",
           "Blueprint, C4, ERD, rastreabilidade arquivo:linha, manifest "
           "SHA-256", fundo=ROXO, borda=ROXO_B, tracejada=True)
    _seta(d, xs[0] + col / 2, ys[2], xs[0] + col / 2, ys[3] + bh,
          cor=ROXO_B, tracejada=True, rotulo="opcional (with_reversa)",
          lado_rotulo=1)
    _seta(d, xs[2] + col * 0.3, ys[3] + bh, xs[1] + col * 0.7, ys[2],
          cor=ROXO_B)
    d.add(String(xs[2] + col * 0.3 + 4, ys[3] + bh + 0.3 * cm, "campos *_md",
                 fontName=FONTE, fontSize=6.0, fillColor=ROXO_B))
    _seta(d, xs[0] + col, ys[3] + bh / 2, xs[1], ys[3] + bh / 2, cor=ROXO_B)
    _seta(d, xs[1] + col, ys[3] + bh / 2, xs[2], ys[3] + bh / 2, cor=ROXO_B)
    return d
