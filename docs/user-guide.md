# Guia do Usuário

O NeuralRepo Scanner é um motor local de descoberta, análise e engenharia reversa de repositórios (GitHub, GitLab, Bitbucket, Hugging Face) e pastas locais, cruzando os resultados com um portfólio de projetos próprios. Por padrão, toda a inferência de IA roda localmente, com modelos do Ollama, e nenhum código-fonte analisado é enviado para a nuvem sem configuração explícita (ver `configuration.md`).

Para detalhes de arquitetura interna, veja `architecture.md`; para o funcionamento passo a passo do pipeline de Engenharia Reversa, veja `reversa-pipeline.md`; para a lista completa de endpoints HTTP, veja `api.md`.

## Primeiros passos

1. Execute `NeuralRepoScanner/iniciar_servidor.bat` (ou `reiniciar_servidor.bat` para reiniciar uma instância já rodando).
2. Abra `http://127.0.0.1:9000` no navegador (porta padrão, configurável via `APP_PORT`).
3. A interface abre na aba **Nova Análise**. O rodapé confirma o modo de operação: inferência local via Ollama, projetos lidos de `PROJECTS_PATH`.

No modo somente local e com o host local em uso, os dois padrões, todas as análises usam só os modelos do Ollama deste computador. O host remoto é opcional: outro dispositivo seu, ligado pela Tailscale. A Tailscale é uma VPN (rede privada virtual) que conecta os seus dispositivos. A escolha fica na aba Conexões.

## Aba "Nova Análise"

### Custo computacional no dispositivo

O painel no topo da aba mostra o que a inferência local custa à máquina e a quem está usando. Ele se atualiza sozinho a cada 6 s, ou a cada 2,5 s enquanto o Ollama está gerando, e para de consultar o servidor quando você muda de aba ou minimiza o navegador.

- **RAM do sistema:** memória em uso na máquina do servidor e quanto o próprio servidor ocupa. A barra fica âmbar acima de 80% e vermelha acima de 90%.
- **VRAM dos modelos:** quanto os modelos carregados ocupam na GPU de cada host Ollama e quanto ficou de fora, na RAM (offload). Com uma GPU NVIDIA nesta máquina, aparece também a VRAM total e usada, lida pelo `nvidia-smi`.
- **Velocidade de geração:** mediana de tokens/s das gerações dos últimos 30 minutos, calculada a partir dos contadores do próprio Ollama, com o tempo até o 1º token e uma estimativa de quanto levaria uma resposta de 1.000 tokens. Enquanto uma geração está em andamento, o selo **Gerando** mostra a velocidade ao vivo.
- **Impacto na experiência:** baixo, moderado ou alto, sempre com o motivo. Entram na conta a RAM livre, modelo rodando total ou parcialmente fora da GPU, tokens/s, espera pelo 1º token, gerações que falharam depois de gastar processamento, CPU saturada, VRAM quase cheia, a latência da API medida no navegador e os travamentos da página (tarefas longas, no Chrome e no Edge).

O botão **Detalhes** abre os motivos completos, CPU do sistema e do servidor, a tabela de modelos carregados e as últimas gerações. O histórico fica em memória e zera quando o servidor reinicia. Os limiares são heurísticos e ficam em `backend/services/device_telemetry.py`.

### Analisar por URL

Cole a URL de um repositório (GitHub, GitLab, Bitbucket ou Hugging Face — modelos, datasets ou spaces) no campo principal e clique em **Analisar**. Por padrão a análise é rápida (avaliação de segurança e aplicabilidade, ~1-2 min).

Marque o toggle **Gerar Engenharia Reversa completa** antes de analisar para disparar em vez disso o pipeline completo de Engenharia Reversa (7+ fases de LLM, Blueprint + C4 + ERD + SDD + knowledge graph), que pode levar de 15 a 30 minutos em hardware local.

### Analisar arquivo

Na zona de upload (arraste um arquivo ou clique para selecionar), envie um arquivo `.txt`, `.pdf` ou `.docx`. O sistema extrai automaticamente links de repositórios GitHub e blocos de Skills de IA contidos no documento e os analisa.

### Engenharia Reversa de programa local

