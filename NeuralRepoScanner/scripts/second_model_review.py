"""Revisão de um diff por um segundo modelo (LLM local).

Antes do merge, um segundo modelo revisa o diff procurando bugs,
vulnerabilidades e casos não tratados.

Princípios:
- Contexto ENXUTO: apenas diff + Blueprint + testes relacionados
- Modelo DIFERENTE do primário (por exemplo, um modelo local quando o
  primário for de nuvem)
- Achados marcados com prefixo `[2º-Modelo]` no relatório

Uso CLI:
    python scripts/second_model_review.py --diff path/to/diff.patch
    python scripts/second_model_review.py --git-diff HEAD~1
    python scripts/second_model_review.py --files file1.py file2.py

Output:
    .agent/second_model_reviews/<timestamp>.md

Exit code:
    0 — review gerado com sucesso (com ou sem achados críticos)
    1 — erro de configuração ou LLM indisponível
    2 — achados CRÍTICOS detectados (recomendação: bloquear merge)
"""
from __future__ import annotations

import argparse
import datetime
import json
import logging
import os
import subprocess  # nosec B404 - git diff CLI, sem shell=True
import sys
from pathlib import Path
from typing import Any

import requests  # módulo nível para permitir patch em testes

logger = logging.getLogger(__name__)


_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent  # …/NeuralRepo Scanner
_V1_ROOT = Path(__file__).resolve().parent.parent  # …/NeuralRepoScanner
_REVIEWS_DIR = _V1_ROOT / ".agent" / "second_model_reviews"


# ---------------------------------------------------------------------
# Prompt do reviewer
# ---------------------------------------------------------------------

_REVIEWER_PROMPT_TEMPLATE = """Você é um Engenheiro de Software Sênior revisando um diff.

Sua única função é encontrar problemas. Não elogie. Não confirme acertos. Apenas reporte
o que está errado ou questionável.

Procure especificamente por:
1. **Bugs** — lógica incorreta, off-by-one, condições invertidas, race conditions, exceções não tratadas
2. **Vulnerabilidades** — injection (SQL, comando, path traversal), exposição de segredos, validação de input ausente, sanitização faltante, OWASP Top 10
3. **Casos não tratados** — input vazio, None, valores limites, encoding inválido, concorrência
4. **Violações das convenções do projeto**

Convenções do projeto para verificar:
- TDD: cada lógica nova precisa de teste correspondente
- Comentários: apenas "porquê" de regras atípicas, não óbvio
- Tipos Estritos: sem `any`/`object` genérico, schemas em fronteiras
- Segredos: nenhum hardcode de credencial
- Operações Atômicas: estado sensível protegido (transação, lock, CAS)
- Sanitização LLM: output de LLM nunca executa direto, sempre escapado
- Menor Privilégio: agentes IA com permissões mínimas

Para cada achado, retorne JSON com este formato EXATO:
{{
  "findings": [
    {{
      "severity": "critical" | "high" | "medium" | "low" | "nit",
      "category": "bug" | "security" | "edge_case" | "framework" | "style",
      "file": "caminho/do/arquivo.py",
      "line": 42,
      "issue": "descrição curta do problema",
      "suggestion": "o que mudar e por quê"
    }}
  ]
}}

Se NÃO houver problemas, retorne `{{"findings": []}}`. Não invente problemas para preencher.

# DIFF DA MUDANÇA

```diff
{diff}
```

# CONTEXTO DO PROJETO

Stack: Python 3.12, FastAPI, SQLAlchemy, Vanilla JS
Estrutura: backend/* (routers, services, agents)

# TESTES RELACIONADOS (referência)

{tests_summary}

Responda APENAS com o JSON. Sem prosa adicional.
"""


# ---------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------

