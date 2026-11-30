# Referência da API

API HTTP do NeuralRepo Scanner, servida pelo FastAPI em `http://127.0.0.1:9000` (porta configurável em `APP_PORT`).

A documentação interativa é gerada automaticamente a partir do código:

- **Swagger UI:** `http://127.0.0.1:9000/docs`. Funciona sem internet: o Swagger UI vem de `frontend/vendor/`.
- **Schema OpenAPI:** `http://127.0.0.1:9000/openapi.json`

O `/redoc` está desligado: ele carregava os arquivos de um CDN, que a CSP bloqueia.

Esta página é um índice das rotas. Para os campos de requisição e resposta, consulte o Swagger UI.

## Convenções

### Tarefas em segundo plano

As operações longas (análise, Pipeline Reversa, varreduras e reavaliações) respondem imediatamente com um `task_id` e continuam em segundo plano:

1. Dispare a operação, por exemplo `POST /api/analyze`, e guarde o `task_id`.
2. Acompanhe o progresso com `GET /api/status/{task_id}`, que devolve o status, a porcentagem, a mensagem e o resultado.
3. Para cancelar, use `DELETE /api/status/{task_id}`.

Uma requisição repetida para uma URL que já está em análise reaproveita a tarefa ativa em vez de criar outra.

### Rotas administrativas

As rotas marcadas com ✔ na coluna **Admin** têm efeito pesado ou destrutivo e passam por `require_admin` (`NeuralRepoScanner/backend/services/auth.py`), que aplica três proteções:

1. **Somente acesso local:** só aceita clientes em loopback (`127.0.0.1`/`::1`). Para liberar acesso remoto, defina `ADMIN_ALLOW_REMOTE=true`.
2. **Anti-CSRF:** recusa com `403` as requisições que o navegador marca como vindas de outra origem, pelos cabeçalhos `Sec-Fetch-Site` e `Origin`.
3. **Token opcional:** se `ADMIN_TOKEN` estiver definido no `.env`, a requisição precisa do cabeçalho `X-Admin-Token` correspondente. Sem ele, a resposta é `401`.

### Erros

Os erros seguem o formato padrão do FastAPI, `{"detail": "..."}`:

| Código | Significado |
|---|---|
| `400` | Entrada inválida |
| `401` / `403` | Acesso negado |
| `404` | Recurso inexistente |
| `409` | Conflito, como um pipeline já em andamento |
| `413` | Upload acima do limite |
| `422` | Validação falhou |

No `422` da validação automática do corpo ou dos parâmetros (a que o FastAPI faz pelos modelos de cada rota), `detail` é uma lista, e cada item traz só `loc` (onde está o erro), `msg` e `type`, em JSON ASCII. O valor recebido não volta na resposta. Duas rotas conferem campos à mão e respondem `422` com `detail` em texto, também sem o valor recebido: `POST /api/benchmark/run` (`n` e `tasks`) e `POST /api/validate/run` (`timeout`). Os `400` da aba Conexões também não repetem o valor digitado.

## Rotas

### Análise

| Método | Rota | Admin | Descrição |
|---|---|---|---|
| `POST` | `/api/analyze` | ✔ | Inicia a análise de um repositório em background. |
| `POST` | `/api/analyze_file` | ✔ | Recebe um arquivo (.txt, .pdf, .docx), extrai URLs e skills e as analisa em background. |
| `GET` | `/api/check_updates` | ✔ | Inicia verificação de novos commits nos repositórios GitHub do histórico. |
| `DELETE` | `/api/status/{task_id}` |  | Cancela uma tarefa em andamento. |
| `GET` | `/api/status/{task_id}` |  | Retorna o estado atual de uma tarefa em background. |
| `POST` | `/api/update_all` | ✔ | Reavalia todos os repositórios do histórico em background. |

### Interface

| Método | Rota | Admin | Descrição |
|---|---|---|---|
| `GET` | `/` |  | Serve a interface web (também em `/index.html`), com `Cache-Control: no-cache`: o navegador pode guardar a página, mas confere com o servidor antes de reusá-la, e assim não mostra uma versão antiga depois de uma atualização. O `script_v4.js` e o `style.css` não levam esse cabeçalho: o `?v=` com que a página os pede muda a cada versão. |

### Benchmark de skills

