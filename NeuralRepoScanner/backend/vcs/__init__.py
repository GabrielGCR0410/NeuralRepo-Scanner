"""Pacote backend.vcs — provedores de Version Control System (Sprint 17).

Uso típico:

    from backend.vcs import detect_from_url, get_provider

    vcs_name = detect_from_url(repo_url)             # 'git' | 'hg' | 'svn' | 'bzr'
    provider = get_provider(vcs_name)
    repo_path = provider.clone(repo_url, target_dir, depth=200)
    commits  = provider.log(repo_path, max_entries=80)
"""
from backend.vcs.base import VCSProvider
from backend.vcs.bzr import BazaarProvider
from backend.vcs.detector import (
    all_providers,
    detect_from_path,
    detect_from_url,
    get_provider,
    installed_status,
)
from backend.vcs.git import GitProvider
from backend.vcs.hg import MercurialProvider
from backend.vcs.svn import SubversionProvider

__all__ = [
    "VCSProvider",
    "GitProvider",
    "MercurialProvider",
    "SubversionProvider",
    "BazaarProvider",
    "all_providers",
    "detect_from_url",
    "detect_from_path",
    "get_provider",
    "installed_status",
]
