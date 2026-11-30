# -*- coding: utf-8 -*-
"""Gera o Relatório Técnico de Engenharia (disciplina Tecnologias Emergentes).

Uso (ambiente isolado, sem instalar nada globalmente):

    python -m venv .venv-relatorio
    .venv-relatorio/bin/pip install reportlab          (Windows: .venv-relatorio\\Scripts\\pip)
    .venv-relatorio/bin/python docs/relatorio-tecnico/gerar_relatorio.py

A seção 3 é montada a partir dos resultados do benchmark de quantização
(docs/benchmark-quantizacao/<data-hora>/resumo.json e ambiente.json). Por
padrão usa a execução mais recente; outra pode ser escolhida com --resultados.
A análise e a escolha do grupo vêm de analise_do_benchmark.md, ao lado.

Sem resultados medidos, ou sem a análise do grupo, o PDF final não é gerado:
nenhum número é inventado. Para ver o layout antes disso, use --rascunho,
que marca cada página e mostra os trechos pendentes em destaque.

Saída: docs/relatorio-tecnico/relatorio-tecnico-neuralrepo-scanner.pdf (ou
--saida). O PDF é montado num arquivo temporário ao lado e só substitui o de
destino se tiver no máximo 5 páginas, o limite do enunciado; com mais, o
gerador sai com erro e o destino fica como estava (--rascunho não tem limite).

Gere o PDF por último, com as mudanças já commitadas: a referência ao
repositório cita o commit atual (git rev-parse). O gerador avisa quando o
git status lista mudanças além do próprio PDF. Gere-o no repositório que
será entregue e envie esse commit sem squash, para o hash citado existir lá.

O texto está todo neste arquivo, na função `conteudo()`. A Figura 1 fica em
`diagramas.py`, ao lado.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import shutil
import subprocess  # nosec B404 - só git rev-parse e git status, args fixos
import sys
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle,
)

AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parents[1]
sys.path.insert(0, str(AQUI))
SAIDA = AQUI / "relatorio-tecnico-neuralrepo-scanner.pdf"
LIMITE_PAGINAS = 5  # o enunciado limita o relatório a 5 páginas
PASTA_BENCHMARK = RAIZ / "docs" / "benchmark-quantizacao"
ANALISE_DO_GRUPO = AQUI / "analise_do_benchmark.md"

# ---------------------------------------------------------------------------
# Fonte: Liberation Sans (Linux) ou Arial (Windows), ambas com acentuação.
# ---------------------------------------------------------------------------
_CANDIDATAS = [
    ("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
     "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
    ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf"),
    ("/Library/Fonts/Arial.ttf", "/Library/Fonts/Arial Bold.ttf"),
]
for _reg, _neg in _CANDIDATAS:
    if Path(_reg).exists() and Path(_neg).exists():
        pdfmetrics.registerFont(TTFont("Sans", _reg))
        pdfmetrics.registerFont(TTFont("Sans-Bold", _neg))
        break
else:
    sys.exit("Nenhuma fonte TTF encontrada (Liberation Sans ou Arial).")
pdfmetrics.registerFontFamily("Sans", normal="Sans", bold="Sans-Bold",
                              italic="Sans", boldItalic="Sans-Bold")

import diagramas as D  # noqa: E402  (precisa das fontes registradas)

# Margens: 3 cm à esquerda, 2,6 cm em cima (com os 3 cm da ABNT o texto passa de
# 5 páginas), 2 cm à direita e embaixo.
M_ESQ, M_DIR, M_SUP, M_INF = 3 * cm, 2 * cm, 2.6 * cm, 2 * cm
LARGURA = A4[0] - M_ESQ - M_DIR

TINTA = colors.HexColor("#111827")
SUAVE = colors.HexColor("#4B5563")
PENDENTE = colors.HexColor("#FEF3C7")

ST = {
    "inst": ParagraphStyle("inst", fontName="Sans-Bold", fontSize=11,
                           leading=14, alignment=TA_CENTER, textColor=TINTA),
    "cab": ParagraphStyle("cab", fontName="Sans", fontSize=9.6, leading=12.6,
                          alignment=TA_CENTER, textColor=TINTA),
    "titulo": ParagraphStyle("titulo", fontName="Sans-Bold", fontSize=13.5,
                             leading=17, alignment=TA_CENTER, textColor=TINTA,
                             spaceBefore=8, spaceAfter=2),
    "subtitulo": ParagraphStyle("subtitulo", fontName="Sans", fontSize=10.5,
                                leading=14, alignment=TA_CENTER,
                                textColor=SUAVE, spaceAfter=4),
    "h1": ParagraphStyle("h1", fontName="Sans-Bold", fontSize=11, leading=14,
                         textColor=TINTA, spaceBefore=9, spaceAfter=4,
                         keepWithNext=1),
    "h2": ParagraphStyle("h2", fontName="Sans-Bold", fontSize=10, leading=13,
                         textColor=TINTA, spaceBefore=5, spaceAfter=2.5,
                         keepWithNext=1),
    "corpo": ParagraphStyle("corpo", fontName="Sans", fontSize=9.8,
                            leading=13.6, alignment=TA_JUSTIFY,
                            textColor=TINTA, spaceAfter=4.6, firstLineIndent=0),
    "pendente": ParagraphStyle("pendente", fontName="Sans", fontSize=9.8,
                               leading=13.6, alignment=TA_JUSTIFY,
                               textColor=TINTA, spaceAfter=4.6,
                               backColor=PENDENTE, borderPadding=3),
    "item": ParagraphStyle("item", fontName="Sans", fontSize=9.8, leading=13.6,
                           alignment=TA_JUSTIFY, textColor=TINTA,
                           leftIndent=13, bulletIndent=3, spaceAfter=2.8),
    "resumo": ParagraphStyle("resumo", fontName="Sans", fontSize=9.3,
                             leading=12.8, alignment=TA_JUSTIFY,
                             textColor=TINTA, spaceAfter=3),
    "legenda": ParagraphStyle("legenda", fontName="Sans", fontSize=8.4,
                              leading=11, alignment=TA_CENTER,
                              textColor=SUAVE, spaceBefore=3, spaceAfter=7),
    "tab": ParagraphStyle("tab", fontName="Sans", fontSize=8.6, leading=10.6,
                          textColor=TINTA),
    "tab_b": ParagraphStyle("tab_b", fontName="Sans-Bold", fontSize=8.6,
                            leading=10.6, textColor=TINTA),
    "ref": ParagraphStyle("ref", fontName="Sans", fontSize=8.8, leading=11.6,
                          alignment=TA_LEFT, textColor=TINTA, spaceAfter=3.4),
}


def P(texto: str, estilo: str = "corpo") -> Paragraph:
    return Paragraph(texto, ST[estilo])


def itens(lista: list[str]) -> list[Paragraph]:
    return [Paragraph(t, ST["item"], bulletText="\u2022") for t in lista]


def figura(desenho, legenda: str) -> KeepTogether:
    return KeepTogether([Spacer(1, 3), desenho, P(legenda, "legenda")])


# ---------------------------------------------------------------------------
# Dados do benchmark
# ---------------------------------------------------------------------------

class Pendencia(Exception):
    """Falta algo que só o grupo pode fornecer (medição ou análise)."""


def carregar_benchmark(pasta: Path | None) -> dict | None:
    """resumo.json e ambiente.json da pasta indicada ou da execução mais recente."""
    if pasta is None:
        candidatas = sorted(p.parent for p in PASTA_BENCHMARK.glob("*/resumo.json"))
        if not candidatas:
            return None
        pasta = candidatas[-1]
    resumo = json.loads((pasta / "resumo.json").read_text(encoding="utf-8"))
    ambiente = json.loads((pasta / "ambiente.json").read_text(encoding="utf-8"))
    if len(resumo.get("modelos") or []) < 2:
        raise Pendencia(f"{pasta} tem menos de dois modelos; a comparação exige dois níveis.")
    return {"pasta": pasta, "resumo": resumo, "ambiente": ambiente}


def carregar_analise_do_grupo() -> list[str]:
    """Parágrafos de analise_do_benchmark.md, ignorando linhas de instrução (#)."""
    if not ANALISE_DO_GRUPO.exists():
        return []
    blocos, atual = [], []
    for linha in ANALISE_DO_GRUPO.read_text(encoding="utf-8").splitlines():
        if linha.lstrip().startswith("#"):
            continue
        if linha.strip():
            atual.append(linha.strip())
        elif atual:
            blocos.append(" ".join(atual))
            atual = []
    if atual:
        blocos.append(" ".join(atual))
    return blocos


def _num(valor, casas: int = 1) -> str:
    if valor is None:
        return "não medido"
    texto = f"{valor:,.{casas}f}"
    return texto.replace(",", "X").replace(".", ",").replace("X", ".")


def _gb(valor_bytes) -> float | None:
    return None if valor_bytes is None else valor_bytes / 1024 ** 3


def _mediana(modelo: dict, chave: str):
    e = (modelo.get("metricas") or {}).get(chave)
    return e["mediana"] if e else None


def _var(a, b) -> str:
    if a in (None, 0) or b is None:
        return "-"
    v = 100 * (b - a) / abs(a)
    if round(v) == 0:
        return "0%"
    return ("+" if v > 0 else "") + _num(v, 0) + "%"


def _pp(a, b, casas: int = 0) -> str:
    if a is None or b is None:
        return "-"
    v = b - a
    if round(v, casas) == 0:
        return "0 p.p."
    return ("+" if v > 0 else "") + _num(v, casas) + " p.p."


# (rótulo, extrator, casas, tipo de variação)
LINHAS_TABELA = [
    ("Memória do modelo carregado (GB)",
     lambda m: _gb(m["memoria_ollama"].get("size_bytes")), 2, "pct"),
    ("Parte do modelo na VRAM (%)",
     lambda m: m["memoria_ollama"].get("pct_na_gpu"), 0, "pp"),
    ("Tokens/s de geração", lambda m: _mediana(m, "tokens_s_geracao"), 1, "pct"),
    ("Tempo até o 1º token (s)", lambda m: _mediana(m, "ttft_s"), 2, "pct"),
    ("Tempo total por análise (s)", lambda m: _mediana(m, "total_s"), 1, "pct"),
    ("Pico de RAM acima da base (GB)",
     lambda m: _gb(_mediana(m, "ram_incremento_bytes")), 2, "pct"),
    ("Pico de VRAM acima da base (GB)",
     lambda m: _gb(_mediana(m, "vram_incremento_bytes")), 2, "pct"),
    ("Energia da GPU por análise (Wh)", lambda m: _mediana(m, "energia_gpu_wh"), 3, "pct"),
    ("Nota de qualidade (0 a 10)", lambda m: _mediana(m, "nota"), 1, "pct"),
    ("Veredito correto (%)", lambda m: m["taxas_pct"]["veredito_correto"], 0, "pp"),
    ("Nível de risco correto (%)", lambda m: m["taxas_pct"]["nivel_risco_correto"], 1, "pp"),
    ("Evidências citadas (%)", lambda m: m["taxas_pct"]["evidencias"], 0, "pp"),
    ("JSON válido (%)", lambda m: m["taxas_pct"]["json_valido"], 0, "pp"),
]


def tabela_benchmark(bench: dict | None) -> Table:
    if bench:
        modelos = bench["resumo"]["modelos"]
        cab = ["Métrica"] + [m["rotulo"] for m in modelos]
        dois = len(modelos) == 2
        if dois:
            cab.append(f"{modelos[1]['rotulo']} vs. {modelos[0]['rotulo']}")
        linhas = [cab]
        for rotulo, extrair, casas, tipo in LINHAS_TABELA:
            valores = [extrair(m) for m in modelos]
            linha = [rotulo] + [_num(v, casas) for v in valores]
            if dois:
                linha.append(_var(*valores) if tipo == "pct" else _pp(*valores, casas))
            linhas.append(linha)
    else:
        cab = ["Métrica", "Q8_0", "Q4_K_M", "Q4_K_M vs. Q8_0"]
        linhas = [cab] + [[r[0], "a medir", "a medir", "-"] for r in LINHAS_TABELA]

    dados = [[Paragraph(str(c), ST["tab_b" if i == 0 or j == 0 else "tab"])
              for j, c in enumerate(linha)] for i, linha in enumerate(linhas)]
    ncol = len(linhas[0])
    larg_rot = 5.6 * cm
    larguras = [larg_rot] + [(LARGURA - larg_rot) / (ncol - 1)] * (ncol - 1)
    t = Table(dados, colWidths=larguras, repeatRows=1)
    estilo = [
        ("LINEABOVE", (0, 0), (-1, 0), 0.8, TINTA),
        ("LINEBELOW", (0, 0), (-1, 0), 0.5, TINTA),
        ("LINEBELOW", (0, -1), (-1, -1), 0.8, TINTA),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 1.6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 1.6),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F3F4F6")]),
    ]
    if not bench:
        estilo.append(("BACKGROUND", (1, 1), (-1, -1), PENDENTE))
    t.setStyle(TableStyle(estilo))
    return t


