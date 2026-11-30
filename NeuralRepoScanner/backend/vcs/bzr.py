"""BazaarProvider — suporte a Bazaar/Breezy via `bzr branch` + `bzr log` (Sprint 17).

Note: o projeto Bazaar foi descontinuado mas o fork **Breezy** (`brz`) é
compatível com a CLI. Se `brz` estiver disponível, ele também responde a
`bzr --version` em algumas distros. Tentamos `bzr` primeiro e caímos para
`brz` se ausente.
"""
from __future__ import annotations

import re
from pathlib import Path

from backend.vcs.base import VCSProvider, force_remove_dir, run_cmd


_BZR_URL_PATTERNS = (
    re.compile(r"^bzr://", re.IGNORECASE),
    re.compile(r"^bzr\+ssh://", re.IGNORECASE),
    re.compile(r"^lp:", re.IGNORECASE),                      # Launchpad shortcut
    re.compile(r"://(www\.)?launchpad\.net/", re.IGNORECASE),
    re.compile(r"://bazaar\.", re.IGNORECASE),
)


class BazaarProvider(VCSProvider):
    name = "bzr"
    binary = "bzr"
    dir_marker = ".bzr"

    def _resolve_binary(self) -> str:
        """Tenta `bzr` primeiro; cai para `brz` (Breezy) se ausente."""
        if run_cmd([self.binary, "--version"], timeout=5).returncode == 0:
            return self.binary
        if run_cmd(["brz", "--version"], timeout=5).returncode == 0:
            return "brz"
        return self.binary  # devolve `bzr` mesmo assim — o erro aparecerá no clone

    def is_installed(self) -> bool:
        return (
            run_cmd([self.binary, "--version"], timeout=5).returncode == 0
            or run_cmd(["brz", "--version"], timeout=5).returncode == 0
        )

    def version(self) -> str:
        """Primeira linha de `<bzr|brz> --version` (vcs-sources#22).

        O `version()` herdado rodava só `bzr`: com apenas o Breezy no PATH o
        diagnóstico dizia 'instalado' com versão vazia.
        """
        res = run_cmd([self._resolve_binary(), "--version"], timeout=5)
        if res.returncode != 0:
            return ""
        linhas = (res.stdout or res.stderr or "").splitlines()
        return linhas[0].strip() if linhas else ""

    def matches_url(self, url: str) -> bool:
        u = url.strip()
        return any(p.search(u) for p in _BZR_URL_PATTERNS)

    def clone(self, url, target_path, depth=200, credentials=None, timeout=180):
        target_path = Path(target_path)
        if target_path.exists():
            force_remove_dir(target_path)

        # H-3 (arg-injection): URL começando com '-' seria interpretada como
        # opção pelo bzr/brz. Rejeitamos antes de montar o comando (defesa
        # obrigatória) e ainda usamos '--' para separar opções de argumentos.
        if url.lstrip().startswith("-"):
            raise ValueError(f"URL de repositório inválida (não pode iniciar com '-'): {url!r}")
        bin_name = self._resolve_binary()
        cmd = [bin_name, "branch", "--", url, str(target_path)]
        res = run_cmd(cmd, timeout=timeout)
        if res.returncode != 0:
            raise Exception(f"{bin_name} branch falhou: {(res.stderr or res.stdout or '').strip()}")
        return str(target_path)

    def log(self, repo_path, max_entries=80):
        bin_name = self._resolve_binary()
        res = run_cmd([bin_name, "log", "--line", "-l", str(max_entries)], cwd=repo_path, timeout=30)
        if res.returncode != 0:
            return []
        return [ln.strip() for ln in (res.stdout or "").splitlines() if ln.strip()]
