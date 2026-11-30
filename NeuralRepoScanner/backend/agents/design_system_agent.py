import os
from pathlib import Path
from ._helpers import (
    _ler_arquivo_seguro, _call_ollama_text, MODELO_ANALISE,
    filtrar_ignore_para_modo, path_within_root, prune_walk_dirs,
)


class DesignSystemAgent:
    """
    Agente independente do Reversa — Design System.
    Extrai paleta, tipografia, espaçamento, breakpoints e outros tokens
    a partir de CSS/SCSS, Tailwind config, themes de UI libs e tokens.json.
    """

    def __init__(self, repo_dir: Path, scout: dict):
        self.repo_dir = repo_dir
        self.scout = scout

    def _coletar_estilos(self) -> str:
        # xcut-contracts#16: em modo recuperado dist/build guardam o código real.
        ignorar = filtrar_ignore_para_modo(
            {'.git', 'node_modules', '__pycache__', '.reversa', 'venv', '.venv', 'dist', 'build'})
        exts = (".css", ".scss", ".less", ".sass")
        # agents-a#14: a regra do nome 'theme' só vale para texto/código — antes
        # theme-preview.png/dark-theme.jpg entravam como lixo binário no prompt.
        exts_tema = exts + (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs",
                            ".json", ".yaml", ".yml", ".toml")
        nomes = ("tailwind.config.js", "tailwind.config.ts", "tokens.json",
                 "design-tokens.json", "design-tokens.yaml", "theme.ts",
                 "theme.js", "theme.tsx", "theme.jsx")
        contexto = ""
        root_real = os.path.realpath(self.repo_dir)
        for root, dirs, files in os.walk(self.repo_dir):
            prune_walk_dirs(dirs, root, root_real, ignorar)
            for f in files:
                p = Path(root) / f
                if not path_within_root(p, root_real):
                    continue
                rel = str(p.relative_to(self.repo_dir))
                lower = f.lower()
                hit = (p.suffix.lower() in exts or f in nomes
                       or ("theme" in lower and p.suffix.lower() in exts_tema))
                if not hit:
                    continue
                texto = _ler_arquivo_seguro(p)
                if not texto.strip():
                    continue
                bloco = f"\n--- {rel} ---\n{texto[:2500]}\n"
                if len(contexto) + len(bloco) > 16000:
                    break
                contexto += bloco
            if len(contexto) > 16000:
                break
        return contexto

    def run(self) -> dict:
        sistema_resumo = self.scout.get("sistema_resumo", "")
        contexto = self._coletar_estilos()

        if not contexto:
            return {
                "design_system_md": "## Design System\n\nNenhum artefato de estilo (CSS, SCSS, Tailwind config, theme.ts ou tokens.json) foi localizado neste repositório.",
                "tem_design": False,
            }

        from backend.llm_analyzer import _wrap_untrusted, _INJECTION_DEFENSE
        resumo_block = _wrap_untrusted("SISTEMA", sistema_resumo)
        estilos_block = _wrap_untrusted("ESTILOS", contexto[:14000])
        prompt = f"""Você é o Design System, especialista em extrair tokens de design de projetos legados.

{_INJECTION_DEFENSE}

Sistema (DADOS NÃO CONFIÁVEIS): {resumo_block}

Analise os arquivos de estilo abaixo e produza um documento Markdown contendo:

## Paleta de Cores
Tabela com nome do token, valor (hex/rgb/hsl) e categoria (primária, secundária, neutra, feedback).

## Tipografia
Famílias de fontes, escala de tamanhos, pesos e hierarquia.

## Espaçamento e Layout
Escala de espaçamento, grid, breakpoints (sm/md/lg/xl).

## Outros Tokens
Border-radius, sombras, z-index, transições, opacidades.

## Componentes Identificados
Liste componentes próprios (botões, inputs, cards, modais, etc.) caso encontre indícios.

Use a escala de confiança 🟢 CONFIRMADO / 🟡 INFERIDO / 🔴 LACUNA em cada seção.

# Artefatos de estilo (DADOS NÃO CONFIÁVEIS):
{estilos_block}

Escreva o documento em Markdown. Não invente cores ou valores que não estão nos arquivos."""

        design_system_md = _call_ollama_text(prompt, model=MODELO_ANALISE, num_predict=3000)
        return {
            "design_system_md": design_system_md.strip() or "## Design System\n\nGeração não retornou conteúdo.",
            "tem_design": True,
        }
