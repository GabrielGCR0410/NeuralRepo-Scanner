# Referência de Configuração

Toda a configuração do NeuralRepo Scanner é feita por variáveis de ambiente, normalmente através de um arquivo `.env` na raiz de `NeuralRepoScanner/`. O template versionado com todas as variáveis documentadas e sem segredos é `NeuralRepoScanner/.env.example` — copie-o para `.env` e preencha apenas o que for necessário.

Esta referência foi conferida contra `NeuralRepoScanner/backend/config.py`: em caso de divergência entre este documento e o código, **o código vence**.

## Precedência e carregamento

- O `.env` da instalação é carregado com `override=True`: mesmo que o ambiente do sistema operacional já tenha uma variável definida (por exemplo, de outra instalação do projeto), o valor do `.env` local prevalece.
- Definir `NEURALREPO_SKIP_DOTENV=1` no ambiente pula o carregamento do `.env` por completo. É assim que as suítes de teste (via `hermetic_test_env.py`) garantem isolamento total de chaves e caminhos de produção — não é recomendado usar essa variável em uso normal.
- Reiniciar o servidor pela própria interface (botão "Reiniciar o servidor") relê o `.env` editado, sem precisar encerrar o processo manualmente.
- **Configuração feita pela interface.** A aba Conexões grava em `NeuralRepoScanner/configuracao_local.json` (fora do Git; `NEURALREPO_CONFIG_LOCAL_PATH` muda o caminho) a escolha de onde a inferência roda, o ID deste dispositivo na Tailscale (uma VPN, rede privada virtual, que liga os seus dispositivos), os dispositivos remotos, as chaves do OpenRouter, o host local, os nomes de dispositivo e a permissão de nuvem. O item escolhido na aba vale por cima do `.env`; sem escolha, vale o `.env`; sem `.env`, o padrão (o host local, sem nuvem). As mudanças feitas pela aba valem sem reiniciar.

## Caminhos relativos

Um valor relativo em qualquer variável de caminho (ex.: `PROJECTS_PATH=Projetos_Demo`) é resolvido em relação à raiz da instalação — a pasta **pai** de `NeuralRepoScanner/` (chamada `APP_ROOT` no código). Isso permite mover a pasta inteira do projeto para outro local sem editar o `.env`. Caminhos absolutos são usados como estão.

## Operação 100% local

Com `LLM_LOCAL_ONLY=true`, o padrão, a inferência roda só no Ollama ou no LM Studio. Provedores de nuvem ficam fora da cadeia mesmo com chave preenchida (`OPENROUTER_API_KEY`, `XAI_API_KEY`, `OPENAI_API_KEY`, `GOOGLE_GENERATIVE_AI_API_KEY`, `NVIDIA_API_KEY`), e nenhuma chamada a provedor de nuvem é feita para inferência de IA.

O modo não bloqueia o host remoto, que é outro dispositivo seu pela Tailscale: em uso (`OLLAMA_REMOTO_URL` ou a aba Conexões), ele é tentado primeiro. Um `LM_STUDIO_URL` fora do loopback também continua em uso. O padrão é o host local: para rodar só nesta máquina, mantenha "Host local (padrão)" em "Onde a inferência roda", na aba Conexões, e confira com o script abaixo, que marca FALHA quando a inferência sai deste computador. A interface também não depende de internet: bibliotecas e fonte vêm de `frontend/vendor/`.

Para usar nuvem, marque "Permitir provedores de nuvem" na aba Conexões (com confirmação) ou defina `LLM_LOCAL_ONLY=false`; a escolha salva na aba vale por cima do `.env`. A partir daí, preencher uma chave habilita aquele provedor conforme a ordem de `LLM_PROVIDER_ORDER`, restrita pela allowlist `LLM_ALLOWED_PROVIDERS`.

Para conferir a configuração antes de uma demonstração offline, rode `python scripts/verificar_modo_local.py` (ou com `--analisar`, que faz uma análise real com a rede externa bloqueada). As análises por URL do GitHub ou do Hugging Face precisam de internet para baixar os metadados; offline, use a análise de pasta local.

