# Changelog

Todas as mudanças relevantes deste projeto são registradas neste arquivo.

O formato segue o [Keep a Changelog](https://keepachangelog.com/pt-BR/1.1.0/), e o projeto adota o [Versionamento Semântico](https://semver.org/lang/pt-BR/).

## [Não publicado]

### Adicionado

- **Benchmark de quantização** (`NeuralRepoScanner/scripts/benchmark_quantizacao.py`): compara o mesmo modelo em níveis de precisão diferentes (por exemplo Q4_K_M e Q8_0) com o prompt real da análise rápida. Mede tokens/s, tempo até o 1º token, tempo total, memória do modelo, picos de RAM e VRAM e energia da GPU e da CPU, quando o sistema permite. A qualidade é medida por uma rubrica explícita sobre 8 casos com gabarito, e há uma folha para avaliação humana às cegas. Guia em `docs/benchmark-quantizacao/`.
- **Modo somente local** (`LLM_LOCAL_ONLY`, ligado por padrão): só o Ollama e o LM Studio entram na cadeia de provedores, mesmo com chave de nuvem no `.env`. Um host Ollama remoto em uso continua valendo; o script de verificação acusa esse caso. O modo aparece no terminal ao subir o servidor e em `GET /api/llm/providers`.
- **`scripts/verificar_modo_local.py`**: confere a configuração antes da demonstração e, com `--analisar`, roda uma análise real bloqueando e registrando qualquer conexão para fora da máquina.
- **`iniciar_servidor.sh`**: inicialização no Linux e no macOS, equivalente ao `iniciar_servidor.bat`.
- **Aba Conexões** na interface. O painel "Onde a inferência roda" tem duas opções: "Host local (padrão)" e "Host remoto pela Tailscale". A Tailscale é uma VPN (rede privada virtual) que liga os seus dispositivos. A segunda opção abre a janela "Host remoto pela Tailscale", onde o usuário informa o ID deste dispositivo na Tailscale e o de cada dispositivo remoto (o IP `100.x.y.z` ou o nome completo terminado em `.ts.net`), com a porta. A janela tem botões para testar cada dispositivo (o teste diz se o endereço é da Tailscale) e para acrescentar outros, até 50. Só o marcado em "Usar" recebe o código, e o host local fica de reserva. A aba também guarda as chaves do OpenRouter, com o nome de cada uma, troca o host local e permite a nuvem (com confirmação). A troca vale na hora, sem reiniciar o servidor. Tudo fica em `NeuralRepoScanner/configuracao_local.json`, fora do Git e da imagem Docker, e a chave só aparece mascarada (`sk-or-…abcd`). Se o arquivo ficar ilegível, no boot ou com o servidor rodando, o sistema passa a usar só o host local e sem nuvem, mostra o motivo na aba e não grava nada até o arquivo ser corrigido e o servidor reiniciado. Rotas em `/api/conexoes`, todas com `require_admin`; a janela grava pela `PUT /api/conexoes/tailscale`.
- **Nome dos dispositivos:** o usuário pode dar um nome ao host ou à chave ao cadastrá-los. Sem nome, o sistema preenche com o nome da máquina na rede (DNS reverso, que na Tailscale devolve o nome do dispositivo), o nome deste computador ou um rótulo genérico. O selo da análise mostra qual dispositivo ou chave respondeu.
- **Espera de 30 s para host Ollama sem resposta** (`backend/hosts_sem_resposta.py`): um host que demorou e não respondeu fica de fora por 30 s, e as chamadas seguintes vão direto para o próximo da cadeia, sem pagar o timeout de novo. Recusa de conexão e o host local configurado (qualquer que seja o endereço, inclusive `host.docker.internal`) não entram na espera: no Windows a recusa de uma porta fechada leva mais de 1 s, e o Ollama local aberto logo depois seria pulado. Um host remoto em espera também sai do plano de geração e da busca semântica, mesmo com a lista de modelos dele em cache.
- **`OLLAMA_REMOTO_URL` e `OLLAMA_LOCAL_URL`**, além de `OLLAMA_REMOTO_NOME`, `OLLAMA_LOCAL_NOME` e `OPENROUTER_NOME`, no `.env`, com nomes que dizem o papel de cada host, e não uma máquina específica. As variáveis antigas dos hosts deixaram de ser lidas (veja Alterado).
- **Relatório técnico reorganizado** (`docs/relatorio-tecnico/`): nova seção de comparação de quantizações, montada a partir do `resumo.json` do benchmark. Sem resultados medidos ou sem a análise do grupo (`analise_do_benchmark.md`), o gerador só produz o PDF com `--rascunho`.
- **Painel "Custo computacional no dispositivo"** no topo da aba Nova Análise:
  - RAM do sistema e do servidor, e RAM/VRAM de cada modelo carregado no Ollama (`/api/ps`), com a VRAM da GPU NVIDIA local quando houver `nvidia-smi`;
  - tokens/s, tempo até o 1º token e tempo de carga, a partir dos contadores nativos do Ollama, com velocidade ao vivo durante a geração;
  - classificação do impacto na experiência (baixo, moderado ou alto) com os motivos, somando a latência da API e os travamentos medidos no navegador;
  - rota `GET /api/device/metrics`, sem dependências novas (`/proc` no Linux, APIs do Windows via ctypes).
- **Envio do `X-Admin-Token` pela interface:** para quem serve o app fora do loopback, a UI passa a anexar o token às chamadas da própria origem. Configure uma vez no console do navegador com `neuralRepoSetAdminToken('seu-token')`.
- **Primeira execução versionada do benchmark de quantização** (`docs/benchmark-quantizacao/20261007-200722/`): Llama 3.1 8B Instruct em Q8_0 e Q4_K_M, 48 execuções numa RTX 4060 Laptop de 8 GB, com os registros brutos e a folha da avaliação às cegas, preenchida por um integrante (média 3,5 no Q4_K_M e 3,4 no Q8_0, em 16 respostas). O relatório técnico (PDF) foi gerado a partir dela, com a análise do grupo na seção 3.3.
- Os seis arquivos `Roadmap_de_Necessidades_*` e `Radar_de_Reaproveitamento_*` do `Projetos_Demo` passam a ser versionados.
- **Verificação do modelo que respondeu:** com `--analisar`, o `scripts/verificar_modo_local.py` mostra o modelo que de fato respondeu e marca FALHA quando ele não é o primeiro de `MODELO_ANALISE` (por exemplo, quando o Ollama não tem o modelo pedido e a aplicação usa outro da mesma família). Com `ENABLE_JS_DEMINIFY` ligado, o script também confere se `JS_DEMINIFY_OLLAMA_URL` fica neste computador.
- **Vídeo da demonstração** (`docs/demo/demonstracao-neuralrepo-scanner.webm`): 2 min 32 s, sem voz, com legendas. Mostra a inferência no host local, uma análise real com o Llama 3.1 8B (Q4_K_M), o painel de custo computacional e a saída do script de verificação, com zero conexões externas.
- **Aviso de modelos ausentes** na aba LLM: quando o Ollama não tem algum modelo de `MODELO_ANALISE` ou `MODELO_BUSCA`, a aba mostra qual falta, qual está sendo usado no lugar e o comando para baixá-lo.
- `.gitattributes` fixa o fim de linha dos scripts (CRLF nos `.bat`, `.cmd`, `.vbs` e `.ps1`; LF nos `.sh`), para que funcionem num clone novo, e o das bibliotecas de `frontend/vendor/` (LF), para que os SHA-256 do README de lá valham em qualquer sistema.

### Alterado

- **Licença:** o projeto passa a usar a licença MIT, com os direitos autorais em nome dos cinco integrantes do grupo. Antes, todos os direitos eram reservados a um único autor.
- **Incompatível: a nuvem deixou de ser usada sem pedido explícito.** Com `LLM_LOCAL_ONLY=true`, o padrão, uma chave do OpenRouter no `.env` não basta para enviar código à nuvem. Quem quiser usar provedores de nuvem precisa marcar "Permitir provedores de nuvem" na aba Conexões ou definir `LLM_LOCAL_ONLY=false`. Nesse modo, o assistente de tamanho do repositório também não recomenda a nuvem e não consulta o catálogo nem o câmbio on-line.
- **A interface funciona sem internet.** Mermaid, marked, Feather Icons e a fonte Inter passaram a ser servidos de `frontend/vendor/`, nas mesmas versões que vinham de unpkg, jsdelivr e Google Fonts. A CSP não libera mais nenhum host externo, e as notificações do navegador usam um ícone local em vez de imagens do flaticon, do GitHub e do Hugging Face.
- **Incompatível: acesso remoto agora exige token forte.** Com `ADMIN_ALLOW_REMOTE=true`, o servidor se recusa a iniciar se `ADMIN_TOKEN` estiver vazio, tiver menos de 16 caracteres ou for um valor de exemplo. Quem expõe o serviço na rede precisa definir um token antes de atualizar. O uso local (apenas loopback) não muda.
- **Incompatível: as variáveis dos hosts Ollama mudaram de nome.** As antigas, com nomes de máquinas específicas, deixaram de ser lidas: quem as tem no `.env` precisa renomeá-las para `OLLAMA_REMOTO_URL` (host remoto) e `OLLAMA_LOCAL_URL` (host local). O host remoto não tem mais valor padrão; antes apontava para um IP fixo de tailnet. Sem ele, o sistema usa só o host local (`http://127.0.0.1:11434` por padrão).
- **Incompatível:** os rótulos fixos com o nome das máquinas do autor deram lugar ao nome configurado de cada host, no painel de custo, na lista de provedores e nas mensagens. Na API, `GET /api/health/llm` responde `active_host` igual a `REMOTO` ou `LOCAL`, com as chaves `hosts.remoto` e `hosts.local`, e `/api/reversa/diagnose` traz `checks.ollama.remoto` e `checks.ollama.local`.
- O benchmark de quantização não grava mais o endereço de um host remoto nos resultados; registra só "remoto (endereço omitido)".
- O `.env.example` e o padrão do código trazem em `MODELO_ANALISE` a quantização escolhida no benchmark (`llama3.1:8b-instruct-q4_K_M,llama3.2:latest`). Antes, os dois apontavam para modelos registrados a partir de arquivos `.gguf` locais, e quem não editava a configuração caía no modelo de fallback.
- Relatório técnico: a Tabela 1 ganha a taxa de nível de risco correto; o texto passa a dizer que o modo somente local não restringe um host Ollama remoto em uso, separa o custo da janela de contexto do custo dos pesos e apoia a conclusão nos números medidos. Contagens atualizadas (12 ADRs, 13 routers).
- Roteiro da demonstração (`docs/demo-offline.md`): apresentação ao vivo, com o vídeo como plano B; versão comprimida para o caso de a arguição contar nos 15 minutos; servidor com um banco só da demo; o que não usar offline; perguntas da arguição com os números do benchmark; o que fazer quando a verificação acusa o host ou o modelo; e cuidados com a máquina (programas abertos, variável `OLLAMA_HOST`, energia e projetor). O painel de custo só atualiza na aba Nova Análise.
- A ADR 0003 registra que a parte sobre CDN foi substituída pela ADR 0011.
- O README abre com a seção **Trabalho acadêmico**: instituição, curso, disciplina, docente, avaliação, proposta, integrantes do grupo e links para os entregáveis da N2.
- Relatório técnico: a capa traz o nome oficial do curso, o nome completo de uma integrante e o mês da geração; a Tabela 1 ganha o pico de RAM; as referências trazem o ano. O gerador não troca mais o PDF quando ele passa de 5 páginas e avisa quando há mudanças não commitadas, porque a referência ao repositório cita o commit atual.
- O campo de URL da Nova Análise aceita também GitLab e Bitbucket, que o backend já coletava, e o texto do campo cita os quatro sites. Os erros de Ollama fora do ar e de falta de internet aparecem numa frase simples, com o detalhe técnico abaixo.
- Subtítulo e rodapé da interface dizem "inferência local" no lugar de "100% local", já que, com um host remoto em uso, o código vai para outro dispositivo.
- Hooks de pre-commit: os nomes e a mensagem de bloqueio não citam mais regras que não estão no repositório, e o bypass com `--no-verify` exige justificativa registrada num ADR.
- O `.gitignore` passa a cobrir todos os ambientes `.venv*/` e as saídas `verificacao*.json` do script de verificação.
- `SECURITY.md`, o guia do usuário, a visão de arquitetura e a referência de configuração acompanham o estado atual: ressalva do host Ollama remoto, 13 routers, 7 abas e o efeito da janela padrão do servidor Ollama.
- O aviso do scan de Skills não cita mais uma quantidade fixa de skills.
- **Incompatível:** o padrão de `MODELO_REVERSA`, no código e no `.env.example`, passa a ser a mesma cadeia da análise (`llama3.1:8b-instruct-q4_K_M,llama3.2:latest`). O padrão antigo pedia modelos de 30B ou mais; sem eles, a Engenharia Reversa caía num modelo que devolvia respostas inválidas e não terminava num computador com GPU de 8 GB. Com o padrão novo, ela concluiu as 7 fases em cerca de 12 minutos numa pasta pequena. Quem usa um modelo maior deve defini-lo em `MODELO_REVERSA`.
- A aba LLM mostra só os provedores permitidos no momento: com a nuvem desligada, que é o padrão, aparecem só o Ollama e o LM Studio. O texto da aba não cita mais uma quantidade fixa de provedores.
- A ADR 0012 ganha a seção "Atualização (28/11/2026)", com a decisão do host remoto pela Tailscale. A convenção das ADRs (`docs/adr/README.md`) passa a aceitar esse complemento datado quando a decisão original continua valendo.

### Segurança

- Endpoints de escrita e de efeito pesado passam a exigir `require_admin`: disparo da Engenharia Reversa por ID, varredura e remoção de skills, processamento de roadmaps e radares, reconstrução dos índices de busca, benchmark, escrita no histórico, chat, esclarecimentos e abertura de pasta. Antes, uma página de outra origem aberta no navegador conseguia acioná-los.
- A autorização de pastas para a Engenharia Reversa local passa a proteger o sistema de arquivos também em Linux e macOS. Antes a lista de pastas proibidas vinha só de variáveis do Windows e ficava vazia no Docker.
- `csv_to_html.py` escapa os campos do CSV e rejeita URLs que não sejam http ou https.
- O atalho `.lnk`, que expunha o caminho local do autor, saiu do versionamento.
- O IP da rede privada do autor saiu dos scripts de medição e dos testes.
- Saíram da árvore o nome de usuário do Windows do autor (num teste), um log de validação e o resultado de uma sondagem com caminhos da máquina dele, e um log com o caminho no próprio nome. O aviso da interface sobre roadmaps, o `csv_to_html.py` e os `Modelfile.*` não citam mais pastas fixas do autor.
- `configuracao_local.json` está no `.gitignore` e no `.dockerignore`, é gravado de forma atômica e, fora do Windows, com permissão 600. A chave do OpenRouter fica nesse arquivo em texto puro, como ficava no `.env`; quem tem acesso à conta do usuário consegue lê-la.
- Saíram do versionamento, e passaram a ser ignorados, arquivos gerados que traziam dados da máquina ou do uso: capturas e logs de `Artefatos_de_Teste/` (uma delas mostrava o histórico de análises), saídas das sondagens de desofuscação (com o caminho local e o endereço do host), relatórios do bandit, saídas do pytest e o HTML do `csv_to_html.py`.
- O `.gitignore` passa a cobrir os caches do validador e do benchmark de skills (`_validator_cache/`, `_benchmark_cache/`, com clones de terceiros e o histórico de avaliações), as saídas do `validar_reversa.bat`, os arquivos auxiliares do SQLite (`*.db-journal`, `-wal`, `-shm`) e os artefatos do mutmut. O ambiente hermético dos testes também redireciona os dois caches.
- O `.dockerignore` usa `**/` nas regras de segredos e de cache: sem o prefixo, elas só valiam na raiz do contexto e não alcançavam `backend/` e `frontend/`, as pastas copiadas para a imagem.
- O benchmark de quantização grava o caminho dos casos relativo ao repositório; o caminho absoluto levava o nome do usuário para o `ambiente.json` versionado.
- **Host remoto só pela Tailscale.** A janela da aba Conexões só aceita IPs das faixas da Tailscale (`100.64.0.0/10` e `fd7a:115c:a1e0::/48`) e o nome completo do dispositivo na MagicDNS, o DNS da Tailscale (terminado em `.ts.net`, como `mini-pc.tail1234.ts.net`). Um nome curto é recusado: com a Tailscale desligada, ele pode ser achado na rede de casa. Ao salvar, a janela consulta no DNS os nomes novos ou alterados e o do dispositivo em uso, e recusa os que apontam para fora da Tailscale. Ela também recusa como remoto o host local e o ID informado para este dispositivo, e o "Usar" do painel segue as mesmas regras. Um IP da rede de casa é recusado, porque por ela o código iria sem criptografia. Ficam fora dessas regras o `OLLAMA_REMOTO_URL` do `.env`, as rotas por URL (`POST` e `PUT /api/conexoes/hosts`, que a interface não usa) e um nome que não resolve na hora de salvar.
- **Host local só neste computador.** Pela aba Conexões, o host local aceita só este computador (`127.0.0.1`, `localhost` ou, no Docker, `host.docker.internal`); para outra máquina, o caminho é "Host remoto pela Tailscale". O host local também nunca fica igual ao host remoto em uso, nem ao restaurar o padrão. Apagar o dispositivo em uso volta a análise para o host local, e não para o host do `.env`. A regra vale também para o `OLLAMA_LOCAL_URL` do `.env` e para um endereço salvo antes dela: um valor de outra máquina é ignorado, a aplicação usa `http://127.0.0.1:11434` e avisa no terminal ao iniciar e na aba Conexões. Com `OLLAMA_LOCAL_URL` vazio, vale o mesmo padrão; antes, a aplicação ficava sem host local.
- **Incompatível:** os erros de validação (422) de todas as rotas trazem só `loc`, `msg` e `type` de cada campo, sem o valor enviado (`input`) nem `ctx`. Antes, uma chave ou um endereço recusado voltava inteiro na resposta, e um caractere UTF-16 solto (surrogate) no corpo causava erro 500. Os dois 422 escritos à mão, o das repetições do benchmark e o do tempo limite do validador, também não repetem mais o valor.
- O modelo de ameaças (`docs/threat-model.md`) ganha a fronteira entre o servidor e o Ollama de outro dispositivo pela Tailscale, com as ameaças e as mitigações dela.

### Corrigido

- Os arquivos `Roadmap_de_Necessidades_*` e `Radar_de_Reaproveitamento_*` do `Projetos_Demo` estavam no `.gitignore`. Num clone novo, o portfólio de demonstração ficava sem eles e 18 testes de ponta a ponta dos brokers falhavam. O `.gitignore` agora os libera só dentro do `Projetos_Demo`, e os seis arquivos estão versionados.
- **Dependências faltando:** `hypothesis` entra no `requirements-dev.txt` e `regex` entra no `requirements.txt`. Sem eles, quatro arquivos de teste não eram coletados, os testes do índice trigram falhavam e a busca perdia o timeout nativo contra ReDoS.
- Removidos da raiz os arquivos vazios `instalacao` e `python`, versionados por engano.
- **Cabeçalho `.asar` aninhado demais** passa a ser recusado do mesmo jeito em qualquer sistema. O limite vinha do próprio Python: no Windows o `json.loads` desistia perto de 3000 níveis, mas no Linux aceitava até 10000, e o mesmo arquivo acabava extraído em parte. Agora o corte é explícito, em 2500 níveis, bem acima de qualquer app real.
- **`/docs` abria em branco.** O FastAPI carregava o Swagger UI de um CDN, que a CSP bloqueia (e que não existe sem internet). A página agora usa o Swagger UI 5.33.1 servido de `frontend/vendor/`. O `/redoc`, que tinha o mesmo problema, foi desligado.
- O cenário BDD de path traversal usava `C:\Windows\System32` e só passava no Windows. Agora usa uma pasta do sistema que existe em qualquer plataforma.
- Os golden files da suíte (`NeuralRepoScanner/tests/snapshots/`) eram ignorados por uma regra genérica do `.gitignore`. Num clone novo, o teste gravava um gabarito novo e nunca acusava regressão. Agora são versionados.
- **README e documentação conferidos contra o código:** comando do Docker que subia um contêiner inacessível (agora com `APP_HOST`, `ADMIN_TOKEN` obrigatório, portfólio montado, configuração da aba Conexões persistida, porta só no loopback e os passos extras do Linux para alcançar o Ollama do host); o modo somente local descrito como "só nesta máquina", embora um host Ollama remoto continue sendo usado (README, `docs/configuration.md` e `.env.example`); a permissão de nuvem da aba Conexões; o alcance do `ADMIN_TOKEN`; o papel de `MODELO_BUSCA`, `MODELO_REVERSA` e `EMBED_MODEL`; o comando do ILSpy, agora fixado na última versão para o .NET 8; o `Modelfile` inexistente; o `/redoc` em `docs/api.md`; a contagem de testes; e o índice `docs/README.md`.
- **Aquecimento do boot com a janela errada:** a geração de aquecimento não enviava `num_ctx`, e o Ollama carregava o modelo com a janela padrão do servidor. Medido num notebook de 32 GB: 131072 tokens, 21,6 GB carregados e RAM a 98%, e a primeira análise ainda recarregava o modelo (18 s). O aquecimento agora envia `OLLAMA_NUM_CTX`.
- **Teste de host na aba Conexões:** o tempo de conexão passa de 2 s para 3 s. No Windows, a recusa de uma porta fechada do loopback leva cerca de 2 s, e um Ollama local fechado aparecia como "tempo esgotado".
- **Docker:** o `docker run` do README e do `Dockerfile` passa `OLLAMA_LOCAL_URL=http://host.docker.internal:11434`; sem isso, o contêiner procurava o Ollama em si mesmo. A imagem passa a levar `skills/`, com o modelo HTML do benchmark A/B.
- Testes: dois que falhavam sempre no Windows por dependerem da recusa imediata de conexão foram corrigidos, e um terceiro passa a ser pulado nesse sistema. Um quarto, que só passava se outro teste rodasse antes, agora passa sozinho. O mesmo valia para o do aviso de inicialização, que agora dubla a rota do painel de custo.
- Roteiro da demonstração: os artefatos da Engenharia Reversa ficam em `_reversa_sdd/`, na raiz do repositório. O roteiro mandava abri-los em `NeuralRepoScanner/_reversa_sdd/`, que fica vazia.
- O navegador podia reaproveitar uma página inicial antiga depois de uma atualização, porque o `index.html` saía sem `Cache-Control`. Agora sai com `no-cache` e é conferido a cada abertura.
- O botão PDF de um card do Histórico sem Engenharia Reversa mostrava um erro com o caminho completo da pasta no disco. Agora a mensagem diz que o repositório ainda não passou pela Engenharia Reversa, sem citar o caminho.
- O painel "Engenharia Reversa de Programa Local" espremia o campo do caminho, que mostrava um caractere só. Os itens do painel agora ficam empilhados e o campo ocupa a largura toda.
- Com o Ollama fora do ar, o terminal dizia que as análises dependeriam só da nuvem, o que contradiz o modo somente local. A mensagem agora manda abrir o Ollama e conferir o host local na aba Conexões.
- Aba Conexões: o resultado de um "Testar" deixava de valer quando o endereço do dispositivo era corrigido pela janela, mas continuava na tela. Agora ele some quando o endereço muda.

### Removido

- Dezoito scripts de medição e sondagem soltos na raiz de `NeuralRepoScanner/` (`_bench_*`, `_probe_*`, `_measure_*`, `_humanify_*`) e o arquivo vazio `test_css.css`. Nenhum código os importava.
- Os scripts avulsos `debug_server.py`, `tests/audit_artifacts.py`, `tests/audit_e2e.py` e `tests/verify_hf_final.py`, que nenhum teste ou código usava.

## [1.0.0] - 2026-09-27

Primeira versão.

### Adicionado

- **Análise de repositórios:**
  - aceita URL do GitHub, GitLab, Bitbucket ou Hugging Face;
  - aceita arquivo `.txt`, `.pdf` ou `.docx` com uma lista de URLs;
  - aceita pasta local ou ZIP;
  - coleta metadados e avalia segurança, aplicabilidade e licença.
- **Pipeline Reversa**, com checkpoint, retomada e cancelamento. Os agentes geram:
  - Blueprint;
  - diagramas C4;
  - ERD;
  - grafo de conhecimento;
  - matriz de rastreabilidade;
  - linha do tempo;
  - dicionário de dados;
  - perguntas de esclarecimento.
- **Engenharia reversa de binários**, com as ferramentas externas opcionais:
  - .NET, com ILSpy;
  - Java, com CFR;
  - nativos, com Ghidra;
  - bundles JS, com webcrack, wakaru e humanify.
- **LLM local-first** com Ollama (host primário e host de fallback). A cadeia de provedores de nuvem é opcional e tem circuit-breaker:
  - OpenRouter;
  - NVIDIA NIM;
  - LM Studio;
  - xAI;
  - OpenAI;
  - Google AI Studio.
- **Busca cross-repo** por regex sobre os Blueprints, com índice de trigramas, e busca semântica por embeddings.
- **Integração com o portfólio:**
  - respostas aos Roadmaps de necessidades;
  - injeção de soluções nos Radares de reaproveitamento;
  - sugestões proativas;
  - tradução para PT-BR.
- **Histórico:** tags, reavaliação em lote, verificação de novos commits, exportação do Blueprint em PDF e prompt sintético para IDEs com IA.
- **Validador de repositórios** com aprovação humana antes da execução, e benchmark A/B de skills.
- **Interface web** em JavaScript puro, com progresso em tempo real e cancelamento de tarefas.
- **Portfólio de demonstração** em `Projetos_Demo/`.
- **Suítes de testes herméticas:**
  - 4.372 testes da aplicação;
  - 154 testes do registro da raiz;
  - 3 cenários BDD.
- **Documentação:**
  - arquitetura;
  - Pipeline Reversa;
  - API;
  - configuração;
  - guia do usuário;
  - testes;
  - modelo de ameaças;
  - ADRs;
  - roadmap.

### Segurança

- **Rotas administrativas:** aceitam só acesso local, recusam requisições de outra origem (proteção CSRF) e aceitam um token opcional (`ADMIN_TOKEN`).
- **Guarda contra SSRF** nas URLs de clone, com checagem dos IPs resolvidos.
- **Extração segura** de arquivos compactados.
- **Hook de pre-commit** contra segredos.
