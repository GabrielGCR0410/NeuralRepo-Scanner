"""Sprint 58 — repo-validator portado para o backend (agnóstico ao modelo).

Validação DINÂMICA de repositórios: clona (cache isolado), detecta stack, propõe um
plano de testes, e — APÓS aprovação humana — instala e roda testes/lint em sandbox,
coleta métricas e dá um veredito. Complementa a análise ESTÁTICA do sistema.

Diferente das demais capacidades, este EXECUTA código de terceiro. Por isso cruza a
linha "estático→executa" do sistema (air-gapped por padrão) e é gateado em dois eixos,
ambos OPT-IN (default OFF):
  - `VALIDATOR_ALLOW_NETWORK` — libera o clone/instalação (precisam de rede).
  - `VALIDATOR_ALLOW_EXEC` — libera rodar install/testes do alvo.
Sem as flags, a capacidade faz só discovery + plano (seguro, offline).

Gate humano (Fase 3 do SKILL.md "PARE AQUI"): `planejar()` devolve o plano e PARA;
`executar()` só roda com `aprovado=True`. Execução sempre via `run_external_tool`
(sem shell, timeout, env mínimo sem segredos) com `cwd` = a pasta do repo: o clone
(contido no cache isolado) ou a pasta LOCAL informada, validada no lugar (fluxo
intencional da UI). `repo_dir` vazio e a própria instalação do NeuralRepo são
recusados; o cleanup só apaga dentro do cache (achado services-misc#7).

Partes LLM (resumo de stack, plano, veredito) usam `config.modelo_validator()` →
Ollama + fallback (nunca cloud).
"""
from __future__ import annotations

import logging
import os
import re
import threading
import time
from pathlib import Path

import backend.config as config
from backend.unpackers.decompilers.external_tool import run_external_tool, force_clean_dir, which_tool

logger = logging.getLogger(__name__)


# ----------------------------- gates opt-in -----------------------------

def _flag(nome: str) -> bool:
    return os.getenv(nome, "").strip().lower() in ("1", "true", "yes", "on")


def exec_permitido() -> bool:
    """Execução do alvo (install/testes) — default OFF (air-gapped)."""
    return _flag("VALIDATOR_ALLOW_EXEC")


def rede_permitida() -> bool:
    """Rede (clone/instalação de deps) — default OFF (air-gapped)."""
    return _flag("VALIDATOR_ALLOW_NETWORK")


# ----------------------------- clone / cache (A1) -----------------------

_ALVO_URL_RE = re.compile(r"github\.com[:/]+([\w.-]+)/([\w.-]+?)(?:\.git)?/?$", re.IGNORECASE)
_ALVO_CURTO_RE = re.compile(r"^([\w.-]+)/([\w.-]+?)(?:\.git)?$")


def normalizar_alvo(entrada: str):
    """(owner, repo) de `owner/repo`, URL `github.com/owner/repo(.git)` ou
    `git@github.com:owner/repo.git`. `(None, None)` se não reconhecer."""
    entrada = (entrada or "").strip()
    if not entrada:
        return (None, None)
    m = _ALVO_URL_RE.search(entrada)
    if m:
        return (m.group(1), m.group(2))
    m = _ALVO_CURTO_RE.match(entrada)
    if m and "/" in entrada and " " not in entrada:
        return (m.group(1), m.group(2))
    return (None, None)


def cache_base() -> Path:
    """Raiz do cache isolado de clones. `VALIDATOR_CACHE_DIR` ou
    `<_v1>/_validator_cache`. Criada sob demanda."""
    raw = os.getenv("VALIDATOR_CACHE_DIR", "").strip()
    base = Path(raw) if raw else Path(__file__).resolve().parents[2] / "_validator_cache"
    base.mkdir(parents=True, exist_ok=True)
    return base


