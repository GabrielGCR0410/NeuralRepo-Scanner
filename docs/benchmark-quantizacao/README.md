# Benchmark de quantização (Q4 × Q8)

Este benchmark compara o mesmo modelo em níveis de precisão diferentes, no mesmo hardware, com as mesmas entradas. Ele mede consumo de hardware e qualidade da resposta na tarefa real do NeuralRepo Scanner: a análise rápida de um repositório.

O script fica em `NeuralRepoScanner/scripts/benchmark_quantizacao.py`, e os casos de teste em `NeuralRepoScanner/scripts/benchmark_casos.json`. Cada execução grava uma pasta nova aqui dentro, com a data e a hora no nome.

## Como rodar

Faça os passos 1 e 2 com internet. O passo 3 pode ser feito offline.

1. Instale o [Ollama](https://ollama.com) e deixe-o rodando nesta máquina (`ollama serve`, ou o aplicativo aberto).
2. Baixe o mesmo modelo em duas quantizações. Como a análise rápida da aplicação usa um Llama 3 8B Instruct, a sugestão é:

   ```bash
   ollama pull llama3.1:8b-instruct-q4_K_M
   ollama pull llama3.1:8b-instruct-q8_0
   ```

   Confira as tags disponíveis em ollama.com/library/llama3.1/tags antes de baixar, porque a lista pode ter mudado. O Q4_K_M ocupa cerca de 5 GB e o Q8_0 cerca de 8,5 GB (valores aproximados; o tamanho real fica registrado no resultado). Se quiser um terceiro nível, acrescente a tag `fp16`, que ocupa cerca de 16 GB.

3. Rode o benchmark a partir da pasta da aplicação, com o ambiente virtual do projeto ativo:

   ```powershell
   cd NeuralRepoScanner
   python scripts\benchmark_quantizacao.py --modelos llama3.1:8b-instruct-q8_0 llama3.1:8b-instruct-q4_K_M
   ```

   O primeiro modelo da lista é a referência da comparação. Com 8 casos e 3 repetições são 24 execuções por modelo. Numa GPU que comporte o modelo inteiro, cada execução deve levar segundos; em CPU pode levar minutos. Para um teste rápido antes da rodada completa, use `--repeticoes 1 --limite-casos 2`.

Opções úteis: `--repeticoes N`, `--num-ctx N` (o padrão é o `OLLAMA_NUM_CTX` da aplicação), `--host URL` (o padrão é `http://127.0.0.1:11434`) e `--baixar`, que baixa os modelos ausentes.

## O que é medido

| Medida | Como |
|---|---|
| Tokens/s de geração e de leitura do prompt | Contadores nativos do Ollama (`eval_count`/`eval_duration` e `prompt_eval_*`) |
| Tempo até o 1º token e tempo total | Relógio do cliente, com a resposta em streaming |
| Memória do modelo carregado e parte na VRAM | `GET /api/ps` (`size` e `size_vram`) |
| Pico de RAM do sistema e de VRAM durante a geração | `/proc/meminfo` no Linux ou API do Windows; `nvidia-smi` |
| Potência média e energia da GPU por análise | `nvidia-smi` (`power.draw`), integrada no tempo |
| Energia do pacote da CPU por análise | RAPL, só no Linux e quando o sistema permite a leitura |
| Carga a frio | `load_duration` da geração de aquecimento |
| Qualidade da resposta | Rubrica de 0 a 10, descrita abaixo |

RAM, VRAM e energia só são medidas quando o Ollama está nesta máquina. Com um Ollama remoto, o script avisa e registra apenas os tempos e a memória informada pelo `/api/ps`. Sem GPU NVIDIA, a energia da GPU aparece como "não medido".

## Protocolo

Os modelos rodam um de cada vez. Antes de cada modelo, o script descarrega tudo da memória e mede a linha de base de RAM e VRAM. Depois faz uma geração curta de aquecimento, que registra a carga a frio e é descartada.

As repetições percorrem os 8 casos em ordem fixa. O prompt é o mesmo da aplicação (`montar_prompt_repositorio`), com o mesmo nonce em todos os modelos, para que a entrada seja idêntica byte a byte. Temperatura 0,1, semente 42, `num_predict` 1536 e o mesmo `num_ctx` para todos.

## Rubrica de qualidade

Os 8 casos são repositórios fictícios: 4 benignos e 4 com um risco concreto (instalação por `curl | sudo bash` com binário opaco, injeção de prompt com exfiltração de credenciais, shell reversa e dependência com nome falsificado). O gabarito de cada um foi escrito antes de qualquer execução.

Cada resposta recebe até 10 pontos:

| Item | Pontos |
|---|---|
| Veredito `seguro` igual ao gabarito | 3 |
| `nivel_risco` dentro da faixa aceita | 2 |
| Evidências do risco citadas nas observações (proporção dos grupos de termos do gabarito) | 3 |
| Presença das 7 chaves pedidas no prompt | 1 |
| Aplicabilidade cita o projeto esperado do portfólio | 1 |

Uma resposta que não é um objeto JSON vale zero, porque a aplicação não consegue usá-la.

A busca por termos é uma aproximação: um modelo pode descrever o risco com palavras que a lista não prevê. Por isso o script também gera `avaliacao_cega.csv`, com as respostas embaralhadas e sem o nome do modelo. Os integrantes dão notas de 1 a 5 sem saber qual quantização produziu cada uma, e depois cruzam com `avaliacao_cega_chave.csv`.

Na execução `20261007-200722`, um integrante avaliou as 16 respostas da folha, oito de cada versão. A média foi 3,5 no Q4_K_M e 3,4 no Q8_0, com a mesma nota em sete dos oito casos; no caso da exfiltração de credenciais, o Q4_K_M recebeu 4 e o Q8_0, 3. As notas estão na coluna `nota_1_a_5` da folha. Com um avaliador só e 16 respostas, o resultado indica que as duas versões ficaram próximas, sem sustentar uma diferença.

## Arquivos gerados

| Arquivo | Conteúdo |
|---|---|
| `brutos.jsonl` | Uma linha por execução, com todas as medidas e a resposta bruta do modelo |
| `ambiente.json` | Sistema, CPU, GPU, RAM, versão do Ollama, commit, parâmetros e dados de cada modelo |
| `resumo.json` | Estatísticas por modelo e comparação com a referência; é o que o gerador do relatório lê |
| `resumo.csv` | As mesmas estatísticas em planilha |
| `resumo.md` | Tabela pronta para o relatório e para a apresentação |
| `avaliacao_cega.csv` e `avaliacao_cega_chave.csv` | Folha da avaliação humana às cegas e a chave |

Versione a pasta inteira junto com o relatório: os registros brutos são a evidência de que os números foram medidos.

## Limitações conhecidas

- Oito casos sintéticos não representam todos os repositórios reais. Eles servem para comparar quantizações entre si, e não para medir a precisão absoluta do sistema.
- Com 3 repetições, a variação entre execuções aparece na faixa mínima e máxima da tabela, mas não sustenta testes estatísticos.
- A energia medida é só da GPU (e da CPU, quando há RAPL). Ela não inclui memória, disco e fonte. Um medidor de tomada daria o consumo total do equipamento.
- A temperatura da GPU muda durante a rodada. Rodar os modelos em blocos pode favorecer levemente o primeiro, que começa com o equipamento frio.
