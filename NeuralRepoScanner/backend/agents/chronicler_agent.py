import logging
import re
import subprocess  # nosec B404 - chamadas restritas a git/python sem shell=True, scope dev local

logger = logging.getLogger(__name__)

# agents-a#12: marcador '!' do Conventional Commits ('feat!:', 'fix(api)!:') é
# mudança incompatível; e 'Fixed ...', 'fixes #12', 'Fixing ...' são correções.
_RE_CC_BREAKING = re.compile(r"^[a-z]+(?:\([^)]*\))?!:")
_RE_FIX_VERBO = re.compile(r"^fix(?:e[sd]|ing)\b")


class ChroniclerAgent:
    """
    Fase intermediária (Sprint 27, Bloco 2) — Linha do tempo histórica.

    Lê o histórico completo de commits (até 2000) via o VCS detectado e:
      - Classifica cada commit por tema heurístico (feat, fix, refactor,
        breaking, test, docs, chore) usando palavras-chave no subject
      - Agrupa commits por mês (YYYY-MM)
      - Gera narrativa Markdown + diagrama Mermaid `timeline` com os marcos
        principais (primeiro mês com feat, picos de fix, refactors etc.)

    Não usa LLM — análise puramente determinística. Rápido (<1s típico).

    Saída principal: `timeline_md` (Markdown) + `commits_classificados` (dict
    com listas por tema para reuso pelo Writer/Reconstructor se necessário).
    """

    # Heurística de classificação (case-insensitive, primeiro match vence).
    # `contains`: substring em qualquer posição. `prefix`: subject COMEÇA com.
    _RULES = [
        ("breaking", {"contains": ["breaking change", "breaking-change", "break:", "[breaking]"]}),
        ("feat",     {"prefix":   ["feat:", "feat(", "feature:", "feature(", "add:", "add ", "new:"],
                      "contains": ["implement"]}),
        ("fix",      {"prefix":   ["fix:", "fix(", "fix ", "bug:", "bugfix", "hotfix", "patch:"]}),
        ("refactor", {"prefix":   ["refactor"],
                      "contains": ["cleanup", "restructure", "rework", "rewrite"]}),
        ("perf",     {"prefix":   ["perf:", "perf("],
                      "contains": ["performance", "speedup"]}),
        ("test",     {"prefix":   ["test:", "test(", "tests:", "tests("]}),
        ("docs",     {"prefix":   ["docs:", "docs(", "doc:"],
                      "contains": ["readme"]}),
        ("chore",    {"prefix":   ["chore:", "chore(", "build:", "ci:", "deps:"],
                      "contains": ["bump"]}),
        ("style",    {"prefix":   ["style:", "style(", "format:"],
                      "contains": ["prettier", "lint:"]}),
    ]

    def __init__(self, repo_dir, max_commits: int = 2000):
        self.repo_dir = repo_dir
        self.max_commits = max_commits
        # agents-a#13: clone raso (o pipeline clona com --depth 200) — o commit
        # mais antigo VISÍVEL não é o primeiro do projeto.
        self._historico_raso = False

    def run(self) -> dict:
        commits = self._fetch_full_log()
        if not commits:
            return {
                "timeline_md": ("## Linha do Tempo\n\n"
                                "🔴 LACUNA — VCS não detectado ou histórico vazio.\n"),
                "total_commits": 0,
                "commits_classificados": {},
                "por_mes": {},
            }

        # Classifica cada commit
        classificados: dict[str, list[dict]] = {t: [] for t, _ in self._RULES}
        classificados["outros"] = []
        for c in commits:
            tema = self._classificar(c["subject"])
            classificados[tema].append(c)

        # Agrupa por mês (YYYY-MM) — usa data quando disponível
        por_mes: dict[str, dict[str, int]] = {}
        for c in commits:
            mes = c.get("mes", "sem-data")
            if mes not in por_mes:
                por_mes[mes] = {t: 0 for t in classificados.keys()}
                por_mes[mes]["total"] = 0
            tema = self._classificar(c["subject"])
            por_mes[mes][tema] += 1
            por_mes[mes]["total"] += 1

        timeline_md = self._render_markdown(commits, classificados, por_mes)

        return {
            "timeline_md": timeline_md,
            "total_commits": len(commits),
            "commits_classificados": {k: len(v) for k, v in classificados.items()},
            "por_mes": por_mes,
        }

    # ---------------------------- helpers -----------------------------

    def _fetch_full_log(self) -> list[dict]:
        """Carrega até `max_commits` via provider VCS. Cada item: {hash, subject, mes}."""
        try:
            from backend.vcs import detect_from_path, get_provider

            vcs_name = detect_from_path(self.repo_dir)
            if vcs_name is None:
                return []
            provider = get_provider(vcs_name)
            if provider is None or not provider.is_installed():
                return []

            # Para git, pedimos formato customizado com data — outros VCSs caem no log básico
            commits = []
            if vcs_name == "git":
                commits = self._fetch_git_with_dates()
            else:
                # Fallback: usa o `provider.log` padrão (apenas hash+subject)
                entries = provider.log(self.repo_dir, max_entries=self.max_commits)
                for ln in entries:
                    parts = ln.split(" ", 1)
                    h = parts[0] if parts else ""
                    s = parts[1] if len(parts) > 1 else ""
                    commits.append({"hash": h, "subject": s, "mes": "sem-data"})
            return commits
        except Exception as e:
            logger.debug(f"ChroniclerAgent: _fetch_full_log falhou: {e}")
            return []

    def _fetch_git_with_dates(self) -> list[dict]:
        """Lê git log com hash, data ISO e subject para classificar e agrupar."""
        try:
            # Args fixos (sem input do usuario), shell=False, git confiavel em PATH
            res = subprocess.run(  # nosec B603 B607
                ["git", "log", f"-{self.max_commits}", "--date=short",
                 "--pretty=format:%h|%ad|%s"],
                cwd=str(self.repo_dir), capture_output=True, text=True,
                timeout=60, encoding="utf-8", errors="ignore",
            )
            if res.returncode != 0:
                return []
            self._historico_raso = self._git_raso()
            out = []
            for ln in (res.stdout or "").splitlines():
                if not ln.strip():
                    continue
                parts = ln.split("|", 2)
                if len(parts) < 3:
                    continue
                h, data, s = parts
                # Extrai mês YYYY-MM da data ISO YYYY-MM-DD
                mes = data[:7] if len(data) >= 7 else "sem-data"
                out.append({"hash": h.strip(), "subject": s.strip(), "mes": mes})
            return out
        except Exception as e:
            logger.debug(f"_fetch_git_with_dates falhou: {e}")
            return []

    def _git_raso(self) -> bool:
        """True se o repositório git é um clone raso (shallow)."""
        try:
            res = subprocess.run(  # nosec B603 B607 - args fixos, shell=False
                ["git", "rev-parse", "--is-shallow-repository"],
                cwd=str(self.repo_dir), capture_output=True, text=True,
                timeout=30, encoding="utf-8", errors="ignore",
            )
            return res.returncode == 0 and res.stdout.strip() == "true"
        except Exception as e:
            logger.debug(f"_git_raso falhou: {e}")
            return False

    def _classificar(self, subject: str) -> str:
        s = (subject or "").lower().lstrip()
        if _RE_CC_BREAKING.match(s):
            return "breaking"
        # 1ª passada: prefixo explícito do subject (convenção) vence qualquer
        # contains de outro tema. Avalia TODOS os prefixes antes dos contains.
        for tema, regras in self._RULES:
            for p in regras.get("prefix", []):
                if s.startswith(p):
                    return tema
        if _RE_FIX_VERBO.match(s):
            return "fix"
        # 2ª passada: palavras-chave em qualquer posição (substring).
        for tema, regras in self._RULES:
            for p in regras.get("contains", []):
                if p in s:
                    return tema
        return "outros"

    def _render_markdown(self, commits: list[dict], classificados: dict, por_mes: dict) -> str:
        total = len(commits)
        meses_ordenados = sorted([m for m in por_mes.keys() if m != "sem-data"])

        # Marcos: primeiro feat/fix/refactor encontrados
        primeiro_feat = next((c for c in reversed(commits) if self._classificar(c["subject"]) == "feat"), None)
        primeiro_fix = next((c for c in reversed(commits) if self._classificar(c["subject"]) == "fix"), None)
        primeiro_refactor = next((c for c in reversed(commits) if self._classificar(c["subject"]) == "refactor"), None)

        lines = [
            "## Linha do Tempo",
            "",
            f"Histórico de **{total}** commits analisados, agrupados por tema heurístico.",
            "",
        ]
        if self._historico_raso:
            lines += [
                f"> ⚠️ Histórico truncado: clone raso (shallow) com só os últimos {total} commits. "
                "Os marcos abaixo são os mais antigos VISÍVEIS, não os primeiros do projeto.",
                "",
            ]
        lines += [
            "### Distribuição por tema",
            "",
            "| Tema | Quantidade |",
            "|---|---|",
        ]
        ordem_tema = ["feat", "fix", "refactor", "perf", "breaking", "test", "docs", "chore", "style", "outros"]
        for t in ordem_tema:
            qtd = len(classificados.get(t, []))
            if qtd > 0:
                lines.append(f"| {t} | {qtd} |")

        if meses_ordenados:
            lines += ["", "### Atividade por mês"]
            # Mermaid timeline (limita a 12 meses mais recentes para legibilidade)
            recent = meses_ordenados[-12:]
            lines += [
                "",
                "```mermaid",
                "timeline",
                "    title Atividade por mês (últimos 12)",
            ]
            for mes in recent:
                dados = por_mes[mes]
                resumo = []
                for t in ("feat", "fix", "refactor"):
                    if dados.get(t):
                        resumo.append(f"{t}:{dados[t]}")
                texto = " ".join(resumo) if resumo else f"{dados['total']} commits"
                lines.append(f"    {mes} : {texto}")
            lines.append("```")

        if primeiro_feat or primeiro_fix or primeiro_refactor:
            lines += ["", "### Marcos"]
            if self._historico_raso:
                rotulos = ("Feature mais antiga visível", "Bugfix mais antigo visível",
                           "Refactor mais antigo visível")
            else:
                rotulos = ("Primeira feature registrada", "Primeiro bugfix registrado",
                           "Primeiro refactor registrado")
            for rotulo, marco in zip(rotulos, (primeiro_feat, primeiro_fix, primeiro_refactor)):
                if marco:
                    lines.append(f"- **{rotulo}:** `{marco['hash']}` — {marco['subject'][:120]}")

        # Lista os 10 commits mais recentes como amostra
        lines += ["", "### Últimos 10 commits"]
        for c in commits[:10]:
            mes = c.get("mes", "")
            tema = self._classificar(c["subject"])
            lines.append(f"- `{c['hash']}` _{mes}_ **[{tema}]** — {c['subject'][:140]}")

        return "\n".join(lines)
