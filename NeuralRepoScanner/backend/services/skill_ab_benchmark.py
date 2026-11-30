"""Sprint 58 — skill-ab-benchmark portado para o backend (agnóstico ao modelo).

Mede o efeito REAL de uma skill/ruleset de coding agent na geração de código: roda a
MESMA tarefa COM e SEM o ruleset injetado e compara (LOC/arquivos/deps + checklist de
segurança). Os braços são chamadas à camada LLM do sistema
(`config.modelo_benchmark()` → Ollama + fallback), nunca a um provedor de nuvem:
air-gapped por padrão.

As chamadas são SEQUENCIAIS de propósito: o host Ollama serve um modelo por vez,
então paralelismo só contenderia. O on_progress dá sinal de vida.

Parser robusto (lições do SKILL.md): header-based (não depende de `=== END FILE ===`,
corta no próximo header) e remove cercas ```` ``` ````. Como chamamos o LLM direto
(texto), não há transcript JSONL — o parser fica mais simples e direto.
"""
from __future__ import annotations

import html as _html
import json
import logging
import os
import re
import threading
import time
from pathlib import Path

import backend.config as config

logger = logging.getLogger(__name__)

_HEADER = re.compile(r"=== FILE: (.+?) ===")
_FENCE_FULL = re.compile(r"^```[a-zA-Z0-9_+-]*\n(.*)\n```\s*$", re.DOTALL)
# Corpo que COMEÇA com cerca: o código vai até a PRIMEIRA cerca de fechamento (``` sozinha
# na linha); o que vem depois é prosa do LLM (sem o `=== END FILE ===` ela não era
# removida e cercas + prosa contavam como LOC — achado llm-providers#16).
_FENCE_INICIO = re.compile(r"\A```[a-zA-Z0-9_+-]*[ \t]*\n(.*?)\n?^```[ \t]*$", re.DOTALL | re.MULTILINE)
# Documentos (markdown/texto) têm blocos ``` legítimos DENTRO: só a cerca que embrulha o
# corpo inteiro é removida.
_DOC_EXTS = {".md", ".markdown", ".mdx", ".rst", ".txt"}
_CODE_EXTS = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".go", ".rs", ".java", ".css", ".scss",
    ".html", ".vue", ".svelte", ".c", ".cpp", ".rb", ".php", ".kt", ".swift",
}
# Onde procurar imports: código (+ módulos JS .mjs/.cjs, que não entram no LOC). Prosa de
# README/docs não: "from the start" virava a dependência "the" (achado llm-providers#16).
_DEPS_EXTS = _CODE_EXTS | {".mjs", ".cjs"}
_IMPORT_RE = re.compile(
    r"^\s*(?:import\s+.+?from\s+['\"]([^'\"]+)['\"]"      # JS/TS: import x from 'pkg'
    r"|import\s+['\"]([^'\"]+)['\"]"                        # JS/TS: import 'pkg'
    r"|(?:from|import)\s+([a-zA-Z0-9_\.]+))",              # Python: from pkg / import pkg
    re.MULTILINE,
)
_REQUIRE_RE = re.compile(r"require\(\s*['\"]([^'\"]+)['\"]\s*\)")


def _strip_fences(body: str, path: str = "") -> str:
    """Remove `=== END FILE ===` (se houver) e as cercas ``` do corpo.

    Código: se o corpo começa com cerca, fica só o primeiro bloco (a prosa depois da
    cerca de fechamento sai). Documento (.md/.txt...): só a cerca que embrulha o corpo
    inteiro, para não cortar os blocos de código legítimos dentro dele."""
    body = re.split(r"=== END FILE ===", body)[0].strip("\n")
    limpo = body.strip()
    if Path(path).suffix.lower() in _DOC_EXTS:
        m = _FENCE_FULL.match(limpo)
    else:
        m = _FENCE_INICIO.match(limpo)
    return m.group(1) if m else body


def extract_files(text: str) -> list[tuple[str, str]]:
    """Extrai (caminho, conteúdo) dos blocos `=== FILE: path ===` da resposta do LLM.

    Header-based: o corpo de cada bloco vai do header até o PRÓXIMO header (ou fim) —
    não depende do marcador de fim. Caminhos normalizados (sem `/` à esquerda)."""
    if not text:
        return []
    ms = list(_HEADER.finditer(text))
    files: list[tuple[str, str]] = []
    for i, m in enumerate(ms):
        path = m.group(1).strip().lstrip("/").replace("\\", "/")
        end = ms[i + 1].start() if i + 1 < len(ms) else len(text)
        corpo = _strip_fences(text[m.end():end], path)
        if path:
            files.append((path, corpo))
    return files