def _gpu(ambiente: dict) -> str:
    gpus = ambiente.get("gpus") or []
    if not gpus:
        return "sem GPU NVIDIA detectada"
    return ", ".join(f"{g['nome']} ({_num(_gb(g['vram_total_bytes']), 0)} GB)" for g in gpus)


def _nome_modelo(tag: str, det: dict) -> str:
    """'llama3.1:8b-instruct-q8_0' vira 'Llama 3.1 8B Instruct'."""
    m = re.match(r"^([a-z]+)[-_]?([\d.]+)?:(\d+(?:\.\d+)?)b(-instruct)?", tag or "", re.I)
    if not m:
        return f"{det.get('family', 'modelo')} com {det.get('parameter_size', '?')} de parâmetros"
    nome, versao, tamanho, instruct = m.groups()
    partes = (nome.capitalize(), versao, f"{tamanho}B", "Instruct" if instruct else None)
    return " ".join(p for p in partes if p)


def _maquina(amb: dict) -> str:
    """Núcleos, RAM, GPU e sistema; 'Windows-11-10.0.26200-SP0' vira 'Windows 11'."""
    so = str(amb.get("so") or "")
    m = re.match(r"^Windows-(\d+)", so)
    return (f"{amb.get('nucleos_logicos')} núcleos lógicos, "
            f"{_num(_gb(amb.get('ram_total_bytes')), 0)} GB de RAM, {_gpu(amb)} e "
            + (f"Windows {m.group(1)}" if m else so))


