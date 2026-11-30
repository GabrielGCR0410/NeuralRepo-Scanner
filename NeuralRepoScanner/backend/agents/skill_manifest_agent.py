"""Sprint 60 (lacuna #5) — coleta determinística do manifesto de uma Skill.

Contexto: Skill (de Hugging Face ou local) é uma das três fontes do sistema, mas
o Blueprint a tratava como qualquer repositório. Uma Skill não tem "módulos e
entidades" — ela tem **manifesto**, **prompts**, **guardrails** e **dependência
de modelo**. Sem essas seções, a análise de uma Skill produzia um Blueprint de 22
seções quase todas vazias e nenhuma das quatro informações que importam.

Decisões de projeto:

* **Zero LLM.** O agente só LÊ arquivos e classifica por evidência. Alvo que não é
  Skill sai em `is_skill=False` sem custo algum — o gate combinado
  (marcadores em disco) roda em milissegundos.
* **Detecção por disco, não por fonte.** Repositório HF é clonado por git como
  qualquer outro, então os marcadores (`SKILL.md`, `tool.json`, `agent.json`...)
  chegam ao disco do mesmo jeito que numa Skill local. Um único detector cobre as
  duas fontes — sem plumbing de metadado do HF até o Writer.
* **Conteúdo não confiável.** Manifesto e prompts vêm do alvo auditado; tudo que
  entra no Blueprint passa por neutralização de cercas de código (o mesmo cuidado
  T3 de `code_graph._neutralizar_fences`) para não fechar o bloco e injetar
  instrução no LLM a jusante.
"""
from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path

from ._helpers import _ler_arquivo_seguro, path_within_root, prune_walk_dirs

logger = logging.getLogger(__name__)

# Marcadores canônicos de Skill (mesmos que `local_surveyor` usa na raiz).
_MARCADORES = ("SKILL.md", "skill.md", "tool.json", "agent.json", "agent.yaml", "agent.yml")

# Diretórios onde prompts costumam viver.
_DIRS_PROMPT = ("prompts", "prompt", "instructions", "templates")
# Pastas em que o LocalSurveyor aceita marcador de prompt (`_DIRS_PROMPTISH`):
# o marcador vem só com o nome e mora numa delas (agents-b#7).
_DIRS_MARCADOR_PROMPT = ("prompts", "prompt", "instructions", "agents", "skills")

# Termos que sinalizam guardrail/limite de comportamento. Cobre PT e EN porque
# manifesto de Skill mistura os dois idiomas com frequência.
_TERMOS_GUARDRAIL = (
    "guardrail", "never ", "must not", "do not ", "don't ", "forbidden",
    "not allowed", "refuse", "safety", "policy", "restriction", "limitation",
    "nunca ", "não deve", "nao deve", "proibido", "não pode", "nao pode",
    "recuse", "segurança", "seguranca", "limite", "restrição", "restricao",
)

# Famílias de modelo reconhecidas quando citadas em manifesto/prompt.
_RE_MODELO = re.compile(
    r"\b("
    r"gpt-[\w.\-]+|o[1-4]-[\w.\-]+|claude[\w.\-]*|llama[\w.\-]*|qwen[\w.\-]*|"
    r"mistral[\w.\-]*|mixtral[\w.\-]*|gemini[\w.\-]*|deepseek[\w.\-]*|phi-?\d[\w.\-]*|"
    r"gemma[\w.\-]*|command-r[\w.\-]*|grok[\w.\-]*"
    r")\b",
    re.IGNORECASE,
)

# Campos de manifesto JSON/YAML que declaram o modelo explicitamente.
_CAMPOS_MODELO = ("model", "models", "base_model", "model_id", "engine", "llm")

_MAX_BYTES_TRECHO = 2000
_MAX_PROMPTS = 20


def _neutralizar_fences(texto: str) -> str:
    """Torna inertes corridas de crase (anti prompt-injection, T3)."""
    if not texto or "```" not in texto:
        return texto
    return re.sub(r"`{3,}", lambda m: "`​" * len(m.group(0)), texto)