def clonar(entrada: str, *, atualizar: bool = False, timeout: int = 300) -> dict:
    """Clone raso (`--depth 1`) para o cache isolado. Gateado por `rede_permitida()`.
    Reusa o cache se já existe (salvo `atualizar`). Destino sempre contido em `cache_base()`."""
    if not rede_permitida():
        return {"status": "bloqueado",
                "motivo": "rede desabilitada — defina VALIDATOR_ALLOW_NETWORK=true para clonar"}
    owner, repo = normalizar_alvo(entrada)
    if not owner or not repo:
        return {"status": "erro", "motivo": "alvo inválido (use owner/repo ou URL do GitHub)"}
    base = cache_base()
    dest = (base / f"{owner}-{repo}").resolve()
    if not caminho_contido(dest, base):
        return {"status": "erro", "motivo": "destino fora do cache (containment)"}
    if dest.is_dir() and not atualizar:
        return {"status": "reuso", "repo_dir": str(dest), "owner": owner, "repo": repo, "reused": True}
    if atualizar:
        # `git clone` num destino existente e não vazio aborta ("already exists and is not
        # an empty directory"): o "atualizar" nunca funcionava (achado services-misc#25).
        # Reclona do zero — `dest` já foi validado como contido no cache.
        force_clean_dir(dest)
    url = f"https://github.com/{owner}/{repo}.git"
    res = run_external_tool(["git", "clone", "--depth", "1", url, str(dest)], timeout=timeout)
    if not res.ok:
        return {"status": "erro", "motivo": f"clone falhou: {res.error or (res.stderr or '')[:200]}"}
    return {"status": "ok", "repo_dir": str(dest), "owner": owner, "repo": repo, "reused": False}


# ----------------------------- containment ------------------------------

def caminho_contido(alvo: str | os.PathLike, base: str | os.PathLike) -> bool:
    """`True` se `alvo` (realpath) está contido em `base` (realpath). Usado no destino
    do clone e no cleanup (nunca fora do cache isolado) e para recusar a própria
    instalação como `cwd` da execução."""
    try:
        a = os.path.realpath(str(alvo))
        b = os.path.realpath(str(base))
    except OSError:
        return False
    return a == b or a.startswith(b + os.sep)


# ----------------------------- discovery --------------------------------

def _ler_package_json(repo: Path) -> dict:
    """`package.json` do alvo como dict — `{}` se ausente, ilegível ou torto.

    O repo é de terceiro: JSON válido que não é objeto (`[1,2]`, `null`, `"x"`) dava
    AttributeError no `.get` e o /api/validate/plan respondia 500 (achado
    services-misc#20). Manifesto torto degrada para "sem deps/scripts"."""
    try:
        import json
        pkg = json.loads((repo / "package.json").read_text(encoding="utf-8", errors="ignore"))
    except (ValueError, OSError):
        return {}
    return pkg if isinstance(pkg, dict) else {}


def _campo_dict(pkg: dict, chave: str) -> dict:
    """`pkg[chave]` só se for objeto (`dependencies`/`scripts` em lista/string → `{}`)."""
    valor = pkg.get(chave)
    return valor if isinstance(valor, dict) else {}


def detectar_stack(repo_dir: str | os.PathLike) -> dict:
    """Detecção DETERMINÍSTICA (sem LLM) de linguagem, package manager, framework
    de teste, container e CI — pelos manifests/arquivos do repo."""
    repo = Path(repo_dir)
    stack = {
        "linguagem": "desconhecida", "package_manager": None, "test_framework": None,
        "container": False, "ci": False,
    }
    if not repo.is_dir():
        return stack
    nomes = {p.name for p in repo.iterdir() if p.is_file()}

    if "package.json" in nomes:
        stack["linguagem"] = "javascript/typescript"
        stack["package_manager"] = (
            "pnpm" if (repo / "pnpm-lock.yaml").exists()
            else "yarn" if (repo / "yarn.lock").exists()
            else "npm"
        )
        pkg = _ler_package_json(repo)
        blob = " ".join(_campo_dict(pkg, "devDependencies")) + " " + \
               " ".join(_campo_dict(pkg, "dependencies"))
        for fw in ("vitest", "jest", "mocha", "playwright"):
            if fw in blob:
                stack["test_framework"] = fw
                break
    elif {"pyproject.toml", "requirements.txt", "setup.py"} & nomes:
        stack["linguagem"] = "python"
        stack["package_manager"] = "poetry" if (repo / "poetry.lock").exists() else "pip"
        stack["test_framework"] = "pytest"
    elif "go.mod" in nomes:
        stack["linguagem"], stack["package_manager"], stack["test_framework"] = "go", "go", "go test"
    elif "Cargo.toml" in nomes:
        stack["linguagem"], stack["package_manager"], stack["test_framework"] = "rust", "cargo", "cargo test"
    elif "pom.xml" in nomes:
        stack["linguagem"], stack["package_manager"] = "java", "maven"

    stack["container"] = (repo / "Dockerfile").exists() or (repo / "docker-compose.yml").exists()
    stack["ci"] = (repo / ".github" / "workflows").is_dir() or (repo / ".gitlab-ci.yml").exists()
    return stack