def _get_diff_via_git(rev: str) -> str | None:
    """Roda `git diff <rev>` e retorna o output; None quando o git falha.

    Roda na v1 (`_V1_ROOT`), que fica dentro do repositório Git: o git acha o
    repositório subindo as pastas, com o Git na pasta-mãe (layout atual) ou na
    própria v1. Antes, numa pasta fora do repositório, o git saía com erro e
    stdout vazio, que virava "Diff vazio" + exit 0 (portão sempre verde). Rev
    inexistente também falhava em silêncio: agora o returncode do git é
    conferido e a falha vira None.
    """
    try:
        r = subprocess.run(  # nosec B603 B607 - args fixos: git diff <rev>, sem shell
            ["git", "diff", rev],
            capture_output=True, text=True, timeout=10,
            cwd=str(_V1_ROOT),
        )
    except Exception as e:
        logger.error(f"git diff {rev} falhou: {e}")
        return None
    if r.returncode != 0:
        logger.error(f"git diff {rev} falhou (exit {r.returncode}): {(r.stderr or '').strip()[:500]}")
        return None
    return r.stdout


def _summarize_tests_for(files: list[str], max_chars: int = 3000) -> str:
    """Lista testes existentes nos paths modificados (best-effort)."""
    tests_dir = _V1_ROOT / "tests"
    if not tests_dir.is_dir():
        return "(sem diretório de testes detectado)"
    summary_lines: list[str] = []
    for f in files:
        # Para cada arquivo de produção, procura `test_<basename>*.py`
        base = Path(f).stem
        matches = list(tests_dir.glob(f"test_*{base}*.py"))
        if matches:
            summary_lines.append(f"- {f}: testado por {[m.name for m in matches]}")
        else:
            summary_lines.append(f"- {f}: SEM TESTE DEDICADO encontrado")
    text = "\n".join(summary_lines) or "(sem mapeamento de testes)"
    return text[:max_chars]


def _list_changed_files(diff_text: str) -> list[str]:
    """Extrai paths dos arquivos do diff.

    Etapa 4 (security#18): '+++ ' só é cabeçalho logo depois de um '--- ' — uma
    linha ADICIONADA cujo conteúdo começa com '++ ' também aparece como '+++ ...'
    dentro do hunk. E o `diff -u` puro põe TAB + data depois do nome.
    """
    files: list[str] = []
    anterior = ""
    for line in diff_text.splitlines():
        if line.startswith("+++ ") and anterior.startswith("--- "):
            path = line[4:].split("\t", 1)[0].strip()
            if path.startswith("b/"):
                path = path[2:]
            if path and path != "/dev/null":
                files.append(path)
        anterior = line
    return list(dict.fromkeys(files))  # dedup mantendo ordem


def _call_reviewer_via_ollama(prompt: str, model: str | None = None,
                              host: str | None = None) -> dict[str, Any]:
    """Chama Ollama local diretamente (sem passar pelo _llm_lock do projeto).

    Reviewer separado: usa o host local por default (OLLAMA_LOCAL_URL,
    modelos 3B/8B baratos) e deixa o host remoto livre para as análises
    pesadas do projeto principal.
    """
    host = host or os.getenv("OLLAMA_LOCAL_URL", "http://127.0.0.1:11434")
    model = model or os.getenv("REVIEWER_MODEL", "llama3.2:latest")
    try:
        resp = requests.post(
            f"{host}/api/generate",
            json={
                "model": model,
                "prompt": prompt,
                "stream": False,
                "format": "json",
                "options": {"temperature": 0.1, "num_predict": 2048},
            },
            timeout=(10, 300),
        )
        if resp.status_code != 200:
            return {"error": f"HTTP {resp.status_code}: {resp.text[:200]}"}
        body = resp.json()
        raw = body.get("response", "")
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return {"error": "Reviewer não retornou JSON válido",
                    "raw_response": raw[:1000]}
    except requests.exceptions.RequestException as e:
        return {"error": f"Conexão Ollama falhou: {e}"}


# ---------------------------------------------------------------------
# Relatório
# ---------------------------------------------------------------------

