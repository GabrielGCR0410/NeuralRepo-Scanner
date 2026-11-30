# 0001 — LLM local-first com Ollama e fallback em nuvem sob quarentena

* Status: Aceita
* Data: 2026-09-27

## Contexto

O propósito do NeuralRepo Scanner é auditar e documentar repositórios de
terceiros, muitas vezes contendo código sensível ou proprietário. Enviar esse
código para um serviço de LLM na nuvem, por padrão, contradiz o objetivo de
uso pessoal e air-gapped do projeto. Ao mesmo tempo, inferência local por
hardware modesto pode ser lenta ou indisponível, e alguns modelos maiores só
existem em nuvem.

## Decisão

Tornar o Ollama local o provider padrão e único ativo sem nenhuma
configuração adicional, com dois hosts possíveis (`OLLAMA_REMOTO_URL`,
`OLLAMA_LOCAL_URL`) para failover entre uma máquina maior e uma máquina
local. Providers de nuvem (OpenRouter como caminho suportado; xAI, OpenAI,
Google AI Studio e NVIDIA como legado) só entram em ação se o usuário
configurar a respectiva chave de API **e** o nome do provider estiver na
allowlist de quarentena. Essa allowlist é lida da env `LLM_ALLOWED_PROVIDERS`
(default `ollama,lmstudio,openrouter`) para a constante
`QUARANTINE_ALLOWED_PROVIDERS` em `NeuralRepoScanner/backend/config.py`, e é aplicada em três
camadas independentes dentro de `NeuralRepoScanner/backend/llm_providers.py`: no registro de
providers disponíveis, em `is_configured()` de cada provider, e na resolução
final da cadeia (`LLM_PROVIDER_ORDER`). Um provider fora da allowlist nunca é
chamado, mesmo que sua chave esteja preenchida no `.env`.

Para conter o risco de custo e de indisponibilidade de um provider externo, os
providers compatíveis com a API da OpenAI usam um circuit-breaker: dois
falhas fatais seguidas (`CIRCUIT_FAILURE_THRESHOLD = 2`) em status HTTP
`401/402/403/404/429` (`404` excluído para o OpenRouter, onde é erro
por-modelo, não do provider) abrem o circuito por 300 segundos
(`CIRCUIT_COOLDOWN_SECONDS`), evitando martelar um provider fora do ar ou sem
crédito.

## Consequências

* Com o `.env` vazio de chaves de nuvem, o sistema opera 100% local por
  construção, não por convenção — a allowlist é fail-closed por padrão.
* Reativar um provider legado exige uma ação explícita e documentada do
  usuário (preencher a chave e incluir o nome na allowlist), nunca um
  comportamento automático de fallback silencioso para a nuvem.
* O circuit-breaker limita o dano de um provider degradado, mas soma latência
  de até 300 segundos de cooldown antes de uma nova tentativa; isso é aceito
  como trade-off por ser preferível a uma cadeia de retries imediatos contra
  um serviço que já sinalizou falha de autenticação ou cota.
* `LLM_PROVIDER_PIN`, que força um único provider sem fallback, existe no
  código mas não deve ser recomendado como configuração padrão: ele quebra o
  roteamento de custo/qualidade da cadeia normal.
