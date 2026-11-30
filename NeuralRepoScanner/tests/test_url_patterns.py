"""Testes TDD para Sprint 18 — URL Patterns Configuráveis."""
from __future__ import annotations

import pytest

from backend.url_patterns import (
    DEFAULT_PATTERNS,
    detect_pattern,
    detect_provider,
    enrich_fontes,
    link_para,
)


# ---------------------------------------------------------------------
# detect_provider / detect_pattern
# ---------------------------------------------------------------------

@pytest.mark.parametrize("url,expected_provider", [
    ("https://github.com/owner/repo", "github"),
    ("https://www.github.com/x/y", "github"),
    ("https://gitlab.com/x/y", "gitlab"),
    ("https://bitbucket.org/a/b", "bitbucket"),
    ("https://huggingface.co/owner/model", "huggingface"),
    ("https://git.sr.ht/~user/proj", "sourcehut"),
    ("https://codeberg.org/x/y", "codeberg"),
    ("https://gitee.com/x/y", "gitee"),
    ("https://example.com/unknown", None),
    ("", None),
])
def test_detect_provider(url, expected_provider):
    assert detect_provider(url) == expected_provider


def test_detect_pattern_para_provider_conhecido():
    assert detect_pattern("https://github.com/x/y") == DEFAULT_PATTERNS["github"]
    assert detect_pattern("https://bitbucket.org/a/b") == DEFAULT_PATTERNS["bitbucket"]


def test_detect_pattern_retorna_none_para_dominio_desconhecido():
    assert detect_pattern("https://random.example.com/x/y") is None


# ---------------------------------------------------------------------
# link_para
# ---------------------------------------------------------------------

def test_link_para_github_padrao():
    link = link_para("https://github.com/owner/repo", "src/auth.py", 42)
    assert link == "https://github.com/owner/repo/blob/main/src/auth.py#L42"


def test_link_para_gitlab_inclui_dash():
    link = link_para("https://gitlab.com/x/y", "app.py", 7)
    assert link == "https://gitlab.com/x/y/-/blob/main/app.py#L7"


def test_link_para_bitbucket_usa_lines_hifen():
    link = link_para("https://bitbucket.org/a/b", "lib/main.go", 100)
    assert "/src/main/lib/main.go#lines-100" in link


def test_link_para_huggingface():
    link = link_para("https://huggingface.co/owner/model", "config.json", 1)
    assert link == "https://huggingface.co/owner/model/blob/main/config.json#L1"


def test_link_para_remove_suffixo_git():
    link = link_para("https://github.com/owner/repo.git", "README.md", 1)
    assert ".git/blob" not in link
    assert link.startswith("https://github.com/owner/repo/blob/")


def test_link_para_remove_subpath_tree():
    """URL com /tree/main não deve aparecer duplicado no link."""
    link = link_para("https://github.com/owner/repo/tree/main", "src/x.py", 5)
    assert link == "https://github.com/owner/repo/blob/main/src/x.py#L5"


def test_link_para_branch_customizada():
    link = link_para("https://github.com/owner/repo", "src/x.py", 1, branch="develop")
    assert "/blob/develop/" in link


def test_link_para_dominio_desconhecido_retorna_vazio():
    """Sem provedor conhecido e sem pattern explícito, devolve string vazia."""
    assert link_para("https://random.org/x/y", "x.py", 1) == ""


def test_link_para_aceita_pattern_explicito():
    """Pattern explícito sobrescreve o detectado e funciona para domínios desconhecidos."""
    pattern = "{url}/view/{path}?line={line}"
    link = link_para("https://internal-corp.example/repo", "x.py", 42, pattern=pattern)
    assert link == "https://internal-corp.example/repo/view/x.py?line=42"


def test_link_para_arquivo_vazio_retorna_vazio():
    assert link_para("https://github.com/x/y", "", 1) == ""


def test_link_para_linha_zero_ou_negativa_vira_1():
    link = link_para("https://github.com/x/y", "a.py", 0)
    assert link.endswith("#L1")
    link2 = link_para("https://github.com/x/y", "a.py", -5)
    assert link2.endswith("#L1")


def test_link_para_normaliza_path_com_backslash():
    """Path com `\\` (Windows) deve virar `/` no link."""
    link = link_para("https://github.com/x/y", r"src\auth.py", 10)
    assert "/src/auth.py#L10" in link


# ---------------------------------------------------------------------
# enrich_fontes
# ---------------------------------------------------------------------

def test_enrich_fontes_anexa_link_em_cada_item():
    fontes = [
        {"arquivo": "auth.py", "linha": 10, "nome": "UserAuth", "tipo": "class"},
        {"arquivo": "main.py", "linha": 1, "nome": "main", "tipo": "function"},
    ]
    out = enrich_fontes("https://github.com/owner/repo", fontes)
    assert all("link" in f for f in out)
    assert out[0]["link"] == "https://github.com/owner/repo/blob/main/auth.py#L10"
    assert out[1]["link"] == "https://github.com/owner/repo/blob/main/main.py#L1"


def test_enrich_fontes_sem_arquivo_recebe_link_vazio():
    fontes = [{"arquivo": "", "linha": 5, "nome": "?"}]
    out = enrich_fontes("https://github.com/x/y", fontes)
    assert out[0]["link"] == ""


def test_enrich_fontes_preserva_campos_originais():
    """O dict original NÃO deve ser mutado."""
    fontes = [{"arquivo": "x.py", "linha": 1, "extra": "foo"}]
    out = enrich_fontes("https://github.com/x/y", fontes)
    assert out[0]["extra"] == "foo"
    assert "link" not in fontes[0]  # original intacto


def test_enrich_fontes_dominio_desconhecido_links_vazios():
    fontes = [{"arquivo": "x.py", "linha": 1}]
    out = enrich_fontes("https://random.com/x/y", fontes)
    assert out[0]["link"] == ""


def test_enrich_fontes_lista_vazia():
    assert enrich_fontes("https://github.com/x/y", []) == []
    assert enrich_fontes("https://github.com/x/y", None) == []