| Método | Rota | Admin | Descrição |
|---|---|---|---|
| `GET` | `/api/benchmark/history` |  | Histórico de benchmarks rodados (evaluations.json). |
| `POST` | `/api/benchmark/run` |  | Executa um benchmark A/B de conjuntos de regras (skills) sobre tarefas de teste. |

### Diagnóstico e provedores de LLM

| Método | Rota | Admin | Descrição |
|---|---|---|---|
| `GET` | `/api/device/metrics` |  | Custo computacional no dispositivo: RAM, CPU, RAM/VRAM dos modelos carregados, tokens/s, tempo até o 1º token e a classificação de impacto na experiência. Parâmetro `janela_min` (1 a 1440, padrão 30). |
| `GET` | `/api/health/llm` |  | Status dos hosts Ollama configurados: `hosts.remoto` e `hosts.local` dizem se cada um respondeu, e `active_host` (`REMOTO` ou `LOCAL`) diz qual atende a análise. |
| `GET` | `/api/llm/cost_stats` |  | Telemetria de custo e uso das chamadas de LLM. |
| `GET` | `/api/llm/providers` |  | Status de todos os provedores de LLM, estatísticas de uso e circuit-breaker. |
| `GET` | `/api/reversa/diagnose` |  | Faz diagnóstico end-to-end do pipeline Reversa. |

### Conexões (onde a inferência roda e chaves)

Todas exigem as rotas administrativas. As respostas trazem o estado completo da aba; a chave do OpenRouter vem só mascarada. `{item_id}` é o id do item na lista. Nas rotas `.../usar`, ele também aceita `env` (voltar ao valor do `.env`) e `nenhum`; `PUT` e `DELETE` com `env` ou `nenhum` respondem 400, porque o item do `.env` só muda no próprio arquivo. Se `configuracao_local.json` estiver ilegível, `GET` traz o motivo em `erro_arquivo`, o servidor passa a usar só o host local sem nuvem, e as alterações respondem 409 sem gravar nada até o reinício.

