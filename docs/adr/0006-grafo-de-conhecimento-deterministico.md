# 0006 — Grafo de conhecimento determinístico como fonte de fatos dos agentes

* Status: Aceita
* Data: 2026-09-27

## Contexto

A abordagem inicial de gerar documentação técnica por LLM era jogar texto
bruto do repositório no modelo e pedir que ele descrevesse a arquitetura. Isso
é sensível a alucinação: o modelo pode inventar módulos, classes ou relações
que não existem, e não há como distinguir depois o que veio do código do que
veio da imaginação do modelo.

## Decisão

Construir primeiro um grafo de conhecimento determinístico
(`NeuralRepoScanner/backend/code_graph.py`, função pública `build_graph(repo_dir)`), sem
depender de LLM, e usar esse grafo como base de fatos para todos os agentes
seguintes do pipeline. A construção usa três estratégias em ordem de
precedência: Tree-sitter quando disponível (parser oficial, máxima precisão),
o módulo `ast` nativo do Python como fallback para arquivos `.py`, e regex
resilientes como fallback universal para outras linguagens. Cada nó do grafo
tem id, tipo, nome, arquivo, linha de início e fim, e assinatura; cada aresta
tem origem, destino e tipo (`calls`, `inherits`, `imports`). Entidades de
domínio que o LLM propõe em fases posteriores só são aceitas se ancorarem em
um símbolo real do grafo (ou, como fallback mais fraco, em um nome de
diretório) — mecanismo chamado de *grounding* (`NeuralRepoScanner/backend/agents/entity_grounding.py`).
Sem nenhuma entidade ancorada, o ERD nem chega a ser pedido ao LLM: o sistema
emite uma lacuna honesta em vez de arriscar um diagrama fantasioso.

## Consequências

* O grafo vira a fonte única de verdade estrutural do repositório analisado;
  agentes de síntese descrevem o grafo em vez de re-descobrir a estrutura a
  cada chamada de LLM, o que reduz o custo de tokens e a chance de alucinação.
* O grafo persiste em `code_graph.json` dentro dos artefatos de reversa (ADR
  0005) e é reutilizado depois pelo chat contextual sobre o repositório
  analisado, sem precisar reprocessar o código-fonte.
* O grounding descarta ativamente conteúdo do LLM que não tem lastro no
  código; isso é uma escolha deliberada de precisão sobre completude — o
  sistema prefere uma lacuna documentada a uma entidade inventada.
* Linguagens sem gramática Tree-sitter instalada e sem suporte no `ast` do
  Python caem no fallback de regex, que é necessariamente menos preciso; essa
  degradação é aceita como trade-off para manter cobertura universal de
  linguagem sem exigir todas as gramáticas Tree-sitter instaladas.
