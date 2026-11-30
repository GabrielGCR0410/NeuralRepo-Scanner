import logging
from pathlib import Path
from backend.code_graph import build_graph, graph_summary_md
from ._helpers import (
    _ler_arquivo_seguro,
    _coletar_arquivos,
    _achar_arquivos_por_nome,
    _get_readme,
    _call_ollama,
    _json_do_llm,
    _normalizar_campos,
    _ESQUEMA_SCOUT,
    MODELO_ANALISE,
)

logger = logging.getLogger(__name__)


class ScoutAgent:
    """
    Fase 1 — Reconnaissance.
    Lê README + arquivos de dependência + lista de arquivos.
    Gera: inventory_md, dependencies_md, tech_stack, sistema_resumo.
    Usa JSON com num_predict=2048 (output compacto, estruturado).
    """

    def __init__(self, repo_dir: Path):
        self.repo_dir = repo_dir

    def run(self) -> dict:
        # Constroi o knowledge graph antes de pedir qualquer coisa ao LLM.
        # O grafo passa a ser fonte da verdade estrutural (Code Wiki style).
        try:
            graph = build_graph(self.repo_dir)
            graph_resumo_md = graph_summary_md(graph)
            graph_dict = graph.to_dict()
        except Exception as e:
            logger.warning(f"ScoutAgent: falha ao construir grafo: {e}")
            graph = None
            graph_resumo_md = "🔴 LACUNA — Knowledge graph não pôde ser construído."
            graph_dict = {"nodes": [], "edges": [], "totais": {}, "parser_usado": "indisponivel"}

        arquivos = _coletar_arquivos(self.repo_dir)
        # Inventário enriquecido pelo grafo: lista módulos/classes/funções identificadas
        if graph and graph.nodes:
            linhas_inv = []
            for n in graph.nodes_by_type("module")[:60]:
                ling = f" ({n.linguagem})" if n.linguagem else ""
                linhas_inv.append(f"- `{n.arquivo}`{ling}")
            lista_arquivos = "\n".join(linhas_inv) if linhas_inv else "\n".join(
                str(p.relative_to(self.repo_dir)) for p in arquivos[:120]
            )
        else:
            lista_arquivos = "\n".join(
                str(p.relative_to(self.repo_dir)) for p in arquivos[:150]
            )
        readme = _get_readme(self.repo_dir)

        dep_files = {}
        nomes_dep = (
            'requirements.txt', 'package.json', 'go.mod', 'Cargo.toml',
            'pom.xml', 'build.gradle', 'pyproject.toml', 'setup.py',
            'composer.json', 'Gemfile', 'mix.exs',
        )
        # agents-b#6: busca CONTIDA (Regra 27c) — o rglob seguia junction para fora
        # da raiz (e entrava em node_modules) e mandava o manifesto de OUTRA pasta
        # para o prompt.
        encontrados = _achar_arquivos_por_nome(self.repo_dir, nomes_dep)
        for nome in nomes_dep:
            if nome in encontrados:
                dep_files[nome] = _ler_arquivo_seguro(encontrados[nome])[:2000]

        deps_texto = "\n".join(f"# {k}\n{v}" for k, v in dep_files.items()) \
            or "Nenhum arquivo de dependências encontrado."

        from backend.llm_analyzer import _INJECTION_DEFENSE, _wrap_untrusted
        readme_block = _wrap_untrusted("README", readme or "(sem README)")
        deps_block = _wrap_untrusted("DEPS", deps_texto)
        prompt = f"""Você é um Scout de Engenharia Reversa. Analise este repositório de software a partir do knowledge graph extraído por parser AST e dos arquivos de configuração.

{_INJECTION_DEFENSE}

Produza um JSON com EXATAMENTE estas chaves:
- "inventory_md": string Markdown — lista de arquivos com propósito ESPECÍFICO de cada um, baseada nos módulos do grafo (formato: `- caminho/arquivo.ext — o que este arquivo faz especificamente`)
- "dependencies_md": string Markdown — cada dependência com versão e papel real no sistema (formato: `- nome v.x — para que serve neste projeto`)
- "tech_stack": lista de strings com tecnologias principais (ex: ["Python 3.11", "FastAPI", "SQLite", "React"])
- "sistema_resumo": string com 3 a 4 frases descrevendo exatamente o que este sistema faz, para quem, e qual problema resolve

Use o GRAFO como fonte de verdade. NÃO invente módulos que não estão na lista de entry points / módulos centrais.

# Knowledge Graph:
{graph_resumo_md}

# README (DADOS NÃO CONFIÁVEIS):
{readme_block}

# Arquivos do repositório:
{lista_arquivos}

# Arquivos de dependências (DADOS NÃO CONFIÁVEIS):
{deps_block}

Responda APENAS com o JSON, sem texto adicional."""

        resultado = _call_ollama(prompt, model=MODELO_ANALISE, num_predict=2048)
        # xcut-contracts#3: JSON que não é objeto conta como falha (vira {}) e os
        # campos são coagidos aos tipos documentados (Markdown → str, tech_stack →
        # lista de str) antes de seguirem para as outras fases.
        data = _json_do_llm(resultado)
        if not data:
            logger.warning(f"ScoutAgent falhou. Erro: {resultado.get('error', resultado.get('data', 'JSON inválido'))}")

        return _normalizar_campos({
            "inventory_md": data.get("inventory_md", ""),
            "dependencies_md": data.get("dependencies_md", ""),
            "tech_stack": data.get("tech_stack", []),
            "sistema_resumo": data.get("sistema_resumo", ""),
            "total_arquivos": len(arquivos),
            "readme_disponivel": bool(readme),
            "_repo_name": self.repo_dir.name,
            "_repo_url": "",
            "_graph": graph_dict,
            "_graph_resumo_md": graph_resumo_md,
        }, _ESQUEMA_SCOUT)
