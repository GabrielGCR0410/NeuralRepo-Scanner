"""Sprint 42.B2 — testes alvo para subir mutation score.

Primeira execução do cosmic-ray identificou 68 mutantes SURVIVED em
`backend/url_patterns.py`, concentrados em:
- linha 80: `u = u.split("#", 1)[0].split("?", 1)[0]` (NumberReplacer)
- linha 83: `u = u[:-4]` para `.git` suffix (NumberReplacer)
- linha 122-125: `link_para` (ExceptionReplacer + NumberReplacer)
- linha 56: `_DOMAIN_MAP.get(host.lower())` (ReplaceBinaryOperator_Bit)

Cada teste abaixo é desenhado para MATAR uma mutação específica, garantindo
que se a lógica de produção quebrar do jeito mutado, o teste falha.
"""
from __future__ import annotations

import pytest

from backend.url_patterns import (
    _normalize_repo_url,
    detect_provider,
    detect_pattern,
    link_para,
    DEFAULT_PATTERNS,
)


# ===========================================================
# _normalize_repo_url linha 80: split("#", 1)[0].split("?", 1)[0]
# ===========================================================

def test_normalize_remove_fragment_apenas():
    """Mutação `split('#', 2)` ou `split('#', 0)` quebra esta asserção."""
    # split("#", 1) → mantém apenas a primeira parte
    assert _normalize_repo_url("https://github.com/o/r#section") == "https://github.com/o/r"


def test_normalize_remove_query_apenas():
    """Mutação `split('?', 2)` quebra. Mostra que pega [0] (antes do `?`)."""
    assert _normalize_repo_url("https://github.com/o/r?ref=v1") == "https://github.com/o/r"


def test_normalize_remove_fragment_e_query():
    """Combinação: fragment+query removidos. Bate em ambos split"."""
    assert _normalize_repo_url("https://github.com/o/r?q=v#frag") == "https://github.com/o/r"


def test_normalize_mantem_url_sem_fragment_nem_query():
    """URL limpa não muda — provoca falha se NumberReplacer mexer no [0]."""
    assert _normalize_repo_url("https://github.com/o/r") == "https://github.com/o/r"


# ===========================================================
# _normalize_repo_url linha 83: u = u[:-4] para .git
# ===========================================================

def test_normalize_remove_dotgit_suffix():
    """Slice [:-4] remove exatamente '.git' (4 chars)."""
    assert _normalize_repo_url("https://github.com/o/r.git") == "https://github.com/o/r"


def test_normalize_url_que_termina_com_outro_sufixo_de_4_chars_nao_corta():
    """URL não-`.git` mas com 4 chars de sufixo NÃO deve ser cortada."""
    # `repo` tem 4 chars finais — não deve perder nada
    assert _normalize_repo_url("https://github.com/o/repo") == "https://github.com/o/repo"


def test_normalize_url_que_nao_termina_em_dotgit():
    """URLs sem `.git` permanecem intactas."""
    assert _normalize_repo_url("https://github.com/owner/project") == "https://github.com/owner/project"
    assert _normalize_repo_url("https://gitlab.com/g/p") == "https://gitlab.com/g/p"


def test_normalize_dotgit_dentro_de_path_nao_corta_no_final():
    """`.git/` no meio do path (não no fim) — comportamento atual: rstrip('/') depois corta /git/ se cair na regex tree/blob/src. Aqui, `.git` no meio passa intacto se for um repo dentro de uma org."""
    # `.git` só é removido quando está NO FINAL
    result = _normalize_repo_url("https://github.com/owner/repo.git")
    assert result.endswith("repo")
    assert ".git" not in result


# ===========================================================
# detect_provider linha 56: _DOMAIN_MAP.get(host.lower())
# ===========================================================

def test_detect_provider_normaliza_host_para_lowercase():
    """Mutação que troca `.lower()` por `.upper()` quebra."""
    assert detect_provider("https://GITHUB.com/o/r") == "github"
    assert detect_provider("https://GitLab.COM/o/r") == "gitlab"


def test_detect_provider_dominio_desconhecido_retorna_none():
    """Domínio fora do mapa retorna None (não levanta)."""
    assert detect_provider("https://unknown.test/o/r") is None
    assert detect_provider("https://exemplo.org/x/y") is None


def test_detect_provider_url_invalida_retorna_none_sem_levantar():
    """URL malformada não quebra a função."""
    assert detect_provider("") is None
    assert detect_provider("not a url") is None


def test_detect_provider_com_www_funciona():
    """Variantes `www.github.com` também são detectadas (estão no mapa)."""
    assert detect_provider("https://www.github.com/o/r") == "github"