## Servidor

| Variável | Padrão | Descrição |
|---|---|---|
| `APP_PORT` | `9000` | Porta HTTP do servidor. Usada por CORS/TrustedHost, pelo restart via UI e pelos launchers (`iniciar_servidor.bat`, `reiniciar_servidor.bat`). |
| `ADMIN_TOKEN` | *(vazio)* | Token exigido no header `X-Admin-Token` em todas as rotas administrativas (as que gravam ou disparam trabalho: análise, reversa, Conexões, shutdown, restart e outras). Vazio desativa a exigência (uso local, um usuário). A interface o envia depois de `neuralRepoSetAdminToken('<token>')` no console do navegador. |
| `ADMIN_ALLOW_REMOTE` | `false` | Quando `false`, os endpoints administrativos só aceitam requisições de `127.0.0.1`/`::1`. `true` libera acesso remoto (recomendado apenas atrás de reverse proxy autenticado) e torna o `ADMIN_TOKEN` obrigatório: com pelo menos 16 caracteres e diferente dos valores de exemplo, ou o servidor não sobe (`ConfiguracaoInsegura`). |
| `STARTUP_SCAN_ENABLED` | `false` | Quando `true`, o servidor dispara automaticamente no boot a varredura de roadmaps, radares e atualização de repositórios/skills. `false` exige acionamento manual pela UI ou pelos endpoints correspondentes. |
| `LLM_WARMUP_ON_STARTUP` | `true` | Dispara um "ping" leve ao Ollama no boot para o modelo entrar em VRAM antes da primeira análise real, sem bloquear outros endpoints durante o aquecimento. |

## Caminhos e portfólio

| Variável | Padrão | Descrição |
|---|---|---|
| `PROJECTS_PATH` | `Projetos_Demo` (relativo à raiz) | Pasta raiz do portfólio de projetos locais. É onde o sistema lê/grava Radares, Roadmaps e skills. |
| `REVERSA_SDD_BASE` | `_reversa_sdd` | Raiz onde os artefatos de Engenharia Reversa (Blueprints, C4, ERD, SDD) são gravados, uma subpasta por repositório. |
| `REVERSA_WORKSPACE_BASE` | `_workspaces` | Raiz dos workspaces de trabalho (clones, checkpoints, índices) usados durante o pipeline de Engenharia Reversa. |
| `NEURALREPO_DB_PATH` | `repos.db` (na raiz de `NeuralRepoScanner/`) | Caminho do banco SQLite. |
| `LLM_CALLS_LOG_PATH` | `<NeuralRepoScanner>/.agent/llm_calls.log` | Log de auditoria de custo das chamadas LLM. |

## LLM local (Ollama)