| Método | Rota | Admin | Descrição |
|---|---|---|---|
| `GET` | `/api/conexoes` | sim | Hosts remotos (cada um com `url`, `endereco` e `porta`), `tailscale.este_dispositivo`, host local, chaves, item em uso e permissão de nuvem. |
| `PUT` | `/api/conexoes/tailscale` | sim | Grava de uma vez o que a janela da Tailscale (uma VPN, rede privada virtual, que liga os dispositivos do usuário) mostra: `este_dispositivo` (obrigatório), `dispositivos` (`[{id, nome, endereco, porta}]`, com `id` nulo para um dispositivo novo e `porta` nula para 11434), `ativo` (a posição na lista do dispositivo em uso, ou `null` para usar o host local) e `carregados` (opcional: os ids que a janela mostrou ao abrir). Com `carregados`, só é apagado quem a janela carregou e não voltou; um dispositivo salvo depois, em outra aba, fica. Sem ele, a lista vale como completa, e quem ficou fora é apagado. O host do `.env` não muda. |
| `POST` | `/api/conexoes/hosts` | sim | Adiciona um host remoto por URL (`url`, `nome` opcional, `usar`). Aceita qualquer endereço de host Ollama, sem as regras da Tailscale. A interface não usa mais esta rota: ela grava pela `PUT /api/conexoes/tailscale`. |
| `PUT` | `/api/conexoes/hosts/{item_id}` | sim | Edita endereço e/ou nome, também sem as regras da Tailscale. A interface não usa esta rota. |
| `DELETE` | `/api/conexoes/hosts/{item_id}` | sim | Apaga o host. Se ele estava em uso, a análise passa ao host local (`host_remoto_ativo` = `nenhum`), e não ao host remoto do `.env`. |
| `POST` | `/api/conexoes/hosts/{item_id}/usar` | sim | Escolhe o host em uso (`nenhum` = só o host local). Um item da lista só entra em uso com as regras da janela (abaixo): ID da Tailscale, diferente de `este_dispositivo` (em qualquer porta) e do host local (na mesma porta), e nome que não aponte para fora da Tailscale. O do `.env` só não pode ser igual ao host local. |
| `POST` | `/api/conexoes/chaves` | sim | Adiciona uma chave do OpenRouter (`api_key`, `nome` opcional, `usar`). |
| `PUT` | `/api/conexoes/chaves/{item_id}` | sim | Edita o nome e/ou troca a chave (vazia mantém a atual). |
| `DELETE` | `/api/conexoes/chaves/{item_id}` | sim | Apaga a chave. |
| `POST` | `/api/conexoes/chaves/{item_id}/usar` | sim | Escolhe a chave em uso (`nenhum` = nenhuma). |
| `PUT` | `/api/conexoes/host-local` | sim | Endereço e nome do host local (`url`, `nome`, `restaurar`). O endereço precisa ser deste computador, em qualquer porta, com `http` ou `https`: IP de loopback (`127.0.0.0/8` ou `::1`), `localhost`, um nome terminado em `.localhost` ou `host.docker.internal`; outro responde 400. `restaurar` volta endereço e nome ao `.env` (ou ao padrão), e a `url` vazia volta só o endereço, guardando o `nome`. Responde 400 se o resultado deixar o host local igual ao host remoto em uso, também na volta ao `.env`, e recusa o endereço de um dispositivo remoto salvo. O `OLLAMA_LOCAL_URL` do `.env`, ou um endereço salvo antes desta regra, passa pela mesma validação quando entra em uso: se não for deste computador, ou se a rota também o recusaria (usuário e senha, caminho, outro esquema), é ignorado, e vale o próximo da ordem (o salvo, o do `.env`, `http://127.0.0.1:11434`). Sem `http://`, ele vale com `http://`. O nome salvo junto com um endereço ignorado também é ignorado, e os dois saem do arquivo na próxima gravação desta rota. No estado (`GET /api/conexoes` e a resposta de cada alteração), `host_local.url` é o endereço em uso, `host_local.origem` diz de onde ele vem (`interface`, `env` ou `padrao`), `host_local.url_salva` e `host_local.nome_salvo` trazem só o que foi salvo e vale, e `host_local.aviso` traz as frases do que foi ignorado (vazio quando não há). O host remoto escolhido que ficar no mesmo endereço do host local sai de uso: `host_remoto_em_uso.id` vem `nenhum`, nenhum item vem com `em_uso`, e a frase entra em `host_local.aviso`. Nessa situação, esta rota não responde 400 e grava `host_remoto_ativo` = `nenhum`. |
| `PUT` | `/api/conexoes/nuvem` | sim | Permite ou não a nuvem (`permitida`: `true`, `false` ou `null` para voltar ao `.env`). |
| `POST` | `/api/conexoes/testar` | sim | Consulta `/api/version` de um endereço e diz se ele respondeu, com a versão, e se o endereço é da Tailscale (`na_tailscale`: `true` se todos os IPs do nome estão nas faixas dela, `false` se algum não está, `null` se o nome não foi resolvido). |

Regras de `PUT /api/conexoes/tailscale`: `este_dispositivo` e cada `endereco` são IDs na Tailscale, sem esquema nem porta. Vale um IP das faixas dela (`100.64.0.0/10` ou `fd7a:115c:a1e0::/48`; o IPv6 com ou sem colchetes) ou o nome completo do MagicDNS (o serviço de nomes da Tailscale): terminado em `.ts.net` e com pelo menos quatro rótulos (as partes separadas por ponto), `dispositivo.tailnet.ts.net` (a tailnet é a rede da conta na Tailscale), como `mini-pc.tail1234.ts.net`. O nome curto (`mini-pc`) é recusado, porque com a Tailscale desligada ele pode ser achado na rede de casa, e o nome incompleto (`tail1234.ts.net`) também. Cada nome novo ou alterado, e o do dispositivo em uso, é resolvido no DNS (o serviço que traduz nomes em IPs) ao salvar, e o que aponta para algum IP fora das faixas é recusado; um nome que não resolve passa. Nenhum dispositivo remoto pode ser este dispositivo, em qualquer porta, nem o host local ou outro da lista na mesma porta (outra porta é outro Ollama). Nessas comparações, o mesmo IP conta também escrito de outro jeito (como `::ffff:100.x.y.z`), e o nome curto de um item antigo vale o nome completo; um nome e um IP não são comparados entre si. A lista vai até 50 dispositivos. Tudo é conferido antes de gravar, e nada é gravado quando algo falha. Um valor inválido responde 400, e o erro de uma linha da lista começa com "Dispositivo N: ". Os erros de tipo e de faixa (porta fora de 1 a 65535, `ativo` negativo, mais de 50 dispositivos no corpo, campo faltando) respondem 422, com `detail` em lista. Com `carregados`, os dispositivos salvos depois, em outra aba, contam no limite: se a soma passar de 50, a resposta é 400. Uma linha igual a um deles, na mesma porta, ou um `este_dispositivo` igual a um deles, em qualquer porta, também responde 400, com uma mensagem que pede para reabrir a janela. Um `id` que não é de um dispositivo salvo responde 404. Um dispositivo salvo antes destas regras (com o nome curto ou, por URL, fora das faixas) que volta com o mesmo endereço e a mesma porta fica como estava; marcado em `ativo`, ele precisa seguir as regras.