def paragrafos_metodo(bench: dict | None, rascunho: bool) -> list:
    if not bench:
        if not rascunho:
            raise Pendencia("Sem resultados em docs/benchmark-quantizacao/. Rode o benchmark "
                            "(NeuralRepoScanner/scripts/benchmark_quantizacao.py) ou use --rascunho.")
        return [P("[PENDENTE: modelo, quantizações, versão do Ollama e hardware vêm do "
                  "ambiente.json do benchmark, preenchidos automaticamente quando ele for rodado.]",
                  "pendente")]
    amb, modelos = bench["ambiente"], bench["resumo"]["modelos"]
    par = amb["parametros"]
    det = modelos[0].get("detalhes") or {}
    niveis = " e ".join(m["rotulo"] for m in modelos)
    nomes = ", ".join(m["modelo"] for m in modelos)
    casos = len(bench["resumo"].get("rubrica", {}).get("casos") or [])
    return [
        P(f"O experimento comparou o mesmo modelo ({_nome_modelo(modelos[0]['modelo'], det)}, "
          f"formato {str(det.get('format', 'gguf')).upper()}) nas quantizações {niveis} ({nomes}). "
          f"Tudo rodou no Ollama {amb.get('ollama_versao')} da mesma máquina: {_maquina(amb)}."),
        P(f"Cada quantização processou os {casos} casos {par['repeticoes']} vezes, com o prompt "
          f"real da análise rápida, temperatura {_num(par['temperatura'], 1)}, semente "
          f"{par['semente']} e janela de {_num(par['num_ctx'], 0)} tokens. Antes de cada modelo, a "
          f"memória foi esvaziada e medida; o aquecimento foi descartado, e as "
          "repetições reaproveitam o cache do prompt."),
    ]