# ----------------------------- plano (LLM) ------------------------------

def gerar_plano(stack: dict, resumo: str = "") -> str:
    """Plano de testes em Markdown, gerado pela camada LLM agnóstica do sistema."""
    from backend.reversa_agents import _call_ollama_text
    prompt = (
        "Você é um engenheiro de QA. Com base na stack detectada de um repositório, "
        "proponha um PLANO DE VALIDAÇÃO em Markdown (instalação isolada, testes a "
        "executar com comando e o que validam, métricas a coletar, riscos).\n\n"
        f"Stack: {stack}\nResumo: {resumo[:500]}\n\nResponda só com o Markdown do plano."
    )
    out = _call_ollama_text(prompt, model=config.modelo_validator())
    return out if isinstance(out, str) and out.strip() else _plano_fallback(stack)


def _plano_fallback(stack: dict) -> str:
    """Plano mínimo determinístico (LLM indisponível) — degradação honesta."""
    return (
        f"## Plano de Validação (fallback)\n\n- Linguagem: {stack.get('linguagem')}\n"
        f"- Package manager: {stack.get('package_manager')}\n"
        f"- Framework de teste: {stack.get('test_framework')}\n\n"
        "1. Instalar deps em ambiente isolado\n2. Lint/type check\n3. Testes unitários + coverage\n"
        "4. Build\n5. Audit de segurança\n"
    )


# ----------------------------- veredito ---------------------------------

def veredito(metrics: dict) -> str:
    """Veredito pelos critérios do SKILL.md. `metrics`: {installed, build_success,
    tests_pass, tests_total, coverage, vulns_critical, vulns_high, vulns_sem_severidade}."""
    if not metrics.get("installed", False):
        return "UNABLE TO VALIDATE"
    total = metrics.get("tests_total") or 0
    taxa = (metrics.get("tests_pass", 0) / total * 100) if total else 0
    cov = metrics.get("coverage") or 0
    crit = metrics.get("vulns_critical") or 0
    high = metrics.get("vulns_high") or 0
    # Vuln de severidade desconhecida (pip-audit não informa): não dá para afirmar
    # "sem high/critical" → bloqueia RECOMMENDED; mas também não prova critical → não
    # força NOT RECOMMENDED (decisão documentada em `_parse_vulns`).
    sem_sev = metrics.get("vulns_sem_severidade") or 0
    build = metrics.get("build_success", True)

    if not build or crit > 0:
        return "NOT RECOMMENDED"
    if not total:
        # Os testes rodaram (build ok), mas nenhuma contagem saiu da saída (formato não
        # reconhecido, ou repo sem teste nenhum): sem taxa não há base para reprovar — é
        # o "não foi possível rodar testes" do SKILL.md (achado services-misc#10).
        return "UNABLE TO VALIDATE"
    if taxa < 70:
        return "NOT RECOMMENDED"
    if taxa >= 90 and cov >= 70 and high == 0 and sem_sev == 0:
        return "RECOMMENDED"
    if taxa >= 70 and cov >= 40:
        return "CONDITIONAL"
    return "NOT RECOMMENDED"


# ----------------------------- orquestração -----------------------------

_MOTIVO_REPO_VAZIO = "repo_dir vazio — informe a pasta local ou o owner/repo do GitHub"


def _ler_readme(repo: Path, *, max_chars: int = 2000) -> str:
    """Primeiros chars do README (discovery mais rico p/ o plano). Best-effort."""
    for nome in ("README.md", "README.rst", "README.txt", "readme.md"):
        p = repo / nome
        if p.exists():
            try:
                return p.read_text(encoding="utf-8", errors="ignore")[:max_chars]
            except OSError:
                return ""
    return ""


