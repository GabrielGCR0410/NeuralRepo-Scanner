# Roteiro da demonstração offline

A proposta 3 pede a execução da aplicação sem conexão com a internet, ao vivo ou em vídeo. O vídeo da demonstração está em [demo/demonstracao-neuralrepo-scanner.webm](demo/demonstracao-neuralrepo-scanner.webm). Este roteiro serve para repetir a demonstração ao vivo, dentro de uma apresentação de 15 minutos com defesa técnica: ele organiza a preparação e a sequência sugerida.

Os fluxos abaixo foram conferidos no código. A renderização da interface sem internet e o script de verificação foram testados com todo o tráfego externo bloqueado. As análises com um modelo real, porém, precisam ser ensaiadas na máquina da apresentação, porque o tempo de cada uma depende do hardware.

## Na véspera, com internet

1. Atualize o repositório e instale as dependências (README, seção Instalação).

Antes do passo 2: se a variável `OLLAMA_HOST` apontar para outra máquina, o comando `ollama` fala com ela, e não com o Ollama deste computador. Ajuste a variável em cada terminal usado para comandos `ollama` (`pull`, `list`, `ps`): no PowerShell, `$env:OLLAMA_HOST = '127.0.0.1:11434'`; no cmd, `set OLLAMA_HOST=127.0.0.1:11434`. A aplicação não lê essa variável. Abra o Ollama pelo aplicativo: um `ollama serve` num terminal sem esse ajuste usaria a variável como endereço de escuta. Na máquina da apresentação, a variável aponta para o host remoto do grupo, e os modelos já estão baixados: lá, o passo 2 pode ser pulado.

2. Baixe os modelos que serão usados:

   ```bash
   ollama pull llama3.1:8b-instruct-q4_K_M
   ollama pull llama3.1:8b-instruct-q8_0
   ollama pull llama3.2:latest
   ```

3. Confira no `NeuralRepoScanner/.env` três valores que o `.env.example` já traz: a cadeia da análise rápida com a quantização escolhida no benchmark (`MODELO_ANALISE=llama3.1:8b-instruct-q4_K_M,llama3.2:latest`), o portfólio de demonstração (`PROJECTS_PATH=Projetos_Demo`) e `STARTUP_SCAN_ENABLED=false`, para o servidor não processar Roadmaps e Radars ao subir.
4. Suba o servidor (`iniciar_servidor.bat`): a aba Conexões só existe com ele no ar. Nessa primeira abertura, carregue a interface com Ctrl+F5 (a recarga completa): a página sai com `Cache-Control: no-cache`, que faz o navegador conferir com o servidor antes de reusá-la, mas uma cópia guardada antes dessa mudança ainda pode aparecer uma vez, com a interface antiga. Na aba Conexões, em "Onde a inferência roda", escolha "Host local (padrão)" e deixe desmarcada a caixa "Permitir provedores de nuvem": a inferência fica só neste computador. A escolha vale por cima do `.env` e pode ser desfeita depois, no botão "Usar" do dispositivo remoto. Em seguida, na pasta `NeuralRepoScanner`, rode `python scripts/verificar_modo_local.py --analisar` até sair "Tudo confere." e "Conexões externas tentadas: 0". Depois, pare o servidor com Ctrl+C: no dia, ele sobe de novo com o banco da demo.
5. Não rode o benchmark de novo dentro de `docs/`: o relatório usa a execução `20261007-200722`, e o gerador do PDF pega a mais recente. Para um teste, use `--saida` com uma pasta fora do repositório. Se outra execução for versionada, gere o PDF com `--resultados docs/benchmark-quantizacao/20261007-200722`.
6. Nas configurações do aplicativo do Ollama:
   - Ponha a janela de contexto em 32k, o mesmo valor do `OLLAMA_NUM_CTX` da aplicação (32.768 tokens). Assim, uma geração feita fora da aplicação usa o modelo já carregado.
   - Desligue a atualização automática, se a opção existir. Se não existir, feche e reabra o aplicativo uma vez, para instalar o que estiver pendente antes do ensaio.
   - Anote a versão (`ollama -v`). A Tabela 1 foi medida no Ollama 0.40.0; se a versão for outra, mencione isso na fala.

   No dia, não conecte o notebook à internet antes da apresentação: com internet, o aplicativo baixa uma versão nova e a instala na abertura seguinte.

7. Faça dois ensaios cronometrados, um para cada versão da sequência (abaixo), como no dia: rede desligada, notebook na tomada e os passos de "Antes de entrar na sala". Anote os números do painel.
8. Opcional: grave um vídeo curto do roteiro abaixo, com a rede desligada, para ter um plano B se algo falhar ao vivo.

