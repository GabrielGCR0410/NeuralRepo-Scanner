"""SubversionProvider — suporte a SVN via `svn checkout` + `svn log` (Sprint 17)."""
from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import quote

from backend.vcs.base import VCSProvider, force_remove_dir, run_cmd


_SVN_URL_PATTERNS = (
    re.compile(r"^svn://", re.IGNORECASE),
    re.compile(r"^svn\+ssh://", re.IGNORECASE),
    # URLs HTTPS comuns de SVN: caminhos com /trunk, /branches/<x>, /tags/<x>.
    # Exclui hosts conhecidos de Git (github/gitlab/bitbucket/codeberg/gitee),
    # onde esses segmentos aparecem em paths de navegacao (/tree/<branch>/tags/...).
    re.compile(
        r"://(?!(?:[^/]+\.)?(?:github|gitlab|bitbucket|codeberg|gitee)\.)"
        r"[^/]+/.+/(trunk|branches/[^/]+|tags/[^/]+)/?",
        re.IGNORECASE,
    ),
    # Domínios famosos do SVN
    re.compile(r"://svn\.", re.IGNORECASE),
)


class SubversionProvider(VCSProvider):
    name = "svn"
    binary = "svn"
    dir_marker = ".svn"

    def matches_url(self, url: str) -> bool:
        u = url.strip()
        return any(p.search(u) for p in _SVN_URL_PATTERNS)

    def clone(self, url, target_path, depth=200, credentials=None, timeout=180):
        """`svn checkout` (não há shallow checkout no SVN — `depth` ignorado).

        `credentials = {"username": "...", "password": "..."}` é repassado via
        `--username` e `--password` (não-interativo).
        """
        target_path = Path(target_path)
        if target_path.exists():
            force_remove_dir(target_path)

        cmd = ["svn", "checkout", "--non-interactive"]
        pwd = ""
        if credentials:
            user = credentials.get("username", "")
            pwd = credentials.get("password", "")
            if user:
                cmd += ["--username", user]
            if pwd:
                # M-4 (resíduo aceito): a senha vai no argv via `--password`, então
                # fica visível em listagem de processos (`ps`/Process Explorer) no
                # intervalo em que o `svn` roda. Risco local single-user (air-gapped).
                # Mitigação recomendada quando houver svn>=1.10: trocar por
                # `--password-from-stdin` (version-gated) ou usar o auth cache do svn.
                # Não trocamos o mecanismo às cegas aqui porque o binário não está
                # disponível para validar a versão. A redação no `raise` abaixo já
                # fecha o canal exploável (Exception/log/status/traceback).
                cmd += ["--password", pwd]
            cmd += ["--no-auth-cache"]
        if url.startswith("-"):
            raise Exception(f"URL SVN invalida (nao pode comecar com '-'): {url!r}")
        cmd += ["--", url, str(target_path)]

        res = run_cmd(cmd, timeout=timeout)
        if res.returncode != 0:
            # M-4: o stderr/stdout do svn pode ecoar a senha ao falhar a autenticação
            # (ex.: "svn: E170001: Authentication failed; password=<pwd>"). Redigimos
            # a senha (forma literal E url-encoded) antes de levantar — e NUNCA
            # incluímos a URL com credencial na mensagem. Espelha o M-4 do hg.py.
            safe_err = (res.stderr or res.stdout or "").strip()
            if pwd:
                safe_err = safe_err.replace(pwd, "***").replace(quote(pwd, safe=""), "***")
            raise Exception(f"svn checkout falhou: {safe_err}")
        return str(target_path)

    def log(self, repo_path, max_entries=80):
        """`svn log -l <n> --xml` para parsing estável."""
        res = run_cmd(
            ["svn", "log", "-l", str(max_entries)],
            cwd=repo_path,
            timeout=30,
        )
        if res.returncode != 0:
            return []
        # `svn log` produz blocos separados por linhas de hífen.
        # Cada bloco: linha cabeçalho (r<rev> | <author> | <date> | <n lines>),
        # depois mensagem multi-linha. Extraímos rev + primeira linha não-vazia.
        entries: list[str] = []
        blocos = re.split(r"^-{3,}\s*$", res.stdout or "", flags=re.MULTILINE)
        for b in blocos:
            linhas = [l.rstrip() for l in b.strip().splitlines() if l.strip()]
            if not linhas:
                continue
            cab = linhas[0]
            m = re.match(r"r(\d+)\s*\|", cab)
            rev = m.group(1) if m else "?"
            primeira_msg = linhas[1] if len(linhas) > 1 else "(sem mensagem)"
            entries.append(f"r{rev}: {primeira_msg[:200]}")
            if len(entries) >= max_entries:
                break
        return entries