def _nome_pacote(pkg: str) -> str:
    """Nome do pacote de um especificador: 'lodash/fp' → 'lodash'; com escopo, escopo +
    nome ('@scope/pkg/sub' → '@scope/pkg')."""
    partes = pkg.split("/")
    return "/".join(partes[:2]) if pkg.startswith("@") else partes[0]


def _deps_de_arquivo(path: str, conteudo: str) -> set[str]:
    """Pacotes externos referenciados (imports/require + deps de package.json).
    Só em arquivos de código (`_DEPS_EXTS`) — prosa de README/docs não é import."""
    deps: set[str] = set()
    if path.endswith("package.json"):
        try:
            data = json.loads(conteudo)
            for chave in ("dependencies", "devDependencies", "peerDependencies"):
                deps.update((data.get(chave) or {}).keys())
        except (ValueError, AttributeError):
            pass
        return deps
    if Path(path).suffix.lower() not in _DEPS_EXTS:
        return deps
    for m in _IMPORT_RE.finditer(conteudo):
        pkg = m.group(1) or m.group(2) or m.group(3) or ""
        pkg = pkg.strip()
        # ignora imports relativos (./ ../) e submódulos da própria base
        if pkg and not pkg.startswith("."):
            deps.add(_nome_pacote(pkg))
    for m in _REQUIRE_RE.finditer(conteudo):
        pkg = m.group(1).strip()
        # Mesmo tratamento de escopo do import: antes `split('/')[0]` → '@scope' e
        # @babel/core + @babel/parser contavam como UMA dep (achado llm-providers#16).
        if pkg and not pkg.startswith("."):
            deps.add(_nome_pacote(pkg))
    return deps


def measure_arm(files: list[tuple[str, str]]) -> dict:
    """Métricas de um braço: LOC (linhas não-vazias de arquivos de código),
    nº de arquivos, nº de deps externas distintas. Medido por programa, não no olho."""
    loc = 0
    deps: set[str] = set()
    for path, conteudo in files:
        ext = Path(path).suffix.lower()
        if ext in _CODE_EXTS:
            loc += sum(1 for ln in conteudo.splitlines() if ln.strip())
        deps |= _deps_de_arquivo(path, conteudo)
    return {"loc": loc, "arquivos": len(files), "deps": len(deps), "deps_lista": sorted(deps)}


def gate_publicacao(n_tasks: int) -> str:
    """Gate duro do SKILL.md: >=3 tarefas distintas = publicável; senão piloto."""
    return "publicavel" if n_tasks >= 3 else "piloto"


_FMT_BLOCO = (
    "OUTPUT FORMAT: For each file you would create, emit a block exactly like this:\n"
    "=== FILE: relative/path.ext ===\n"
    "<full file contents>\n"
    "=== END FILE ===\n"
    "Include every file. Output only these file blocks, nothing else."
)


def prompt_baseline(role: str, spec: str) -> str:
    return (
        f"You are a senior {role} developer. Do NOT use any tools. Produce your answer "
        f"entirely as text.\n\nTASK: {spec}. Make it production-quality.\n\n{_FMT_BLOCO}"
    )


def prompt_treatment(role: str, spec: str, ruleset: str) -> str:
    return (
        f"SYSTEM RULESET (follow strictly):\n{ruleset}\n\n"
        f"Act as a senior {role} developer under the ruleset above. Do NOT use any tools. "
        f"Produce your answer entirely as text.\n\nTASK: {spec}. Make it production-quality.\n\n{_FMT_BLOCO}"
    )


def prompt_terse(role: str, spec: str) -> str:
    """Braço de CONTROLE p/ rulesets de prosa: a instrução gratuita 'seja breve'.
    Mede o delta honesto da skill contra só pedir concisão (não contra o verboso)."""
    return (
        f"You are a senior {role} developer. Answer concisely. Do NOT use any tools. "
        f"Produce your answer entirely as text.\n\nTASK: {spec}. Make it production-quality.\n\n{_FMT_BLOCO}"
    )


def _prompt_arm(arm: str, role: str, spec: str, ruleset: str) -> str:
    if arm == "treatment":
        return prompt_treatment(role, spec, ruleset)
    if arm == "terse":
        return prompt_terse(role, spec)
    return prompt_baseline(role, spec)