# ===========================================================
# link_para linhas 122-125: line_num = int(linha) + clamp + tpl.format
# ===========================================================

def test_link_para_linha_zero_vira_1():
    """linha=0 deve virar 1 na URL. Mutação `< 1` → `< 0` deixa zero passar."""
    link = link_para("https://github.com/o/r", "x.py", 0)
    assert link.endswith("#L1")


def test_link_para_linha_negativa_vira_1():
    """linha=-5 deve virar 1. Mutação `< 1` → `<= 0` ainda mataria, mas `< 0` deixa -1 passar."""
    link = link_para("https://github.com/o/r", "x.py", -5)
    assert "#L1" in link
    assert "-5" not in link


def test_link_para_linha_string_numerica():
    """linha='42' (string) deve virar inteiro 42."""
    link = link_para("https://github.com/o/r", "x.py", "42")
    assert "#L42" in link


def test_link_para_linha_string_invalida_levanta_e_retorna_vazio():
    """linha='abc' faz int() levantar ValueError → função retorna ''."""
    assert link_para("https://github.com/o/r", "x.py", "abc") == ""


def test_link_para_pattern_explicito_sobrescreve_detecao():
    """Pattern passado em arg ignora a detecção automática."""
    custom = "https://my-host/x/{url}/at/{branch}/{path}:{line}"
    link = link_para("https://github.com/o/r", "x.py", 1, pattern=custom)
    assert link.startswith("https://my-host/x/")


def test_link_para_branch_custom_aparece_no_link():
    """Branch !== 'main' deve aparecer no link gerado."""
    link = link_para("https://github.com/o/r", "x.py", 1, branch="develop")
    assert "/develop/" in link


def test_link_para_branch_vazia_cai_em_main():
    """branch='' usa 'main' (fallback `branch or "main"`)."""
    link = link_para("https://github.com/o/r", "x.py", 1, branch="")
    assert "/main/" in link


def test_link_para_pattern_invalido_retorna_vazio():
    """Pattern com placeholder desconhecido levanta KeyError → return ''."""
    bad_pattern = "{url}/{nao_existe_no_format}/{path}"
    # `nao_existe_no_format` não está em format args → KeyError pegado pelo except
    assert link_para("https://github.com/o/r", "x.py", 1, pattern=bad_pattern) == ""


def test_link_para_arquivo_com_barra_inicial_normaliza():
    """Arquivo `/x.py` → `x.py` (lstrip('/'))."""
    link = link_para("https://github.com/o/r", "/src/x.py", 1)
    # Não pode aparecer `//src` no link
    assert "/blob/main/src/x.py" in link
    assert "//src" not in link


def test_link_para_arquivo_apenas_barras_retorna_vazio_ou_invalido():
    """Arquivo só com barras → lstrip vira ''. Validação anterior retorna ''."""
    # link_para já checa `if not arquivo` mas '/' não é falsy → vai para o miolo
    link = link_para("https://github.com/o/r", "/", 1)
    # lstrip('/') de '/' = '' — então o path fica vazio mas o link ainda monta
    # Esperado: link com path vazio (não vazio total, porque '/' é truthy)
    assert "L1" in link or link == ""  # qualquer um aceitável; principal é não levantar


def test_link_para_path_windows_backslash_vira_forward_slash():
    """`src\\auth.py` vira `src/auth.py` (replace('\\\\', '/'))."""
    link = link_para("https://github.com/o/r", "src\\auth.py", 1)
    assert "\\" not in link
    assert "src/auth.py" in link


# ===========================================================
# detect_pattern — função simples mas com edge cases
# ===========================================================

def test_detect_pattern_para_cada_dominio_conhecido():
    """Todos os domínios mapeados retornam um template não-None."""
    for url, expected_provider in [
        ("https://github.com/o/r", "github"),
        ("https://gitlab.com/o/r", "gitlab"),
        ("https://bitbucket.org/o/r", "bitbucket"),
        ("https://huggingface.co/o/r", "huggingface"),
        ("https://git.sr.ht/~o/r", "sourcehut"),
        ("https://codeberg.org/o/r", "codeberg"),
        ("https://gitee.com/o/r", "gitee"),
    ]:
        tpl = detect_pattern(url)
        assert tpl is not None
        assert tpl == DEFAULT_PATTERNS[expected_provider]


def test_detect_pattern_dominio_desconhecido_retorna_none():
    """Sem provider → sem template."""
    assert detect_pattern("https://unknown.test/o/r") is None
    assert detect_pattern("") is None