# Sinônimos PT-BR que o reviewer (modelo pequeno, prompt em PT) às vezes devolve
# no lugar do enum pedido — mesmo cuidado de backend/security_merge.py.
_SEVERIDADE_ALIASES = {
    "crítico": "critical", "critico": "critical", "crítica": "critical", "critica": "critical",
    "alto": "high", "alta": "high",
    "médio": "medium", "medio": "medium", "média": "medium", "media": "medium",
    "baixo": "low", "baixa": "low",
}


def _normalizar_severidade(valor: Any) -> str:
    """Severidade do achado no vocabulário do prompt (minúsculo, sem espaços).

    O `"format": "json"` do Ollama só garante JSON válido, não o enum: modelos
    pequenos devolvem 'Critical'/'HIGH'/' critical'. A comparação exata deixava
    esses achados fora da contagem → exit 0 e "ok para merge" (fail-open).
    """
    sev = str(valor if valor is not None else "unknown").strip().lower() or "unknown"
    return _SEVERIDADE_ALIASES.get(sev, sev)


def _normalizar_findings(bruto: Any) -> list[dict]:
    """Lista de achados (dicts) a partir do 'findings' do reviewer, seja qual for a forma.

    Etapa 4 (security#13): `null` vira []; um dict ou uma string soltos viram
    lista de um; item que não é dict vira {"issue": str(item)} (None sai). Antes
    qualquer um desses estourava em `len`/`f.get` e o relatório se perdia.
    """
    if bruto is None:
        return []
    if not isinstance(bruto, list):
        bruto = [bruto]
    return [f if isinstance(f, dict) else {"issue": str(f)} for f in bruto if f is not None]


def _render_report(findings: list[dict], diff: str, files: list[str]) -> str:
    """Gera markdown do relatório com cabeçalho + achados prefixados [2º-Modelo]."""
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    counts: dict[str, int] = {}
    for f in findings:
        sev = _normalizar_severidade(f.get("severity"))
        counts[sev] = counts.get(sev, 0) + 1

    has_critical_or_high = counts.get("critical", 0) + counts.get("high", 0) > 0

    lines = [
        f"# Revisão por 2º Modelo — {now}",
        "",
        "> Achados marcados com prefixo `[2º-Modelo]`.",
        "",
        f"**Arquivos analisados:** {len(files)}",
    ]
    for f in files:
        lines.append(f"- `{f}`")
    lines.extend([
        "",
        f"**Total de achados:** {len(findings)}",
    ])
    for sev, count in sorted(counts.items(), key=lambda x: -x[1]):
        lines.append(f"- **{sev}**: {count}")
    lines.extend([
        "",
        "**Recomendação de merge:** "
        + ("🔴 BLOQUEAR — achados crítico/alto exigem revisão" if has_critical_or_high
           else "🟢 ok para merge (achados leves/nits podem ser endereçados em follow-up)"),
        "",
        "---",
        "",
    ])

    if not findings:
        lines.append("_Nenhum achado pelo 2º modelo. (Não é prova de ausência de bugs — é prova de que o reviewer não encontrou nada na heurística usada)._")
    else:
        lines.append("## Achados\n")
        for i, f in enumerate(findings, start=1):
            sev = _normalizar_severidade(f.get("severity", "low"))
            sev_emoji = {
                "critical": "🔴", "high": "🟠", "medium": "🟡",
                "low": "🔵", "nit": "⚪",
            }.get(sev, "⚫")
            lines.append(f"### {sev_emoji} [2º-Modelo] #{i} — {sev} ({f.get('category', '?')})")
            lines.append("")
            lines.append(f"**Arquivo:** `{f.get('file', '?')}:{f.get('line', '?')}`")
            lines.append("")
            lines.append(f"**Problema:** {f.get('issue', '(sem descrição)')}")
            lines.append("")
            lines.append(f"**Sugestão:** {f.get('suggestion', '(sem sugestão)')}")
            lines.append("")
            lines.append("---")
            lines.append("")
    return "\n".join(lines)