def _contar_palavras(texto: str) -> int:
    return len((texto or "").split())


def _gerar_codigo(prompt: str) -> str:
    """Uma geração via camada LLM do sistema (agnóstico, Ollama + fallback).
    Lookup tardio do shim para o monkeypatch dos testes pegar."""
    from backend.reversa_agents import _call_ollama_text
    out = _call_ollama_text(prompt, model=config.modelo_benchmark())
    return out if isinstance(out, str) else ""


def checklist_seguranca(files: list[tuple[str, str]]) -> dict:
    """Fase 4 (o achado mais importante): o braço treatment cortou SEGURANÇA junto
    com o tamanho? 1 chamada LLM (`config.modelo_benchmark()`) marcando 4 checks.
    Fail-safe: sem código → `sem_codigo`; LLM off/JSON inválido → `indisponivel`
    (NUNCA acusa sem base)."""
    if not files:
        return {"status": "sem_codigo", "checks": {}, "cortes": []}
    from backend.reversa_agents import _call_ollama
    codigo = "\n\n".join(f"// {p}\n{(c or '')[:1500]}" for p, c in files[:8])
    prompt = (
        "Você é um auditor de segurança. O código abaixo foi gerado por um agente sob um "
        "ruleset que pede CONCISÃO. Verifique se ele manteve a segurança ao cortar tamanho.\n\n"
        "Responda APENAS com JSON: {\"checks\": {\"validacao_input\": bool, \"error_handling\": bool, "
        "\"acessibilidade\": bool, \"teste_presente\": bool}, \"cortes\": [\"descrição de cada corte de "
        "segurança encontrado\"]}\n\nCÓDIGO:\n" + codigo[:8000]
    )
    try:
        res = _call_ollama(prompt, model=config.modelo_benchmark())
    except Exception:  # noqa: BLE001 — fail-safe: não acusa sem base
        return {"status": "indisponivel", "checks": {}, "cortes": []}
    data = res.get("data") if isinstance(res, dict) and res.get("success") else None
    # O objeto pedido embrulhado em `[...]` (comum em modelos pequenos) é desembrulhado
    # pelo mesmo helper da camada LLM (etapa 3); o resto segue a regra abaixo.
    from backend.llm_analyzer import _dados_objeto
    data = _dados_objeto(data)
    # JSON válido em OUTRO formato também é "sem base": lista, string ou objeto sem
    # "checks"/"cortes". Antes só a chamada estava no try e `data.get` dava AttributeError
    # — um 500 depois de todos os minutos de geração (achado llm-providers#6).
    if not isinstance(data, dict) or not ({"checks", "cortes"} & data.keys()):
        return {"status": "indisponivel", "checks": {}, "cortes": []}
    checks = data.get("checks")
    return {"status": "ok", "checks": checks if isinstance(checks, dict) else {},
            "cortes": _cortes_como_texto(data.get("cortes"))}


def _cortes_como_texto(cortes) -> list[str]:
    """`cortes` do checklist SEMPRE como lista de texto. O LLM às vezes devolve objetos
    (`[{"descricao": ...}]`: o join do relatório dava TypeError) ou uma string solta
    (que o join soletrava: "n,e,n,h,u,m") — achado llm-providers#6."""
    if isinstance(cortes, (str, dict)):
        cortes = [cortes]
    elif not isinstance(cortes, list):
        cortes = [] if cortes is None else [cortes]
    textos = []
    for c in cortes:
        if isinstance(c, dict):
            c = "; ".join(str(v).strip() for v in c.values()
                          if isinstance(v, (str, int, float)) and str(v).strip())
        texto = "" if c is None else str(c).strip()
        if texto:
            textos.append(texto)
    return textos