def paragrafos_resultados(bench: dict | None, rascunho: bool) -> list:
    if not bench:
        return [P("[PENDENTE: as frases com os números da comparação são geradas a partir do "
                  "resumo.json do benchmark.]", "pendente")]
    modelos = bench["resumo"]["modelos"]
    a, b = modelos[0], modelos[1]
    ra, rb = a["rotulo"], b["rotulo"]
    mem_a, mem_b = _gb(a["memoria_ollama"].get("size_bytes")), _gb(b["memoria_ollama"].get("size_bytes"))
    tps_a, tps_b = _mediana(a, "tokens_s_geracao"), _mediana(b, "tokens_s_geracao")
    tot_a, tot_b = _mediana(a, "total_s"), _mediana(b, "total_s")
    nota_a, nota_b = _mediana(a, "nota"), _mediana(b, "nota")
    conc = next((c.get("concordancia_veredito_pct") for c in bench["resumo"].get("comparacao") or []
                 if c.get("modelo") == rb), None)
    notas = (f"foi {_num(nota_b)} nas duas versões" if nota_a == nota_b
             else f"foi {_num(nota_b)}, contra {_num(nota_a)}")
    saida = [P(
        f"Com o {rb}, o modelo carregado ocupou {_num(mem_b, 2)} GB, contra {_num(mem_a, 2)} GB "
        f"do {ra} ({_var(mem_a, mem_b)}), e gerou {_num(tps_b)} tokens/s, contra {_num(tps_a)} "
        f"({_var(tps_a, tps_b)}). O tempo total por análise ficou em {_num(tot_b)} s, contra "
        f"{_num(tot_a)} s (Tabela 1). A nota mediana {notas}"
        + (f", e o veredito coincidiu em {_num(conc, 0)}% das execuções."
           if conc is not None else "."))]
    en_a, en_b = _mediana(a, "energia_gpu_wh"), _mediana(b, "energia_gpu_wh")
    if en_a is not None and en_b is not None:
        saida.append(P(
            f"A GPU gastou, em mediana, {_num(en_b, 3)} Wh por análise com o {rb} e "
            f"{_num(en_a, 3)} Wh com o {ra}. Em mil análises, isso equivale a cerca de "
            f"{_num(en_b, 2)} kWh e {_num(en_a, 2)} kWh, sem contar CPU, memória e fonte."))
    else:
        saida.append(P(
            "A energia não foi medida nesta máquina, por falta de GPU NVIDIA ou de acesso ao "
            "contador RAPL. O tempo total por análise serve como indicador indireto do consumo, "
            "porque a máquina fica ocupada durante toda a geração."))
    return saida


def paragrafos_analise(rascunho: bool) -> list:
    blocos = carregar_analise_do_grupo()
    if blocos:
        return [P(b) for b in blocos]
    if not rascunho:
        raise Pendencia(f"Escreva a análise e a escolha do grupo em {ANALISE_DO_GRUPO.name} "
                        "depois de ver os resultados (ou use --rascunho).")
    return [P("[PENDENTE, escrito pelo grupo depois de ver os números: qual quantização "
              "oferece o melhor equilíbrio para a análise rápida, em que casos a qualidade "
              "mudou, se o modelo coube inteiro na VRAM e qual configuração foi adotada em "
              "MODELO_ANALISE. Escreva em analise_do_benchmark.md.]", "pendente")]


def frase_gargalo(bench: dict | None) -> str:
    """Seção 4.2: por que o modelo não coube na VRAM, com os números da execução."""
    if not bench:
        return ("A quantização é a alavanca mais direta: quando o modelo não cabe, as camadas "
                "que sobram rodam na CPU e a geração fica limitada pela memória do sistema, o "
                "que o painel de custo sinaliza.")
    amb, modelos = bench["ambiente"], bench["resumo"]["modelos"]
    menor = min(modelos, key=lambda m: m["memoria_ollama"].get("size_bytes") or 0)
    alem = _gb((menor["memoria_ollama"].get("size_bytes") or 0) - (menor.get("tamanho_disco_bytes") or 0))
    vram = sum(g.get("vram_total_bytes") or 0 for g in amb.get("gpus") or [])
    pct = menor["memoria_ollama"].get("pct_na_gpu")
    if not vram or pct is None or pct >= 100:
        return frase_gargalo(None)
    return ("A quantização ajuda, mas não bastou: com a janela de "
            f"{_num(amb['parametros']['num_ctx'], 0)} tokens, as duas versões ocupam "
            f"{_num(alem)} GB além do arquivo, e nem o "
            f"{menor['rotulo']} ({_num(_gb(menor.get('tamanho_disco_bytes')))} GB em disco) coube "
            f"nos {_num(_gb(vram), 0)} GB; o resto roda na CPU, como o painel de custo sinaliza.")


def frase_prontidao(bench: dict | None) -> str:
    """Seção 5: o juízo de prontidão apoiado nos números medidos."""
    if not bench:
        return ("Para o grupo, a tecnologia está pronta para protótipos e estudo, com alguém "
                "revisando o que o sistema produz, e ainda não para o uso no dia a dia.")
    amb, b = bench["ambiente"], bench["resumo"]["modelos"][1]
    vram = sum(g.get("vram_total_bytes") or 0 for g in amb.get("gpus") or [])
    return (f"Para o grupo, a inferência local com modelos quantizados está pronta para "
            f"protótipos e estudo, e ainda não para o uso no dia a dia em hardware comum: numa "
            f"GPU de {_num(_gb(vram), 0)} GB, o {b['rotulo']} acertou o veredito em "
            f"{_num(b['taxas_pct']['veredito_correto'], 0)}% das execuções, com "
            f"{_num(_mediana(b, 'total_s'))} s por análise, mas errou o nível de risco em "
            f"{_num(100 - b['taxas_pct']['nivel_risco_correto'], 0)}% delas, e alguém precisa "
            f"revisar o resultado.")


_MESES = ("jan.", "fev.", "mar.", "abr.", "maio", "jun.", "jul.", "ago.", "set.", "out.",
          "nov.", "dez.")
_MESES_EXTENSO = ("janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho",
                  "agosto", "setembro", "outubro", "novembro", "dezembro")


def _hoje() -> str:
    """Data da geração no formato das referências: '8 out. 2026'."""
    d = dt.date.today()
    return f"{d.day} {_MESES[d.month - 1]} {d.year}"


def _mes_e_ano() -> str:
    """Mês e ano da geração, por extenso, para a capa: 'outubro de 2026'."""
    d = dt.date.today()
    return f"{_MESES_EXTENSO[d.month - 1]} de {d.year}"


