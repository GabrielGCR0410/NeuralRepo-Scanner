# Architecture Decision Records (ADR)

Este diretório reúne as decisões de arquitetura do NeuralRepo Scanner no formato
[MADR](https://adr.github.io/madr/) (Markdown Architecture Decision Records):
cada registro descreve **Status**, **Contexto**, **Decisão** e **Consequências**.

## Convenções

- Numeração sequencial de 4 dígitos: `NNNN-titulo-em-kebab-case.md`.
- Um ADR não é reescrito quando a decisão muda; um novo ADR é criado e o antigo
  passa para o status "Substituída por ADR-NNNN".
- Um complemento que mantém a decisão entra no próprio ADR, numa seção
  "Atualização (data)", e o índice registra a data no status.
- A data de cada ADR é a data de redação deste conjunto inicial de registros
  (2026-09-27) quando a data histórica exata da decisão não pôde ser confirmada
  no código ou no controle de versão.

## Índice

| ADR | Título | Status |
|-----|--------|--------|
| [0001](0001-llm-local-first-com-fallback-em-nuvem.md) | LLM local-first com Ollama e fallback em nuvem sob quarentena | Aceita |
| [0002](0002-sqlite-com-sqlalchemy.md) | SQLite com SQLAlchemy como persistência única | Aceita |
| [0003](0003-frontend-vanilla-js-sem-build.md) | Frontend em JavaScript puro sem toolchain de build | Aceita (CDN substituído pela 0011) |
| [0004](0004-tasks-em-memoria-espelhadas-em-sqlite.md) | Tasks em background: singleton em memória espelhado em SQLite | Aceita |
| [0005](0005-artefatos-de-reversa-em-disco.md) | Artefatos da engenharia reversa persistidos em disco, fora do banco | Aceita |
| [0006](0006-grafo-de-conhecimento-deterministico.md) | Grafo de conhecimento determinístico como fonte de fatos dos agentes | Aceita |
| [0007](0007-roteamento-de-modelo-por-agente.md) | Roteamento de modelo LLM por agente (tiers) | Aceita |
| [0008](0008-scores-deterministicos-em-python.md) | Scores de confiança calculados em Python, nunca pelo LLM | Aceita |
| [0009](0009-indice-trigram-para-busca-cross-repo.md) | Índice trigram para busca textual cross-repo | Aceita |
| [0010](0010-ambiente-de-testes-hermetico.md) | Ambiente de testes hermético (isolamento de rede e diretórios) | Aceita |
| [0011](0011-modo-somente-local-por-padrao.md) | Modo somente local por padrão e interface sem dependências externas | Aceita |
| [0012](0012-conexoes-salvas-pela-interface.md) | Hosts e chaves cadastrados pela interface, fora do código | Aceita (atualizada em 28/11/2026: host remoto pela Tailscale) |

Ver também: [Arquitetura](../architecture.md), [Pipeline Reversa](../reversa-pipeline.md).