| Variável | Padrão | Descrição |
|---|---|---|
| `OLLAMA_REMOTO_URL` | vazio | Host remoto opcional: outro dispositivo seu com o Ollama, pela Tailscale. Em uso, é tentado primeiro, e o host local fica de reserva. Ex.: `http://mini-pc.tail1234.ts.net:11434`. Vazio significa só o host local. Prefira a aba Conexões, que guarda vários dispositivos e só põe em uso um ID da Tailscale: o IP `100.x.y.z` ou o nome completo, terminado em `.ts.net` (o nome curto, como `mini-pc`, pode ser achado na rede de casa com a Tailscale desligada). O valor do `.env` não passa por essa conferência. Se ele for o mesmo endereço do host local em uso, o host remoto sai de uso, com aviso no terminal e na aba: a análise roda só no host local. |
| `OLLAMA_REMOTO_NOME` | vazio | Nome do host remoto na interface. Vazio = o sistema escolhe (nome na rede ou "Host remoto"). |
| `OLLAMA_LOCAL_URL` | `http://127.0.0.1:11434` | Host local: o Ollama deste computador. É o padrão e a reserva quando o host remoto não responde. O host local é sempre este computador, o que roda a aplicação: `127.0.0.1` (ou outro IP de loopback, o endereço do próprio computador), `localhost` ou, no Docker, `host.docker.internal`. Um valor de outra máquina, ou com algo que a aba também recusa (usuário e senha, um caminho, ou um endereço que não seja `http` nem `https`), é ignorado: a aplicação usa `http://127.0.0.1:11434`, ou o endereço salvo na aba Conexões, e avisa no terminal ao iniciar e no painel "Host local" da aba. Escrito sem `http://`, o valor vale com `http://`. Para usar o Ollama de outra máquina, o caminho é "Host remoto pela Tailscale", na aba. |
| `OLLAMA_LOCAL_NOME` | vazio | Nome do host local na interface. Vazio = o nome deste computador. |
| `OLLAMA_KEEP_ALIVE` | `1h` | Tempo que o Ollama mantém o modelo carregado em VRAM entre requisições. Aceita `"30m"`, `"-1"` (sempre) ou `"0"` (descarrega imediatamente). |
| `OLLAMA_NUM_CTX` | `32768` | Janela de contexto alocada por requisição ao Ollama. Se a aplicação não a enviasse, valeria a janela padrão do servidor Ollama, que depende da versão e da configuração dele: pequena (2048–4096 tokens), trunca prompts grandes em silêncio; grande (131072 tokens, medido num notebook de 32 GB), multiplica a memória do modelo. Reduza apenas se faltar VRAM e os repositórios analisados forem pequenos. |
| `OLLAMA_READ_TIMEOUT_S` | `240` | Timeout (segundos) entre chunks consecutivos de um stream do Ollama — cobre também o tempo até o primeiro token. Estourar esse tempo aciona failover para o próximo host/modelo. |
| `OLLAMA_GEN_DEADLINE_S` | `600` | Teto de tempo total (wall-clock) de uma única geração do Ollama, independente de haver progresso constante. |
| `EMBED_MODEL` | `bge-m3` | Modelo de embedding usado na busca semântica (via `/api/embeddings` do Ollama). Trocar exige reconstruir o índice. |
| `MODELO_ANALISE` | `llama3.1:8b-instruct-q4_K_M,llama3.2:latest` | Cadeia (`primário,fallbacks`) usada na análise rápida do card/Histórico — prioriza velocidade. O primário é a quantização escolhida no benchmark. |
| `MODELO_BUSCA` | `qwen2.5-coder:32b,qwen2.5-coder:3b` | Cadeia usada pelo agente de busca/descoberta. |
| `MODELO_REVERSA` | `llama3.1:8b-instruct-q4_K_M,llama3.2:latest` | Cadeia usada pelos agentes da Engenharia Reversa. O padrão é a mesma cadeia da análise, que termina a Reversa numa GPU de 8 GB. Num host com mais memória, um modelo maior (por exemplo, `qwen3-coder:30b`) dá mais profundidade. |
| `MODELO_REVERSA_FAST` | *(vazio → `MODELO_REVERSA`)* | Modelo por agente para tarefas mecânicas (scout, explorer, tracer, chronicler, design_system, clarify). |
| `MODELO_REVERSA_EXTRACT` | *(vazio → `MODELO_REVERSA`)* | Modelo dedicado ao Archaeologist. |
| `MODELO_REVERSA_REVIEW` | *(vazio → `MODELO_REVERSA`)* | Modelo para as fases de crítica/raciocínio (reviewer, reconstructor, security_audit, verifier). |
| `MODELO_REVERSA_VERIFY` | *(vazio → `MODELO_REVERSA_REVIEW`, e daí → `MODELO_REVERSA`)* | Modelo do Verifier (checagem adversarial de claims extraídos contra o código). |
| `MODELO_REVERSA_VISION` | *(vazio → `MODELO_REVERSA`)* | Modelo com suporte a visão, usado pelo Visor (inventário de telas via imagem). |
| `MODELO_VALIDATOR` | *(vazio → `MODELO_ANALISE`)* | Modelo usado pelo Validador de Repositório (resumo de stack, plano, veredito). |
| `MODELO_BENCHMARK` | *(vazio → `MODELO_REVERSA`)* | Modelo usado pelo Benchmark A/B de skills. |

## Provedores de nuvem (opcionais)