def _commit() -> str:
    git = shutil.which("git")
    if not git:
        return "?"
    try:
        r = subprocess.run([git, "-C", str(RAIZ), "rev-parse", "--short", "HEAD"],  # nosec B603
                           capture_output=True, text=True, timeout=5, shell=False)
        return r.stdout.strip() or "?"
    except Exception:
        return "?"


def _mudancas_nao_commitadas(saida: Path) -> list[str]:
    """Linhas do git status além do próprio PDF: o PDF citaria um commit sem elas."""
    git = shutil.which("git")
    if not git:
        return []
    try:
        r = subprocess.run([git, "-C", str(RAIZ), "status", "--porcelain"],  # nosec B603
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=10, shell=False)
    except Exception:
        return []
    proprios = set()
    for pdf in (SAIDA, saida):
        try:
            proprios.add(pdf.resolve().relative_to(RAIZ).as_posix())
        except ValueError:  # --saida fora do repositório
            pass
    return [linha for linha in r.stdout.splitlines()
            if linha.strip() and linha[3:].strip('"') not in proprios]


# ---------------------------------------------------------------------------
# Texto
# ---------------------------------------------------------------------------

def conteudo(bench: dict | None, rascunho: bool) -> list:
    s: list = []

    # ------------------------------------------------------------------ capa
    s += [
        P("FACULDADE SENAI FATESG", "inst"),
        P("Curso de Tecnologia em Inteligência Artificial", "cab"),
        P("Disciplina: Tecnologias Emergentes", "cab"),
        P("Professor: Allan da Silva Braga", "cab"),
        Spacer(1, 3),
        P("Integrantes: Daniela Ferreira dos Santos, Eduardo Lucena Alves, "
          "Gabriel Gonzaga Correa Reis, Maria Clara Fernandes e Pedro Henrique Vieira",
          "cab"),
        Spacer(1, 4),
        P("RELATÓRIO TÉCNICO DE ENGENHARIA", "titulo"),
        P("NeuralRepo Scanner: análise de repositórios com modelos de "
          "linguagem quantizados executados no dispositivo", "subtitulo"),
        P(f"Goiânia, {_mes_e_ano()}", "cab"),
        Spacer(1, 8),
    ]
    resumo = Table([[[
        P("<b>Resumo.</b> Este relatório apresenta o NeuralRepo Scanner, sistema que "
          "avalia repositórios de código aberto quanto à funcionalidade, segurança e "
          "licença usando modelos de linguagem executados na própria máquina e um "
          "pipeline de agentes especializados.", "resumo"),
        P("Nesta etapa, o grupo adaptou o sistema à proposta de Edge AI: tornou a "
          "inferência somente local por padrão, retirou as dependências de internet da "
          "interface, instrumentou o custo computacional no dispositivo e comparou duas "
          "quantizações do mesmo modelo na tarefa real da aplicação.", "resumo"),
        P("<b>Palavras-chave:</b> Edge AI; LLM local; quantização; GGUF; Ollama; agentes; "
          "eficiência energética.", "resumo"),
    ]]], colWidths=[LARGURA])
    resumo.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.6, colors.HexColor("#9CA3AF")),
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F9FAFB")),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    s += [resumo]

    # ------------------------------------------------------------ seção 1
    s += [P("1 INTRODUÇÃO E CONTEXTUALIZAÇÃO DA TECNOLOGIA", "h1")]
    s += [
        P("Antes de adotar um repositório de código aberto, uma equipe "
          "precisa saber o que ele faz, se é seguro e se a licença permite o "
          "uso pretendido. Feita à mão, essa triagem consome horas de "
          "leitura por repositório e depende da experiência de quem lê."),
        P("O NeuralRepo Scanner automatiza essa triagem com modelos de linguagem "
          "de grande porte (LLMs) de pesos abertos, executados no próprio "
          "computador e coordenados por agentes especializados, cada um "
          "responsável por uma etapa do trabalho."),
        P("Rodar esses modelos fora de um data center depende de quantização: os "
          "pesos, distribuídos em 16 bits, passam a ser guardados em blocos de 4 a 8 "
          "bits com um fator de escala por bloco. Dettmers et al. (2022) mostraram "
          "que 8 bits preservam o desempenho de modelos grandes; abaixo disso, a "
          "perda depende do método e do modelo, e precisa ser medida."),
        P("O formato GGUF, do projeto llama.cpp, empacota modelos assim "
          "quantizados, e o Ollama os serve por uma API HTTP local (GGML, 2026; "
          "OLLAMA, 2026). Com isso, o código analisado, que pode ser proprietário, "
          "não sai da máquina, mas o desempenho passa a depender do hardware. O "
          "WebGPU foi descartado: os agentes rodam no servidor Python, e o 8B "
          "não coube só na VRAM (seção 3)."),
        P("O grupo partiu de uma versão funcional do sistema, com cerca de 41 mil "
          "linhas de Python e 4,4 mil testes, e fez quatro mudanças para atender à "
          "proposta: o modo somente local por padrão, a interface servida sem CDN, "
          "o painel de custo computacional e um benchmark reproduzível de "
          "quantização, cujos registros brutos estão versionados no repositório."),
    ]

    # ------------------------------------------------------------ seção 2
    s += [P("2 ARQUITETURA DA SOLUÇÃO E FLUXO DE DADOS", "h1"),
          P("2.1 Visão geral", "h2")]
    s += [
        P("O sistema é um monólito local por decisão de projeto: um único "
          "processo Python (FastAPI com Uvicorn) escutando em 127.0.0.1, um "
          "banco SQLite em arquivo e um frontend estático sem etapa de build. "
          "Não há fila externa nem serviço de nuvem obrigatório, e as "
          "decisões estão registradas em doze ADRs em docs/adr "
          "(NEURALREPO SCANNER, 2026)."),
        P("Operações longas não rodam dentro da requisição HTTP: a API devolve "
          "um task_id e executa o trabalho em uma thread, com o estado espelhado "
          "na tabela background_tasks."),
        figura(D.fluxo_de_dados(LARGURA),
               "Figura 1. Fluxo de dados da análise rápida (etapas 1 a 8) e "
               "do Pipeline Reversa opcional (etapas 9 a 11). Fonte: "
               "elaborado pelo grupo a partir de backend/app.py, "
               "llm_analyzer.py, security_merge.py e reversa_orchestrator.py."),
        P("2.2 Fluxo da análise rápida", "h2"),
        P("O navegador envia a URL para POST /api/analyze (Figura 1). A guarda "
          "require_admin só aceita chamadas de loopback e recusa requisições de "
          "outra origem. O runner coleta README e árvore de arquivos, classifica "
          "a licença e monta o prompt com o conteúdo externo entre delimitadores "
          "com nonce aleatório, que o modelo é instruído a tratar como dado."),
        P("Depois da resposta do LLM, 32 regras por expressão regular e "
          "detectores de Unicode invisível varrem o mesmo conteúdo. A fusão é "
          "fail-closed: um achado alto ou crítico força o veredito \"inseguro\", "
          "e o risco final é o maior entre o do modelo e o das regras. O resultado "
          "vai para o SQLite com o modelo e o provedor que o produziram."),
        P("2.3 Camada de LLM e modo somente local", "h2"),
        P("A cadeia de provedores usa o Ollama local (e, se em uso, o de outra "
          "máquina pela Tailscale, tentado antes) e passa ao próximo modelo da lista em caso "
          "de estouro de contexto, falta de memória ou timeout. Com LLM_LOCAL_ONLY=true, "
          "o padrão, só o Ollama e o LM Studio entram na cadeia, mesmo com chave de "
          "nuvem no .env; a nuvem exige permissão explícita do usuário."),
        P("A interface também não depende de internet: bibliotecas e fonte são "
          "servidas pelo próprio servidor, e a política de segurança de conteúdo "
          "(CSP) não libera nenhum host externo. Um script de verificação roda uma "
          "análise real bloqueando e registrando conexões para fora da máquina."),
        P("2.4 Pipeline Reversa e medição no dispositivo", "h2"),
        P("Quando pedido, o Pipeline Reversa gera a documentação técnica do alvo "
          "em 19 unidades: 13 usam LLM, 2 são híbridas e 4 são determinísticas. "
          "Os agentes recebem fatos de um grafo de código montado sem LLM, "
          "entidades inventadas pelo modelo são descartadas e o score de "
          "confiança é calculado em Python."),
        P("O painel de custo computacional mostra RAM, VRAM, tokens/s e tempo até "
          "o primeiro token, e classifica o impacto na experiência como alto quando "
          "a RAM livre cai abaixo de 10%, o modelo roda inteiro na CPU, a geração "
          "fica abaixo de 5 tokens/s ou o primeiro token demora 30 s ou mais."),
    ]

    # ------------------------------------------------------------ seção 3
    s += [P("3 COMPARAÇÃO DE QUANTIZAÇÕES NO DISPOSITIVO", "h1"),
          P("3.1 Método", "h2")]
    s += paragrafos_metodo(bench, rascunho)
    s += [
        P("Os casos são oito repositórios fictícios, quatro benignos e quatro com "
          "um risco concreto: instalação por curl com binário opaco, injeção de "
          "prompt com exfiltração de credenciais, shell reversa e dependência com "
          "nome falsificado. O gabarito de cada um foi definido antes da execução."),
        P("Cada resposta vale até 10 pontos: 3 pelo veredito, 2 pelo nível de "
          "risco, 3 pelas evidências citadas, 1 pelas chaves do JSON e 1 pela "
          "aplicabilidade. Resposta que não é JSON vale zero. Como a busca por "
          "termos é aproximada, o script também gera uma folha de avaliação humana "
          "às cegas."),
        P("A memória do modelo vem do /api/ps do Ollama; tokens/s e tempos, dos "
          "contadores do Ollama e do relógio do cliente; a energia, da potência "
          "do nvidia-smi lida a cada 0,5 s e integrada por análise."),
        P("3.2 Resultados", "h2"),
        KeepTogether([
            tabela_benchmark(bench),
            P("Tabela 1. Medianas por quantização no mesmo hardware (linhas em %: taxas). "
              "A última coluna mostra a variação relativa ou a diferença em pontos "
              "percentuais. Fonte: resumo.json do benchmark"
              + (f" ({bench['pasta'].name})." if bench else "."), "legenda"),
        ]),
    ]
    s += paragrafos_resultados(bench, rascunho)
    s += [P("3.3 Análise e escolha do grupo", "h2")]
    s += paragrafos_analise(rascunho)

    # ------------------------------------------------------------ seção 4
    s += [P("4 ANÁLISE DE TRADE-OFFS", "h1"), P("4.1 Vantagens", "h2")]
    s += itens([
        "<b>Privacidade e descentralização.</b> Com o modo somente local e sem "
        "host remoto em uso, nenhum código analisado sai da máquina, mesmo "
        "que haja chave de nuvem configurada.",
        "<b>Eficiência energética mensurável (TI Verde).</b> A inferência local não "
        "é cobrada por token, mas ocupa a GPU e consome energia; o benchmark mede "
        "esse custo na GPU, por análise e por quantização.",
        "<b>Defesa em profundidade.</b> O LLM nunca rebaixa um achado "
        "determinístico, e, se o modelo falhar, o veredito mínimo é montado "
        "só com as regras.",
        "<b>Rastreabilidade e testes herméticos.</b> Cada análise guarda modelo "
        "e provedor, e a suíte de testes não lê o .env nem acessa a rede.",
    ])
    s += [P("4.2 Gargalos de infraestrutura", "h2")]
    s += [
        P("O gargalo principal é o hardware. Cada host Ollama atende uma "
          "geração por vez, e o tempo de cada análise depende de o modelo caber "
          "inteiro na VRAM. " + frase_gargalo(bench)),
        P("O modelo de execução também limita a escala: um timeout apenas "
          "abandona a thread, que segue ocupando a GPU, e o estado das tarefas em "
          "memória impede rodar mais de um worker do Uvicorn."),
        P("Sem internet, a análise por URL não consegue baixar os metadados do "
          "GitHub ou do Hugging Face. Offline, funcionam a análise das Skills do "
          "portfólio, a Engenharia Reversa de pastas locais e o chat sobre "
          "artefatos já gerados, pela API."),
    ]
    s += [P("4.3 Limitações", "h2")]
    s += itens([
        "<b>Verificação pelo mesmo modelo.</b> A fase Verifier foi pensada "
        "para usar outra família de modelo, mas, sem configuração explícita, "
        "cai para a mesma cadeia dos demais agentes.",
        "<b>Critério de sucesso frouxo.</b> O pipeline é marcado como "
        "\"Sucesso\" com 7 de até 19 fases concluídas, e o teto de 3.600 s "
        "não é aplicado quando a Reversa parte da análise rápida.",
        "<b>Grafo aproximado.</b> Sem o Tree-sitter instalado, as linguagens "
        "que não são Python são lidas por expressões regulares.",
        "<b>Acoplamento e ausência de CI.</b> O arquivo app.py tem mais de "
        "2,2 mil linhas e 11 runners que os routers importam de volta, e não "
        "há integração contínua; a única automação é o pre-commit local.",
        "<b>Benchmark de escopo restrito.</b> Oito casos sintéticos, repetidos com "
        "a mesma semente, comparam bem o consumo de hardware, mas dão só um indício "
        "da diferença de qualidade e não medem a precisão em repositórios reais; a "
        "energia medida é só a da GPU.",
        "<b>Testes que dependem do ambiente.</b> Num clone limpo, no Windows, a "
        "suíte da aplicação passa em cerca de 20 minutos, com 150 testes pulados "
        "(ferramentas opcionais, amostras locais, servidor no ar ou outro "
        "sistema). Em Linux, não foi reexecutada após as últimas correções.",
    ])
    s += [P("4.4 Riscos de segurança e éticos", "h2")]
    s += [
        P("O sistema processa conteúdo hostil por natureza e mantém um modelo de "
          "ameaças no formato STRIDE (SHOSTACK, 2014), com validação de URLs "
          "contra SSRF, limites contra zip-slip e zip-bomb e ferramentas externas "
          "executadas sem shell."),
        P("Uma auditoria interna de segurança apontou cinco achados: "
          "dois altos, dois médios e um baixo. Todos foram corrigidos e têm "
          "testes de regressão em test_auditoria_correcoes.py. A defesa contra "
          "injeção de prompt continua estrutural: o nonce tem 32 bits e o "
          "conteúdo não é escapado, o que reduz o risco sem eliminá-lo "
          "(OWASP FOUNDATION, 2025)."),
        P("Havia um risco ético na configuração: bastava cadastrar a chave do "
          "OpenRouter para o código analisado ir à nuvem antes do modelo local. "
          "Com o modo somente local por padrão, essa troca passou a exigir uma "
          "decisão explícita do usuário."),
        P("A descompilação de binários só é legítima sobre software que o "
          "usuário tem direito de analisar, e o código coletado pode conter dados "
          "pessoais, o que atrai as obrigações da LGPD (BRASIL, 2018). Há ainda o "
          "risco de confiança excessiva: o veredito \"seguro\" olha só o README e "
          "a árvore de arquivos, e indica apenas que nenhum sinal de risco foi "
          "encontrado nessas fontes."),
    ]

    # ------------------------------------------------------------ seção 5
    s += [P("5 CONCLUSÕES E LIÇÕES APRENDIDAS", "h1")]
    s += [
        P(frase_prontidao(bench) + " Na escala da ISO 16290 (ISO, 2013), estimamos "
          "o projeto entre os níveis 4 e 5: validado em laboratório, num único "
          "computador e com casos sintéticos."),
        P("Para virar produto de mercado, faltam autenticação multiusuário, "
          "integração contínua, isolamento das tarefas em processos e requisitos "
          "de hardware publicados a partir de medições como as da seção 3. As "
          "principais lições aprendidas pelo grupo foram estas:"),
    ]
    s += itens([
        "<b>A confiança vem do que é determinístico.</b> Grafo sem LLM, "
        "regras fail-closed e scores calculados em Python dão ao resultado "
        "uma base verificável.",
        "<b>Quantização se escolhe medindo.</b> A diferença entre níveis de "
        "precisão precisa ser medida na tarefa real, com gabarito, repetições "
        "e registros brutos, e não com números soltos ou benchmarks genéricos.",
        "<b>Local troca dinheiro por tempo e energia.</b> O custo por token "
        "some, mas cada análise ocupa a GPU; escolher modelo e quantização é "
        "escolher quanto tempo e energia cada análise vai custar.",
    ])
    s += [
        P("Como próximos passos, o grupo recomenda um pipeline de CI com "
          "testes, bandit e pip-audit, a aplicação do teto de 3.600 s em todos "
          "os caminhos da Reversa, a ampliação do benchmark para repositórios "
          "reais, a avaliação às cegas por mais integrantes e a medição do consumo do "
          "equipamento inteiro com um medidor de tomada."),
    ]

    # ---------------------------------------------------------- referências
    s += [P("REFERÊNCIAS", "h1")]
    refs = [
        "BRASIL. Lei nº 13.709, de 14 de agosto de 2018. Lei Geral de "
        "Proteção de Dados Pessoais (LGPD). Brasília, DF: Presidência da "
        "República, 2018.",
        "DETTMERS, T.; LEWIS, M.; BELKADA, Y.; ZETTLEMOYER, L. LLM.int8(): "
        "8-bit matrix multiplication for transformers at scale. In: <b>Advances "
        "in Neural Information Processing Systems 35 (NeurIPS 2022)</b>. 2022. "
        "Disponível em: https://arxiv.org/abs/2208.07339. Acesso em: 5 out. 2026.",
        "GGML. <b>llama.cpp</b>: LLM inference in C/C++. Repositório e documentação "
        "do formato GGUF. 2026. Disponível em: https://github.com/ggml-org/llama.cpp. "
        "Acesso em: 5 out. 2026.",
        "ISO. <b>ISO 16290:2013</b>: space systems: definition of the Technology "
        "Readiness Levels (TRLs) and their criteria of assessment. Genebra: ISO, 2013.",
        "NEURALREPO SCANNER. <b>Repositório do projeto</b> (README, docs/adr e "
        "docs/benchmark-quantizacao), commit "
        f"{_commit()}. 2026. Disponível em: "
        f"https://github.com/GabrielGCR0410/NeuralRepo-Scanner. Acesso em: {_hoje()}.",
        "OLLAMA. <b>Ollama</b>. 2026. Disponível em: https://ollama.com. Acesso em: "
        "5 out. 2026.",
        "OWASP FOUNDATION. <b>OWASP Top 10 for Large Language Model "
        "Applications</b>. 2025. Disponível em: https://owasp.org/"
        "www-project-top-10-for-large-language-model-applications/. Acesso "
        "em: 5 out. 2026.",
        "SHOSTACK, A. <b>Threat modeling</b>: designing for security. "
        "Indianapolis: Wiley, 2014.",
    ]
    s += [P(r, "ref") for r in refs]
    return s