def planejar(repo_dir: str | os.PathLike, *, resumo: str = "") -> dict:
    """Discovery + plano. NÃO executa testes (gate humano). Se `repo_dir` for uma
    URL/owner-repo (não um dir local), CLONA para o cache (quando rede on) e planeja
    sobre o clone. Seguro/offline quando aponta para dir local."""
    if not str(repo_dir or "").strip():
        # Path('') é '.': o plano saía sobre o CWD do servidor (achado services-misc#7).
        return {"status": "erro", "motivo": _MOTIVO_REPO_VAZIO}
    repo = Path(repo_dir)
    clone_info = None
    if not repo.is_dir():
        owner, _name = normalizar_alvo(str(repo_dir))
        if owner:
            clone_info = clonar(str(repo_dir))
            if clone_info.get("status") in ("ok", "reuso"):
                repo = Path(clone_info["repo_dir"])
            else:
                return {"status": "erro", "motivo": clone_info.get("motivo", "clone falhou"),
                        "clone": clone_info}
        else:
            return {"status": "erro", "motivo": "repo_dir inexistente (ou alvo inválido)"}
    stack = detectar_stack(repo)
    plano = gerar_plano(stack, resumo or _ler_readme(repo))
    return {"status": "plano_pronto", "stack": stack, "plano_md": plano, "repo_dir": str(repo),
            "clone": clone_info,
            "aviso": ("Aprove o plano (gate humano) e habilite VALIDATOR_ALLOW_EXEC e "
                      "VALIDATOR_ALLOW_NETWORK para executar.")}


def _ler_scripts_perigosos(repo: Path) -> list[str]:
    """Lê os scripts de install/build do alvo ANTES de executar (regra 7 do SKILL.md):
    devolve trechos relevantes para o operador inspecionar."""
    achados = []
    if (repo / "package.json").exists():
        scripts = _campo_dict(_ler_package_json(repo), "scripts")
        for nome in ("preinstall", "postinstall", "prepare", "build"):
            if nome in scripts:
                achados.append(f"package.json[{nome}]: {scripts[nome]}")
    return achados


def executar(repo_dir: str | os.PathLike, *, aprovado: bool = False,
             timeout: int = 600, on_progress=None) -> dict:
    """Roda install + testes em sandbox APÓS aprovação. Bloqueado se `aprovado`
    for falso, se `VALIDATOR_ALLOW_EXEC` estiver off ou se `VALIDATOR_ALLOW_NETWORK`
    estiver off (o install de deps e o audit precisam de rede). `cwd` = a pasta do repo
    (clone no cache ou pasta local); nunca vazio nem a própria instalação."""
    if not aprovado:
        return {"status": "bloqueado", "motivo": "plano não aprovado (gate humano obrigatório)"}
    if not exec_permitido():
        return {"status": "bloqueado",
                "motivo": "execução desabilitada — defina VALIDATOR_ALLOW_EXEC=true para liberar"}
    if not str(repo_dir or "").strip():
        # Path('').resolve() é o CWD do servidor: venv + `pip install -e .` rodavam na
        # raiz da própria v1 (achado services-misc#7).
        return {"status": "erro", "motivo": _MOTIVO_REPO_VAZIO}
    base = Path(repo_dir).resolve()
    if not base.is_dir():
        return {"status": "erro", "motivo": "repo_dir inexistente"}
    # Pasta local é validada NO LUGAR (intencional); o que nunca vira cwd de install/testes
    # de terceiro é a própria instalação do NeuralRepo nem uma pasta que a contenha. Antes
    # o check era `caminho_contido(base, base)` — sempre True (achado services-misc#7).
    if caminho_contido(config.V1_ROOT, base):
        return {"status": "erro",
                "motivo": "repo_dir é a própria instalação do NeuralRepo (ou a contém) — recusado"}

    stack = detectar_stack(base)
    scripts = _ler_scripts_perigosos(base)
    metrics = {"installed": False, "build_success": False,
               "tests_pass": 0, "tests_total": 0, "coverage": 0,
               "vulns_critical": 0, "vulns_high": 0, "vulns_sem_severidade": 0,
               "lint_ok": None, "audit_ok": False}
    logs: dict = {}

    steps = _plano_execucao(stack, base)
    if not steps:
        return {"status": "sem_suporte", "motivo": f"stack '{stack.get('linguagem')}' sem receita de execução",
                "stack": stack, "scripts_inspecionados": scripts}
    if not rede_permitida():
        # Toda receita começa pelo install de deps (PyPI/npm/proxy Go/crates.io) e o audit
        # consulta serviços online — é o que VALIDATOR_ALLOW_NETWORK libera. Antes só o
        # EXEC era checado e, com a rede OFF, tudo isso rodava mesmo assim (achado
        # services-misc#8). Sem install as demais etapas nem rodariam: bloqueia antes.
        return {"status": "bloqueado",
                "motivo": ("rede desabilitada — instalar as dependências e o audit precisam de rede; "
                           "defina VALIDATOR_ALLOW_NETWORK=true (além de VALIDATOR_ALLOW_EXEC)"),
                "stack": stack, "scripts_inspecionados": scripts}

    instalou = False
    for nome, cmd in steps:
        # Etapas pós-install só rodam se o install deu certo (evita ruído/erro em cascata).
        if nome in ("tooling", "lint", "test", "coverage", "audit") and not instalou:
            continue
        if on_progress:
            try:
                on_progress(f"validator: {nome}")
            except Exception:  # noqa: BLE001
                pass
        res = run_external_tool(cmd, cwd=base, timeout=timeout)
        # O motivo de falhas sem saída (executável não encontrado, timeout...) também vai
        # para o log — antes ficava vazio e nada explicava o "UNABLE TO VALIDATE"
        # (achado services-misc#4).
        erro = f"[erro] {cmd[0]}: {res.error}\n" if res.error else ""
        logs[nome] = (erro + res.stdout + res.stderr)[:4000]
        if nome == "venv":
            continue
        if nome == "install":
            instalou = res.ok
            metrics["installed"] = res.ok
        elif nome == "lint":
            metrics["lint_ok"] = res.ok
        elif nome == "test":
            metrics.update(_parse_metricas(res.stdout + res.stderr))
            metrics["build_success"] = res.ok or metrics["tests_total"] > 0
        elif nome == "coverage":
            metrics.update(_parse_cobertura_total(res.stdout))
        elif nome == "audit":
            # SÓ o stdout: é lá que pip-audit/npm audit escrevem o JSON. O stderr (o
            # pip-audit SEMPRE imprime o resumo "Found N known vulnerabilities..." ali)
            # fica só no log — concatená-lo quebrava o json.loads e a auditoria dava
            # sempre 0/0 (achado services-misc#0). `audit_ok` vem do parse: só é True
            # se a saída for um relatório reconhecido.
            metrics.update(_parse_vulns(res.stdout))

    return {"status": "ok", "stack": stack, "metrics": metrics,
            "veredito": veredito(metrics), "logs": logs, "scripts_inspecionados": scripts}