## Antes de entrar na sala

1. Ao chegar, desligue o Wi-Fi e desconecte o cabo de rede. Deixe a tela de rede do sistema aberta para mostrar à banca.
2. Antes da verificação, prepare a máquina: notebook na tomada, modo de energia de melhor desempenho e projetor conectado. Feche jogos, lançadores e abas de navegador que não serão usados. Parte do modelo roda na CPU: com o processador ocupado, a geração pode ficar bem mais lenta que os cerca de 20 tokens/s do benchmark.
3. Abra o Ollama pelo aplicativo. Antes de usar o comando `ollama` num terminal (`ollama ps`, por exemplo), ajuste o `OLLAMA_HOST`, como na véspera.
4. Rode a verificação e deixe o terminal visível:

   ```bash
   cd NeuralRepoScanner
   python scripts/verificar_modo_local.py --analisar
   ```

   O esperado é "Tudo confere." e "Conexões externas tentadas: 0". Se aparecer FALHA em "OLLAMA_REMOTO_URL nesta máquina", o host remoto ainda está em uso: suba o servidor (passo 5), escolha "Host local (padrão)" em "Onde a inferência roda", na aba Conexões, e rode a verificação de novo. O host local é sempre este computador: se o `OLLAMA_LOCAL_URL` do `.env` apontar para outra máquina, a aplicação ignora o valor e usa `http://127.0.0.1:11434`, e a verificação mostra uma linha `[AVISO]` com essa informação, sem contar como FALHA. Para tirar o aviso, corrija ou apague a linha do `.env`. Outra linha `[AVISO]` aparece quando o host remoto escolhido é o mesmo endereço do host local: ele sai de uso, e a análise roda só neste computador. Se a FALHA for em "Modelo que respondeu é o configurado", o primeiro modelo de `MODELO_ANALISE` não está no Ollama deste computador: com o `OLLAMA_HOST` ajustado, rode `ollama pull llama3.1:8b-instruct-q4_K_M` e repita a verificação. A primeira análise também aquece o modelo, o que evita a espera da carga a frio durante a apresentação.

5. Num segundo terminal do PowerShell, na raiz do repositório, suba o servidor com um banco só da demo, para o Histórico não mostrar o uso pessoal da máquina:

   ```powershell
   cd NeuralRepoScanner
   $env:NEURALREPO_DB_PATH = 'repos_demo.db'
   .\iniciar_servidor.bat
   ```

   No bash, o equivalente é `NEURALREPO_DB_PATH=repos_demo.db ./iniciar_servidor.sh`. O banco fica em `NeuralRepoScanner/repos_demo.db`, que o Git ignora. Se o `.env` definir `NEURALREPO_DB_PATH`, ele vence o terminal; o desta máquina não define. O `.bat` abre `http://127.0.0.1:9000` no navegador antes de o servidor subir: aperte F5 e confira que o contador do Histórico mostra 0.

## O que não usar na apresentação

- O chat do aplicativo do Ollama e o `ollama run`. Se a janela do aplicativo não estiver em 32k, eles recarregam o modelo, e a análise seguinte espera a recarga. Para mostrar o modelo carregado, use o painel ou `ollama ps`.
- Processar Roadmaps e o processamento de Radars (`POST /api/process_radars`). Sem o GitHub e o Hugging Face, a resposta a cada pedido em aberto traz só o que houver no banco local; com o banco da demo, "Nenhuma sugestão encontrada". Essa resposta é gravada nos arquivos versionados do `Projetos_Demo`, e o pedido passa a ser dado como respondido. Se isso acontecer num ensaio, restaure os arquivos com `git restore Projetos_Demo`, na raiz do repositório.
- As buscas Proativa e Direcionada: não gravam nada, mas offline voltam sem resultado.
- A análise por URL: sem internet, ela não baixa os metadados do repositório.

## Sequência sugerida (15 minutos)

