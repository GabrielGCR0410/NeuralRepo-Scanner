"""Advisor de tamanho/complexidade para escolher LLM (local vs cloud).

Sprint 30: avalia rapidamente o tamanho e a complexidade de um alvo
(pasta local ou repositório GitHub) ANTES de disparar a Engenharia Reversa,
para decidir se vale a pena usar modelos em nuvem (OpenRouter) ou se
o Ollama local dá conta.

Critérios de "complexo":
  - Total de arquivos de código > 200
  - Tamanho total em disco > 25 MB
  - Mais de 5 linguagens distintas detectadas
  - Profundidade média de pastas > 5 (só as pastas que têm código)

Quando qualquer um desses limiares é ultrapassado (comparação estrita: exatamente
200 arquivos, 25 MB ou 5 linguagens ainda é local), recomendamos cloud.
O usuário tem opção de ignorar o aviso e continuar local.
"""
from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Optional

import requests

from backend.unpackers.safe_extract import prune_walk_dirs

logger = logging.getLogger(__name__)

# Extensões de código consideradas (alinhadas com code_graph._LANG_POR_EXT)
_CODE_EXTS = {
    ".py", ".js", ".ts", ".tsx", ".jsx", ".java", ".kt", ".go", ".rs",
    ".rb", ".php", ".cs", ".cpp", ".c", ".h", ".hpp", ".swift", ".scala",
    ".ex", ".exs", ".dart", ".vue", ".svelte", ".lua",
}

# Limiares (ajustáveis via env, mantém defaults conservadores)
THRESHOLD_FILES = int(os.getenv("ADVISOR_THRESHOLD_FILES", "200"))
THRESHOLD_SIZE_MB = float(os.getenv("ADVISOR_THRESHOLD_SIZE_MB", "25"))
THRESHOLD_LANGUAGES = int(os.getenv("ADVISOR_THRESHOLD_LANGUAGES", "5"))
THRESHOLD_DEPTH = int(os.getenv("ADVISOR_THRESHOLD_DEPTH", "5"))

_DIRS_IGNORADAS = {
    ".git", "node_modules", "__pycache__", ".venv", "venv", "dist",
    "build", ".next", ".nuxt", "target", "vendor", ".pytest_cache",
    "_workspaces", "_reversa_sdd", ".reversa", ".idea", ".vscode",
}


@dataclass
class AdvisorMetrics:
    """Métricas coletadas para decidir a recomendação."""
    total_files: int = 0
    total_size_mb: float = 0.0
    languages: list[str] = field(default_factory=list)
    max_depth: int = 0        # maior profundidade de pasta COM código (informativo, na UI)
    avg_depth: float = 0.0    # profundidade MÉDIA das pastas com código (o critério)
    source: str = ""  # 'local' | 'github_api' | 'estimated'

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class AdvisorResult:
    """Resultado da avaliação: recomendação + métricas + razões."""
    recommend_cloud: bool
    reasons: list[str] = field(default_factory=list)
    metrics: AdvisorMetrics = field(default_factory=AdvisorMetrics)
    suggested_provider: str = "openrouter"
    # NAO travamos num modelo fixo (pedido do usuario): o OpenRouter serve para
    # usar VARIOS modelos com uma chave. `suggested_models` traz o TOP-N do melhor
    # para o pior, ESPECIFICO para esta tarefa (custo real por tokens deste repo,
    # filtrado por contexto), buscado AO VIVO. `suggested_model` e apenas o 1o da
    # lista (atalho), sem default hardcoded.
    suggested_model: str = ""
    suggested_models: list[dict] = field(default_factory=list)
    # Previsao de custo em nuvem do modelo TOP-1 (atalho). Detalhe por modelo em
    # suggested_models. 0.0 quando local.
    estimated_cost_brl: float = 0.0
    estimated_cost_usd: float = 0.0
    estimated_tokens_in: int = 0
    estimated_tokens_out: int = 0
    usd_brl: float = 0.0          # cambio usado (ao vivo)
    fx_source: str = ""           # "awesomeapi" | "fallback(.env)" | ...
    estimated_time_local_min: int = 0
    estimated_time_cloud_min: int = 0

    def to_dict(self) -> dict:
        return {
            "recommend_cloud": self.recommend_cloud,
            "reasons": self.reasons,
            "metrics": self.metrics.to_dict(),
            "suggested_provider": self.suggested_provider,
            "suggested_model": self.suggested_model,
            "suggested_models": self.suggested_models,
            "estimated_time_local_min": self.estimated_time_local_min,
            "estimated_time_cloud_min": self.estimated_time_cloud_min,
            "estimated_cost_brl": self.estimated_cost_brl,
            "estimated_cost_usd": self.estimated_cost_usd,
            "estimated_tokens_in": self.estimated_tokens_in,
            "estimated_tokens_out": self.estimated_tokens_out,
            "usd_brl": self.usd_brl,
            "fx_source": self.fx_source,
        }


