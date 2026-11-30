# Modelo de Ameaças

Este documento descreve o modelo de ameaças do NeuralRepo Scanner segundo o
framework STRIDE (Spoofing, Tampering, Repudiation, Information Disclosure,
Denial of Service, Elevation of Privilege). Cada ameaça lista a mitigação
existente, verificada diretamente no código-fonte, com arquivo e trecho
citados. Ameaças sem mitigação confirmada aparecem como risco aceito.

## Escopo e perfil de uso

O sistema é uma aplicação local de um único usuário, sem autenticação
multiusuário, pensada para rodar na máquina do próprio usuário (ver
[Arquitetura](architecture.md)). O modelo de ameaças reflete esse perfil: a
fronteira relevante não é "usuário A contra usuário B", e sim "a máquina local
do usuário contra conteúdo hostil vindo de fora" — repositórios de terceiros,
URLs arbitrárias, arquivos enviados por upload e respostas de LLM.

## Ativos

- Código-fonte e metadados dos repositórios analisados, persistidos em
  `repos.db` (SQLite) e em `_reversa_sdd/<repo>/` (Blueprints e artefatos).
- Segredos de configuração no `.env`: tokens de GitHub/Hugging Face, chaves de
  provedores de LLM em nuvem, `ADMIN_TOKEN`.
- Integridade do processo do servidor (disponibilidade local) e do
  sistema de arquivos do usuário fora da árvore do projeto (`PROJECTS_PATH` e
  qualquer pasta que o usuário autorize para engenharia reversa local).
- Portfólio de projetos do usuário em `PROJECTS_PATH`, cujos arquivos de
  Roadmap/Radar são editados automaticamente pelos brokers de integração
  proativa.

## Fronteiras de confiança

1. **Rede do navegador → servidor local.** O frontend estático conversa com o
   backend por `fetch`/polling na mesma origem.
2. **Servidor → repositórios e serviços externos.** URLs de GitHub/GitLab/
   Bitbucket/Hugging Face, clones Git/Mercurial/SVN/Bazaar e chamadas a
   providers de LLM em nuvem cruzam essa fronteira.
3. **Servidor → conteúdo não confiável do repositório analisado.** Uma vez
   coletado (por clone ou upload), o conteúdo do alvo — árvore de arquivos,
   README, código-fonte, arquivos compactados, binários — é tratado como
   entrada hostil dentro do próprio processo do servidor.
4. **Servidor → LLM e LLM → servidor.** Tudo que entra no prompt (conteúdo do
   repositório) e tudo que volta do modelo (texto gerado, potencialmente
   instruções injetadas) cruza essa fronteira.
5. **Servidor → sistema de arquivos local.** Engenharia reversa local
   (`analyze_local`) e extração de arquivos (ZIP, ASAR) escrevem e leem fora
   da árvore do projeto, dentro de diretórios autorizados.
6. **Servidor → Ollama de outro dispositivo pela Tailscale.** Com o host remoto
   em uso (escolha do usuário na aba Conexões; o padrão é o host local), o
   prompt, com o código analisado, sai deste computador para o Ollama de outro
   dispositivo do usuário, pela Tailscale, uma VPN (rede privada virtual) que
   liga os dispositivos de uma conta e criptografa o tráfego entre eles.

## Vetores de input externo

- URLs de repositório submetidas via `POST /api/analyze` e endpoints de
  reversa.
- Arquivos `.txt/.pdf/.docx` e arquivos compactados enviados por upload.
- Caminhos de pasta local e nomes de repositório em endpoints de reversa
  local.
- Conteúdo arbitrário de repositórios clonados (código, binários, `.git/`,
  arquivos compactados) processado por scanners, extratores e descompiladores.
- Saída de LLM, que é persistida em SQLite e em arquivos `.md`/`.json`.

## Ameaças por categoria (STRIDE)

### Spoofing (falsificação de identidade)