| Tempo | Se a arguição contar | Conteúdo | Onde | Quem fala |
|---|---|---|---|---|
| 0:00 a 1:30 | 0:00 a 1:15 | Problema e tecnologia: triagem de repositórios com LLM local, privacidade, por que GGUF quantizado no Ollama | Slides | |
| 1:30 a 3:30 | 1:15 a 3:00 | Arquitetura: fluxo da análise rápida, fusão fail-closed com as regras, modo somente local | Figura 1 do relatório (PDF) | |
| 3:30 a 4:30 | 3:00 a 4:00 | Prova de que está offline: rede desligada, `http://127.0.0.1:9000/api/llm/providers` no navegador e saída do script de verificação com zero conexões externas | Navegador e terminal | |
| 4:30 a 8:00 | 4:00 a 7:30 | Demo ao vivo: na aba Skills, clique em "Escanear Skills" (portfólio de demonstração, `Projetos_Demo/Assistente_Estudos_IA/skills`) e volte para a aba Nova Análise, onde fica o painel de custo computacional: RAM, VRAM, tokens/s e impacto. O painel só atualiza com essa aba aberta | Interface | |
| 8:00 a 11:00 | 7:30 a 9:30 | Benchmark Q4 × Q8: tabela de resultados, o que muda em memória, velocidade, energia e qualidade, e qual quantização o grupo escolheu | Tabela 1 do relatório ou `resumo.md` do benchmark | |
| 11:00 a 13:00 | 9:30 a 11:30, com a conclusão | Trade-offs e riscos: hardware como gargalo, limites da rubrica, injeção de prompt, LGPD | Slides | |
| 13:00 a 14:00 | no bloco acima | Conclusão e prontidão para o mercado | Slides | |
| 14:00 a 15:00 | 11:30 a 15:00 | Folga; na versão comprimida, arguição | | |

A segunda coluna vale se a arguição contar nos 15 minutos: problema e arquitetura perdem 15 s cada, o benchmark cai para 2 minutos, e trade-offs e conclusão ficam juntos em 2 minutos. Assim, o conteúdo termina às 11:30. Confirmem o formato com o professor. Na coluna "Quem fala", dividam os blocos entre os cinco integrantes: cada um responde às perguntas do tema do seu bloco, e todos devem saber conduzir o scan, caso precisem assumir.

- **Prova offline:** o `/api/llm/providers` mostra `"local_only": true` e só provedores locais em `allowed_providers`: a nuvem está bloqueada. Quem confere o host do Ollama é o script. Não procurem a linha "Inferência: somente local" no terminal do servidor: o log de acesso a tira da tela em poucos minutos.
- **Demo ao vivo:** o scan das duas Skills leva cerca de um minuto nesta classe de hardware.
- **Engenharia Reversa:** a completa não cabe na apresentação, porque a própria interface estima de 15 a 30 minutos em hardware local. Para mostrá-la, gerem o resultado na véspera já com "Host local (padrão)" escolhido na aba Conexões, anotem o modelo que o gerou (aparece no indicador do modelo em uso) e abram-no pronto. Gerado com o banco pessoal, o resultado não aparece no Histórico da demo: abram os artefatos em `_reversa_sdd/<nome do repositório>/`, na raiz do repositório.

## Perguntas prováveis na arguição

O critério de apresentação avalia o domínio técnico de todos os integrantes. Vale cada um saber responder a estas:

### Tecnologia e arquitetura

- Por que Ollama com GGUF e não WebGPU no navegador? O enunciado aceita os dois caminhos. A aplicação já é um servidor local em Python, onde rodam os agentes que analisam repositórios inteiros. E o 8B não coube só na VRAM de 8 GB: o Ollama, que usa o llama.cpp, divide as camadas entre a GPU e a RAM (seção 3 do relatório).
- Vocês usaram MCP? Não. Os agentes são internos ao servidor: a Engenharia Reversa tem 19 unidades, das quais 13 usam LLM, 2 são híbridas e 4 são determinísticas (relatório, seção 2.4).
- O que impede uso em produção? Um usuário por instância, tarefas em threads sem isolamento de processo, ausência de integração contínua e dependência de hardware com GPU para tempos interativos.

### Quantização e hardware

- O que a quantização muda? Os pesos passam a ser guardados com menos bits. Contando as escalas de cada bloco, o Q4_K_M fica em torno de 4,5 a 5 bits por peso e o Q8_0 em torno de 8,5. No benchmark, os arquivos têm 4,6 GB e 8,0 GB em disco (GB binário, como no relatório: 4,92 e 8,54 bilhões de bytes, ambiente.json) para 8,0 bilhões de parâmetros. Menos bits reduzem a memória e costumam acelerar a geração, com algum custo de precisão. O benchmark mede esse custo na tarefa real da aplicação.
- O modelo coube na GPU? Não. Com a janela de 32.768 tokens, ficaram na VRAM de 8 GB 66% do Q4_K_M e 48% do Q8_0; o resto roda na CPU. Por isso a velocidade também depende do processador.
- Por que 32.768 tokens, se o prompt da análise rápida tem cerca de 800? A janela é uma só (`OLLAMA_NUM_CTX`) e foi dimensionada para a Engenharia Reversa, cujo maior prompt tem cerca de 19 mil tokens. Trocar a janela a cada tarefa faz o Ollama recarregar o modelo: medimos 18 s quando o aquecimento usava outra janela. O preço é o cache KV: carregado, o Q4_K_M ocupa 8,87 GB, cerca de 4,3 GB além do arquivo, e um terço dele fica fora da GPU. Com uma janela menor, o Q4_K_M provavelmente caberia na GPU de 8 GB, mas isso não foi medido.
- Por que a VRAM ficou igual nas duas versões? O Ollama ocupa a VRAM livre com o máximo de camadas que cabem: acima da base, ficaram 5,92 GB no Q4_K_M e 5,98 GB no Q8_0. A diferença aparece na parte do modelo na GPU (66% contra 48%) e na RAM acima da base (4,38 contra 6,87 GB).
- Quanto o Q4_K_M ganhou? Nesta máquina, 20,5 contra 8,8 tokens/s e 14,5 s contra 34,0 s por análise. O ganho mistura a quantização com a parte maior do modelo na GPU e não vale para outro hardware.

