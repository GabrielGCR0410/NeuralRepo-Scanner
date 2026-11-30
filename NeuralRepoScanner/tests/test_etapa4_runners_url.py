"""Etapa 4 (runners) — links de rastreabilidade (`backend/url_patterns.py`).

Achado vcs-sources#14: `_normalize_repo_url` removia o PRIMEIRO trecho
`/(tree|blob|src)/<x>` do caminho — mesmo quando era o dono ou o nome do repositório
(`github.com/owner/src`, `github.com/src/repo`, `bitbucket.org/src/proj`) — e não
tratava o separador `/-/` do GitLab (`gitlab.com/g/p/-/tree/main` virava
`.../g/p/-/-/blob/...`). Agora só o que vem DEPOIS da raiz do repositório sai.
"""
from __future__ import annotations

import pytest

from backend.url_patterns import _normalize_repo_url, link_para


@pytest.mark.parametrize("url, esperado", [
    ("https://gitlab.com/g/p/-/tree/main", "https://gitlab.com/g/p/-/blob/main/a.py#L1"),
    ("https://gitlab.com/g/sub/p/-/tree/main/src", "https://gitlab.com/g/sub/p/-/blob/main/a.py#L1"),
    ("https://gitlab.com/g/sub/p", "https://gitlab.com/g/sub/p/-/blob/main/a.py#L1"),
    ("https://github.com/owner/src/tree/main", "https://github.com/owner/src/blob/main/a.py#L1"),
    ("https://github.com/src/repo", "https://github.com/src/repo/blob/main/a.py#L1"),
    ("https://github.com/tree/blob", "https://github.com/tree/blob/blob/main/a.py#L1"),
    ("https://bitbucket.org/src/proj", "https://bitbucket.org/src/proj/src/main/a.py#lines-1"),
    ("https://bitbucket.org/o/p/src/main/", "https://bitbucket.org/o/p/src/main/a.py#lines-1"),
    ("https://huggingface.co/datasets/o/n/tree/main", "https://huggingface.co/datasets/o/n/blob/main/a.py#L1"),
    ("https://huggingface.co/o/model/blob/main/x.py", "https://huggingface.co/o/model/blob/main/a.py#L1"),
    ("https://github.com/o/r.git", "https://github.com/o/r/blob/main/a.py#L1"),
    ("https://github.com/o/r/", "https://github.com/o/r/blob/main/a.py#L1"),
])
def test_link_para_so_corta_depois_da_raiz_do_repo(url, esperado):
    assert link_para(url, "a.py", 1) == esperado


def test_normalize_mantem_os_casos_canonicos():
    assert _normalize_repo_url("https://github.com/o/r#section") == "https://github.com/o/r"
    assert _normalize_repo_url("https://github.com/o/r?ref=v1") == "https://github.com/o/r"
    assert _normalize_repo_url("https://github.com/owner/project") == "https://github.com/owner/project"
    assert _normalize_repo_url("") == ""


def test_host_desconhecido_com_pattern_explicito():
    """GitLab self-hosted (pattern vindo do banco): corta no '/-/' e não duplica."""
    tpl = "{url}/-/blob/{branch}/{path}#L{line}"
    assert link_para("https://git.empresa.com/g/p/-/tree/dev", "a.py", 3, pattern=tpl) == \
        "https://git.empresa.com/g/p/-/blob/main/a.py#L3"
    assert link_para("https://git.empresa.com/o/src/tree/dev", "a.py", 3, pattern=tpl) == \
        "https://git.empresa.com/o/src/-/blob/main/a.py#L3"