| Ameaça | Mitigação | Evidência |
|---|---|---|
| Cliente externo se passa por chamada administrativa local | `require_admin` exige origem loopback por padrão (`127.0.0.1`, `::1`, `localhost`, e `testclient` para o TestClient de teste) antes de considerar qualquer token | `NeuralRepoScanner/backend/services/auth.py`, função `require_admin` |
| Requisição cross-site (CSRF) contra endpoint administrativo | Checagem de `Sec-Fetch-Site`/`Origin` recusa requisição cross-site mesmo vindo de loopback | `NeuralRepoScanner/backend/services/auth.py`, função `_motivo_cross_site` |
| Acesso administrativo sem prova de posse de segredo | Token opcional `ADMIN_TOKEN` no header `X-Admin-Token`, comparado com `secrets.compare_digest` (tempo constante, evita timing attack) | `NeuralRepoScanner/backend/services/auth.py`, função `_token_confere` |
| Servidor aceitando Host header arbitrário (host header injection) | `TrustedHostMiddleware` restringe a `127.0.0.1`, `localhost`, `127.0.0.1:<porta>`, `localhost:<porta>` e `testserver` | `NeuralRepoScanner/backend/app.py` (configuração do `TrustedHostMiddleware`) |

Risco aceito: sem autenticação multiusuário. Em máquina compartilhada,
qualquer processo local que alcance a porta loopback tem o mesmo acesso do
usuário dono da sessão — aceitável para o perfil de uso pessoal declarado.

### Tampering (adulteração)