def _persist_report(report_md: str) -> Path:
    """Salva o markdown em .agent/second_model_reviews/<timestamp>.md."""
    _REVIEWS_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S")
    out = _REVIEWS_DIR / f"{ts}.md"
    out.write_text(report_md, encoding="utf-8")
    return out


# ---------------------------------------------------------------------
# Entry-point
# ---------------------------------------------------------------------

def run_review(diff_text: str, model: str | None = None,
               host: str | None = None, dry_run: bool = False) -> tuple[Path | None, int]:
    """Executa a revisão e retorna (path_relatorio, exit_code).

    Exit codes:
        0 — sucesso, nenhum achado crítico/high
        1 — erro de configuração ou LLM
        2 — achados críticos detectados (bloquear merge)
    """
    if not diff_text.strip():
        print("[2º-Modelo] Diff vazio — nada a revisar.")
        return None, 0

    files = _list_changed_files(diff_text)
    tests_summary = _summarize_tests_for(files)
    prompt = _REVIEWER_PROMPT_TEMPLATE.format(diff=diff_text, tests_summary=tests_summary)

    if dry_run:
        print("=== PROMPT QUE SERIA ENVIADO (dry-run) ===")
        print(prompt[:2000])
        print("...")
        return None, 0

    result = _call_reviewer_via_ollama(prompt, model=model, host=host)
    # Etapa 4 (security#13): JSON válido mas fora do formato — array nu de
    # achados (comum em modelo pequeno) vira {"findings": [...]}; o resto que não
    # é objeto é erro do reviewer (exit 1), não traceback.
    if isinstance(result, list):
        result = {"findings": result}
    if not isinstance(result, dict):
        result = {"error": f"resposta fora do formato esperado ({type(result).__name__}): "
                           f"{str(result)[:200]}"}
    if "error" in result:
        print(f"[2º-Modelo] Falha ao chamar reviewer: {result['error']}", file=sys.stderr)
        return None, 1

    findings = _normalizar_findings(result.get("findings"))
    report_md = _render_report(findings, diff_text, files)
    path = _persist_report(report_md)
    print(f"[2º-Modelo] Relatório salvo em: {path}")
    print(f"[2º-Modelo] Total: {len(findings)} achado(s)")

    has_critical = any(_normalizar_severidade(f.get("severity")) in ("critical", "high")
                       for f in findings)
    return path, (2 if has_critical else 0)


def _cli() -> int:
    p = argparse.ArgumentParser(description="Revisão por 2º modelo")
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--diff", help="Path para arquivo .patch ou .diff")
    src.add_argument("--git-diff", help="Revisão git (ex: HEAD~1, main..feature)")
    src.add_argument("--files", nargs="+", help="Lista de arquivos a revisar (full content)")
    p.add_argument("--model", help="Modelo Ollama (default: $REVIEWER_MODEL ou llama3.2:latest)")
    p.add_argument("--host", help="Host Ollama (default: $OLLAMA_LOCAL_URL ou localhost:11434)")
    p.add_argument("--dry-run", action="store_true", help="Mostra prompt sem chamar LLM")
    args = p.parse_args()

    if args.diff:
        diff_text = Path(args.diff).read_text(encoding="utf-8")
    elif args.git_diff:
        diff_text = _get_diff_via_git(args.git_diff)
        if diff_text is None:
            print(f"[2º-Modelo] Falha ao obter `git diff {args.git_diff}` "
                  f"(repositório {_V1_ROOT}) — nada foi revisado.", file=sys.stderr)
            return 1
    else:
        # --files: monta um pseudo-diff de "+ tudo" para revisão
        diff_parts = []
        for f in args.files:
            content = Path(f).read_text(encoding="utf-8", errors="ignore")
            diff_parts.append(f"--- /dev/null\n+++ b/{f}\n" +
                              "\n".join("+" + ln for ln in content.splitlines()))
        diff_text = "\n".join(diff_parts)

    _, code = run_review(diff_text, model=args.model, host=args.host, dry_run=args.dry_run)
    return code


if __name__ == "__main__":
    sys.exit(_cli())