# Perfil de cobertura do Go, relativo ao repo (cwd das etapas) — como o `.validator-venv`.
_PERFIL_COBERTURA_GO = ".validator-cover.out"


def _venv_python(base: str | os.PathLike) -> str:
    """Caminho do python do `.validator-venv` sob `base` (install isolado, A2)."""
    base = Path(base)
    if os.name == "nt":
        return str(base / ".validator-venv" / "Scripts" / "python.exe")
    return str(base / ".validator-venv" / "bin" / "python")


def _resolver_exe(nome: str) -> str:
    """Caminho ABSOLUTO do executável `nome` achado no PATH (ou o próprio `nome`).

    No Windows, npm/npx/pnpm/yarn são shims `.cmd`: com `shell=False` o CreateProcess
    só tenta `<nome>.exe` e TODA etapa JS/TS falhava com FileNotFoundError (achado
    services-misc#4). `which_tool` (→ `shutil.which`) respeita o PATHEXT e acha o
    `.cmd`, que o Windows executa pelo caminho completo sem `shell=True`. O `.cmd` passa
    pelo cmd.exe, então só é seguro com args CONSTANTES — é o caso das etapas JS (nada
    do repo alvo vira argumento). Não achou → devolve `nome` e o erro vai para o log.
    """
    achado = which_tool(nome) if nome else None
    return os.path.abspath(achado) if achado else nome


def _plano_execucao(stack: dict, base: str | os.PathLike) -> list[tuple[str, list[str]]]:
    """Etapas ORDENADas (nome, cmd) por linguagem — listas de args, nunca shell.
    Python cria um venv e usa o python DELE (isolamento real). Inclui lint, coverage
    e audit de vulnerabilidades."""
    lang = stack.get("linguagem", "")
    if lang.startswith("python"):
        vp = _venv_python(base)
        return [
            ("venv", ["python", "-m", "venv", ".validator-venv"]),
            ("install", [vp, "-m", "pip", "install", "-e", "."]),
            # Ferramentaria de teste/lint/audit NO venv — sem isto o `python -m pytest`
            # falha ("No module named pytest") em repos que não declaram dev-deps, e a
            # validação degrada para 0/0 (falso negativo). Achado do E2E (Sprint 58.2 C3).
            ("tooling", [vp, "-m", "pip", "install", "pytest", "pytest-cov", "ruff", "pip-audit"]),
            ("lint", [vp, "-m", "ruff", "check", "."]),
            ("test", [vp, "-m", "pytest", "--cov=.", "--cov-report=term-missing", "--tb=short", "-q"]),
            ("audit", [vp, "-m", "pip_audit", "-f", "json"]),
        ]
    if "javascript" in lang:
        pm = _resolver_exe(stack.get("package_manager", "npm"))
        npx, npm = _resolver_exe("npx"), _resolver_exe("npm")
        return [
            ("install", [pm, "install"]),
            ("lint", [npx, "eslint", "."]),
            ("test", [pm, "test"]),
            ("audit", [npm, "audit", "--json"]),
        ]
    if lang == "go":
        # `-v`: sem ele o `go test` não imprime contagem nenhuma (só "ok <pacote>"), e a
        # cobertura dele é POR PACOTE — o TOTAL ponderado por statements sai do perfil
        # via `go tool cover -func` (achado services-misc#10).
        return [("install", ["go", "mod", "download"]), ("lint", ["go", "vet", "./..."]),
                ("test", ["go", "test", "./...", "-v", f"-coverprofile={_PERFIL_COBERTURA_GO}"]),
                ("coverage", ["go", "tool", "cover", f"-func={_PERFIL_COBERTURA_GO}"])]
    if lang == "rust":
        return [("install", ["cargo", "build"]), ("lint", ["cargo", "clippy"]),
                ("test", ["cargo", "test"])]
    return []


