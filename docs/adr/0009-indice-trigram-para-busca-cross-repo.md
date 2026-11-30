# 0009 — Índice trigram para busca textual cross-repo

* Status: Aceita
* Data: 2026-09-27

## Contexto

Cada execução do pipeline de engenharia reversa produz um Blueprint extenso.
Com centenas de repositórios já analisados, encontrar em qual Blueprint um
determinado termo, função ou padrão de texto aparece exigiria varrer todos os
arquivos a cada busca, ou manter um serviço de busca externo (Elasticsearch,
Solr) só para esse propósito — desproporcional para uma aplicação de uso
pessoal e local.

## Decisão

Implementar em Python um índice trigram (na linha do algoritmo popularizado
por Russ Cox para busca regex em código) sobre o conjunto de Blueprints
gerados, persistido em `_workspaces/.trigram_index/`. A busca por regex é
protegida contra ReDoS por limites explícitos em `NeuralRepoScanner/backend/trigram_index.py`:
`MAX_PATTERN_LEN = 200` caracteres de padrão, `REGEX_TIMEOUT_S = 2.0` segundos
por documento/campo e `REGEX_PRAZO_TOTAL_S = 5.0` segundos para a busca
inteira, usando o motor `regex` (que libera a GIL e suporta timeout nativo),
com fallback documentado quando indisponível.

## Consequências

* Busca cross-repo responde em menos de 200 ms sobre o corpus de Blueprints
  sem infraestrutura externa, mantendo a filosofia local-first do projeto.
* Os limites de tamanho de padrão e de tempo protegem contra um padrão regex
  patológico (ou deliberadamente malicioso, já que parte da entrada pode vir
  de conteúdo de repositórios de terceiros) travar o processo do servidor.
* O índice precisa ser atualizado a cada novo Blueprint gerado ou modificado;
  um Blueprint gravado fora do fluxo normal do orquestrador (edição manual,
  por exemplo) não aparece na busca até a próxima atualização do índice.
* Por viver em `_workspaces/`, fora da árvore versionada, o índice é
  descartável e reconstruível a qualquer momento a partir dos Blueprints em
  `_reversa_sdd/`.
