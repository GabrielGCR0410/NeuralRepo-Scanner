"""MercurialProvider — suporte a Mercurial via `hg clone` + `hg log` (Sprint 17)."""
from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import quote

from backend.vcs.base import VCSProvider, force_remove_dir, run_cmd


_HG_URL_PATTERNS = (
    re.compile(r"^https?://hg\.", re.IGNORECASE),         # hg.example.com/...
    re.compile(r"://(www\.)?bitbucket\.org/.+\.hg/?$"),   # bitbucket legado .hg
    re.compile(r"^hg://"),
    re.compile(r"^ssh://hg@"),
)


class MercurialProvider(VCSProvider):
    name = "hg"
    binary = "hg"
    dir_marker = ".hg"

    def matches_url(self, url: str) -> bool:
        u = url.strip()
        return any(p.search(u) for p in _HG_URL_PATTERNS)

    def clone(self, url, target_path, depth=200, credentials=None, timeout=180):
        """Clone Mercurial. `depth` é ignorado — Hg não tem shallow clone equivalente
        ao Git (precisa de full history para `hg log`). `credentials` aceita
        {"username","password"} embutidos na URL HTTPS."""
        target_path = Path(target_path)
        if target_path.exists():
            force_remove_dir(target_path)

        effective_url = url
        pwd = ""
        if credentials and url.startswith(("http://", "https://")):
            user = credentials.get("username", "")
            pwd = credentials.get("password", "")
            if user and pwd:
                # M-4: URL-encode user/pwd para que ':' '@' '/' no segredo não
                # quebrem o parsing da URL nem o façam vazar fora da seção de
                # credenciais. `safe=''` codifica TODOS os reservados.
                scheme, rest = url.split("://", 1)
                enc_user = quote(user, safe="")
                enc_pwd = quote(pwd, safe="")
                effective_url = f"{scheme}://{enc_user}:{enc_pwd}@{rest}"

        if effective_url.startswith("-") or url.startswith("-"):
            raise Exception("URL Mercurial invalida: nao pode iniciar com '-'.")
        res = run_cmd(["hg", "clone", "--", effective_url, str(target_path)], timeout=timeout)
        if res.returncode != 0:
            # M-4: o stderr do hg pode ecoar a URL inteira (com user:pwd@host) ao
            # falhar a autenticação. Redigimos a senha (forma literal E url-encoded)
            # antes de levantar — e NUNCA incluímos `effective_url` na mensagem.
            safe_err = (res.stderr or res.stdout or "").strip()
            if pwd:
                safe_err = safe_err.replace(pwd, "***").replace(quote(pwd, safe=""), "***")
            raise Exception(f"hg clone falhou: {safe_err}")
        return str(target_path)

    def log(self, repo_path, max_entries=80):
        """`hg log -l <n> --template '{rev}: {desc|firstline}\\n'`."""
        res = run_cmd(
            ["hg", "log", "-l", str(max_entries), "--template", "{rev}: {desc|firstline}\n"],
            cwd=repo_path,
            timeout=30,
        )
        if res.returncode != 0:
            return []
        return [ln.strip() for ln in (res.stdout or "").splitlines() if ln.strip()]