Todos opcionais; sem chaves preenchidas, permanecem inertes e o sistema roda só com Ollama.

| Variável | Padrão | Descrição |
|---|---|---|
| `LLM_LOCAL_ONLY` | `true` | Modo somente local. Com `true`, só `ollama` e `lmstudio` entram na cadeia, mesmo com chave de nuvem, PIN ou nome na allowlist. Use `false` para permitir nuvem. |
| `LLM_PROVIDER_ORDER` | `openrouter,ollama,lmstudio` | Ordem de tentativa dos provedores. Só entram na cadeia os que estiverem configurados (chave presente ou host local ativo) **e** presentes em `LLM_ALLOWED_PROVIDERS`. |
| `LLM_ALLOWED_PROVIDERS` | `ollama,lmstudio,openrouter` | Allowlist única de provedores que podem entrar na cadeia de execução, mesmo que outras chaves estejam presentes no ambiente. Para reativar um provedor fora dessa lista (ex.: `nvidia`), adicione-o aqui. |
| `LLM_PROVIDER_PIN` | *(vazio)* | Força um provedor específico, ignorando ordem e fallback. Deve estar na allowlist. |
| `HF_TOKEN` | *(vazio)* | Token de leitura do Hugging Face. |
| `GITHUB_TOKEN` | *(vazio)* | Token do GitHub — eleva o rate limit de 60/h para 5000/h. |
| `USE_GITHUB` | `true` | Habilita a busca no GitHub (buscas proativa e direcionada, Roadmaps e Radars). `false` desliga só a busca no GitHub: a coleta de metadados por URL, a verificação de novos commits e a busca no Hugging Face continuam. |
| `OPENROUTER_API_KEY` | *(vazio)* | Chave da OpenRouter. |
| `OPENROUTER_DEFAULT_MODEL` | `google/gemini-2.5-flash` | Modelo de última instância da OpenRouter, usado só quando o provider é chamado sem modelo explícito. |
| `NVIDIA_API_KEY` / `NVIDIA_MODEL` | *(vazio)* | Chave e modelo do NVIDIA NIM (build.nvidia.com). Fora da allowlist por padrão. |
| `LM_STUDIO_URL` | `http://127.0.0.1:1234/v1` | URL base do LM Studio (LLM local com UI, compatível com a API da OpenAI). |
| `LM_STUDIO_API_KEY` | `lm-studio` | Placeholder padrão exigido pela própria API do LM Studio. |
| `LM_STUDIO_MODEL` | *(vazio)* | Nome do modelo; vazio usa o modelo atualmente carregado na UI do LM Studio. |
| `XAI_API_KEY` | *(vazio)* | Chave da xAI (Grok). Fora da allowlist por padrão. |
| `OPENAI_API_KEY` | *(vazio)* | Chave da OpenAI direta. Fora da allowlist por padrão. |
| `GOOGLE_GENERATIVE_AI_API_KEY` | *(vazio)* | Chave do Google AI Studio (Gemini). Fora da allowlist por padrão. |
| `COTACAO_USD_BRL` | `5.40` | Cotação USD→BRL de reserva para a previsão de custo de nuvem do advisor de complexidade: com a nuvem permitida, o câmbio vem da AwesomeAPI, e este valor só vale se a consulta falhar. Aceita vírgula decimal (`5,40`). |
| `ARENA_RANKING_URL` | *(vazio)* | URL opcional de um espelho JSON de leaderboard (LMArena/Arena) para mesclar scores ao vivo sobre o snapshot embutido no catálogo. Vazio usa só o snapshot, sem rede. |

## Comportamento de Engenharia Reversa