| Ameaça | Mitigação | Evidência |
|---|---|---|
| SSRF via URL de clonagem apontando para rede interna ou metadata de nuvem | `validate_clone_url` bloqueia esquemas perigosos (`file, data, javascript, blob, ftp, ftps, tftp, gopher, dict, ldap, ldaps, smb, cifs, unix, local, view-source`), IP privado/loopback/link-local/reservado/CGNAT (a faixa `100.64.0.0/10`, de endereços compartilhados entre clientes de operadora), o IP de metadata `169.254.169.254`, IP literal disfarçado (decimal, hex, octal) e `localhost`/`*.localhost`; hosts fora de uma allowlist (github.com, gitlab.com, bitbucket.org, codeberg.org, gitee.com, sr.ht e afins) só são aceitos se `REVERSA_CLONE_RESOLVE_DNS=true` estiver ligado, senão são rejeitados sem tocar rede | `NeuralRepoScanner/backend/vcs/url_guard.py`, função `validate_clone_url` e funções auxiliares `_is_blocked_ip`, `_host_is_literal_ip`, `_allowed_hosts`, `_resolve_dns_enabled` |
| Path traversal ao gravar/ler artefato de reversa por nome de repositório | `_validate_repo_name_safe` rejeita `..`, separadores de path, `:` e nomes de dispositivo Windows, e confirma contenção real do resultado dentro da base | `NeuralRepoScanner/backend/routers/reversa.py`, função `_validate_repo_name_safe` |
| Path traversal ao autorizar pasta local para reversa | `_validate_local_path` resolve o caminho e exige que fique dentro de `PROJECTS_PATH` ou do workspace do orquestrador | `NeuralRepoScanner/backend/routers/reversa.py`, função `_validate_local_path` |
| Path traversal ao gravar artefato usando o nome do repositório como token de diretório | `_guard_repo_token` recusa token vazio ou que escape da base (`_reversa_sdd/<repo>/`) via resolução de path e checagem de contenção, inclusive recusando um token que resolve para a própria base (bloqueia apagar a raiz de artefatos) | `NeuralRepoScanner/backend/reversa_orchestrator.py`, método `_guard_repo_token` |
| Zip-slip (entrada de ZIP escrevendo fora do diretório de destino) | Toda extração usa `safe_join`, que resolve o caminho final e garante contenção real por diretório de destino | `NeuralRepoScanner/backend/unpackers/safe_extract.py` (`is_within_root`, `safe_join`, `prune_walk_dirs`); consumido por `NeuralRepoScanner/backend/archive_handler.py` |
| Zip-bomb (arquivo compactado que expande para consumir todo o disco) | Limites explícitos: 500 MB de total extraído, 10.000 arquivos por ZIP, 100 MB por arquivo individual; a contagem usa os bytes realmente escritos em disco, não o tamanho declarado no cabeçalho do ZIP (que pode ser subdeclarado) | `NeuralRepoScanner/backend/archive_handler.py`, função `extract_zip` e constantes `_MAX_TOTAL_BYTES`, `_MAX_FILES_IN_ZIP`, `_MAX_FILE_BYTES` |
| Symlink malicioso dentro de um ZIP apontando para fora do sandbox | Toda entrada do tipo symlink (arquivo ou diretório) é rejeitada antes mesmo de verificar se é diretório | `NeuralRepoScanner/backend/archive_handler.py`, função `_is_symlink_entry`, aplicada em `extract_zip` |
| Junction/symlink de sistema de arquivos usado para escapar da árvore durante uma varredura recursiva | `prune_walk_dirs` poda junctions e symlinks durante `os.walk` sobre árvores não confiáveis | `NeuralRepoScanner/backend/unpackers/safe_extract.py`, função `prune_walk_dirs`; reusada por `NeuralRepoScanner/backend/code_graph.py` |
| Injeção de comando via subprocesso de ferramenta externa (descompiladores, wakaru/webcrack) | Todo subprocesso roda com `shell=False`, argumentos em lista (nunca string interpolada), timeout obrigatório e ambiente mínimo (não herda o `os.environ` cru do servidor, evitando vazar tokens para o processo filho) | `NeuralRepoScanner/backend/unpackers/decompilers/external_tool.py`, função `run_external_tool`; usada por `dotnet_decompiler.py`, `java_decompiler.py`, `js_wakaru.py` |
| Regra de segurança determinística sendo contornada por um veredito otimista do LLM | Merge fail-closed: achado `HIGH`/`CRITICAL` das regras determinísticas força `seguro = "Não"` mesmo que o LLM tenha avaliado como seguro; o nível de risco final é o máximo entre o rank do LLM e o rank dos achados determinísticos, nunca um rebaixamento | `NeuralRepoScanner/backend/security_merge.py`, função `merge_security_findings`; integrado em `NeuralRepoScanner/backend/llm_analyzer.py` (achados de `security_rules.scan_content` mesclados antes de persistir) |
| Segredo commitado acidentalmente no repositório git | Hook de pre-commit dedicado detecta por regex chaves AWS, tokens GitHub/Slack/Stripe/OpenAI/OpenRouter/Anthropic, blocos PEM e credenciais de service-account Google antes do commit | `NeuralRepoScanner/scripts/check_critical_secrets.py`, registrado como hook `critical-secret-patterns` no `.pre-commit-config.yaml` da raiz do repositório |

### Repudiation (repúdio)

| Ameaça | Mitigação | Evidência |
|---|---|---|
| Erro interno sem rastro correlacionável | Todo erro 500 inclui um `error_id` (UUID) correlacionável ao log do servidor, sem expor detalhes internos na resposta | `NeuralRepoScanner/backend/app.py`, handler global de exceções |
| Ausência de trilha do que o sistema mudou automaticamente | Merge de segurança grava um marcador de auditoria determinística para evitar duplicar achados em reanálises; artefatos de reversa incluem `manifest.json` com hash SHA-256 por artefato e digest do commit/árvore de origem, ancorando qual execução gerou qual documento | `NeuralRepoScanner/backend/security_merge.py`; artefatos descritos em [Pipeline Reversa](reversa-pipeline.md) |

Risco aceito: não há log de auditoria formal de quem fez qual requisição
(uso pessoal, sem múltiplos usuários a distinguir).

### Information Disclosure (vazamento de informação)