### Histórico

| Método | Rota | Admin | Descrição |
|---|---|---|---|
| `GET` | `/api/history` |  | Retorna repositórios analisados, ordenados alfabeticamente por nome. |
| `POST` | `/api/history/cleanup` |  | Lista (ou remove) entradas do histórico cuja URL aponta para arquivos individuais. |
| `GET` | `/api/history/stats` |  | Retorna estatísticas do histórico (total de repos, com Reversa, por fonte). |
| `DELETE` | `/api/history/{repo_id}` |  | Remove um repositório do histórico pelo ID. |
| `PUT` | `/api/history/{repo_id}/tags` |  | Atualiza as tags manuais de um repositório. |

### Portfólio de projetos

| Método | Rota | Admin | Descrição |
|---|---|---|---|
| `GET` | `/api/projects` |  | Lista os projetos disponíveis em PROJECTS_PATH. |
| `POST` | `/api/scan_projects` |  | Inicia a varredura de um projeto local em background e retorna o task_id para polling. |

### Pipeline Reversa

| Método | Rota | Admin | Descrição |
|---|---|---|---|
| `POST` | `/api/reversa/accept_update/{repo_id}` | ✔ | Aceita ou recusa rodar de novo a Engenharia Reversa após uma atualização detectada no repositório. |
| `GET` | `/api/reversa/agents_help` |  | Retorna o catálogo de agentes Reversa. |
| `POST` | `/api/reversa/analyze` | ✔ | Dispara o pipeline Reversa por URL. |
| `POST` | `/api/reversa/analyze/{owner}/{repo}/{focus_path:path}` | ✔ | Análise Reversa focada em uma subpasta do repositório. |
| `POST` | `/api/reversa/analyze_by_id/{repo_id}` |  | Dispara o pipeline Reversa para um repositório individual do histórico. |
| `POST` | `/api/reversa/analyze_local` | ✔ | Dispara o pipeline Reversa em um sistema local (sem clonagem). |
| `GET` | `/api/reversa/artifacts/{repo_name}` |  | Lista os artefatos Reversa disponíveis para um repositório, com tamanho e timestamp. |
| `POST` | `/api/reversa/authorize_path` | ✔ | Autoriza, em runtime, uma pasta fora do sandbox para análise local. |
| `POST` | `/api/reversa/batch` | ✔ | Aplica o pipeline Reversa a todos os repositórios já no banco em background. |
| `GET` | `/api/reversa/blueprint/{repo_name}/pdf` |  | Exporta o Blueprint do repositório em PDF. |
| `POST` | `/api/reversa/chat/{repo_name}` |  | Chat contextual sobre o repositório, apoiado no grafo de conhecimento gerado pelo pipeline. |
| `GET` | `/api/reversa/clarify/{repo_name}` |  | Retorna as clarifications (perguntas + respostas atuais) de um repo. |
| `POST` | `/api/reversa/clarify/{repo_name}` |  | Aplica respostas do usuário ao clarifications.json e persiste. |
| `POST` | `/api/reversa/export_diagrams/{repo_name}` | ✔ | Exporta diagramas Mermaid via mermaid-cli (mmdc). |
| `POST` | `/api/reversa/identity` |  | Resolve a identidade (pasta de artefatos Reversa) de um repositório. |
| `GET` | `/api/reversa/installed_programs` | ✔ | Lista os programas INSTALADOS na máquina para o seletor de Engenharia Reversa. |
| `POST` | `/api/reversa/open_folder` |  | Abre no Explorer do Windows a pasta de artefatos Reversa do repositório. |
| `POST` | `/api/reversa/queue` | ✔ | Enfileira o pipeline Reversa para uma lista de repositórios do histórico (por ID). |
| `POST` | `/api/reversa/rename/{repo_name}` | ✔ | Renomeia a identidade de um repositório para um nome legível. |
| `POST` | `/api/reversa/reset/{repo_name}` | ✔ | Apaga apenas o checkpoint de um repositório, forçando nova execução. |
| `POST` | `/api/reversa/scan_local` | ✔ | Análise profunda de uma pasta local arbitrária. |
| `GET` | `/api/reversa/status/{repo_name}` |  | Retorna o estado atual do pipeline para um repositório. |
| `GET` | `/api/reversa/synthetic_prompt/{repo_name}` |  | Gera um prompt sintético a partir do Blueprint, para uso em IDEs com IA. |
| `DELETE` | `/api/reversa/uninstall/{repo_name}` | ✔ | Remove artefatos Reversa e checkpoint de um repositório. |
| `POST` | `/api/reversa/upload_archive` | ✔ | Upload de um ZIP com uma pasta inteira para análise local. |

