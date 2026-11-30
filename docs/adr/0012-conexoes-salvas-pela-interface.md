# 0012 — Hosts e chaves cadastrados pela interface, fora do código

* Status: Aceita (complementa a [ADR 0011](0011-modo-somente-local-por-padrao.md)); atualizada em 28/11/2026 ([host remoto pela Tailscale](#atualização-28112026-host-remoto-pela-tailscale))
* Data: 2026-10-06

## Contexto

O sistema nasceu na máquina do autor e carregava, no código e na documentação, dados que só faziam sentido ali: o endereço de um host Ollama numa tailnet (a rede privada da Tailscale, uma VPN que liga os dispositivos de uma conta), rótulos fixos com o nome das máquinas dele e a expectativa de que a chave do OpenRouter estivesse no `.env`. Quem clonava o repositório herdava esses nomes e precisava editar arquivos para apontar para as próprias máquinas.

O grupo também usa mais de um host remoto e mais de uma chave ao longo do semestre. Trocar de um para outro exigia editar o `.env` e reiniciar o servidor, e não havia registro dos endereços e chaves já usados.

## Decisão

Criar a aba Conexões, que mantém duas listas: hosts Ollama remotos e chaves do OpenRouter. Cada item tem um nome, e o usuário escolhe qual usar, edita, apaga ou acrescenta. A mesma aba define o host local e a permissão de nuvem.

Os dados ficam em `configuracao_local.json`, na pasta da aplicação. O arquivo está no `.gitignore` e no `.dockerignore`, é gravado de forma atômica e recebe permissão 600 quando o sistema operacional permite. O caminho pode ser trocado por `NEURALREPO_CONFIG_LOCAL_PATH`.

A precedência do valor em uso é: o item escolhido na interface; se nenhum foi escolhido, o `.env`; senão, o padrão do código (sem host remoto, host local em `127.0.0.1:11434`, sem chave). "Não usar" é uma escolha explícita e vale mesmo quando o `.env` tem um valor.

Um arquivo que existe e não pode ser lido (JSON quebrado, sem permissão) não é tratado como vazio. No boot, ou assim que a aba o lê com o servidor rodando, o processo passa a funcionar sem host remoto, sem chave e sem nuvem, a aba mostra o motivo e as alterações são recusadas até o arquivo ser corrigido e o servidor reiniciado. O reinício é exigido de propósito: gravar por cima de um arquivo recém-corrigido religaria a nuvem e a chave salvas sem nova confirmação. Tratá-lo como vazio faria o sistema voltar ao `.env` sem aviso e a próxima gravação apagaria tudo o que estava salvo.

A troca vale sem reiniciar. O serviço reatribui as constantes nos módulos que as copiaram no import, refaz o registro de provedores, limpa os caches de modelos, saúde e hosts sem resposta, zera o circuit breaker do OpenRouter quando a chave muda e revalida os modelos em segundo plano.

Quando o usuário não dá nome a um host, o sistema usa o nome da máquina na rede, o nome deste computador para endereços locais ou um rótulo genérico. O nome da máquina vem do DNS reverso: o DNS é o serviço que traduz nomes em IPs, e a consulta reversa parte do IP para achar o nome (na Tailscale, ela devolve o nome do dispositivo). Uma chave sem nome vira "OpenRouter (…abcd)".

Todas as rotas `/api/conexoes` exigem `require_admin`, porque decidem para onde vai o código analisado. A chave entra por POST ou PUT e nunca volta: as respostas e a tela mostram só a máscara.

## Consequências

* O repositório deixa de depender da rede do autor. As variáveis dos hosts levam o nome do papel, e não o de uma máquina: `OLLAMA_REMOTO_URL` e `OLLAMA_LOCAL_URL`.
* A chave do OpenRouter continua em texto puro no disco, como já ficava no `.env`. A permissão 600 limita a leitura ao dono do arquivo, mas não protege contra alguém com acesso à conta do usuário. Cifrar o arquivo exigiria guardar outra chave em algum lugar, e o cofre do sistema operacional não existe de forma uniforme em Windows, Linux e Docker; a decisão foi não fazer isso agora.
* A configuração passa a ter duas fontes, o arquivo e o `.env`. A aba mostra a origem de cada valor (interface, `.env` ou padrão do código) para evitar confusão.
* A reaplicação em tempo de execução troca o atributo de mesmo nome em todo módulo `backend.*` que ainda tenha o valor antigo, então um módulo novo que faça `from backend.config import OLLAMA_LOCAL_URL` é atualizado sozinho. Fica de fora o valor guardado com outro nome ou dentro de uma estrutura montada no import (uma lista ou tupla de hosts, por exemplo); esses módulos precisam ler de `config` na hora do uso ou ser tratados no serviço.
* O DNS reverso pode demorar quando o host não responde. A consulta tem timeout curto e o resultado fica em cache, e os testes bloqueiam a consulta para endereços que não são locais.

## Atualização (28/11/2026): host remoto pela Tailscale

### Decisão

O painel de hosts remotos virou "Onde a inferência roda", com duas opções: "Host local (padrão)" e "Host remoto pela Tailscale". A segunda abre uma janela com o ID deste dispositivo na Tailscale e a lista de dispositivos remotos, cada um com nome opcional, ID e porta. O ID é o IP que a Tailscale mostra ou o nome completo do dispositivo no MagicDNS (o serviço de nomes da Tailscale), terminado em `.ts.net`. A janela grava tudo de uma vez, em `PUT /api/conexoes/tailscale`, e só quando o usuário salva. O formulário de host por URL e o botão "Não usar host remoto" saíram da interface; escolher "Host local (padrão)" faz o papel do botão.

Na janela, um IP só é aceito nas faixas da Tailscale (`100.64.0.0/10` e `fd7a:115c:a1e0::/48`), e um nome só se for o completo: terminado em `.ts.net` e com pelo menos quatro rótulos (as partes separadas por ponto), como `mini-pc.tail1234.ts.net`. O nome curto (`mini-pc`) é recusado. Ao salvar, cada nome novo ou alterado, e o do dispositivo em uso, é resolvido no DNS, e o que aponta para fora das faixas é recusado. O dispositivo remoto não pode ser este dispositivo, em qualquer porta, nem o host local ou outro da lista na mesma porta (outra porta é outro Ollama); a comparação vale para o mesmo nome e para o mesmo IP, mas não compara um nome com um IP. O dispositivo em uso segue essas regras por qualquer caminho: a janela, o "Usar" do painel (que também recusa o ID de "Este dispositivo") e a troca do host local, inclusive o "Restaurar padrão" e o campo de endereço vazio. Apagar o dispositivo em uso deixa a análise no host local, e não no host remoto do `.env`. O host local digitado na aba passa a aceitar só este computador: um IP de loopback, o do próprio computador (`127.0.0.0/8` e `::1`), `localhost` e `host.docker.internal`, o endereço pelo qual o contêiner chega ao computador. Para usar o Ollama de outro dispositivo, o caminho é a Tailscale. Continua havendo um dispositivo remoto em uso por vez, com o host local de reserva: o plano de tentativas não mudou. A lista guarda até 50 dispositivos, e trocar de um para outro é um clique. O host local é o padrão. O modo somente local continua sem bloquear o host remoto, que é um dispositivo do próprio usuário, e `scripts/verificar_modo_local.py` continua marcando FALHA quando a inferência sai deste computador.

### Motivo

A proposta da atividade (a N2 de Tecnologias Emergentes) exige inferência local. Com o host local como padrão, a análise roda neste computador sem nenhuma configuração, e o host remoto vira uma escolha explícita de quem quer usar outro dispositivo seu. Assim, a função continua e o padrão atende o que a atividade pede. Restringir à Tailscale o host remoto que a interface põe em uso faz o código, quando sai deste computador, ir criptografado e só para um dispositivo da rede privada do usuário (a tailnet). Identificar o dispositivo pelo ID que a Tailscale mostra também poupa o usuário de montar uma URL à mão.

O nome curto ficou de fora porque o sistema operacional o resolve de novo a cada análise. Com a Tailscale desligada, o Windows pode achá-lo pela rede de casa, por LLMNR e NetBIOS (protocolos que perguntam o nome aos aparelhos da rede local) ou pelo DNS do roteador, e o código iria por ela sem criptografia. O host local ficou restrito a este computador para que "Host local (padrão)" seja, de fato, inferência no dispositivo: o painel do host local aceitava o endereço de outra máquina, que passava a receber o código sem as regras da Tailscale. A regra vale por qualquer caminho: o `OLLAMA_LOCAL_URL` do `.env` e um endereço já salvo no arquivo, quando apontam para outra máquina, são ignorados. Nesse caso, a aplicação sobe com `http://127.0.0.1:11434` e avisa, em vez de recusar a subida: o padrão já é o que a atividade pede, e o aviso diz o que fazer para usar outra máquina.

### Alternativas descartadas

* **Listar os dispositivos pela API da Tailscale.** Exigiria uma chave de API e consultas à nuvem da Tailscale: mais um segredo para guardar e mais uma dependência de internet, numa aplicação que precisa funcionar offline. O usuário copia o ID do aplicativo da Tailscale ou de `tailscale status`.
* **Vários dispositivos remotos em sequência.** Tentar um remoto depois do outro mexeria no núcleo do plano de tentativas (`build_ollama_attempt_plan`), que já trata host travado e timeout. Um remoto por vez, com o host local de reserva, mantém o plano como está.
* **Aceitar IP da rede local.** Com um IP como `192.168.x.y`, o código analisado passaria sem criptografia pela rede de casa, onde um aparelho conectado a ela poderia interceptá-lo.
* **Aceitar o nome curto e conferi-lo a cada análise.** Seria preciso resolver o nome e conferir os IPs antes de cada chamada ao Ollama, dentro do plano de tentativas (`build_ollama_attempt_plan`). Recusar o nome curto resolve o caso sem mexer no plano.
* **Aceitar outra máquina no host local.** Com "Host local (padrão)" escolhido, o código sairia deste computador sem as regras da Tailscale e sem aviso na aba. Conferir só o endereço digitado na aba deixaria o mesmo buraco aberto pelo `.env`.

### Consequências

* O dispositivo remoto precisa da Tailscale ligada e de um Ollama que aceite conexões por ela (`OLLAMA_HOST`). Como o Ollama não tem autenticação, as regras de acesso da Tailscale (ACLs) passam a decidir quem mais da tailnet consegue usá-lo. Com `OLLAMA_HOST=0.0.0.0`, o firewall (o filtro de conexões) do dispositivo remoto decide também se a rede de casa dele o alcança; com o IP da Tailscale em `OLLAMA_HOST`, ela não o alcança.
* Um host remoto pelo IP da rede local, ou pelo nome curto, não pode mais ser cadastrado pela interface. Um host assim, salvo antes, continua na lista, mas a interface não o põe em uso; se já estava em uso, continua até o usuário escolher outro dispositivo ou "Host local (padrão)", porque nada é migrado. Nas comparações, o nome curto de um item antigo vale o nome completo. As rotas por URL (`POST` e `PUT /api/conexoes/hosts`) continuam na API, sem as regras da Tailscale, mas a interface não as usa.
* Ficam fora da conferência do host remoto o `OLLAMA_REMOTO_URL` do `.env` e essas rotas. O host local é sempre este computador, por qualquer caminho: um `OLLAMA_LOCAL_URL` do `.env`, ou um host local salvo antes, que não seja deste computador é ignorado, e a aplicação usa o próximo da ordem (o salvo, o do `.env`, `http://127.0.0.1:11434`), com aviso no terminal ao iniciar e na aba. O valor do `.env` e o do arquivo passam pela mesma validação do endereço digitado na aba (`configuracao_local.url_do_host_local`), e o endereço em uso é montado com as partes conferidas, para o cliente HTTP ler o mesmo host que a regra leu. O nome salvo junto com um endereço ignorado também é ignorado. A regra fica num lugar só (`configuracao_local.host_local_em_uso`), que o boot e a aba usam. Quando o host local muda por ela, o host remoto escolhido pode ficar no mesmo endereço: nesse caso ele sai de uso, também com aviso (`configuracao_local.host_remoto_em_uso`), e a análise roda só no host local. A consulta de DNS só acontece ao salvar e no "Usar": na análise, o nome é resolvido de novo, e um nome completo que não resolve ao salvar (com a Tailscale desligada, por exemplo) é aceito. O IP `100.x.y.z` não depende do DNS.
* A janela manda os ids que carregou ao abrir (`carregados`), e só eles podem ser apagados: um dispositivo salvo em outra aba, com a janela aberta, continua salvo.
* Os nomes antigos das variáveis, com o nome das máquinas do autor, não são mais lidos: valem só `OLLAMA_REMOTO_URL` e `OLLAMA_LOCAL_URL`. A mudança é incompatível para quem tinha os nomes antigos no `.env`.