A seção **Engenharia Reversa de Programa Local** aceita o caminho de uma pasta de instalação de um programa (Electron, .NET, Java, Python ou binário nativo) no campo de texto (ex.: `C:\Program Files\MeuApp`) e roda o pipeline completo sobre ela via o botão **Analisar programa local**. Pastas fora do sandbox padrão (`PROJECTS_PATH` e os workspaces internos) precisam ser autorizadas antes da análise — o próprio painel oferece a autorização quando necessário.

Alternativamente, o painel **Ou escolha um programa instalado** lista os programas instalados na máquina (botão **Listar programas instalados**, com filtro por nome/fabricante) e permite clicar diretamente em um item para disparar a mesma análise, sem digitar caminho. O tipo mostrado na lista (Electron/.NET/Java/Nativo/Python) é um palpite rápido; a classificação final acontece durante a análise.

### Escanear projeto do portfólio

O seletor **Escanear Projeto** lista os projetos encontrados em `PROJECTS_PATH` (ou a opção "Todos os projetos") e dispara uma varredura de necessidades/oportunidades daquele projeto específico.

### Descoberta Proativa na Web

A seção **Busca Proativa: Descobrir novos repositórios** permite filtrar por linguagem, número mínimo de stars e um tema livre (ex.: "RAG", "agentes", "embeddings") e clicar em **Descobrir Sugestões** para que o sistema busque repositórios novos relevantes ao portfólio.

### Busca Direcionada

A seção **Busca Direcionada** permite descrever em texto livre o que você precisa (ex.: "uma biblioteca para processar PDFs e extrair texto estruturado"), opcionalmente associar a um projeto específico do portfólio e filtrar por linguagem/stars mínimas. O botão **Buscar Repositórios** gera queries contextualizadas via IA e retorna repositórios candidatos.

### Orquestrador de Roadmaps

A seção **Orquestrador de Roadmaps: Resolver Necessidades de Projetos** varre todos os arquivos `Roadmap_de_Necessidades.md` dentro de `PROJECTS_PATH` e, ao clicar em **Processar Roadmaps**, injeta sugestões de repositórios/skills para cada desafio em aberto documentado nesses arquivos.

### Sugestões Proativas

Logo abaixo, **Análise Proativa: Sugerir Melhorias** analisa os Blueprints e o código dos projetos do portfólio e, ao clicar em **Fazer Sugestões**, sugere tecnologias já auditadas que possam agregar valor — sem que haja um pedido explícito do usuário.

## Aba "Histórico"

Lista todas as análises já realizadas, com busca textual, filtros dinâmicos e pills de filtro por fonte (GitHub, Hugging Face, local).

Cada card de repositório no histórico oferece:

- **Reavaliar** (ícone de atualização) — repete a análise rápida (1-2 min).
- **Gerar Engenharia Reversa completa** (ícone de CPU) — dispara o pipeline completo (Blueprint, C4, ERD — 10-30 min) para aquele repositório específico.
- **Remover** — apaga o repositório do histórico.
- **Artefatos Reversa** — abre a pasta local com os artefatos gerados pela Engenharia Reversa, quando existirem.
- **PDF** — exporta o Blueprint gerado em PDF.
- **AI Prompt** — gera um prompt sintético condensado, pronto para colar em um assistente de programação com IA.
- **Tags** (`+ tag` / `editar`) — adiciona ou edita etiquetas livres associadas ao repositório, usadas nos filtros do histórico.
- Badge de **clarificação** (quando aplicável) — indica perguntas pendentes geradas pela fase de esclarecimento da Engenharia Reversa.
- Badge de **licença** — indica se a licença detectada é segura para uso comercial.
- Badge com o **provider/modelo** de IA que gerou aquela análise.

O botão **Reavaliar todos** no topo da aba dispara a reavaliação em lote de todo o histórico.

## Aba "Skills"

Audita arquivos `.md` e `.skill` de Skills de IA encontrados dentro dos projetos do portfólio (em pastas como `skills/`, `.agent/skills/` ou subpastas de projeto). Use **Escanear Skills** para descobrir novas skills e **Reavaliar Todas** para atualizar a análise de todas as já cadastradas. A aba tem busca textual e filtros dinâmicos próprios, no mesmo padrão do Histórico.

## Busca cross-repo ("Busca")

A aba **Busca** consulta, por regex ou linguagem natural, o conteúdo de todos os Blueprints já gerados pela Engenharia Reversa (busca via índice trigram, tipicamente abaixo de 200 ms). Filtros disponíveis:

- **Fontes**: GitHub, Hugging Face, Local (checkboxes combináveis).
- **Status**: Todos, "Engenharia Reversa" (só repositórios com Blueprint) ou "Só escaneados".
- **Regex**: trata a consulta como expressão regular Python (modo avançado).
- **Máx**: número máximo de resultados (25 a 250).

O botão **Buscar** executa a consulta; **Rebuild Index** reconstrói o índice trigram do zero.

Os resultados da busca alimentam uma **fila de Engenharia Reversa**: é possível enfileirar todos os resultados ou só os que ainda não têm Engenharia Reversa gerada, e depois iniciar o processamento em lote da fila (com barra de progresso) ou limpá-la.

## Aba "LLM"

Mostra o status e as estatísticas de uso dos provedores de LLM permitidos no momento, com a cadeia ativa (a ordem em que eles são tentados). Com a nuvem desligada, que é o padrão, aparecem só os provedores locais, o Ollama e o LM Studio; os de nuvem (como o OpenRouter; ver `configuration.md`) só aparecem depois de a nuvem ser permitida na aba Conexões. O botão **Atualizar** recarrega o status.

## Aba "Conexões"

A aba decide onde a inferência roda e guarda as chaves do OpenRouter. Tudo fica em `configuracao_local.json`, fora do Git, e as mudanças valem na hora, sem reiniciar o servidor.

### Onde a inferência roda

O painel tem duas opções:

- **Host local (padrão):** o Ollama deste computador. O código analisado não sai da máquina. Escolher esta opção deixa de usar o host remoto na hora, e os dispositivos continuam salvos.
- **Host remoto pela Tailscale:** outro dispositivo seu, na mesma rede Tailscale. Se ele não responder, a análise usa o host local. Escolher esta opção abre a janela "Host remoto pela Tailscale".

O botão **Dispositivos na Tailscale…** também abre a janela. Ao abrir, ela carrega de novo o que está salvo, e a aba mostra "Carregando os dispositivos..." se a espera demorar. Se, antes de a carga terminar, você trocar de aba, escolher "Host local (padrão)", apertar Esc ou começar a digitar em outro campo, a janela não abre. Abaixo das opções ficam a linha do que está em uso e a lista dos dispositivos remotos salvos. Em cada um, **Usar** passa a usar aquele dispositivo, na hora, com as mesmas regras da janela (abaixo): o ID precisa ser da Tailscale, não pode ser o de "Este dispositivo" nem o do host local, e um nome não pode apontar para fora da Tailscale. **Testar** consulta o Ollama dele e diz se ele respondeu, com a versão, e se o endereço é mesmo da Tailscale. Um host remoto definido no `.env` aparece com o selo `.env`: pode ser usado e testado, mas só se edita no próprio arquivo. Apagar o dispositivo em uso nunca põe em uso o do `.env`: sem outra escolha, a análise fica no host local, e para usar o do `.env` é preciso clicar em **Usar** nele.

### Janela "Host remoto pela Tailscale"

- **Este dispositivo (ID na Tailscale):** o ID deste computador na Tailscale, obrigatório para salvar. Com ele, o sistema recusa um dispositivo remoto com o mesmo nome ou o mesmo IP, em qualquer porta.
- **Dispositivos remotos:** uma linha por dispositivo, com **Usar** (marca o que fica em uso), **Nome (opcional)**, **ID na Tailscale**, **Porta** (padrão 11434), **Testar** (o mesmo teste do painel) e **Remover**.
- **Adicionar dispositivo:** acrescenta uma linha, até 50 dispositivos.
- **Salvar e usar o selecionado:** grava a janela e passa a usar o dispositivo marcado em "Usar". Quem foi removido da lista é apagado nesse momento. Sem nenhuma linha, a análise passa a usar só o host local.
- **Cancelar** ou Esc: fecha a janela sem gravar. Depois de clicar em salvar, a janela fica travada até a resposta do servidor: não dá para editar os campos, acrescentar ou remover linhas, nem fechá-la.