### Busca cross-repo

| Método | Rota | Admin | Descrição |
|---|---|---|---|
| `POST` | `/api/search/cross_repo` |  | Busca regex instantânea sobre todos os Blueprints já gerados. |
| `GET` | `/api/search/embed_stats` |  | Status do índice de embeddings (busca semântica): itens, dim, modelo, host. |
| `GET` | `/api/search/index_stats` |  | Estatísticas do índice trigram: total de docs, trigramas, tamanho, último rebuild. |
| `POST` | `/api/search/rebuild_embeddings` |  | (Re)constrói o índice de embeddings a partir de todos os repos do banco. |
| `POST` | `/api/search/rebuild_index` |  | Reconstrói o índice trigram completo a partir de todos os Blueprints existentes. |
| `POST` | `/api/search/repos` |  | Busca unificada: banco (TODOS os repos escaneados) + Blueprints (conteúdo). |

### Busca proativa, Roadmap e Radar

| Método | Rota | Admin | Descrição |
|---|---|---|---|
| `POST` | `/api/directed_search` |  | Inicia busca direcionada de repositórios que complementam um projeto específico. |
| `POST` | `/api/proactive_search` |  | Inicia a descoberta proativa de repositórios em background. |
| `POST` | `/api/process_radars` |  | Inicia o processamento manual dos Radares de reaproveitamento. |
| `POST` | `/api/process_roadmaps` |  | Inicia o processamento manual de roadmaps. |
| `POST` | `/api/push_suggestions` |  | Inicia a análise proativa de portfolio para sugestões. |
| `POST` | `/api/translate_responses` |  | Traduz para pt-BR os nomes e descrições existentes nos arquivos Roadmap e Radar. |

### Skills

| Método | Rota | Admin | Descrição |
|---|---|---|---|
| `GET` | `/api/skills/history` |  | Retorna todas as skills analisadas, ordenadas por projeto e nome. |
| `POST` | `/api/skills/scan` |  | Varre as pastas de skills configuradas e analisa cada uma via LLM. |
| `POST` | `/api/skills/update_all` |  | Reavalia todas as skills do histórico relendo os arquivos do disco e chamando o LLM. |
| `DELETE` | `/api/skills/{skill_id}` |  | Remove uma skill do histórico pelo ID. |

### Sistema e tarefas

| Método | Rota | Admin | Descrição |
|---|---|---|---|
| `GET` | `/api/system/ping` |  | Health-check leve; o frontend o usa para detectar quando o servidor voltou. |
| `POST` | `/api/system/restart` | ✔ | Reinicia o servidor. |
| `POST` | `/api/system/shutdown` | ✔ | Encerra o servidor de forma graciosa. |
| `GET` | `/api/tasks/active` |  | Lista as tarefas em execução ou pendentes. |

### Validador de repositórios

| Método | Rota | Admin | Descrição |
|---|---|---|---|
| `POST` | `/api/validate/cleanup` | ✔ | Remove um repo do cache isolado (containment estrito). |
| `GET` | `/api/validate/history` |  | Histórico de avaliações + tabela comparativa. |
| `POST` | `/api/validate/plan` |  | Discovery + plano de testes (não executa nada — gate humano). |
| `POST` | `/api/validate/run` | ✔ | Executa o plano após aprovação humana, em sandbox. `background=true` → tarefa de fundo. |
