# SPDX-License-Identifier: Apache-2.0
"""SEC-CORE-01 — homoglifos Armênio e Cherokee disparam UNICODE_HOMOGLYPH.

Antes do fix, ``_scripts_de_palavras_ascii_like`` só tratava Cirílico e Grego
como confusáveis com ASCII. Estes testes provam que tokens misturando ASCII com
caractere Armênio (bloco U+0530..U+058F) ou Cherokee (bloco U+13A0..U+13FF)
AGORA disparam a regra, sem introduzir falso-positivo em ASCII puro nem em
acentuação latina normal (ex.: "função").

API pública exercitada: :func:`security_rules.detect_unicode_anomalies` (e o
orquestrador :func:`security_rules.scan_content`). Tudo puro/air-gapped: sem
rede, sem LLM. Os caracteres não-latinos são montados por ``chr(codepoint)``
para manter o fonte ASCII-safe (evita problemas de encoding do console).
"""
from __future__ import annotations

from backend import security_rules as sr


# Codepoints confusáveis dentro dos blocos recém-suportados.
_ARMENIO_OH = chr(0x0585)      # ARMENIAN SMALL LETTER OH (parece 'o'/'q')
_CHEROKEE_A = chr(0x13A0)      # CHEROKEE LETTER A
# Limites dos blocos — provam que as bordas dos ranges estão cobertas.
_ARMENIO_INICIO = chr(0x0531)  # ARMENIAN CAPITAL LETTER AYB (borda inferior)
_CHEROKEE_FIM = chr(0x13F5)    # CHEROKEE LETTER MV (perto da borda superior)


def _tem_homoglifo(texto: str) -> bool:
    """True se ``detect_unicode_anomalies`` emitir UNICODE_HOMOGLYPH."""
    findings = sr.detect_unicode_anomalies(texto)
    return any(f["id"] == "UNICODE_HOMOGLYPH" for f in findings)


# ---------------------------------------------------------------------------
# POSITIVOS — ASCII colado a script confusável no MESMO token dispara.
# ---------------------------------------------------------------------------

def test_homoglifo_armenio_positivo():
    """Token ASCII + letra Armênia grudada dispara UNICODE_HOMOGLYPH."""
    # 'passw' + Armênio + 'rd' — mistura ASCII + não-latino no mesmo token.
    texto = "passw" + _ARMENIO_OH + "rd = obter_segredo()"
    assert _tem_homoglifo(texto)


def test_homoglifo_armenio_borda_inferior_positivo():
    """Borda inferior do bloco Armênio (U+0531) também dispara."""
    texto = "adm" + _ARMENIO_INICIO + "n_token"
    assert _tem_homoglifo(texto)


def test_homoglifo_cherokee_positivo():
    """Token ASCII + letra Cherokee grudada dispara UNICODE_HOMOGLYPH."""
    texto = "p" + _CHEROKEE_A + "ssword = 1"
    assert _tem_homoglifo(texto)


def test_homoglifo_cherokee_borda_superior_positivo():
    """Letra Cherokee perto da borda superior do bloco também dispara."""
    texto = "v" + _CHEROKEE_FIM + "lor_admin"
    assert _tem_homoglifo(texto)


def test_homoglifo_armenio_via_scan_content():
    """O orquestrador público scan_content também propaga o achado."""
    texto = "us" + _ARMENIO_OH + "er = login()"
    resultado = sr.scan_content(texto)
    assert any(f["id"] == "UNICODE_HOMOGLYPH" for f in resultado["findings"])


# ---------------------------------------------------------------------------
# NEGATIVOS — sem mistura suspeita não pode disparar (anti falso-positivo).
# ---------------------------------------------------------------------------

def test_ascii_puro_nao_dispara():
    """Código ASCII puro não gera homoglifo."""
    findings = sr.detect_unicode_anomalies("def soma(a, b):\n    return a + b\n")
    assert not any(f["id"] == "UNICODE_HOMOGLYPH" for f in findings)


def test_acento_latino_normal_nao_dispara():
    """Acentuação latina normal (Latin-1/Latin Extended) NÃO é confusável.

    'função' usa 'ç' (U+00E7) e 'ã' (U+00E3); ambos estão FORA dos ranges
    confusáveis, então a regra não pode disparar (evita falso-positivo em
    PT-BR legítimo).
    """
    texto = "def calcular_função(salário, índice):\n    return salário * índice\n"
    assert not _tem_homoglifo(texto)


def test_i18n_armenio_puro_nao_dispara():
    """Token inteiramente Armênio (i18n legítimo) não dispara: falta ASCII."""
    texto = _ARMENIO_INICIO + _ARMENIO_OH + " " + _CHEROKEE_A + _CHEROKEE_FIM
    assert not _tem_homoglifo(texto)