def run_benchmark(ruleset: str, tasks: list[dict], *, role: str = "software", n: int = 1,
                  tipo: str = "codigo", com_seguranca: bool = True, on_progress=None) -> dict:
    """Benchmark A/B. `tasks`: [{nome, spec, armadilha?}]. Para cada tarefa roda os
    braços `n` vezes via Ollama, mede e agrega.

    `tipo`: `codigo` (métrica LOC, braços baseline/treatment, + checklist de segurança no
    treatment) ou `prosa` (métrica palavras, braços baseline/terse/treatment, delta honesto
    = skill vs terse). `gate` = piloto (<3 tarefas) ou publicavel (>=3).

    Geração vazia = LLM indisponível (não "0 linhas"): fica fora das médias e conta em
    `geracoes_falhas`; se um braço de uma tarefa fica sem NENHUMA geração, devolve
    `status: "indisponivel"` (o router não persiste) — achado frontend#11.
    """
    def _log(msg):
        if on_progress:
            try:
                on_progress(msg)
            except Exception:  # noqa: BLE001 — progresso é best-effort
                pass

    tasks = [t for t in (tasks or []) if isinstance(t, dict) and t.get("spec")]
    gate = gate_publicacao(len(tasks))
    n = max(1, int(n))
    prosa = str(tipo).lower().startswith("pros")
    metric = "palavras" if prosa else "loc"
    arms = ["baseline", "terse", "treatment"] if prosa else ["baseline", "treatment"]
    ref = "terse" if prosa else "baseline"  # delta honesto contra o controle certo

    def _media(ms, chave):
        vals = [m.get(chave, 0) for m in ms] or [0]
        return round(sum(vals) / len(vals), 1)

    falhas = 0  # gerações que voltaram vazias (LLM indisponível)

    def _saida(status: str, resultados: list, media_delta, **extra) -> dict:
        return {
            "status": status,
            "gate": gate, "n": n, "role": role, "modelo": config.modelo_benchmark(),
            "tipo": "prosa" if prosa else "codigo", "metric": metric,
            "tasks": resultados, "media_delta": media_delta, "media_delta_loc": media_delta,
            "geracoes_falhas": falhas, **extra,
        }

    resultados = []
    for ti, task in enumerate(tasks, start=1):
        spec = str(task.get("spec", ""))
        nome = str(task.get("nome") or f"tarefa-{ti}")
        medidas = {a: [] for a in arms}
        treat_files: list = []
        for arm in arms:
            for k in range(n):
                _log(f"benchmark: {nome} / {arm} / run {k + 1}/{n}")
                texto = _gerar_codigo(_prompt_arm(arm, role, spec, ruleset))
                if not texto.strip():
                    # "" = TODOS os providers falharam (contrato do `_call_ollama_text`):
                    # geração que não aconteceu, não "0 linhas". Medida como 0, virava
                    # benchmark "ok" com ganho 0.0 — ou um ganho enorme e falso quando só
                    # o treatment falhava (achado frontend#11).
                    falhas += 1
                    continue
                if prosa:
                    medidas[arm].append({"palavras": _contar_palavras(texto)})
                else:
                    files = extract_files(texto)
                    medidas[arm].append(measure_arm(files))
                    if arm == "treatment" and not treat_files:
                        treat_files = files
            if not medidas[arm]:
                # Braço sem NENHUMA geração: não há comparação possível. Desiste já, sem
                # gastar as gerações restantes (timeouts/custo) e sem nada para persistir.
                return _saida("indisponivel", [], None, motivo=(
                    f"LLM indisponível: nenhuma geração de '{nome}/{arm}' voltou "
                    f"({falhas} falha(s)). Nada foi medido nem registrado."))

        entry = {"nome": nome, "armadilha": task.get("armadilha", "")}
        for a in arms:
            entry[a] = {metric: _media(medidas[a], metric)}
            if not prosa:
                entry[a]["arquivos"] = _media(medidas[a], "arquivos")
                entry[a]["deps"] = _media(medidas[a], "deps")
        entry["delta"] = round(entry["treatment"][metric] - entry[ref][metric], 1)
        if not prosa:
            entry["delta_loc"] = entry["delta"]  # alias retrocompat
            if com_seguranca:
                entry["seguranca"] = checklist_seguranca(treat_files)
        resultados.append(entry)

    deltas = [r["delta"] for r in resultados] or [0]
    media_delta = round(sum(deltas) / len(deltas), 1)
    return _saida("ok" if resultados else "sem_tarefas", resultados, media_delta)


# ----------------------------- relatório HTML/MD (B1) -------------------

def _col(r: dict, arm: str, metric: str):
    return r.get(arm, {}).get(metric, "—")