| Ameaça | Mitigação | Evidência |
|---|---|---|
| Vazamento de path absoluto ou stack trace em resposta de erro | Corpo de erro genérico (`{"detail": "..."}`), sem caminho absoluto nem mensagem de exceção interna | `NeuralRepoScanner/backend/app.py`, handler global |
| Vazamento de segredo em log ao invocar ferramenta externa | Subprocessos recebem ambiente mínimo construído explicitamente, não o `os.environ` do servidor (que contém tokens) | `NeuralRepoScanner/backend/unpackers/decompilers/external_tool.py`, função `_build_minimal_env` |
| Vazamento de segredo por resposta de erro de provider LLM ou por commit acidental | Ver hook de pre-commit acima; nenhuma chave é logada nas integrações de LLM | `NeuralRepoScanner/scripts/check_critical_secrets.py` |
| Exfiltração de dado sensível do host via prompt injection indireta | Conteúdo do repositório analisado é tratado como não confiável no prompt (delimitadores com nonce e instrução de defesa contra injeção — ver [Pipeline Reversa](reversa-pipeline.md)); ainda assim, sanitização de saída do LLM antes de renderizar é uma mitigação parcial, não uma prova formal contra todo payload possível | `NeuralRepoScanner/backend/agents/_helpers.py` e demais agentes |
| CSP frouxo permitindo carregar script de origem arbitrária no frontend | `Content-Security-Policy` restringe `script-src`, `style-src`, `font-src` e `connect-src` a `'self'` (mais `data:` para fontes e imagens); bibliotecas e fonte são servidas de `frontend/vendor/`, sem CDN | `NeuralRepoScanner/backend/app.py`, cabeçalhos de segurança |
| CORS permitindo origem arbitrária | `CORSMiddleware` restringe `allow_origins` a `http://127.0.0.1:<porta>` e `http://localhost:<porta>` (a porta configurada, default 9000) | `NeuralRepoScanner/backend/app.py`, configuração do `CORSMiddleware` |
| Código analisado enviado a outro dispositivo, ou para fora da Tailscale sem criptografia; o Ollama de lá, sem autenticação, alcançável por qualquer dispositivo da tailnet (a rede Tailscale do usuário) | O host local é o padrão, e o remoto só entra em uso por escolha explícita na aba Conexões. A janela e o "Usar" do painel só põem em uso um IP das faixas da Tailscale ou o nome completo do dispositivo no MagicDNS (o serviço de nomes da Tailscale), terminado em `.ts.net`; o nome curto é recusado, porque com a Tailscale desligada ele pode ser achado na rede de casa. Os IPs do nome são conferidos no DNS (o serviço que traduz nomes em IPs) ao salvar e no "Usar". O remoto em uso nunca é o host local nem o próprio computador (o ID de "Este dispositivo", na janela), e o host local é sempre este computador (loopback, `localhost` ou `host.docker.internal`): a aba recusa outro endereço, e o do `.env` ou um salvo antes, se for de outra máquina, é ignorado, com aviso no terminal e na aba. Apagar o dispositivo em uso volta ao host local, e não ao host remoto do `.env`. Quem alcança o Ollama remoto é decidido pelas ACLs (as regras de acesso) da Tailscale e, com `OLLAMA_HOST=0.0.0.0`, pelo firewall (o filtro de conexões) do dispositivo remoto, configurados pelo usuário. `verificar_modo_local.py` marca FALHA quando a inferência sai deste computador | `NeuralRepoScanner/backend/configuracao_local.py` (`validar_id_tailscale`, `normalizar_url_host_local`, `url_do_host_local`, `host_local_em_uso`, `host_remoto_em_uso`), `NeuralRepoScanner/backend/services/conexoes.py` (`salvar_tailscale`, `usar_host`, `_poder_usar`, `definir_host_local`, `apagar_host`), `NeuralRepoScanner/scripts/verificar_modo_local.py` |
| Valor enviado a uma rota repetido na resposta de erro de validação | O `422` da validação automática traz só `loc`, `msg` e `type` de cada erro, sem o valor recebido, e sai em JSON ASCII (um caractere UTF-16 solto não vira `500`). Os `422` dos campos conferidos à mão (`n` e `tasks` em `POST /api/benchmark/run`, `timeout` em `POST /api/validate/run`) têm texto fixo, também sem o valor | `NeuralRepoScanner/backend/app.py`, handler de `RequestValidationError`; `NeuralRepoScanner/backend/routers/benchmark.py` (`_validar_payload`); `NeuralRepoScanner/backend/routers/validate.py` (`_timeout_do_payload`) |

