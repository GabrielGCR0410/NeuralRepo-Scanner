import logging
from pathlib import Path
from backend.code_graph import (
    build_graph,
    extract_node_source,
    imports_from_module,
    members_of_module,
    CodeGraph,
)
from ._helpers import _call_ollama_text, MODELO_ANALISE

logger = logging.getLogger(__name__)


class ExplorerAgent:
    """
    Fase 3.5 — Exploration agentic (estilo Code Wiki).
    Navega o knowledge graph iterativamente. Para cada modulo central e cada
    classe principal, faz uma chamada Ollama curta com contexto pequeno (apenas
    o trecho de codigo do no), pedindo descricao concisa. Esse mecanismo elimina
    o problema de "LLM advinhar a arquitetura" — o LLM apenas descreve um no
    por vez com fatos do grafo + trecho real do codigo.
    """

    def __init__(self, repo_dir: Path, scout: dict, archaeologist: dict,
                 max_modulos: int = 12, max_classes: int = 15):
        self.repo_dir = repo_dir
        self.scout = scout
        self.archaeologist = archaeologist
        self.max_modulos = max_modulos
        self.max_classes = max_classes

    def _safe_describe(self, prompt: str, num_predict: int = 350, fallback: str = "") -> str:
        try:
            resp = _call_ollama_text(prompt, model=MODELO_ANALISE, num_predict=num_predict)
            return (resp or "").strip() or fallback
        except Exception as e:
            logger.debug(f"ExplorerAgent: chamada falhou: {e}")
            return fallback

    def _rebuild_graph(self) -> CodeGraph | None:
        """Reconstroi o objeto CodeGraph a partir do dict salvo no scout, OU reconstroi
        do zero se o dict estiver ausente."""
        try:
            return build_graph(self.repo_dir)
        except Exception as e:
            logger.warning(f"ExplorerAgent: falha ao reconstruir grafo: {e}")
            return None

    def run(self) -> dict:
        sistema_resumo = self.scout.get("sistema_resumo", "")
        graph = self._rebuild_graph()
        if graph is None or not graph.nodes:
            return {
                "module_descriptions": {},
                "class_descriptions": {},
                "explorer_status": "skipped — grafo indisponivel",
            }

        modulos_centrais = graph.central_modules(self.max_modulos)
        if not modulos_centrais:
            modulos_centrais = graph.nodes_by_type("module")[:self.max_modulos]
        classes_principais = sorted(
            graph.nodes_by_type("class"),
            key=lambda n: -(n.linha_fim - n.linha_inicio if n.linha_fim and n.linha_inicio else 0),
        )[:self.max_classes]

        module_descriptions: dict[str, dict] = {}
        for mod in modulos_centrais:
            classes, funcoes = members_of_module(graph, mod.id)
            imports = imports_from_module(graph, mod.id)[:10]
            trecho = extract_node_source(mod, self.repo_dir, max_chars=2200)
            classes_str = ", ".join(c.nome for c in classes[:6]) or "(nenhuma)"
            funcoes_str = ", ".join(f.nome for f in funcoes[:8]) or "(nenhuma)"
            imports_str = ", ".join(imports[:8]) or "(nenhum import)"

            from backend.llm_analyzer import _wrap_untrusted, _INJECTION_DEFENSE
            prompt = f"""Voce esta documentando um sistema. Para o modulo abaixo, escreva uma descricao concisa em portugues.

{_INJECTION_DEFENSE}

Sistema: {sistema_resumo[:200]}
Modulo: `{mod.arquivo}` (linguagem: {mod.linguagem})
Classes neste modulo: {classes_str}
Funcoes neste modulo: {funcoes_str}
Modulos que ele importa: {imports_str}

Trecho de codigo (inicio do arquivo):
{_wrap_untrusted("CODE", trecho)}

Responda APENAS com 2-4 frases em portugues descrevendo:
1. O que este modulo faz especificamente.
2. Qual seu papel no sistema (entrada, dominio, infraestrutura, etc).
3. Quais sao suas interfaces publicas principais.

Nao invente. Se algo nao estiver claro pelo codigo, escreva 🔴."""

            descricao = self._safe_describe(prompt, num_predict=350,
                                             fallback=f"Modulo {mod.nome} em {mod.arquivo}. Descricao nao gerada pelo LLM.")
            module_descriptions[mod.arquivo] = {
                "nome": mod.nome,
                "arquivo": mod.arquivo,
                "linguagem": mod.linguagem,
                "classes": [c.nome for c in classes[:8]],
                "funcoes": [f.nome for f in funcoes[:12]],
                "imports": imports[:10],
                "descricao": descricao,
            }

        class_descriptions: dict[str, dict] = {}
        for cls in classes_principais:
            trecho = extract_node_source(cls, self.repo_dir, max_chars=2500)
            heranca = [e.target.split(":")[-1] for e in graph.edges
                       if e.source == cls.id and e.tipo == "inherits"]
            metodos = [n.nome for n in graph.nodes
                       if n.id.startswith(f"method:{cls.arquivo}:{cls.nome}.")][:10]

            prompt_c = f"""Voce esta documentando uma classe. Escreva descricao concisa em portugues.

{_INJECTION_DEFENSE}

Classe: {cls.nome}
Arquivo: `{cls.arquivo}` (linguagem: {cls.linguagem})
Assinatura: {cls.assinatura[:160]}
Heranca: {', '.join(heranca) if heranca else '(nenhuma)'}
Metodos detectados: {', '.join(metodos) if metodos else '(parser nao detectou)'}

Trecho de codigo:
{_wrap_untrusted("CODE", trecho)}

Responda APENAS com 2-3 frases em portugues:
1. Proposito da classe.
2. Papel/responsabilidade principal.
3. Quando ela e instanciada/usada (se inferivel do codigo).

Nao invente. Use 🔴 para o que nao estiver claro."""

            descricao_cls = self._safe_describe(prompt_c, num_predict=300,
                                                 fallback=f"Classe {cls.nome}. Descricao nao gerada.")
            class_descriptions[f"{cls.arquivo}::{cls.nome}"] = {
                "nome": cls.nome,
                "arquivo": cls.arquivo,
                "linha": cls.linha_inicio,
                "assinatura": cls.assinatura,
                "heranca": heranca,
                "metodos": metodos,
                "descricao": descricao_cls,
            }

        return {
            "module_descriptions": module_descriptions,
            "class_descriptions": class_descriptions,
            "explorer_status": f"ok | {len(module_descriptions)} modulos descritos, {len(class_descriptions)} classes descritas",
            "modulos_explorados": len(module_descriptions),
            "classes_exploradas": len(class_descriptions),
        }