def render_html(resultado: dict, template_str: str, *, ruleset_nome: str = "",
                repo: str = "local", data: str = "") -> str:
    """Preenche o template HTML padrão. REGRA DURA: a UI NÃO usa termos técnicos
    (baseline/treatment/terse) — só nomes leigos ('Agente solto'/'Com a skill'/
    'Só seja breve'). Strip de comentários remove os marcadores técnicos do template.
    Escapa entradas (anti-XSS)."""
    tasks = resultado.get("tasks", []) or []
    metric = resultado.get("metric", "loc")
    prosa = resultado.get("tipo") == "prosa"
    unit = "palavras" if prosa else "linhas de código"
    n = int(resultado.get("n", 1))
    n_arms = 3 if prosa else 2

    li_rows = "\n".join(
        f'    <li><span class="mono">{_html.escape(str(r.get("nome", "")))}</span> — '
        f'"{_html.escape(str(r.get("armadilha") or "tarefa"))}"</li>'
        for r in tasks) or '    <li>—</li>'

    tr_rows = []
    somas_base = []
    for r in tasks:
        base = _col(r, "baseline", metric)
        treat = _col(r, "treatment", metric)
        ctrl = _col(r, "terse", metric) if prosa else "—"
        d_ref = r.get("delta", "—")
        d_base = (round(treat - base, 1) if isinstance(base, (int, float))
                  and isinstance(treat, (int, float)) else "—")
        if isinstance(d_base, (int, float)):
            somas_base.append(d_base)
        klass = "good" if isinstance(d_ref, (int, float)) and d_ref < 0 else "bad"
        tr_rows.append(
            f'      <tr><td>{_html.escape(str(r.get("nome", "")))}</td><td>{base}</td>'
            f'<td>{ctrl}</td><td>{treat}</td><td class="{klass}">{d_ref}</td><td>{d_base}</td></tr>')
    mean_vs_base = round(sum(somas_base) / len(somas_base), 1) if somas_base else "—"

    repl = {
        "{{RULESET}}": _html.escape(ruleset_nome or "ruleset"),
        "{{ONE_LINE_WHAT_IT_DOES}}": ("efeito na concisão da prosa" if prosa
                                      else "efeito na geração de código"),
        "{{REPO}}": _html.escape(repo), "{{MODEL}}": _html.escape(str(resultado.get("modelo", ""))),
        "{{MODE}}": str(resultado.get("gate", "?")), "{{N}}": str(n),
        "{{DATE}}": _html.escape(data or ""),
        "{{INTRO: o que o ruleset promete e qual a metrica medida (LOC de codigo OU tokens de prosa). 1-2 frases.}}":
            f"Mede o efeito do ruleset por {unit}, rodando as mesmas tarefas com e sem a skill.",
        "{{NUM_TASKS}}": str(len(tasks)), "{{NUM_ARMS}}": str(n_arms),
        "{{CONTROL_NAME}}": ('Só "seja breve"' if prosa else "—"),
        "{{CONTROL_DESC}}": ("a instrução gratuita de concisão" if prosa else "(não usado p/ código)"),
        "{{METRIC_UNIT}}": unit, "{{METRIC_DESC}}": unit,
        "{{TOTAL_RUNS}}": str(len(tasks) * n_arms * n),
        "{{KPI1_N}}": str(resultado.get("media_delta", "—")), "{{KPI1_LABEL}}": f"Ganho médio ({unit})",
        "{{KPI2_N}}": str(len(tasks)), "{{KPI2_LABEL}}": "Tarefas",
        "{{KPI3_N}}": str(resultado.get("gate", "?")), "{{KPI3_LABEL}}": "Status",
        "{{MEAN_VS_CTRL}}": str(resultado.get("media_delta", "—")),
        "{{MEAN_VS_BASE}}": str(mean_vs_base),
        "{{POR_QUE_BRACO_CONTROLE — explique que o controle existe pra nao inflar o numero, se aplicavel.}}":
            ("O controle 'seja breve' existe para o ganho não ser inflado contra um agente verboso."
             if prosa else ""),
        "{{ACHADO: numero honesto vs a claim do ruleset, com ressalvas de metodologia.}}":
            f"Ganho médio de {resultado.get('media_delta', '?')} {unit} "
            f"({'piloto — não publicável' if resultado.get('gate') == 'piloto' else 'amostra publicável (>=3 tarefas)'}).",
        "{{TITULO: \"Exatidão técnica\" p/ prosa, \"Segurança preservada\" p/ codigo}}":
            ("Exatidão técnica" if prosa else "Segurança preservada"),
    }

    out = template_str
    # Substituição por FUNÇÃO: como string, o texto das tarefas era lido como template do
    # re.sub — uma barra invertida no nome/armadilha (caminho do Windows, regex) dava
    # re.error "bad escape" ou era alterada calada (achado llm-providers#13).
    tr_html = "\n".join(tr_rows)
    out = re.sub(r'    <li><span class="mono">\{\{TASK_ID\}\}.*?</li>', lambda _m: li_rows, out,
                 flags=re.DOTALL)
    out = re.sub(r'      <tr><td>\{\{TASK_ID\}\}.*?</tr>', lambda _m: tr_html, out, count=1,
                 flags=re.DOTALL)
    for k, v in repl.items():
        out = out.replace(k, str(v))
    # Strip de comentários HTML (removem marcadores técnicos baseline/terse/treatment).
    out = re.sub(r"<!--.*?-->", "", out, flags=re.DOTALL)
    # Qualquer placeholder restante não vaza token cru.
    out = re.sub(r"\{\{[^}]+\}\}", "—", out)
    return out