| Variável | Padrão | Descrição |
|---|---|---|
| `AUTO_REVERSA` | `false` | Quando `true`, os runners de análise rápida (`/api/analyze`, `/api/analyze_file`, `/api/update_all`, `/api/check_updates`) disparam automaticamente o pipeline completo de Engenharia Reversa. `false` mantém a análise rápida separada da Reversa explícita. |
| `REVERSA_ALLOWED_ROOTS` | *(vazio)* | Lista de diretórios-raiz adicionais (separados por `;`) autorizados para Engenharia Reversa local fora de `PROJECTS_PATH`/`_workspaces` — necessário para analisar programas instalados fora do sandbox padrão. Pode também ser concedido em runtime via `POST /api/reversa/authorize_path`, mas essa concessão não sobrevive a um reinício. |
| `REVERSA_PIPELINE_TIMEOUT_S` | `3600` | Teto de tempo (segundos) do pipeline de Engenharia Reversa completo (7+ fases). Ao estourar, a task é marcada como erro; como o pipeline tem checkpoint, a retomada reexecuta só as fases pendentes. |
| `REVERSA_PHASE_TIMEOUT_S` | `1800` | Teto por fase individual da Reversa. `<= 0` desliga. |
| `REVERSA_HEARTBEAT_S` | `20` | Intervalo do sinal de "em andamento" durante fases longas. `<= 0` desliga; valor inválido volta a `20`. |
| `REPO_ANALYSIS_TIMEOUT_S` | `600` | Teto de tempo para a análise rápida de um único repositório dentro de um batch. |

## Limites e segurança

| Variável | Padrão | Descrição |
|---|---|---|
| `MAX_UPLOAD_BYTES` | `629145600` (600 MB) | Teto de tamanho do corpo de upload em `/api/reversa/upload_archive`; o corpo é lido em chunks e a requisição é abortada (HTTP 413) ao ultrapassar o limite. |
| `EXTRACTOR_MAX_FILES` | `20000` | Teto anti-DoS de arquivos processados pelos extratores in-house (fallback puro Python). |
| `EXTRACTOR_MAX_TOTAL_BYTES` | `524288000` | Teto anti-DoS de bytes totais emitidos pelos extratores in-house. |
| `ADVISOR_THRESHOLD_FILES` | `200` | Acima deste número de arquivos, o advisor de complexidade recomenda considerar nuvem em vez de modelos locais. |
| `ADVISOR_THRESHOLD_SIZE_MB` | `25` | Idem, por tamanho total do repositório em MB. |
| `ADVISOR_THRESHOLD_LANGUAGES` | `5` | Idem, por número de linguagens distintas detectadas. |
| `ADVISOR_THRESHOLD_DEPTH` | `5` | Idem, por profundidade de diretórios. |

## Ferramentas de engenharia reversa (descompiladores/desminificadores)

Todas opcionais e air-gapped (nunca baixadas em runtime); na ausência de uma ferramenta, a funcionalidade correspondente degrada graciosamente para um **Inventário de Binário** honesto em vez de falhar. Caminhos aceitam valor relativo à raiz da instalação (ex.: `Ferramentas_RE\ilspy\ilspycmd.exe`).