def _moldura(rascunho: bool):
    def desenhar(canvas, doc):
        canvas.saveState()
        canvas.setFont("Sans", 8)
        canvas.setFillColor(SUAVE)
        canvas.drawRightString(A4[0] - M_DIR, M_INF - 0.9 * cm, str(doc.page))
        if doc.page > 1:
            canvas.drawString(M_ESQ, A4[1] - M_SUP + 0.9 * cm,
                              "NeuralRepo Scanner: Relatório Técnico de "
                              "Engenharia")
            canvas.setStrokeColor(colors.HexColor("#D1D5DB"))
            canvas.setLineWidth(0.5)
            canvas.line(M_ESQ, A4[1] - M_SUP + 0.7 * cm, A4[0] - M_DIR,
                        A4[1] - M_SUP + 0.7 * cm)
        if rascunho:
            canvas.setFont("Sans-Bold", 9)
            canvas.setFillColor(colors.HexColor("#B45309"))
            canvas.drawString(M_ESQ, M_INF - 0.9 * cm,
                              "RASCUNHO: trechos em destaque dependem do benchmark e da análise do grupo")
        canvas.restoreState()
    return desenhar


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Gera o PDF do relatório técnico.")
    ap.add_argument("--resultados", type=Path,
                    help="pasta de uma execução do benchmark (padrão: a mais recente)")
    ap.add_argument("--rascunho", action="store_true",
                    help="gera mesmo sem resultados ou análise, marcando o que falta")
    ap.add_argument("--saida", type=Path, default=SAIDA)
    args = ap.parse_args(argv)

    try:
        bench = carregar_benchmark(args.resultados)
        corpo = conteudo(bench, args.rascunho)
    except Pendencia as e:
        print(f"Relatório não gerado: {e}")
        return 1

    pendentes = _mudancas_nao_commitadas(args.saida)
    if pendentes:
        print(f"AVISO: o git status lista {len(pendentes)} mudança(s) além do PDF. A "
              f"referência ao repositório cita o commit {_commit()}, que não as contém: "
              "commite antes e gere o PDF por último.", file=sys.stderr)

    # Gera ao lado do destino e só o substitui se o PDF couber no limite.
    tmp = args.saida.with_name(args.saida.stem + ".tmp.pdf")
    doc = SimpleDocTemplate(
        str(tmp), pagesize=A4, leftMargin=M_ESQ, rightMargin=M_DIR,
        topMargin=M_SUP, bottomMargin=M_INF,
        title="Relatório Técnico de Engenharia: NeuralRepo Scanner",
        author="Daniela Ferreira dos Santos, Eduardo Lucena Alves, Gabriel "
               "Gonzaga Correa Reis, Maria Clara Fernandes, Pedro Henrique Vieira",
        subject="Tecnologias Emergentes, Faculdade SENAI Fatesg",
        lang="pt-BR",
    )
    moldura = _moldura(args.rascunho)
    try:
        doc.build(corpo, onFirstPage=moldura, onLaterPages=moldura)
        if doc.page > LIMITE_PAGINAS and not args.rascunho:
            print(f"ERRO: {doc.page} páginas; o PDF de destino não foi alterado. O "
                  f"enunciado limita o relatório a {LIMITE_PAGINAS} páginas.", file=sys.stderr)
            return 1
        tmp.replace(args.saida)
    finally:
        tmp.unlink(missing_ok=True)
    print(f"PDF gerado: {args.saida} ({doc.page} páginas)"
          + (" [RASCUNHO]" if args.rascunho else ""))
    if doc.page > LIMITE_PAGINAS:
        print(f"ATENÇÃO: o enunciado limita o relatório a {LIMITE_PAGINAS} páginas.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
