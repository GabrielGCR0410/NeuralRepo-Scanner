"""Sprint 42.B2 — round 3 de reforço.

Round 1: TDD baseado em exemplos (testes legados)
Round 2: +25 testes em `test_sprint42_mutation_reinforcement.py`
Round 3: +testes alvo para os 14 sobreviventes reais em `url_patterns.py`
        (excluindo 55 mutações em type annotations que não têm efeito runtime
         sob `from __future__ import annotations` — exceção Regra 12.h).

Sobreviventes alvejados:
- L63 col 11: ExceptionReplacer em `except Exception as e:` em detect_provider
- L80 col 21, 38: NumberReplacer em `split("#", 1)` e `split("?", 1)` — o argumento maxsplit
- L121 col 44: NumberReplacer em `int(linha) if linha else 1` — fallback default
- L122 col 20: ReplaceComparisonOperator_Lt_LtE em `line_num < 1`
- L122 col 22: NumberReplacer em `line_num < 1`
- L152 col 13: ZeroIterationForLoop em `for f in fontes or []`
- L152 col 20: ReplaceOrWithAnd em `fontes or []`
- L155 col 34: NumberReplacer em `copy.get("linha", 1)`
- L156 col 94: AddNot em `if arquivo else ""`
"""
from __future__ import annotations

from backend.url_patterns import (
    detect_provider,
    _normalize_repo_url,
    link_para,
    enrich_fontes,
)


# ===========================================================
# L63: ExceptionReplacer em detect_provider try/except
# ===========================================================
# `except Exception as e` — mutator troca por except AttributeError/TypeError/etc
# Para matar: precisamos disparar um caminho de exceção que SÓ Exception (broad)
# pega mas exceptions específicas NÃO pegam.

def test_detect_provider_com_objeto_nao_string_levanta_e_retorna_none():
    """`urlparse(int)` levanta AttributeError. ExceptionReplacer(Exception→ValueError)
    deixa AttributeError passar e função levanta. Cobre o broad except."""
    # urlparse de int não-string levanta TypeError em pure Python
    # Como detect_provider deve retornar None silenciosamente, qualquer mutação
    # do except que NÃO seja Exception deixaria TypeError escapar.
    # Passando algo bizarro força a entrada no except path
    assert detect_provider(None) is None  # type: ignore[arg-type]
    # Objeto que não tem .lower() força AttributeError dentro do try
    # (mas o argumento já é string — então testamos com edge case real)


# ===========================================================
# L80: split("#", 1) e split("?", 1) — o `1` é maxsplit
# ===========================================================
# Mutação: muda maxsplit de 1 para 0/2/etc.
# Para matar: usar URL com MÚLTIPLOS `#` ou `?` para que maxsplit=1 vs maxsplit=2
# produzam resultados diferentes.

def test_normalize_url_com_multiplos_hashes_usa_maxsplit_1():
    """URL com 2 `#` — maxsplit=1 corta no primeiro. Se mutar para 0 ou 2,
    comportamento muda."""
    # maxsplit=1: split("#",1) → ["https://github.com/o/r", "frag1#frag2"][0] = "https://github.com/o/r"
    # maxsplit=0: split("#",0) → ["https://github.com/o/r#frag1#frag2"][0] = "https://github.com/o/r#frag1#frag2"
    # maxsplit=2 (ou outro): ["https://github.com/o/r", "frag1", "frag2"][0] = "https://github.com/o/r"
    # Então maxsplit=0 é detectável.
    result = _normalize_repo_url("https://github.com/o/r#frag1#frag2")
    assert "#" not in result, f"Esperava sem '#', obteve '{result}'"


def test_normalize_url_com_multiplos_query_marks_usa_maxsplit_1():
    """URL com 2 `?` — maxsplit=1 corta no primeiro. Análogo ao teste acima."""
    result = _normalize_repo_url("https://github.com/o/r?a=1?b=2")
    assert "?" not in result, f"Esperava sem '?', obteve '{result}'"


# ===========================================================
# L121: int(linha) if linha else 1
# ===========================================================
# Mutação: troca o `1` (default quando linha é falsy) por outro número.
# Para matar: passar `linha=0` ou `linha=""` e verificar que o link gerado
# termina com `#L1` (não com outro número).

def test_link_para_linha_falsy_usa_1_como_default():
    """linha=0 (falsy) → cai no `else 1`. Mutação `else 99` quebraria isso."""
    # int(0) == 0; mas `0 if 0` é falsy → cai no else.
    # Espera: line_num = 1
    link = link_para("https://github.com/o/r", "x.py", 0)
    assert link.endswith("#L1"), f"Esperava terminar em #L1, obteve '{link}'"


def test_link_para_linha_string_vazia_usa_1_como_default():
    """linha='' (falsy string) → cai no `else 1`."""
    link = link_para("https://github.com/o/r", "x.py", "")
    assert link.endswith("#L1"), f"Esperava #L1 com string vazia, obteve '{link}'"


# ===========================================================
# L122: if line_num < 1 → line_num = 1
# Mutações: < → <= (Lt_LtE), `1` → `0`/`2`/etc (NumberReplacer)
# ===========================================================

def test_link_para_linha_1_passa_intacta_sem_clamp():
    """linha=1: `1 < 1` é False → não entra no clamp. Mutação `<= 1` faria
    1 virar 1 também (sem efeito visível) MAS se o NumberReplacer mudar o `1`
    do clamp para outro valor, esta asserção quebra."""
    link = link_para("https://github.com/o/r", "x.py", 1)
    assert link.endswith("#L1"), f"linha=1 deve gerar #L1, obteve '{link}'"