Nada é gravado antes de "Salvar e usar o selecionado". Sem nenhum dispositivo salvo, a janela abre com uma linha vazia. Com o nome vazio, o sistema usa o nome do dispositivo na rede (na Tailscale, o nome que ele tem lá) ou "Host remoto". Um dispositivo salvo em outra aba enquanto a janela estava aberta não é apagado ao salvar (só sai da lista quem foi removido nela) e conta no limite de 50: se a soma passar disso, o salvamento é recusado. Se uma linha repetir esse dispositivo, ou se ele tiver o ID de "Este dispositivo", a janela pede para ser fechada e aberta de novo; ao reabrir, ela mostra a lista atual.

O ID na Tailscale pode ser:

- o IP que a Tailscale mostra para o dispositivo: `100.x.y.z`, ou um IPv6 que começa com `fd7a:115c:a1e0:`;
- o nome completo do dispositivo no MagicDNS, o serviço de nomes da Tailscale: o nome do dispositivo, o da tailnet (a rede Tailscale da sua conta) e `.ts.net`, como em `mini-pc.tail1234.ts.net`.

O nome curto, como `mini-pc`, é recusado: com a Tailscale desligada, ele pode ser achado na rede de casa, e por ela o código iria sem criptografia. Um nome incompleto, como `tail1234.ts.net`, também é recusado. Digite só o nome ou o IP, sem `http://` e sem porta: a porta tem campo próprio. Um IP fora das faixas da Tailscale, como o `192.168.x.y` da rede de casa, é recusado, e também um nome fora do `.ts.net`, como `nas.lan`. Ao salvar, o sistema consulta no DNS (o serviço que traduz nomes em IPs) os IPs de cada nome novo ou alterado, e do dispositivo marcado em "Usar", e recusa o nome que aponta para fora da Tailscale. Um nome que não resolve, com a Tailscale desligada, por exemplo, é aceito; o IP `100.x.y.z` não depende disso.

O dispositivo remoto também não pode ser este computador nem o host local, e não pode repetir outro da lista. A comparação com "Este dispositivo" vale em qualquer porta, porque é o mesmo computador. Com o host local e entre os da lista, conta também a porta: o mesmo dispositivo em outra porta é outro Ollama e é aceito. Um nome e um IP não são comparados entre si, porque isso exigiria consultar o DNS.

Um dispositivo salvo antes destas regras, com o nome curto ou, por URL, com um endereço da rede de casa, continua na lista como estava e não impede o salvamento das outras linhas. Ele só não entra em uso: para usá-lo, troque o ID pelo IP ou pelo nome completo. Se ele já estava em uso, continua até você escolher outro dispositivo ou "Host local (padrão)".

Para achar o ID, abra a lista de dispositivos no aplicativo da Tailscale ou rode `tailscale status`, que mostra o IP e o nome curto de cada dispositivo da tailnet. `tailscale ip -4` mostra o IP deste dispositivo, e `tailscale ip -4 <nome>`, o de outro. O nome completo é o nome curto seguido do sufixo da tailnet, que `tailscale dns status` mostra em `suffix = ...`.

A preparação do dispositivo remoto (a Tailscale, o Ollama e o firewall, que filtra as conexões que chegam a ele) e os cuidados de privacidade estão no `README.md` da raiz, na seção "Conexões: onde a inferência roda e chaves".

### Host local, chaves e nuvem