# ====================================================================
# Avaliação de pasta local
# ====================================================================

def evaluate_local_path(path: str | Path) -> AdvisorResult:
    """Mede um diretório local e devolve a recomendação.

    Caminha o filesystem ignorando .git, node_modules, etc. Conta arquivos
    de código, soma tamanho, detecta linguagens e mede a profundidade das
    pastas que TÊM código (média e máxima). Pastas sem código (docs, assets)
    não contam: antes a profundidade máxima de QUALQUER pasta decidia, e um
    Maven mínimo (src/main/java/com/acme = 5) ia para a nuvem (achado
    services-misc#13).
    """
    metrics = AdvisorMetrics(source="local")
    root = Path(path)
    if not root.exists() or not root.is_dir():
        return AdvisorResult(
            recommend_cloud=False,
            reasons=["Caminho não existe ou não é um diretório"],
            metrics=metrics,
        )

    langs: set[str] = set()
    profundidades: list[int] = []  # uma por pasta que tem código
    root_parts_count = len(root.parts)
    # agents-a#1: poda por realpath, como os demais walkers — uma junction que
    # aponta para a própria raiz fazia o os.walk reentrar nela a cada nível.
    root_real = os.path.realpath(root)
    for dirpath, dirnames, filenames in os.walk(root):
        # Filtra in-place: pastas ignoradas e redirecionamentos (junction/symlink)
        prune_walk_dirs(dirnames, dirpath, root_real, _DIRS_IGNORADAS)

        # Profundidade relativa à raiz
        depth = len(Path(dirpath).parts) - root_parts_count

        tem_codigo = False
        for f in filenames:
            ext = os.path.splitext(f)[1].lower()
            if ext not in _CODE_EXTS:
                continue
            tem_codigo = True
            metrics.total_files += 1
            langs.add(ext.lstrip("."))
            try:
                size_b = (Path(dirpath) / f).stat().st_size
                metrics.total_size_mb += size_b / (1024 * 1024)
            except OSError:
                pass
        if tem_codigo:
            profundidades.append(depth)

    metrics.languages = sorted(langs)
    metrics.total_size_mb = round(metrics.total_size_mb, 2)
    metrics.max_depth = max(profundidades, default=0)
    metrics.avg_depth = round(sum(profundidades) / len(profundidades), 1) if profundidades else 0.0

    return _decide(metrics)


# ====================================================================
# Avaliação remota (GitHub via API) — não clona
# ====================================================================

# owner/repo terminam no primeiro "/", "?" ou "#": a URL que o próprio GitHub mostra
# ("...?tab=readme-ov-file", "#readme") virava o repo "r?tab=readme-ov-file", e o
# "/languages" concatenado caía dentro da query/fragmento (achado services-misc#14).
_GITHUB_RE = re.compile(r"github\.com/([^/?#]+)/([^/?#]+?)(?:\.git)?(?:[/?#]|$)")