### Qualidade e energia

- E a qualidade? O veredito foi o mesmo nas 48 execuções. O nível de risco saiu correto em 75% das execuções do Q4_K_M e em 87,5% das do Q8_0: a diferença é um caso, a exfiltração de credenciais, em que o Q4_K_M deu Médio em vez de Alto. São só oito casos.
- Qual a fraqueza da medida de qualidade? A rubrica procura termos esperados nas respostas, o que é uma aproximação. Por isso o benchmark gera uma folha de avaliação humana às cegas. Ela ainda não foi preenchida e fica como próximo passo.
- Como a energia foi medida? Pela potência da GPU lida no `nvidia-smi` durante cada análise, integrada no tempo. Não inclui CPU, memória e fonte; um medidor de tomada daria o consumo total.
- Por que o Q4_K_M puxa mais potência e gasta menos energia? A GPU trabalha mais, por menos tempo: a potência média é de 22,6 W contra 17,0 W, mas a análise termina em 14,5 s em vez de 34,0 s. A energia por análise fica em 0,111 contra 0,164 Wh, 32% a menos. São medianas de execuções diferentes, por isso potência vezes tempo não dá exatamente a energia; em cada execução, dá.

### Privacidade

- Como vocês sabem que nada vai para a nuvem? Com `LLM_LOCAL_ONLY=true`, a cadeia fica limitada ao Ollama e ao LM Studio; chave de nuvem salva, PIN ou provedor escolhido na hora da análise não mudam isso. A nuvem só entra se alguém marcar "Permitir provedores de nuvem" na aba Conexões, que pede confirmação, ou definir `LLM_LOCAL_ONLY=false`. Na demo, a caixa fica desmarcada, e o script de verificação confere isso no item "Nenhum provedor de nuvem permitido". O script também bloqueia e registra qualquer conexão externa do processo. E a demo roda com a rede desligada.
- Um Ollama em outra máquina é 100% local? Não é nuvem de terceiros: é uma máquina do grupo numa rede privada. Mas também não é inferência no dispositivo. Por isso o repositório vem sem host remoto, a aba Conexões só aceita este computador como host local, o script de verificação acusa esse caso, o benchmark rodou só no notebook e a demo também roda só nele.

## Se algo falhar ao vivo

- Página não abriu: o `iniciar_servidor.bat` abre o navegador antes de o servidor subir. Aperte F5. Se a aba Conexões aparecer sem "Onde a inferência roda", é uma cópia antiga da página: aperte Ctrl+F5.
- Erro 401 no scan: o `.env` tem `ADMIN_TOKEN`. Para evitar, salve o token no navegador usado no ensaio e na demo (no console, `neuralRepoSetAdminToken('<token>')`) ou deixe a variável vazia na demo.
- Modelo demorando muito: num notebook com 8 GB de VRAM, cerca de um terço do Q4_K_M já roda fora da GPU. Confira no painel a CPU do sistema e feche o que estiver ocupando o processador. Depois, espere o scan terminar e explique o painel: trocar de modelo exige editar o `.env` e reiniciar o servidor, o que não se faz com o projetor ligado.
- Erro de conexão com o Ollama: confira se o aplicativo está aberto e se o host local em uso é `http://127.0.0.1:11434` (o painel "Host local" da aba Conexões mostra o endereço em uso).
- Não use o botão de reiniciar do cabeçalho (as setas circulares, no canto superior direito): ele descarrega o modelo, e a análise seguinte paga a carga de novo (cerca de 6 s no benchmark).
- Qualquer outra falha: pare o servidor com Ctrl+C e rode `.\iniciar_servidor.bat` de novo no mesmo terminal, que mantém o banco da demo. Depois, repita o scan; se houver vídeo gravado, passe para ele.
