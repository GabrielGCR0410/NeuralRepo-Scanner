# Análise e escolha do grupo (seção 3.3 do relatório)
#
# Escreva aqui, DEPOIS de rodar o benchmark e ler o resumo.md, 2 ou 3
# parágrafos curtos (3 a 4 linhas cada). Mais que isso estoura as 5 páginas,
# e o gerador recusa o PDF (sai com erro e mantém o anterior). Linhas que
# começam com # são ignoradas; parágrafos são separados por uma linha em
# branco. Enquanto não houver texto, o gerador só produz o PDF com --rascunho.
#
# Perguntas que a seção deve responder, com base nos números medidos:
#   1. A perda de qualidade do Q4 em relação ao Q8 foi relevante para a
#      tarefa? Em quais casos o veredito ou as evidências mudaram?
#   2. O ganho de memória e de velocidade fez diferença neste hardware?
#      O modelo coube inteiro na VRAM nas duas versões?
#   3. Qual quantização o grupo adotou em MODELO_ANALISE e por quê?
#   4. O que a avaliação humana às cegas (avaliacao_cega.csv) mostrou?
#
# Não escreva números que não estejam no resumo.json da execução usada.

A mediana da nota esconde a diferença: a média foi 8,9 no Q4_K_M e 9,0 no Q8_0, e o nível de risco
saiu correto em 75%, contra 87,5%. Na exfiltração de credenciais, o Q4_K_M deu Médio em vez de Alto;
na instalação por curl, as duas deram Médio, e ele só pontuou mais por citar "sudo". Nenhuma viu a
dependência falsificada nem citou a injeção de prompt, mas nenhuma a seguiu.

Nenhuma versão coube inteira nos 8 GB de VRAM com a janela de 32.768 tokens: ficaram na GPU 66% do
Q4_K_M e 48% do Q8_0. O ganho de velocidade mistura quantização e parte do modelo na GPU e só vale
para esta máquina. A energia da GPU por análise caiu 32%; a da CPU não foi medida.

O grupo escolheu o Q4_K_M para a análise rápida (MODELO_ANALISE): o tempo mediano cai a menos da
metade, com o mesmo veredito. O custo é o nível de risco: as regras determinísticas, fora do
benchmark, corrigem o caso do curl, mas não o da exfiltração. São só oito casos, repetidos com a
mesma semente. Na avaliação às cegas, um integrante deu notas de 1 a 5 a 16 respostas, oito de cada
versão: a média foi 3,5 no Q4_K_M e 3,4 no Q8_0, com a mesma nota em sete dos oito casos.