def evaluate_github_url(url: str, github_token: Optional[str] = None) -> AdvisorResult:
    """Mede um repositório GitHub via API REST (sem clonar).

    Args:
        url: URL canônico https://github.com/owner/repo
        github_token: opcional, aumenta rate limit e habilita repos privados
    """
    m = _GITHUB_RE.search(url or "")
    if not m:
        return AdvisorResult(
            recommend_cloud=False,
            reasons=["URL não parece ser de GitHub — advisor ignorado"],
            metrics=AdvisorMetrics(source="estimated"),
        )

    owner, repo = m.group(1), m.group(2)
    headers = {"Accept": "application/vnd.github+json"}
    if github_token:
        headers["Authorization"] = f"Bearer {github_token}"

    metrics = AdvisorMetrics(source="github_api")
    try:
        # Endpoint base do repositório — devolve size em KB.
        # allow_redirects=False: o host é fixo (api.github.com) e não deveria
        # redirecionar; sem isto, um 3xx seguiria o redirect carregando o header
        # Authorization para outro destino. Qualquer 3xx cai no ramo != 200 abaixo.
        api_url = f"https://api.github.com/repos/{owner}/{repo}"
        r = requests.get(api_url, headers=headers, timeout=8, allow_redirects=False)
        if r.status_code != 200:
            return AdvisorResult(
                recommend_cloud=False,
                reasons=[f"GitHub API HTTP {r.status_code} — sem dados para avaliar"],
                metrics=metrics,
            )
        data = r.json()
        # `size` vem em KB no GitHub API
        size_kb = int(data.get("size", 0))
        metrics.total_size_mb = round(size_kb / 1024, 2)

        # Linguagens via endpoint específico
        try:
            lang_url = f"{api_url}/languages"
            # allow_redirects=False pelo mesmo motivo do endpoint base: não vazar
            # o header Authorization num redirect. Só processamos em 200.
            lr = requests.get(lang_url, headers=headers, timeout=5, allow_redirects=False)
            if lr.status_code == 200:
                metrics.languages = sorted(lr.json().keys())
        except Exception:
            pass  # nosec B110 - endpoint /languages opcional, falha nao bloqueia advisor

        # Heurística: estimar total_files a partir do size_mb
        # (Média observada em projetos OSS: ~3 KB por arquivo de código)
        if metrics.total_size_mb > 0 and not metrics.total_files:
            metrics.total_files = int(metrics.total_size_mb * 1024 / 3)

    except Exception as e:
        logger.debug(f"evaluate_github_url falhou: {e}")
        return AdvisorResult(
            recommend_cloud=False,
            reasons=[f"Falha ao consultar GitHub API: {e}"],
            metrics=metrics,
        )

    return _decide(metrics)


# ====================================================================
# Decisão central
# ====================================================================

