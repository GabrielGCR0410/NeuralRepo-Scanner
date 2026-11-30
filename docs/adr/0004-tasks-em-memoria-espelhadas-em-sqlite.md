# 0004 — Tasks em background: singleton em memória espelhado em SQLite

* Status: Aceita
* Data: 2026-09-27

## Contexto

Operações pesadas (análise de repositório, engenharia reversa completa,
varreduras de portfólio) não podem bloquear a requisição HTTP que as dispara:
podem levar de minutos a mais de uma hora. O cliente (frontend) precisa
acompanhar o progresso por polling. Além disso, o servidor pode ser reiniciado
(deploy, crash, restart manual pelo endpoint administrativo) enquanto uma
tarefa está em andamento, e a UI precisa continuar conseguindo consultar o
status dessa tarefa depois do reinício.

## Decisão

Implementar as tarefas de background com `threading.Thread(daemon=True)` —
não `asyncio.create_task` nem o `BackgroundTasks` nativo do FastAPI — e manter
o estado de cada tarefa num singleton em memória, `active_tasks`
(`NeuralRepoScanner/backend/state.py`). Esse dicionário é uma estrutura observável: toda
mutação (`__setitem__`/`.update()`) é automaticamente espelhada na tabela
`background_tasks` do SQLite, sob um lock global (`threading.RLock`). Uma
tarefa concluída permanece 60 segundos em memória
(`_COMPLETED_TTL_SECONDS = 60`) para tolerar o intervalo de polling do
frontend, e depois disso passa a ser resolvida só pelo SQLite — até 7 dias,
quando é removida por `cleanup_old_background_tasks`. No boot,
`recover_interrupted_tasks()` varre o banco e marca como `interrupted`
qualquer tarefa que estivesse `running`/`pending` quando o processo parou. O
cancelamento é uma flag (`is_cancelled`) e, uma vez marcada, o estado
`cancelled` é tratado como terminal: um runner não pode sobrescrevê-lo para
outro status.

## Consequências

* O cliente sempre resolve `GET /api/status/{task_id}` da mesma forma,
  independente de o processo do servidor ter reiniciado no meio do caminho —
  a camada de memória é só uma otimização de latência sobre a fonte de
  verdade em disco.
* `threading.Thread` foi escolhido em vez de `asyncio` porque grande parte do
  trabalho (chamadas de rede síncronas via `requests`, subprocessos de
  descompiladores, geração de LLM via bibliotecas síncronas) não é
  naturalmente assíncrona; rodar em thread evita reescrever essas integrações
  para `async`/`await`.
* O custo é a necessidade de um lock explícito para toda leitura/escrita de
  `active_tasks`, e a atenção redobrada em cancelamento cooperativo (nenhuma
  API de `threading` mata uma thread à força — ver os agentes da reversa e os
  tetos de tempo descritos em [Pipeline Reversa](../reversa-pipeline.md)).
* Uma tarefa nunca "sai do nada" quando o servidor reinicia no meio dela: ela
  aparece como `interrupted`, um estado terminal explícito, em vez de ficar
  presa em `running` para sempre.