class SkillManifestAgent:
    """Fase 4.7 — inventário determinístico da Skill (manifesto/prompts/guardrails/modelo).

    Saída consumida pelo `WriterAgent` na §22 do Blueprint. Quando o alvo não é
    uma Skill, devolve `is_skill=False` e o Writer simplesmente não emite a seção.
    """

    def __init__(self, repo_dir: Path, scout: dict | None = None):
        self.repo_dir = Path(repo_dir)
        self.scout = scout or {}

    # agents-b#6 (Regra 27c): marcadores, pastas de prompt e prompts só valem se
    # o realpath fica DENTRO do alvo. Uma junction (mklink /J, sem admin) em
    # `prompts/` ou numa subpasta levava arquivos de fora — guardrails e trechos
    # de prompt — para o artefato e a §22 do Blueprint.
    def _contido(self, caminho) -> bool:
        return path_within_root(caminho, os.path.realpath(self.repo_dir))

    # ------------------------------------------------------------------
    # Detecção
    # ------------------------------------------------------------------

    def _marcadores_em_disco(self) -> list[str]:
        """Marcadores na raiz e um nível abaixo (Skill empacotada em subpasta).

        O filesystem do Windows é case-insensitive: `SKILL.md` e `skill.md` são o
        MESMO arquivo e ambos respondem `is_file()`. Sem deduplicar por caixa, o
        mesmo manifesto apareceria duas vezes no Blueprint.
        """
        achados: list[str] = []
        vistos: set[str] = set()

        def _add(rel: str) -> None:
            if rel.lower() not in vistos:
                vistos.add(rel.lower())
                achados.append(rel)

        try:
            for nome in _MARCADORES:
                alvo = self.repo_dir / nome
                if alvo.is_file() and self._contido(alvo):
                    _add(nome)
            if not achados:
                for sub in sorted(p for p in self.repo_dir.iterdir()
                                  if p.is_dir() and self._contido(p)):
                    for nome in _MARCADORES:
                        if (sub / nome).is_file() and self._contido(sub / nome):
                            _add(f"{sub.name}/{nome}")
                    if achados:
                        break  # primeira subpasta com marcador basta para classificar
        except OSError as e:
            logger.debug(f"SkillManifestAgent: leitura da raiz falhou: {e}")
        return achados

    def _raizes_de_skill(self, survey: dict) -> list[tuple[str, list[str]]]:
        """Diretórios que SÃO uma Skill, como `[(rel, [marcadores])]`.

        Sprint 60 (lacuna #6): prefere o que o LocalSurveyor já detectou —
        ele varre a árvore inteira (raiz + subpastas) e enxerga o caso do PACOTE
        de skills (`skills/<nome>/SKILL.md`), que a varredura rasa daqui não
        alcança. Sem survey (análise por URL), cai no scan próprio de raiz+nível-1.
        """
        detectadas = survey.get("skills_detectadas") if isinstance(survey, dict) else None
        if detectadas:
            return [(d.get("path", "."), list(d.get("markers") or [])) for d in detectadas]

        marcadores = self._marcadores_em_disco()
        if not marcadores:
            return []
        # Agrupa por diretório dono (marcador em subpasta vem como "sub/nome").
        por_dir: dict[str, list[str]] = {}
        for rel in marcadores:
            dono, _, nome = rel.rpartition("/")
            por_dir.setdefault(dono or ".", []).append(nome)
        return sorted(por_dir.items())

    def _base_de(self, rel: str) -> Path:
        return self.repo_dir if rel in (".", "") else self.repo_dir / rel

    def _prompts_de(self, base: Path) -> list[Path]:
        """Arquivos de prompt (`prompts/*.md` e afins), ordenados e limitados.

        Walk contido (agents-b#6): substitui o `rglob("*")`, que descia em junction
        para fora do alvo; mesma ordenação (caminhos ordenados) e mesmo limite."""
        encontrados: list[Path] = []
        root_real = os.path.realpath(self.repo_dir)
        for nome_dir in _DIRS_PROMPT:
            d = base / nome_dir
            if not d.is_dir() or not self._contido(d):
                continue
            try:
                todos: list[Path] = []
                for root, dirs, files in os.walk(d):
                    prune_walk_dirs(dirs, root, root_real, ())
                    todos.extend(Path(root) / f for f in files)
                for p in sorted(todos):
                    if (p.suffix.lower() in (".md", ".txt", ".prompt", ".jinja", ".j2")
                            and p.is_file() and path_within_root(p, root_real)):
                        encontrados.append(p)
                        if len(encontrados) >= _MAX_PROMPTS:
                            return encontrados
            except OSError as e:
                logger.debug(f"SkillManifestAgent: varredura de {d} falhou: {e}")
        return encontrados

    # ------------------------------------------------------------------
    # Extração
    # ------------------------------------------------------------------

    @staticmethod
    def _guardrails_de(texto: str, origem: str) -> list[dict]:
        """Linhas que expressam limite de comportamento, com a origem citada."""
        achados: list[dict] = []
        for i, linha in enumerate(texto.splitlines(), 1):
            limpa = linha.strip()
            if len(limpa) < 8 or len(limpa) > 400:
                continue
            baixa = limpa.lower()
            if any(termo in baixa for termo in _TERMOS_GUARDRAIL):
                achados.append({"arquivo": origem, "linha": i, "texto": limpa})
        return achados

    @staticmethod
    def _modelos_de(texto: str, origem: str) -> list[dict]:
        """Dependências de modelo — campo explícito do manifesto ou citação no texto."""
        achados: list[dict] = []
        vistos: set[str] = set()

        # 1) Campo declarado num manifesto JSON (fonte mais confiável).
        try:
            dados = json.loads(texto)
            if isinstance(dados, dict):
                for campo in _CAMPOS_MODELO:
                    valor = dados.get(campo)
                    if isinstance(valor, str) and valor.strip():
                        vistos.add(valor.strip())
                        achados.append({"modelo": valor.strip(), "arquivo": origem, "via": "campo"})
                    elif isinstance(valor, list):
                        for v in valor:
                            if isinstance(v, str) and v.strip() and v.strip() not in vistos:
                                vistos.add(v.strip())
                                achados.append({"modelo": v.strip(), "arquivo": origem, "via": "campo"})
        except (json.JSONDecodeError, TypeError, ValueError):
            pass  # não é JSON — segue para o reconhecimento textual

        # 2) Frontmatter YAML simples (`base_model: x`) e citação livre no texto.
        # agents-b#10: [ \t]* (não \s*) — o \s* atravessava a quebra de linha e
        # 'models:\n  - gpt-4o' virava o modelo '-', 'llm:\n  provider: x' virava
        # 'provider:'. Chave sem valor na linha: os itens '- x' logo abaixo são os
        # valores (lista YAML); mapa aninhado ('provider: x') não é modelo.
        for m in re.finditer(r"(?mi)^[ \t]*(%s)[ \t]*:[ \t]*[\"']?([\w./:\-]*)" % "|".join(_CAMPOS_MODELO), texto):
            valor = m.group(2).strip()
            if valor:
                valores = [] if valor == "-" or valor.endswith(":") else [valor]
            else:
                valores = []
                for linha in texto[m.end():].splitlines()[1:]:
                    item = re.match(r"[ \t]+-[ \t]+[\"']?([\w./:\-]+)", linha)
                    if not item:
                        break
                    valores.append(item.group(1))
            for valor in valores:
                if valor not in vistos:
                    vistos.add(valor)
                    achados.append({"modelo": valor, "arquivo": origem, "via": "campo"})

        for m in _RE_MODELO.finditer(texto):
            valor = m.group(1).strip()
            if valor.lower() not in {v.lower() for v in vistos}:
                vistos.add(valor)
                achados.append({"modelo": valor, "arquivo": origem, "via": "citação"})
        return achados

    # ------------------------------------------------------------------
    # Execução
    # ------------------------------------------------------------------

    def run(self) -> dict:
        survey = self.scout.get("_local_survey") or {}
        raizes = self._raizes_de_skill(survey)

        if not raizes and not survey.get("is_skill"):
            return {
                "is_skill": False, "skill_md": "", "skill_markers": [],
                "skills_detectadas": [], "prompts": [], "guardrails": [], "model_deps": [],
            }

        manifesto_arquivo, manifesto_texto = "", ""
        marcadores_todos: list[str] = []
        guardrails: list[dict] = []
        model_deps: list[dict] = []
        prompts_info: list[dict] = []

        for rel_dir, marcadores in raizes:
            base = self._base_de(rel_dir)
            if not self._contido(base):
                continue  # b#6: raiz de skill cujo realpath sai do alvo não é lida
            prefixo = "" if rel_dir in (".", "") else f"{rel_dir}/"

            # Manifesto: o primeiro marcador legível vira o documento principal,
            # mas TODOS são varridos — é comum a Skill declarar o comportamento
            # em `SKILL.md` e o modelo em `tool.json`; ler só o primeiro perderia
            # metade da informação.
            for nome in marcadores:
                caminho, rel = base / nome, f"{prefixo}{nome}"
                if not caminho.is_file():
                    # agents-b#7: o LocalSurveyor reporta `prompts/system.md` (e
                    # agent.md, instructions.md) como marcador da pasta DE CIMA, só
                    # com o nome — ler <raiz>/system.md dava "sem manifesto legível".
                    for d in _DIRS_MARCADOR_PROMPT:
                        if (base / d / nome).is_file():
                            caminho, rel = base / d / nome, f"{prefixo}{d}/{nome}"
                            break
                if rel not in marcadores_todos:
                    marcadores_todos.append(rel)
                if not self._contido(caminho):
                    continue  # b#6: marcador que é link para fora do alvo
                texto = _ler_arquivo_seguro(caminho)
                if not texto.strip():
                    continue
                if not manifesto_arquivo:
                    manifesto_arquivo, manifesto_texto = rel, texto
                guardrails += self._guardrails_de(texto, rel)
                model_deps += self._modelos_de(texto, rel)

            for p in self._prompts_de(base):
                try:
                    rel = str(p.relative_to(self.repo_dir)).replace("\\", "/")
                except ValueError:
                    rel = p.name
                texto = _ler_arquivo_seguro(p)
                prompts_info.append({
                    "arquivo": rel,
                    "bytes": len(texto.encode("utf-8", errors="ignore")),
                    "trecho": _neutralizar_fences(texto[:400].strip()),
                })
                guardrails += self._guardrails_de(texto, rel)
                model_deps += self._modelos_de(texto, rel)

        # Dedup determinístico preservando a primeira evidência de cada item.
        guardrails = _dedup(guardrails, chave=lambda g: g["texto"].lower())
        model_deps = _consolidar_modelos(model_deps)
        detectadas = [{"path": rel, "markers": list(mk)} for rel, mk in raizes]

        # `skill_markers` mantém o contrato antigo (nomes puros) quando a Skill é
        # a própria raiz; num pacote, traz o caminho relativo de cada marcador.
        markers_saida = [m for m in marcadores_todos if "/" not in m] or marcadores_todos

        return {
            "is_skill": True,
            "skill_markers": markers_saida,
            "skills_detectadas": detectadas,
            "manifesto_arquivo": manifesto_arquivo,
            "manifesto_trecho": _neutralizar_fences(manifesto_texto[:_MAX_BYTES_TRECHO]),
            "prompts": prompts_info,
            "guardrails": guardrails[:20],
            "model_deps": model_deps[:15],
            "skill_md": _render_md(
                markers_saida, manifesto_arquivo, manifesto_texto,
                prompts_info, guardrails[:20], model_deps[:15], detectadas,
            ),
        }