def _parse_vulns(saida: str) -> dict:
    """Extrai as vulns do relatório JSON de `npm audit --json` ou `pip-audit -f json`.

    Recebe SÓ o stdout da ferramenta (onde as duas escrevem o JSON; avisos e o resumo
    do pip-audit vão para o stderr). Devolve `vulns_critical`, `vulns_high`,
    `vulns_sem_severidade` e `audit_ok` — este só é True se a saída for um relatório
    RECONHECIDO. Sem relatório (ferramenta ausente, sem rede, npm sem lockfile...) os
    zeros NÃO significam "sem vulns": `audit_ok=False` e o relatório diz "(audit
    indisponível)" (degradação honesta, não inventa).

    Severidade — decisão de projeto: o npm audit informa severidade
    (`metadata.vulnerabilities.{critical,high,...}`); o pip-audit NÃO (cada dep traz
    `vulns: [{id, fix_versions, aliases, description}]`, sem severidade/CVSS). Em vez de
    rotular essas vulns como "high" (severidade inventada), elas são contadas em
    `vulns_sem_severidade`, que o `veredito()` trata como bloqueio de RECOMMENDED sem
    forçar NOT RECOMMENDED.
    """
    vazio = {"vulns_critical": 0, "vulns_high": 0, "vulns_sem_severidade": 0, "audit_ok": False}
    try:
        data = __import__("json").loads(saida)
    except (ValueError, TypeError):
        return vazio
    # npm audit --json: metadata.vulnerabilities.{critical,high}
    if isinstance(data, dict):
        meta = data.get("metadata")
        v = meta.get("vulnerabilities") if isinstance(meta, dict) else None
        if isinstance(v, dict) and v:
            return {**vazio, "vulns_critical": int(v.get("critical") or 0),
                    "vulns_high": int(v.get("high") or 0), "audit_ok": True}
    # pip-audit -f json (2.x): {"dependencies": [{name, version, vulns: [...]} | {name,
    # skip_reason}], "fixes": [...]}; o 1.x emitia a lista de deps direto.
    deps = data.get("dependencies") if isinstance(data, dict) else data
    if not isinstance(deps, list) or not all(isinstance(d, dict) for d in deps):
        return vazio
    sem_sev = sum(len(d["vulns"]) for d in deps if isinstance(d.get("vulns"), list))
    return {**vazio, "vulns_sem_severidade": sem_sev, "audit_ok": True}


# ----------------------------- relatório + histórico (A4) ---------------

