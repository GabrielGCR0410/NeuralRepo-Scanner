import os
from pathlib import Path
from ._helpers import (
    _call_ollama_text, MODELO_ANALISE,
    filtrar_ignore_para_modo, path_within_root, prune_walk_dirs,
)


class VisorAgent:
    """
    Agente independente do Reversa — Visor.
    Documenta a interface a partir de screenshots disponíveis no projeto.
    Como o Verificador não roda em modelo multimodal por padrão, este
    agente apenas inventaria as imagens encontradas e gera um stub de
    documentação para preenchimento posterior.
    """

    def __init__(self, repo_dir: Path, scout: dict):
        self.repo_dir = repo_dir
        self.scout = scout

    def _listar_imagens(self) -> list[Path]:
        # xcut-contracts#16: em modo recuperado dist/build guardam o código real.
        ignorar = filtrar_ignore_para_modo(
            {'.git', 'node_modules', '__pycache__', '.reversa', 'venv', '.venv', 'dist', 'build'})
        exts = ('.png', '.jpg', '.jpeg', '.webp', '.gif', '.svg')
        encontradas: list[Path] = []
        root_real = os.path.realpath(self.repo_dir)
        for root, dirs, files in os.walk(self.repo_dir):
            prune_walk_dirs(dirs, root, root_real, ignorar)
            for f in files:
                if f.lower().endswith(exts):
                    p = Path(root) / f
                    if not path_within_root(p, root_real):
                        continue
                    # agents-b#13: as_posix — no Windows str() dava 'docs\img\x.png' e
                    # as palavras-chave 'docs/img'/'assets/img' nunca casavam.
                    rel_lower = p.relative_to(self.repo_dir).as_posix().lower()
                    if any(kw in rel_lower for kw in ("screenshot", "screen", "ui", "preview", "demo", "docs/img", "assets/img")):
                        encontradas.append(p)
                        if len(encontradas) >= 80:
                            return encontradas
        return encontradas

    def run(self) -> dict:
        imagens = self._listar_imagens()
        if not imagens:
            return {
                "visor_md": "## Visor\n\nNenhum screenshot ou ativo de interface candidato foi localizado no repositório.",
                "screenshots_count": 0,
            }

        from backend.llm_analyzer import _wrap_untrusted, _INJECTION_DEFENSE

        sistema_resumo = self.scout.get("sistema_resumo", "")
        listagem = "\n".join(f"- `{p.relative_to(self.repo_dir)}`" for p in imagens[:60])
        _bloco_sistema = _wrap_untrusted("SISTEMA", sistema_resumo)
        _bloco_imagens = _wrap_untrusted("IMAGENS", listagem)

        prompt = f"""Você é o Visor, responsável por documentar interfaces a partir de inventários visuais.

{_INJECTION_DEFENSE}

Sistema:
{_bloco_sistema}

Sem acesso direto às imagens, gere um documento Markdown com:

## Inventário de Telas Candidatas
Tabela com: arquivo, tela inferida pelo nome, propósito provável.

## Fluxo de Navegação Inferido
Bloco Mermaid `flowchart LR` propondo a navegação entre as telas, sinalizando 🔴 LACUNA quando o fluxo não puder ser confirmado.

## Próximos Passos
Liste o que falta confirmar com o usuário (envio dos screenshots, ordem dos fluxos, estados de cada tela).

# Imagens detectadas:
{_bloco_imagens}

Escreva o documento em Markdown."""

        visor_md = _call_ollama_text(prompt, model=MODELO_ANALISE, num_predict=2000)
        if not visor_md.strip():
            visor_md = (
                f"## Visor\n\n{len(imagens)} ativo(s) de interface detectados:\n\n{listagem}\n\n"
                "Geração via LLM não produziu inventário detalhado. Aguarde envio dos screenshots reais para análise multimodal."
            )

        return {
            "visor_md": visor_md.strip(),
            "screenshots_count": len(imagens),
        }