def _consolidar_modelos(itens: list[dict]) -> list[dict]:
    """Dedup de modelos, com a versão DECLARADA vencendo a citação parcial.

    `base_model: qwen2.5-coder:32b` no manifesto e a citação solta `qwen2.5-coder`
    no corpo do mesmo arquivo são a MESMA dependência — listar as duas dá a falsa
    impressão de que a Skill depende de dois modelos. Mantemos a entrada de campo
    (mais específica e confiável) e descartamos a citação contida nela.
    """
    itens = _dedup(itens, chave=lambda m: (m["modelo"].lower(), m["via"]))
    campos = [m for m in itens if m["via"] == "campo"]
    saida: list[dict] = []
    vistos: set[str] = set()
    for m in itens:
        nome = m["modelo"].lower()
        if nome in vistos:
            continue
        if m["via"] == "citação" and any(
            nome != c["modelo"].lower() and nome in c["modelo"].lower() for c in campos
        ):
            continue  # citação é pedaço de um modelo já declarado explicitamente
        vistos.add(nome)
        saida.append(m)
    return saida


def _dedup(itens: list[dict], chave) -> list[dict]:
    vistos: set = set()
    saida: list[dict] = []
    for item in itens:
        k = chave(item)
        if k not in vistos:
            vistos.add(k)
            saida.append(item)
    return saida