- **Host local:** endereço e nome do Ollama deste computador. O endereço precisa ser deste computador, em qualquer porta: um IP de loopback (o endereço do próprio computador, como `127.0.0.1` ou `::1`), `localhost` ou, no Docker, `host.docker.internal` (o endereço pelo qual o contêiner chega ao computador). Outro endereço é recusado: para usar o Ollama de outro dispositivo, escolha "Host remoto pela Tailscale". **Restaurar padrão** volta endereço e nome ao `.env` (ou ao padrão, `http://127.0.0.1:11434`); salvar com o endereço vazio volta só o endereço e guarda o nome digitado. O host local não pode ficar igual ao host remoto em uso, nem ao voltar ao `.env`: nesse caso, escolha antes "Host local (padrão)". O `OLLAMA_LOCAL_URL` do `.env` segue a mesma regra: se ele apontar para outra máquina, ou trouxer algo que o painel também recusa (usuário e senha, um caminho, ou um endereço que não seja `http` nem `https`), a aplicação ignora o valor e usa o padrão, `http://127.0.0.1:11434` (ou o endereço salvo no painel). Escrito sem `http://`, como `localhost:11434`, ele vale como `http://localhost:11434`. O mesmo vale para um endereço de outra máquina salvo antes desta regra; o nome salvo com ele era o da outra máquina e também é ignorado. Nos dois casos, o painel mostra o endereço em uso e um aviso de que o valor foi ignorado, o mesmo que o terminal mostra quando o servidor inicia. O aviso do `.env` some quando a linha é corrigida ou apagada e o servidor é reiniciado; o do endereço salvo, ao clicar em "Salvar" ou em "Restaurar padrão". Quando o host local passa a ser outro por essa regra, ele pode ficar no mesmo endereço do host remoto escolhido (por exemplo, com este computador como host remoto no `.env`). Nesse caso, o host remoto sai de uso, a análise roda só no host local, e o painel avisa. Esse aviso também some ao clicar em "Salvar" ou em "Restaurar padrão", que deixam a escolha em "Host local (padrão)".
- **Chaves do OpenRouter:** cada chave mostra o nome, a chave mascarada (o começo e os 4 últimos caracteres), a data em que foi adicionada e o último uso. **Usar** passa a usar a chave, na hora; **Editar** troca a chave ou o nome (chave vazia mantém a atual; nome vazio faz o sistema preencher); **Apagar** remove a chave depois de confirmar e, se ela estava em uso, volta a valer o `.env`; **Não usar chave** deixa de usar qualquer chave. O formulário no fim da lista acrescenta uma chave, com nome opcional. Uma chave definida no `.env` aparece com o selo `.env` e só se edita no arquivo.
- **Provedores de nuvem:** permite ou não o envio do código analisado ao OpenRouter. Permitir pede confirmação.

## Aba "Capacidades"

### Validar Repositório

Painel que clona um repositório (ou aponta para uma pasta local), instala em sandbox e roda testes/lint/auditoria de dependências, com um gate humano em duas etapas: **Planejar** (gera o plano sem executar nada) e **Aprovar e Rodar** (executa o plano aprovado). A opção **Limpar cache ao final** remove o repositório clonado após a validação. Execução e acesso à rede exigem `VALIDATOR_ALLOW_EXEC`/`VALIDATOR_ALLOW_NETWORK` habilitados no `.env` (desligados por padrão, air-gapped).

### Benchmark A/B de Ruleset

Mede o efeito de uma skill/ruleset comparando a mesma tarefa executada com e sem o texto da skill injetado no prompt, usando o Ollama local. Campos: o ruleset a testar, uma lista de tarefas (uma por linha), o tipo de saída esperado (código ou prosa), o número de repetições (`n`) e um checklist opcional que audita se o tratamento cortou cuidados de segurança. Botão **Rodar Benchmark**.

## Pipeline Reversa pela interface

A Engenharia Reversa completa pode ser disparada de três lugares na UI:

1. Toggle **Gerar Engenharia Reversa completa** na aba Nova Análise, junto com uma nova URL.
2. Botão de ícone de CPU em qualquer card do Histórico, para repositórios já analisados.
3. A fila de Engenharia Reversa da aba Busca, para processar em lote os resultados de uma consulta cross-repo.

Em qualquer um dos casos, os artefatos gerados (Blueprint, diagramas C4, ERD, SDD, plano de reconstrução, knowledge graph) ficam disponíveis pelo botão **Artefatos Reversa** do card correspondente no Histórico, com exportação em PDF e geração de prompt sintético para agentes de codificação.

### Chat contextual por repositório

O backend expõe `POST /api/reversa/chat/{repo_name}`, que responde perguntas livres sobre um repositório já processado usando o knowledge graph e o Blueprint como base, sempre citando as fontes como `arquivo:linha`. Esse endpoint ainda não tem um painel dedicado no frontend atual — o uso é feito diretamente via chamada HTTP (ver `api.md`).

## Ações do sistema

No cabeçalho da aplicação:

- **Badge de tarefas ativas** — mostra quantas tarefas em segundo plano (análises, Engenharia Reversa, varreduras) estão em execução.
- **Reiniciar o servidor** — reinicia o processo, liberando a VRAM ocupada pelo Ollama e relendo o `.env`.
- **Desligar o servidor** — encerra o processo, liberando a VRAM do Ollama.

Ambas as ações passam pelos endpoints administrativos `/api/system/restart` e `/api/system/shutdown`, protegidos por padrão para acesso somente local (ver `configuration.md`, variáveis `ADMIN_TOKEN` e `ADMIN_ALLOW_REMOTE`).
