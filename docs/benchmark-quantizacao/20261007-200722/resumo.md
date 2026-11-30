| Métrica | Q8_0 | Q4_K_M |
|---|---|---|
| Modelo | llama3.1:8b-instruct-q8_0 | llama3.1:8b-instruct-q4_K_M |
| Parâmetros | 8.0B | 8.0B |
| Tamanho em disco (GB) | 7.95 | 4.58 |
| Memória do modelo carregado (GB) | 12.24 | 8.87 |
| Parte na VRAM (%) | 48.0 | 65.6 |
| Carga a frio (s) | 9.20 | 6.18 |
| Tokens/s (geração), mediana (mín. a máx.) | 8.82 (8.65 a 9.48) | 20.52 (19.73 a 22.38) |
| Tokens/s (leitura do prompt), mediana (mín. a máx.) | 6786.67 (795.37 a 7641.84) | 13395.88 (1353.02 a 16284.67) |
| Tempo até o 1º token (s), mediana (mín. a máx.) | 0.24 (0.21 a 1.07) | 0.18 (0.14 a 0.64) |
| Tempo total por análise (s), mediana (mín. a máx.) | 34.01 (23.52 a 40.18) | 14.48 (11.02 a 23.19) |
| RAM do sistema acima da base (GB), mediana (mín. a máx.) | 6.87 (6.41 a 7.11) | 4.38 (3.55 a 4.53) |
| VRAM acima da base (GB), mediana (mín. a máx.) | 5.98 (5.98 a 5.98) | 5.92 (5.92 a 5.92) |
| Potência média da GPU (W), mediana (mín. a máx.) | 17.00 (16.70 a 19.60) | 22.60 (20.70 a 32.60) |
| Energia da GPU por análise (Wh), mediana (mín. a máx.) | 0.1638 (0.1271 a 0.1891) | 0.1113 (0.0712 a 0.1643) |
| Energia da CPU por análise (Wh), mediana (mín. a máx.) | não medido | não medido |
| Nota de qualidade (0 a 10), mediana (mín. a máx.) | 10.00 (6.50 a 10.00) | 10.00 (6.50 a 10.00) |
| JSON válido (%) | 100.0 | 100.0 |
| Veredito correto (%) | 100.0 | 100.0 |
| Nível de risco correto (%) | 87.5 | 75.0 |
| Evidências citadas (%) | 75.0 | 79.2 |
| Execuções (falhas) | 24 (0) | 24 (0) |

Ollama 0.40.0 em http://127.0.0.1:11434 (local); Windows-11-10.0.26200-SP0; CPU Intel64 Family 6 Model 183 Stepping 1, GenuineIntel; RAM 31.73 GB; GPU NVIDIA GeForce RTX 4060 Laptop GPU.
3 repetição(ões) por caso; temperatura 0.1; semente 42; num_ctx 32768; num_predict 1536. Data: 2026-10-07T20:07:22-03:00.
Q4_K_M em relação a Q8_0: memória do modelo -27.6%; tokens/s de geração +132.8%; tokens/s de leitura do prompt +97.4%; tempo até o 1º token -24.2%; tempo total -57.4%; RAM acima da base -2.48 GB; VRAM acima da base -0.06 GB; potência da GPU +32.9%; energia da GPU -32.0%; nota de qualidade +0.0%; concordância do veredito 100.0%.