def render_report_md(resultado: dict) -> str:
    """REPORT.md no formato do SKILL.md: veredito + tabela de métricas + notas."""
    m = resultado.get("metrics", {}) or {}
    total = m.get("tests_total") or 0
    taxa = f"{m.get('tests_pass', 0)}/{total}" + (
        f" ({round(m.get('tests_pass', 0) / total * 100)}%)" if total else "")
    sem_sev = m.get("vulns_sem_severidade") or 0
    txt_sem_sev = f" / {sem_sev} sem severidade (pip-audit não informa)" if sem_sev else ""
    linhas = [
        f"# Validação: {resultado.get('repo') or resultado.get('stack', {}).get('linguagem', '?')}",
        "",
        f"## Veredito: {resultado.get('veredito', '?')}",
        "",
        "| Métrica | Resultado |",
        "|---|---|",
        f"| Testes | {taxa} |",
        f"| Coverage | {m.get('coverage', 0)}% |",
        f"| Build | {'ok' if m.get('build_success') else 'falha'} |",
        f"| Lint | {'ok' if m.get('lint_ok') else ('—' if m.get('lint_ok') is None else 'erros')} |",
        f"| Vulnerabilidades | {m.get('vulns_critical', 0)} critical / {m.get('vulns_high', 0)} high"
        f"{txt_sem_sev}{'' if m.get('audit_ok') else ' (audit indisponível)'} |",
        f"| Instalou | {'sim' if m.get('installed') else 'não'} |",
    ]
    scripts = resultado.get("scripts_inspecionados") or []
    if scripts:
        linhas += ["", "### Scripts inspecionados (antes de executar)", ""]
        linhas += [f"- `{s}`" for s in scripts]
    return "\n".join(linhas) + "\n"


def historico_path() -> Path:
    return cache_base() / "evaluations.json"


# Serializa leitura e read-modify-write do histórico: as validações em background
# rodam no threadpool e podem terminar juntas (achado services-misc#15). RLock porque
# a gravação relê o arquivo dentro da mesma seção.
_HISTORICO_LOCK = threading.RLock()