Risco aceito: `.env` armazena tokens em texto plano (sem cofre de segredos),
aceitável para instalação local de um único usuário; backups como
`.env.bak_*`/`repos.db.bak.*` merecem entrada explícita no `.gitignore` para
não correr o risco de serem commitados por engano.

Risco aceito: não passam pela conferência da Tailscale o `OLLAMA_REMOTO_URL` do
`.env` e as rotas por URL (`POST` e `PUT /api/conexoes/hosts`, que a interface
não usa). Um host salvo antes das regras atuais (com o nome curto ou, por URL,
com um endereço da rede de casa) que já estava em uso continua em uso até o
usuário escolher outro, porque nada é migrado. Nesses casos,
`verificar_modo_local.py` marca FALHA. O host local não entra nesse risco: o
`OLLAMA_LOCAL_URL` do `.env` e um host local salvo antes, quando apontam para
outra máquina, são ignorados. A consulta de
DNS só acontece ao salvar e no "Usar": na análise, o sistema operacional
resolve o nome de novo, e um nome que não resolvia ao salvar é aceito. Com a
Tailscale desligada, o nome completo, terminado em `.ts.net`, em geral não
resolve, e a análise passa ao host local. Já o IP `100.x.y.z`, que não depende
do DNS, segue a rota padrão, rumo ao roteador e à operadora, e a faixa
`100.64.0.0/10` também é a do CGNAT, que operadoras usam: o código só sai se
algum aparelho de lá aceitar a conexão na porta do Ollama.

### Denial of Service (negação de serviço)

| Ameaça | Mitigação | Evidência |
|---|---|---|
| Regex patológica (ReDoS) em busca cross-repo | Padrão de busca limitado a 200 caracteres, timeout de 2 s por documento/campo e prazo total de 5 s por busca, usando motor de regex com timeout nativo | `NeuralRepoScanner/backend/trigram_index.py` (`MAX_PATTERN_LEN`, `REGEX_TIMEOUT_S`, `REGEX_PRAZO_TOTAL_S`) |
| Consumo ilimitado de custo/tempo por um provider de LLM degradado ou em loop de falha | Circuit-breaker: 2 falhas fatais seguidas em status `401/402/403/404/429` (404 exclusivo do NVIDIA NIM; OpenRouter usa o mesmo conjunto sem o 404) abrem o circuito por 300 segundos | `NeuralRepoScanner/backend/llm_providers.py` (`CIRCUIT_FATAL_STATUS`, `CIRCUIT_FAILURE_THRESHOLD`, `CIRCUIT_COOLDOWN_SECONDS`) |
| Upload de arquivo excessivamente grande | `MAX_UPLOAD_BYTES` limita o tamanho aceito de upload | `NeuralRepoScanner/backend/config.py` |
| Árvore de arquivos de repositório GitHub excessivamente grande | Cap de bytes na árvore recursiva da API GitHub; acima do limite, degrada para árvore vazia em vez de falhar cru | `NeuralRepoScanner/backend/github_scanner.py` |
| Zip-bomb consumindo disco/CPU na extração | Ver limites de `extract_zip` na seção Tampering | `NeuralRepoScanner/backend/archive_handler.py` |
| Pipeline de reversa preso indefinidamente em uma fase ou geração de LLM lenta | Teto por fase (`REVERSA_PHASE_TIMEOUT_S`), teto do pipeline inteiro (`REVERSA_PIPELINE_TIMEOUT_S`) e deadline por geração (`OLLAMA_GEN_DEADLINE_S`) | `NeuralRepoScanner/backend/reversa_orchestrator.py`, `NeuralRepoScanner/backend/config.py` |