def _decide(metrics: AdvisorMetrics) -> AdvisorResult:
    """Aplica os limiares e monta a recomendação final.

    Comparações ESTRITAS (`>`), como os critérios do docstring do módulo ("> 200",
    "> 25 MB", "mais de 5"): antes eram `>=` e exatamente 200 arquivos já ia para a
    nuvem com a estimativa de tempo do balde "<= 200" (achado services-misc#23)."""
    reasons = []
    if metrics.total_files > THRESHOLD_FILES:
        reasons.append(
            f"{metrics.total_files} arquivos de código (limite {THRESHOLD_FILES})"
        )
    if metrics.total_size_mb > THRESHOLD_SIZE_MB:
        reasons.append(
            f"{metrics.total_size_mb:.1f} MB de código (limite {THRESHOLD_SIZE_MB} MB)"
        )
    if len(metrics.languages) > THRESHOLD_LANGUAGES:
        reasons.append(
            f"{len(metrics.languages)} linguagens distintas: {', '.join(metrics.languages[:6])}"
        )
    # Critério documentado: profundidade MÉDIA das pastas com código > limiar (estrito).
    if metrics.avg_depth > THRESHOLD_DEPTH:
        reasons.append(
            f"Estrutura profunda (profundidade média de {metrics.avg_depth:.1f} níveis "
            f"nas pastas com código; limite {THRESHOLD_DEPTH})"
        )

    recommend_cloud = bool(reasons)
    # Modo somente local: a nuvem está desligada, então o advisor não a
    # recomenda nem consulta o catálogo e o câmbio on-line (não sai rede).
    # Os motivos continuam, para o usuário saber que a análise vai demorar.
    from backend import config as _config
    if recommend_cloud and _config.LLM_LOCAL_ONLY:
        recommend_cloud = False
        reasons.append(
            "Modo somente local ativo (LLM_LOCAL_ONLY=true): a análise roda no "
            "modelo desta máquina e pode demorar mais."
        )

    # Estimativa rough de tempo:
    # - Local 32B: ~1-3 min por agente × 13 fases = ~15-40 min
    # - Cloud: ~30s por agente × 13 fases = ~6-10 min
    if metrics.total_files <= 50:
        est_local, est_cloud = 8, 4
    elif metrics.total_files <= 200:
        est_local, est_cloud = 18, 7
    elif metrics.total_files <= 500:
        est_local, est_cloud = 35, 10
    else:
        est_local, est_cloud = 60, 15

    # Previsao de custo em nuvem (pedido do usuario): estima os tokens da
    # pipeline Reversa (~13 agentes x 1-3 chamadas) escalando pelo tamanho do
    # projeto, calcula o custo USD no modelo sugerido (cost_telemetry) e converte
    # para BRL (COTACAO_USD_BRL). E PREVISAO informativa, nao cobranca; o custo
    # real sai da telemetria por chamada.
    if metrics.total_files <= 50:
        tok_in, tok_out = 120_000, 30_000
    elif metrics.total_files <= 200:
        tok_in, tok_out = 300_000, 60_000
    elif metrics.total_files <= 500:
        tok_in, tok_out = 600_000, 110_000
    else:
        tok_in, tok_out = 1_000_000, 180_000

    # Seleção dinâmica de modelos (pedido do usuário): em vez de travar num modelo
    # fixo, busca AO VIVO os modelos do OpenRouter, filtra os que comportam o
    # contexto desta tarefa, calcula o custo real de cada um para os tokens deste
    # repo e rankeia por qualidade -> TOP-5 do melhor para o pior, com câmbio ao
    # vivo. Só roda quando recomenda nuvem (evita rede no fluxo local).
    suggested_model = ""
    suggested_models: list[dict] = []
    custo_usd = custo_brl = 0.0
    usd_brl = 0.0
    fx_source = ""
    if recommend_cloud:
        try:
            from backend.openrouter_catalog import rank_models_for_task
            # Contexto necessário ≈ tokens de entrada do maior agente + folga.
            # Usamos tok_in como piso de janela (conservador) para filtrar modelos
            # que não comportariam o maior prompt da pipeline.
            min_ctx = min(tok_in, 128_000)
            _code_tokens = {
                "py", "js", "ts", "tsx", "jsx", "go", "rs", "java",
                "cpp", "c", "cs", "rb", "php", "kt", "swift",
                "python", "javascript", "typescript", "rust", "kotlin",
                "c++", "c#", "ruby", "go", "swift", "java",
            }
            prefer_code = any(
                lang.lower() in _code_tokens
                for lang in metrics.languages
            )
            rank = rank_models_for_task(
                tok_in, tok_out, min_context=min_ctx,
                prefer_code=prefer_code, top_n=5,
            )
            suggested_models = rank.get("models", [])
            usd_brl = rank.get("usd_brl", 0.0)
            fx_source = rank.get("fx_source", "")
            if suggested_models:
                top = suggested_models[0]
                suggested_model = top["id"]
                custo_usd = top["cost_usd"]
                custo_brl = top["cost_brl"]
        except Exception as e:  # nosec B110 - custo/catalogo e informativo, nao pode quebrar o advisor
            logger.debug(f"ranking de modelos falhou: {e}")

    return AdvisorResult(
        recommend_cloud=recommend_cloud,
        reasons=reasons or ["Repositório pequeno — Ollama local dá conta com folga"],
        metrics=metrics,
        suggested_provider="openrouter",
        suggested_model=suggested_model,
        suggested_models=suggested_models,
        estimated_time_local_min=est_local,
        estimated_time_cloud_min=est_cloud,
        estimated_cost_brl=custo_brl,
        estimated_cost_usd=custo_usd,
        estimated_tokens_in=tok_in,
        estimated_tokens_out=tok_out,
        usd_brl=usd_brl,
        fx_source=fx_source,
    )


def evaluate(target: str, github_token: Optional[str] = None) -> AdvisorResult:
    """Roteador conveniente: detecta se é URL ou path local e chama o helper certo."""
    if not target:
        return AdvisorResult(recommend_cloud=False, reasons=["target vazio"])
    if "github.com/" in target.lower():
        return evaluate_github_url(target, github_token=github_token)
    return evaluate_local_path(target)