def ler_historico() -> list:
    p = historico_path()
    with _HISTORICO_LOCK:
        if not p.exists():
            return []
        try:
            import json
            data = json.loads(p.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except (ValueError, OSError):
            return []


def _gravar_atomico(p: Path, texto: str) -> bool:
    """Grava `texto` num temporário ao lado e troca por `os.replace` — quem lê vê o
    arquivo antigo OU o novo, nunca um truncado (o `write_text` direto truncava antes
    de escrever). No Windows o replace falha enquanto outro processo (antivírus,
    editor) segura o arquivo: tenta de novo algumas vezes."""
    tmp = p.with_name(f".{p.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(texto, encoding="utf-8")
        for tentativa in range(5):
            try:
                os.replace(tmp, p)
                return True
            except PermissionError:
                if tentativa == 4:
                    raise
                time.sleep(0.05)
    except OSError as e:
        logger.warning(f"[validator] histórico não gravado ({p}): {e}")
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
    return False


def _preservar_ilegivel(p: Path) -> bool:
    """Tira do caminho um histórico que não é uma lista JSON válida, SEM apagá-lo:
    vira `evaluations.corrompido-<data>.json` ao lado (recuperável à mão)."""
    carimbo = time.strftime("%Y%m%d-%H%M%S")
    destino = p.with_name(f"{p.stem}.corrompido-{carimbo}{p.suffix}")
    n = 1
    while destino.exists():
        n += 1
        destino = p.with_name(f"{p.stem}.corrompido-{carimbo}-{n}{p.suffix}")
    try:
        os.replace(p, destino)
    except OSError as e:
        logger.warning(f"[validator] histórico ilegível {p} não pôde ser preservado: {e}")
        return False
    logger.warning(f"[validator] histórico ilegível preservado em {destino}; recomeçando a lista")
    return True


def registrar_avaliacao(entry: dict) -> None:
    """Append fail-secure no `evaluations.json` (histórico p/ comparação futura).

    Sob lock e com gravação atômica: antes, duas validações terminando juntas perdiam
    entradas, e uma leitura rasgada (ou arquivo corrompido) virava `[]` e a gravação
    seguinte apagava todo o histórico (achado services-misc#15). Histórico ilegível
    agora é preservado ao lado (`_preservar_ilegivel`), nunca sobrescrito; se nem isso
    der (arquivo travado), a entrada nova é que fica de fora."""
    import json
    p = historico_path()
    with _HISTORICO_LOCK:
        hist: list = []
        if p.exists():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except OSError as e:
                logger.warning(f"[validator] histórico ilegível ({p}): {e}; entrada não gravada")
                return
            except ValueError:
                data = None
            if isinstance(data, list):
                hist = data
            elif not _preservar_ilegivel(p):
                return
        hist.append(dict(entry or {}))
        _gravar_atomico(p, json.dumps(hist, indent=2, ensure_ascii=False))


def comparar_md(historico: list) -> str:
    """Tabela comparativa lado a lado das avaliações do histórico."""
    if not historico:
        return "## Comparação\n\n_Sem avaliações no histórico._\n"
    linhas = ["## Comparação de repositórios avaliados", "",
              "| Repo | Veredito | Testes | Coverage | Vulns (crit/high) |", "|---|---|---|---|---|"]
    for e in historico:
        m = e.get("metrics", {}) or {}
        tot = m.get("tests_total") or 0
        testes = f"{m.get('tests_pass', 0)}/{tot}" if tot else "—"
        sem_sev = m.get("vulns_sem_severidade") or 0
        txt_sem_sev = f" (+{sem_sev} sem severidade)" if sem_sev else ""
        linhas.append(
            f"| {e.get('repo', '?')} | {e.get('verdict', e.get('veredito', '?'))} | {testes} | "
            f"{m.get('coverage', 0)}% | {m.get('vulns_critical', 0)}/{m.get('vulns_high', 0)}"
            f"{txt_sem_sev} |")
    return "\n".join(linhas) + "\n"


def limpar(repo_dir: str | os.PathLike) -> dict:
    """Cleanup (Fase 7): remove um dir DENTRO do cache isolado. Containment estrito
    (nunca apaga fora do cache, nem o próprio root do cache)."""
    base = cache_base().resolve()
    alvo = Path(repo_dir).resolve()
    if alvo == base or not caminho_contido(alvo, base):
        return {"status": "erro", "motivo": "alvo fora do cache (containment) — não removido"}
    force_clean_dir(alvo)
    return {"status": "ok", "removido": str(alvo)}


def _parse_metricas(saida: str) -> dict:
    """Extrai métricas best-effort de saídas comuns (pytest/jest/cargo/go). No Go só a
    contagem: a cobertura total vem da etapa `coverage` (`_parse_cobertura_total`)."""
    out = {}
    # pytest: "X passed", "Y failed"
    p = re.search(r"(\d+) passed", saida)
    f = re.search(r"(\d+) failed", saida)
    # pytest: erros de setup/teardown/coleta saem À PARTE ("3 passed, 2 errors in 0.37s")
    # e são testes que não passaram — fora do total, a taxa inflava (achado
    # services-misc#19). Só na linha de resumo (termina em "in <tempo>s"), para não
    # contar um "N errors" qualquer do log.
    e = re.search(r"(?m)^.*\b(\d+) errors?\b.*\bin [\d.]+s\b", saida)
    passed = int(p.group(1)) if p else 0
    failed = (int(f.group(1)) if f else 0) + (int(e.group(1)) if e else 0)
    if not (passed or failed):
        # go test -v (achado services-misc#10): conta os testes de NÍVEL SUPERIOR ("---
        # PASS: TestX" na coluna 0; os subtestes vêm indentados e a falha deles já reprova
        # o pai) e cada pacote que nem compilou ("FAIL <pacote> [build failed]") como 1
        # falha — os testes dele não rodaram.
        passed = len(re.findall(r"(?m)^--- PASS: ", saida))
        failed = (len(re.findall(r"(?m)^--- FAIL: ", saida))
                  + len(re.findall(r"(?m)^FAIL\s+\S+\s+\[(?:build|setup) failed\]", saida)))
    if passed or failed:
        out["tests_pass"] = passed
        out["tests_total"] = passed + failed
    # coverage do pytest-cov: a linha "TOTAL  <stmts> <miss>  <N>%" (não a última
    # linha, que costuma ser o "N passed in Xs" do pytest). Achado do E2E (C3): o
    # parse antigo pegava a última linha e perdia a cobertura → 0 → veredito travava.
    total = re.search(r"(?m)^TOTAL\b.*?(\d{1,3})%", saida)
    cov = re.search(r"(?:coverage|cov)[^\d]{0,12}(\d{1,3})%", saida, re.IGNORECASE)
    ultima = re.search(r"(\d+)%\s*$", saida.strip().splitlines()[-1]) if saida.strip() else None
    if total:
        out["coverage"] = int(total.group(1))
    elif cov:
        out["coverage"] = int(cov.group(1))
    elif ultima:
        out["coverage"] = int(ultima.group(1))
    return out


def _parse_cobertura_total(saida: str) -> dict:
    """Cobertura TOTAL do `go tool cover -func=<perfil>` — a última linha é
    "total:  (statements)  81.3%" (ponderada por statements, 1 casa decimal).
    Sem essa linha (perfil ausente, ferramenta falhou) não mexe na cobertura."""
    m = re.search(r"(?m)^total:\s+\(statements\)\s+(\d{1,3}(?:\.\d+)?)%", saida or "")
    return {"coverage": float(m.group(1))} if m else {}