Risco aceito/conhecido: o cancelamento de uma tarefa é cooperativo na
fronteira de fase — uma geração de LLM já em curso pode continuar até o
deadline antes da tarefa parar de fato (latência de cancelamento, não uma
falha de mitigação).

### Elevation of Privilege (elevação de privilégio)

| Ameaça | Mitigação | Evidência |
|---|---|---|
| Cliente remoto executando ação administrativa (restart, uninstall de artefatos, execução de validação) sem estar na máquina local | `require_admin` aplicado a endpoints destrutivos/administrativos em `NeuralRepoScanner/backend/routers/reversa.py` (cerca de 18 endpoints, incluindo uninstall, rename, reset, scan_local, batch, queue, upload_archive), `NeuralRepoScanner/backend/routers/analyze.py` (4 endpoints), `NeuralRepoScanner/backend/routers/system.py` (shutdown/restart) e `NeuralRepoScanner/backend/routers/validate.py` (`/run`, `/cleanup`) | `NeuralRepoScanner/backend/services/auth.py` (definição), routers citados (uso) |
| Ferramenta externa de descompilação obtendo mais acesso do que o necessário | Subprocesso roda sem shell, com ambiente mínimo e timeout — reduz superfície mesmo se a ferramenta externa for comprometida ou receber entrada hostil | `NeuralRepoScanner/backend/unpackers/decompilers/external_tool.py` |
| Provider de LLM legado (xAI, OpenAI, Google, NVIDIA) sendo usado sem intenção explícita do usuário | Modo somente local por padrão (`LLM_LOCAL_ONLY=true`, ADR 0011), que restringe a allowlist a `ollama` e `lmstudio`; fora dele, quarentena por allowlist (`LLM_ALLOWED_PROVIDERS`, constante `QUARANTINE_ALLOWED_PROVIDERS`) checada em três pontos independentes: registro de providers, `is_configured()` de cada provider, e resolução final da cadeia — um provider fora da lista nunca é chamado mesmo com chave preenchida | `NeuralRepoScanner/backend/config.py`, `NeuralRepoScanner/backend/llm_providers.py` |
| Bind em interface de rede exposta por engano | Bind default em `127.0.0.1` no `Dockerfile` (`ENV APP_HOST=127.0.0.1`), em `iniciar_servidor.bat` e no comando de restart; expor externamente exige `APP_HOST=0.0.0.0` explícito, o que por sua vez deveria vir acompanhado de `ADMIN_ALLOW_REMOTE=true` e `ADMIN_TOKEN` configurado conscientemente | `Dockerfile`, `iniciar_servidor.bat` |

## Limitações conhecidas deste modelo

- Não cobre ameaças de supply chain de dependências Python/Node de terceiros
  em profundidade (auditoria de CVE de pacotes fixados no `requirements.txt`
  é um processo externo a este documento).
- Não cobre a robustez do parser de cada ferramenta externa de engenharia
  reversa (Ghidra, ILSpy, CFR) contra binários adversariais — o sistema
  confia na ferramenta externa não ser explorável, mitigando apenas a camada
  de invocação (subprocesso sem shell, timeout, ambiente mínimo).
- A defesa contra prompt injection é estrutural (delimitação de conteúdo não
  confiável no prompt) e não elimina o risco por completo; não há sanitização
  formal de todo o espaço de saída do LLM antes de persistir ou renderizar.
- O escopo de confiança assume que quem acessa a porta loopback do servidor é
  o próprio usuário; em uma máquina com múltiplos usuários locais isso deixa
  de ser uma fronteira de confiança válida.

## Referências

- [Arquitetura](architecture.md)
- [Pipeline Reversa](reversa-pipeline.md)
- [Configuração](configuration.md)
