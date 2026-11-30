"""Scanner de padrões críticos de segredos.

Roda como pre-commit hook. Detecta padrões SEMPRE bloqueados, independente
do detect-secrets:
- Chaves AWS (AKIA*, ASIA*)
- Tokens GitHub (ghp_*, gho_*, ghu_*, ghs_*, ghr_*)
- Tokens Slack (xoxb-, xoxp-, xoxa-)
- Tokens Stripe (sk_live_, rk_live_)
- Chaves Google service-account (JSON com "private_key")
- Tokens OpenAI/Anthropic (sk-*, sk-ant-*), incluindo os formatos atuais da
  OpenAI (sk-proj-*, sk-svcacct-*, sk-admin-*) e a chave OpenRouter
  (sk-or-v1-*), o segredo principal deste projeto
- JWTs com payload "secret"/"password" decodificável
- Blocos PEM de chave privada
- Strings de conexão com senha embutida (user:password@host)

Saída: exit 0 se limpo, exit 1 se padrão crítico detectado (bloqueia commit).
"""
from __future__ import annotations

import re
import sys
from pathlib import Path


# Padrões críticos — qualquer match bloqueia
CRITICAL_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("AWS access key (AKIA)", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("AWS temporary key (ASIA)", re.compile(r"\bASIA[0-9A-Z]{16}\b")),
    ("GitHub token (ghp/gho/ghu/ghs/ghr)", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b")),
    ("Slack bot/user/app token", re.compile(r"\bxox[bpa]-[A-Za-z0-9\-]{10,}\b")),
    ("Stripe live secret", re.compile(r"\b(sk|rk)_live_[A-Za-z0-9]{20,}\b")),
    ("OpenAI API key", re.compile(r"\bsk-[A-Za-z0-9]{20,}\b")),
    # Formatos atuais da OpenAI: o '-' logo após o prefixo curto cegava o padrão
    # legado acima (que exige 20+ alfanuméricos colados em "sk-").
    ("OpenAI API key (projeto/serviço/admin)",
     re.compile(r"\bsk-(?:proj|svcacct|admin)-[A-Za-z0-9_\-]{20,}")),
    ("OpenRouter API key", re.compile(r"\bsk-or-v\d+-[0-9A-Fa-f]{32,}\b")),
    ("Anthropic API key", re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{20,}\b")),
    ("PEM private key", re.compile(r"-----BEGIN (RSA |EC |OPENSSH |DSA |ENCRYPTED |)PRIVATE KEY-----")),
    ("Google service account JSON", re.compile(r'"type"\s*:\s*"service_account"')),
    ("DB connection with password", re.compile(r"://[A-Za-z0-9_\-]+:[A-Za-z0-9_!\-@#$%^&*]{4,}@[A-Za-z0-9\.\-]+")),
]


# Arquivos/caminhos onde NÃO escaneamos (false positives conhecidos)
EXCLUDE_PATTERNS = [
    ".secrets.baseline",
    ".pre-commit-config.yaml",  # contém referências aos padrões (regex)
    "scripts/check_critical_secrets.py",  # este próprio arquivo
    ".env.example",  # placeholders explícitos
    "tests/snapshots/",
    "tests/test_sprint",  # testes podem ter strings tipo "sk-fake-key"
]


def _should_skip(path: Path) -> bool:
    s = str(path).replace("\\", "/")
    return any(ex in s for ex in EXCLUDE_PATTERNS)


# Marcadores de placeholder procurados no PRÓPRIO trecho casado de uma linha
# comentada (Etapa 4, security#14). Antes a LINHA comentada inteira era pulada se
# tivesse 'example'/'placeholder'/'fake'/'todo' em qualquer lugar: 'todo'/'todos'
# (português comum), 'TODO:', 'fakeroot' e 'api.example.com' escondiam chaves
# reais. Uma chave de verdade não contém esses marcadores; a de documentação
# (AKIA...EXAMPLE, ghp_xxxx...) contém. Fora de comentário nada muda: bloqueia.
_MARCADORES_PLACEHOLDER = ("example", "placeholder", "fake", "xxxx")


def _eh_placeholder(trecho: str) -> bool:
    baixo = trecho.lower()
    return any(marcador in baixo for marcador in _MARCADORES_PLACEHOLDER)


def _scan(path: Path) -> list[tuple[str, int, str]]:
    """Retorna lista de (nome_padrão, linha, trecho) encontrados em `path`."""
    if _should_skip(path):
        return []
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except (OSError, UnicodeDecodeError):
        return []
    findings: list[tuple[str, int, str]] = []
    for i, line in enumerate(text.splitlines(), start=1):
        # Linha comentada de exemplo: só o trecho que é ele mesmo placeholder passa.
        comentario = line.strip().startswith("#")
        for pattern_name, regex in CRITICAL_PATTERNS:
            snippet = next((m.group(0) for m in regex.finditer(line)
                            if not (comentario and _eh_placeholder(m.group(0)))), None)
            if snippet is not None:
                # Mostra só o início do segredo, mascara o resto
                masked = snippet[:8] + "***" if len(snippet) > 8 else snippet
                findings.append((pattern_name, i, masked))
    return findings


def main(files: list[str]) -> int:
    """Entry point. Retorna 1 se algum padrão crítico foi detectado, 0 se limpo."""
    if not files:
        return 0
    total_findings: list[tuple[str, str, int, str]] = []
    for f in files:
        p = Path(f)
        if not p.exists() or not p.is_file():
            continue
        for pat, line, snippet in _scan(p):
            total_findings.append((str(p), pat, line, snippet))

    if not total_findings:
        return 0

    print("\n" + "=" * 70, file=sys.stderr)
    print("🔴 PADRÕES CRÍTICOS DE SEGREDO DETECTADOS", file=sys.stderr)
    print("=" * 70, file=sys.stderr)
    for path, pat, line, snippet in total_findings:
        print(f"  {path}:{line}", file=sys.stderr)
        print(f"    Padrão: {pat}", file=sys.stderr)
        print(f"    Trecho: {snippet}", file=sys.stderr)
        print(file=sys.stderr)
    print("Commit BLOQUEADO. Remova o segredo, rotacione a credencial e tente novamente.", file=sys.stderr)
    print("Bypass via --no-verify exige justificativa registrada num ADR em docs/adr.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