def _render_md(marcadores, manifesto_arquivo, manifesto_texto,
               prompts, guardrails, model_deps, detectadas=None) -> str:
    """Markdown da §22, com escala de confiança por sub-seção.

    🟢 quando o item foi lido de um arquivo real; 🔴 LACUNA quando a Skill existe
    mas aquele aspecto não está declarado em lugar nenhum — que é informação tão
    útil quanto o conteúdo (Skill sem guardrail declarado é um achado).
    """
    partes: list[str] = []

    # 22.0 só existe quando a Skill NÃO é a própria raiz (pacote de skills ou
    # Skill empacotada em subpasta) — é a informação que faltava no caso do ZIP.
    fora_da_raiz = [d for d in (detectadas or []) if d.get("path") not in (".", "", None)]
    if fora_da_raiz:
        partes.append("### 22.0 Skills detectadas na árvore")
        partes.append(f"🟢 {len(fora_da_raiz)} Skill(s) identificada(s) fora da raiz do alvo:\n")
        partes.append("| Diretório | Marcadores |")
        partes.append("|-----------|------------|")
        for d in fora_da_raiz:
            marks = ", ".join(f"`{m}`" for m in d.get("markers", []))
            partes.append(f"| `{d['path']}` | {marks} |")
        partes.append("")

    partes.append("### 22.1 Manifesto")
    if manifesto_arquivo:
        partes.append(f"🟢 Declarado em `{manifesto_arquivo}`.\n")
        partes.append("```text")
        partes.append(_neutralizar_fences(manifesto_texto[:1200].strip()))
        partes.append("```")
    else:
        partes.append("🔴 LACUNA — marcador de Skill presente "
                      f"({', '.join(f'`{m}`' for m in marcadores)}) mas sem manifesto legível.")

    partes.append("\n### 22.2 Prompts")
    if prompts:
        partes.append("🟢 Arquivos de prompt encontrados:\n")
        partes.append("| Arquivo | Bytes |")
        partes.append("|---------|-------|")
        for p in prompts:
            partes.append(f"| `{p['arquivo']}` | {p['bytes']} |")
    else:
        partes.append("🔴 LACUNA — nenhum arquivo de prompt localizado "
                      "(`prompts/`, `instructions/`, `templates/`).")

    partes.append("\n### 22.3 Guardrails")
    if guardrails:
        partes.append("🟡 Limites de comportamento detectados por evidência textual "
                      "(revisar: a extração é heurística):\n")
        for g in guardrails:
            partes.append(f"- `{g['arquivo']}:{g['linha']}` — {g['texto']}")
    else:
        partes.append("🔴 LACUNA — nenhum guardrail declarado. Uma Skill sem limite "
                      "explícito de comportamento é um risco a confirmar com o autor.")

    partes.append("\n### 22.4 Dependências de Modelo")
    if model_deps:
        partes.append("| Modelo | Origem | Como foi detectado |")
        partes.append("|--------|--------|--------------------|")
        for m in model_deps:
            confianca = "🟢 campo do manifesto" if m["via"] == "campo" else "🟡 citação no texto"
            partes.append(f"| `{m['modelo']}` | `{m['arquivo']}` | {confianca} |")
    else:
        partes.append("🔴 LACUNA — nenhuma dependência de modelo declarada; a Skill "
                      "pode assumir o modelo do host.")

    return "\n".join(partes)
