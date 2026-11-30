# 0010 — Ambiente de testes hermético (isolamento de rede e diretórios)

* Status: Aceita
* Data: 2026-09-27

## Contexto

Antes desta decisão, rodar a suíte de testes na árvore real inseria tasks
falsas no `repos.db` de produção, gravava Blueprints falsos em `_reversa_sdd/`
e no índice de busca, e produzia milhões de linhas falsas no log de custo de
LLM. Testes que disparavam o pipeline de reversa em background também podiam
gerar chamadas de verdade contra o Ollama local, o que prendia o processo do
`pytest` por minutos esperando uma geração terminar, e outros testes faziam
chamadas de rede reais para a API do GitHub, o catálogo do OpenRouter e um
host remoto de Ollama via Tailscale.

## Decisão

Ativar um ambiente hermético antes de qualquer `import backend...`, via
`hermetic_test_env.py`, carregado no primeiro `conftest.py` da árvore de
testes (`conftest.py` na raiz de `NeuralRepoScanner/` e o de `tests/`). A
ativação (`hermetic_test_env.ativar()`):

* desliga o carregamento do `.env` do desenvolvedor (`NEURALREPO_SKIP_DOTENV=1`),
  zerando as chaves de provider (OpenRouter, GitHub, HF, NVIDIA, xAI, Google,
  admin token);
* redireciona banco, `_reversa_sdd`, `_workspaces` (checkpoints e índices) e
  `PROJECTS_PATH` para um diretório temporário único por processo de teste,
  removido no `atexit`;
* aponta os hosts de Ollama (remoto, local e deminify) para portas
  loopback mortas, de modo que qualquer chamada real falhe imediatamente em
  vez de tentar gerar texto de verdade;
* bloqueia `socket.getaddrinfo`/`socket.socket.connect` para qualquer host que
  não seja loopback, a menos que `NEURALREPO_TEST_ALLOW_NETWORK=1` seja
  definido explicitamente.

Testes legados que dependem de um servidor `uvicorn` vivo (`test_backend.py`,
`test_e2e_search.py`, `test_health.py`) são pulados por padrão (`skip`, não
`fail`) quando o servidor não responde, e só rodam de fato contra um servidor
real com `NEURALREPO_LIVE_TESTS=1`.

## Consequências

* A suíte pode rodar em qualquer máquina, em qualquer ordem
  (`pytest -p randomly`), sem tocar dados de produção nem a rede externa.
* Um teste que precise validar comportamento de rede real precisa optar
  explicitamente por `NEURALREPO_TEST_ALLOW_NETWORK=1` ou pelos testes live
  com `NEURALREPO_LIVE_TESTS=1`, tornando o custo de rede visível e
  intencional em vez de acidental.
* Qualquer novo módulo que leia configuração ou monte caminhos de artefato no
  nível de import precisa continuar lendo essas variáveis de ambiente (ou
  `NeuralRepoScanner/backend/config.py`) em vez de fixar caminhos, sob pena de recriar o
  vazamento entre testes e produção que motivou esta decisão.