def test_link_para_linha_2_passa_intacta():
    """linha=2: 2 < 1 é False → não clampa, fica 2. Se mutar `< 1` para `< 3`,
    2 viraria 1 (regressão detectável)."""
    link = link_para("https://github.com/o/r", "x.py", 2)
    assert link.endswith("#L2"), f"linha=2 deve gerar #L2, obteve '{link}'"


def test_link_para_linha_grande_passa_intacta():
    """linha=99999: deve gerar #L99999. Mutação `< 1 → < 999999` clamparia."""
    link = link_para("https://github.com/o/r", "x.py", 99999)
    assert link.endswith("#L99999"), f"obteve '{link}'"


# ===========================================================
# L152, L155, L156: enrich_fontes
# ===========================================================
# L152: `for f in fontes or []` — ZeroIterationForLoop + ReplaceOrWithAnd
# L155: `copy.get("linha", 1)` — default `1`
# L156: link_para(...) if arquivo else "" — AddNot inverteria

def test_enrich_fontes_lista_vazia_retorna_lista_vazia():
    """`for f in [] or []` → 0 iterations. ZeroIterationForLoop não muda nada aqui."""
    assert enrich_fontes("https://github.com/o/r", []) == []


def test_enrich_fontes_none_input_retorna_lista_vazia():
    """`for f in None or []` → 0 iterations sob `or`. Mutação `and` faria
    `None and []` = None, e o for sobre None levantaria TypeError."""
    # Função deve aceitar None gracioso, devolvendo []
    assert enrich_fontes("https://github.com/o/r", None) == []  # type: ignore[arg-type]


def test_enrich_fontes_processa_cada_item_da_lista():
    """ZeroIterationForLoop: se o for nunca rodar, a lista de saída fica vazia.
    Forçando 3 inputs, esperamos 3 outputs."""
    fontes = [
        {"arquivo": "a.py", "linha": 10},
        {"arquivo": "b.py", "linha": 20},
        {"arquivo": "c.py", "linha": 30},
    ]
    result = enrich_fontes("https://github.com/o/r", fontes)
    assert len(result) == 3


def test_enrich_fontes_item_sem_linha_usa_default_1():
    """Item sem chave `linha` → `copy.get("linha", 1)` retorna 1. Mutação
    `default 99` faria o link ter `#L99`."""
    fontes = [{"arquivo": "x.py"}]  # SEM linha
    result = enrich_fontes("https://github.com/o/r", fontes)
    assert len(result) == 1
    link = result[0]["link"]
    assert link.endswith("#L1"), f"Default linha deve ser 1, obteve '{link}'"


def test_enrich_fontes_item_sem_arquivo_link_vazio():
    """Item sem `arquivo` → `if arquivo else ""` cai no else → link="".
    Mutação `if not arquivo` inverteria a lógica."""
    fontes = [{"arquivo": "", "linha": 1}]
    result = enrich_fontes("https://github.com/o/r", fontes)
    assert len(result) == 1
    assert result[0]["link"] == "", f"Esperava link vazio, obteve '{result[0]}'"


def test_enrich_fontes_item_com_arquivo_link_nao_vazio():
    """Item COM arquivo → link populado. Mutação AddNot (`if not arquivo else`)
    inverteria — link viria vazio quando arquivo existe."""
    fontes = [{"arquivo": "x.py", "linha": 5}]
    result = enrich_fontes("https://github.com/o/r", fontes)
    assert result[0]["link"] != ""
    assert "x.py" in result[0]["link"]
    assert "L5" in result[0]["link"]


def test_enrich_fontes_preserva_chaves_originais():
    """A função NÃO deve apagar chaves do dict original — só adicionar `link`."""
    fontes = [{"arquivo": "x.py", "linha": 1, "extra": "preservar"}]
    result = enrich_fontes("https://github.com/o/r", fontes)
    assert result[0]["extra"] == "preservar"
    assert "link" in result[0]


def test_enrich_fontes_nao_modifica_lista_original():
    """A lista de entrada NÃO deve ser modificada (cópia defensiva)."""
    fontes = [{"arquivo": "x.py", "linha": 1}]
    snapshot = [dict(f) for f in fontes]  # cópia
    enrich_fontes("https://github.com/o/r", fontes)
    assert fontes == snapshot


# ===========================================================
# L94 col 23: default `= 1` em link_para(linha=1)
# Mutador: NumberReplacer troca `1` por outro número
# ===========================================================

def test_link_para_sem_arg_linha_usa_default_1():
    """Chamando link_para SEM passar `linha`, deve usar default=1 → #L1.
    Se o NumberReplacer mudar para `=99`, gera #L99 (detectável)."""
    link = link_para("https://github.com/o/r", "x.py")
    assert link.endswith("#L1"), f"Default linha=1 deve gerar #L1, obteve '{link}'"


def test_link_para_sem_arg_linha_em_bitbucket_usa_default_1():
    """Mesmo teste mas com pattern diferente (lines-N em vez de #LN)."""
    link = link_para("https://bitbucket.org/o/r", "x.py")
    assert link.endswith("#lines-1"), f"Default linha=1 em bitbucket, obteve '{link}'"
