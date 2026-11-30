# Política de segurança

## Versões suportadas

| Versão | Suporte |
|---|---|
| 1.0.x | ✔ |

## Como relatar uma vulnerabilidade

**Não abra uma issue pública.** Entre em contato de forma privada com o mantenedor, [@GabrielGCR0410](https://github.com/GabrielGCR0410), pelo GitHub. Inclua:

- a descrição da vulnerabilidade e o impacto esperado;
- os passos para reproduzir: versão, configuração relevante do `.env` (sem chaves) e requisição ou arquivo de exemplo;
- uma sugestão de correção, se houver.

Você recebe uma confirmação de recebimento em até 7 dias. Depois da correção, a mudança é registrada no [CHANGELOG.md](CHANGELOG.md), na seção "Segurança".

## Modelo de uso e proteções

O NeuralRepo Scanner foi projetado para uso **local e de um único usuário**:

- **Rede:** o servidor escuta em `127.0.0.1`. Com o modo somente local (`LLM_LOCAL_ONLY=true`) e o host local em uso, os dois padrões, nenhum código analisado sai da máquina, porque o LLM roda no Ollama deste computador: o host local é sempre este computador. A aba Conexões recusa outro endereço, e um `OLLAMA_LOCAL_URL` do `.env` que aponte para outra máquina é ignorado, com aviso no terminal e na aba. Com o host remoto em uso, o código analisado vai para esse dispositivo. Pela aba Conexões, ele só entra em uso com um ID da Tailscale, uma VPN (rede privada virtual) que liga os seus dispositivos e criptografa o tráfego entre eles: o IP `100.x.y.z` ou o nome completo, terminado em `.ts.net`. O nome curto é recusado, porque com a Tailscale desligada ele pode ser achado na rede de casa. O `OLLAMA_REMOTO_URL` do `.env` não é conferido assim: com ele em uso, o código sai deste computador e, se o endereço não for da Tailscale, vai sem essa criptografia. O Ollama não tem autenticação: restrinja quem alcança a porta dele com as regras de acesso da Tailscale (as ACLs) e com o firewall (o filtro de conexões) do dispositivo remoto, como mostra o [README](README.md#preparar-o-host-remoto).
- **Rotas administrativas:**
  - aceitam apenas acesso por loopback, a menos que `ADMIN_ALLOW_REMOTE=true`;
  - recusam requisições de outra origem (proteção CSRF);
  - exigem `X-Admin-Token` quando `ADMIN_TOKEN` está definido.
- **URLs de clone:** passam por uma guarda contra SSRF, que bloqueia loopback, redes privadas e IPs resolvidos proibidos.
- **Arquivos compactados:** são extraídos com contenção de caminho e poda de links e junctions.
- **Skills analisadas:** passam por regras de segurança antes de qualquer uso.
- **Segredos:** o `.env` nunca é versionado, e o hook de pre-commit bloqueia padrões de chaves.

A análise detalhada de ativos, fronteiras de confiança, ameaças e mitigações está em [docs/threat-model.md](docs/threat-model.md).

Expor o servidor fora da máquina local **não é recomendado**. Se for necessário, use um proxy reverso autenticado, defina `ADMIN_ALLOW_REMOTE=true` e um `ADMIN_TOKEN` forte.