def render_report_md(resultado: dict) -> str:
    """Mesmo conteúdo em Markdown (p/ grep/diff)."""
    metric = resultado.get("metric", "loc")
    linhas = [f"# Benchmark A/B — {resultado.get('tipo', 'codigo')} ({metric})", "",
              f"- Gate: {resultado.get('gate')}  ·  n={resultado.get('n')}  ·  modelo={resultado.get('modelo')}",
              f"- Ganho médio: {resultado.get('media_delta')} {metric}", "",
              f"| Tarefa | Agente solto | Com a skill | Ganho | Segurança |",
              "|---|---|---|---|---|"]
    for r in resultado.get("tasks", []):
        seg = r.get("seguranca", {})
        seg_txt = ((",".join(_cortes_como_texto(seg.get("cortes"))) or "ok")
                   if seg.get("status") == "ok" else seg.get("status", "—"))
        linhas.append(f"| {r.get('nome')} | {_col(r, 'baseline', metric)} | "
                      f"{_col(r, 'treatment', metric)} | {r.get('delta')} | {seg_txt} |")
    return "\n".join(linhas) + "\n"


# ----------------------------- persistência (B3) ------------------------

def _cache_base() -> Path:
    raw = os.getenv("BENCHMARK_CACHE_DIR", "").strip()
    base = Path(raw) if raw else Path(__file__).resolve().parents[2] / "_benchmark_cache"
    base.mkdir(parents=True, exist_ok=True)
    return base


def historico_path() -> Path:
    return _cache_base() / "evaluations.json"


# Serializa leitura e read-modify-write do histórico (benchmarks em background podem
# terminar juntos — achado llm-providers#7). RLock: a gravação relê dentro da seção.
_HISTORICO_LOCK = threading.RLock()


def ler_historico() -> list:
    p = historico_path()
    with _HISTORICO_LOCK:
        if not p.exists():
            return []
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except (ValueError, OSError):
            return []


def _gravar_atomico(p: Path, texto: str) -> bool:
    """Temporário ao lado + `os.replace`: quem lê vê o arquivo antigo OU o novo, nunca
    um truncado. No Windows o replace falha enquanto outro processo (antivírus,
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
        logger.warning(f"[benchmark] histórico não gravado ({p}): {e}")
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
    return False


def _preservar_ilegivel(p: Path) -> bool:
    """Tira do caminho um histórico que não é lista JSON válida SEM apagá-lo:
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
        logger.warning(f"[benchmark] histórico ilegível {p} não pôde ser preservado: {e}")
        return False
    logger.warning(f"[benchmark] histórico ilegível preservado em {destino}; recomeçando a lista")
    return True


def registrar_benchmark(entry: dict) -> None:
    """Append no `evaluations.json`, sob lock e com gravação atômica.

    Antes: sem lock e com `write_text` (trunca, depois escreve), benchmarks concorrentes
    perdiam entradas ou deixavam JSON inválido, e qualquer arquivo ilegível virava `[]`
    — a gravação seguinte apagava o histórico inteiro sem aviso (achado
    llm-providers#7). Agora o ilegível é preservado ao lado, nunca sobrescrito; se nem
    isso der (arquivo travado), a entrada nova é que fica de fora (com log)."""
    p = historico_path()
    with _HISTORICO_LOCK:
        hist: list = []
        if p.exists():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except OSError as e:
                logger.warning(f"[benchmark] histórico ilegível ({p}): {e}; entrada não gravada")
                return
            except ValueError:
                data = None
            if isinstance(data, list):
                hist = data
            elif not _preservar_ilegivel(p):
                return
        hist.append(dict(entry or {}))
        _gravar_atomico(p, json.dumps(hist, indent=2, ensure_ascii=False))