| Variável | Padrão | Descrição |
|---|---|---|
| `ENABLE_DECOMPILERS` | `true` | Liga a tentativa de descompilação (.NET/Java/Python congelado) antes de cair no Inventário de Binário. |
| `ILSPYCMD_PATH` | *(vazio → procura no PATH)* | Caminho do executável `ilspycmd` (ILSpy CLI), usado para descompilar IL (.NET) de volta para C#. |
| `CFR_JAR_PATH` | *(vazio)* | Caminho do `cfr.jar` (CFR), usado para descompilar `.class`/`.jar` (Java) de volta para Java. |
| `JAVA_PATH` | *(vazio → PATH)* | Executável `java` usado para rodar o CFR. |
| `DOTNET_ROOT` | *(vazio)* | Raiz do runtime/SDK do .NET, usada pelo `ilspycmd`. |
| `GHIDRA_HEADLESS_PATH` | *(vazio → PATH)* | Caminho do `analyzeHeadless` do Ghidra, usado para descompilar binários nativos (C/C++/Rust/Go) em pseudo-C. Ghidra 12.x exige JDK 21. |
| `DECOMPILE_TIMEOUT_S` | `120` | Timeout por invocação de descompilador externo (mata o processo travado em vez de travar o servidor). |
| `ENABLE_INHOUSE_EXTRACTORS` | `true` | Liga o extrator in-house puro Python (marshal+dis) como fallback quando o descompilador externo falta ou falha — hoje só implementado para Python congelado. |
| `WAKARU_BIN` | *(vazio)* | Caminho do binário `wakaru` (unminify de JavaScript, determinístico). |
| `ENABLE_JS_DEBUNDLE` | `true` | Liga o de-bundler `webcrack` (determinístico, zero-LLM) para desempacotar bundles webpack/browserify e desminificar JS. |
| `WEBCRACK_CLI` | *(vazio)* | Caminho do CLI wrapper do `webcrack` (instalado via `npm install webcrack`). Sem ele, essa etapa é pulada mesmo com `ENABLE_JS_DEBUNDLE=true`. |
| `JS_DEBUNDLE_MAX_FILES` / `JS_DEBUNDLE_MAX_FILE_BYTES` / `JS_DEBUNDLE_TIMEOUT_S` | `60` / `16777216` / `300` | Tetos anti-DoS do de-bundler. |
| `JS_SOURCEMAP_MAX_FILES` / `JS_SOURCEMAP_MAX_TOTAL_BYTES` | `20000` / `209715200` | Tetos anti-DoS da recuperação de fonte JS via source maps. |
| `ENABLE_JS_DEMINIFY` | `false` | Liga a desminificação de JS via `humanify` + Ollama local, usada quando não há source map. Custoso (uma chamada LLM por identificador); desligado por padrão. |
| `HUMANIFY_PATH` | *(vazio)* | Caminho do binário `humanify`. |
| `JS_DEMINIFY_MODEL` | `qwen2.5-coder:7b` | Modelo Ollama usado pelo `humanify`. |
| `JS_DEMINIFY_OLLAMA_URL` | `http://127.0.0.1:11434/v1` | Host Ollama usado pela desminificação. |
| `JS_DEMINIFY_MAX_FILES` / `JS_DEMINIFY_MAX_FILE_BYTES` / `JS_DEMINIFY_FILE_TIMEOUT_S` / `JS_DEMINIFY_REQUEST_TIMEOUT_S` | `12` / `524288` / `1800` / `1800` | Tetos de custo da desminificação. |
| `ENABLE_NATIVE_REFINE` | `false` | Liga o refino via LLM local do pseudo-C gerado pelo Ghidra (melhora legibilidade; não garante correção). |
| `MODELO_NATIVE_REFINE` | *(vazio)* | Modelo local usado no refino nativo (ex.: um modelo especializado em descompilação). |
| `NATIVE_REFINE_MAX_FILES` / `NATIVE_REFINE_MAX_CHARS` / `NATIVE_REFINE_NUM_PREDICT` | `40` / `16000` / `4096` | Tetos de custo do refino nativo. |

## Validador de Repositório (Capacidades)

| Variável | Padrão | Descrição |
|---|---|---|
| `VALIDATOR_ALLOW_NETWORK` | `false` | Libera clone/instalação de dependências (exige rede) para o Validador de Repositório. |
| `VALIDATOR_ALLOW_EXEC` | `false` | Libera execução de instalação/testes do alvo (em sandbox) pelo Validador de Repositório. Ambos opt-in; o Validador executa código de terceiros, cruzando a linha "estático → executa" do restante do sistema. |

## Flags e diagnóstico

| Variável | Padrão | Descrição |
|---|---|---|
| `NEURALREPO_SKIP_DOTENV` | *(não setado)* | Pula o carregamento do `.env` — usado pelas suítes de teste para isolamento hermético (ver `testing.md`). |
| `NEURALREPO_DB_PATH`, `REVERSA_SDD_BASE`, `REVERSA_WORKSPACE_BASE` | ver seção "Caminhos e portfólio" | Também sobrescrevíveis por variável de ambiente sem precisar de `.env`, úteis em Docker/CI e na suíte de testes hermética. |

Todas as variáveis booleanas deste projeto aceitam, de forma case-insensitive: `1`, `true`, `yes`, `on`, `sim` como verdadeiro e `0`, `false`, `no`, `off`, `não`, `nao` como falso; um valor não reconhecido cai no padrão com um aviso de log que nomeia a variável.
