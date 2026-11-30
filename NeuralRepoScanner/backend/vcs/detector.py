"""Detector de VCS por URL ou por path do diretório clonado (Sprint 17).

Singletons dos providers vivem aqui — `get_provider(name)` é o ponto único de
acesso para o orchestrator e o DetectiveAgent.
"""
from __future__ import annotations

from pathlib import Path

from backend.vcs.base import VCSProvider
from backend.vcs.bzr import BazaarProvider
from backend.vcs.git import GitProvider
from backend.vcs.hg import MercurialProvider
from backend.vcs.svn import SubversionProvider


# Ordem importa: Git tem URLs mais permissivas (https://github.com/...),
# então deixamos os providers mais específicos antes na detecção por URL.
_PROVIDERS: dict[str, VCSProvider] = {
    "hg": MercurialProvider(),
    "svn": SubversionProvider(),
    "bzr": BazaarProvider(),
    "git": GitProvider(),
}

# Para iteração ordenada nas heurísticas de detecção
_DETECTION_ORDER = ("hg", "svn", "bzr", "git")


def all_providers() -> dict[str, VCSProvider]:
    """Devolve o dict completo `{nome: instância singleton}`."""
    return _PROVIDERS


def get_provider(name: str) -> VCSProvider | None:
    """Retorna o singleton do provider pelo nome (case-insensitive)."""
    return _PROVIDERS.get(name.strip().lower()) if name else None


def detect_from_url(url: str) -> str:
    """Detecta o VCS a partir da URL. Tenta heurísticas na ordem
    `(hg, svn, bzr, git)` — Git fica por último porque tem o padrão mais largo.

    Retorna o nome do VCS (`git`, `hg`, `svn`, `bzr`). Se nenhum bater,
    devolve `git` por ser o caso mais comum (com aviso no log).
    """
    if not url:
        return "git"
    for name in _DETECTION_ORDER:
        if _PROVIDERS[name].matches_url(url):
            return name
    return "git"


def detect_from_path(path: str | Path) -> str | None:
    """Detecta o VCS pela presença de `.git/`, `.hg/`, `.svn/`, `.bzr/`.

    Retorna o nome do VCS encontrado ou None se nenhum marcador estiver presente.
    """
    p = Path(path)
    if not p.exists():
        return None
    for name in _DETECTION_ORDER:
        if _PROVIDERS[name].detect_in_path(p):
            return name
    return None


def installed_status() -> dict[str, dict]:
    """Snapshot do estado de instalação de cada VCS (para /api/reversa/diagnose).

    Sempre devolve a mesma estrutura `{installed, version, binary}` para todos
    os VCSs — binários ausentes vêm com `installed=False, version=""`.
    """
    out = {}
    for name, prov in _PROVIDERS.items():
        installed = prov.is_installed()
        out[name] = {
            "installed": installed,
            "version": prov.version() if installed else "",
            "binary": prov.binary,
        }
    return out
