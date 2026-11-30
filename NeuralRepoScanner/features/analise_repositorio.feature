# language: pt
# Aceitação BDD — cenários mapeados 1:1 aos critérios de aceite do sistema
# (ver docs/architecture.md e docs/testing.md)
#
# Rodar com: behave features/analise_repositorio.feature

Funcionalidade: Análise rápida de repositório
  Como usuário do NeuralRepo Scanner
  Quero submeter uma URL para análise
  Para receber avaliação de segurança e aplicabilidade

  Contexto:
    Dado que o servidor está rodando localmente
    E o histórico de análises está disponível

  Cenário: URL inválida é rejeitada
    Dado uma URL malformada "definitivamente_nao_e_uma_url"
    Quando o usuário envia POST /api/analyze com a URL
    Então o servidor responde com status 200 ou 422
    E a URL é recusada sem gerar análise

  Cenário: URL com path traversal em analyze_local é bloqueada
    Dado uma pasta do sistema que existe e fica fora do sandbox
    Quando o usuário envia POST /api/reversa/analyze_local com esse path
    Então o servidor responde com status 400
    E a mensagem indica "fora do sandbox"

  Cenário: Tasks completas têm telemetria de provider LLM
    Dado o endpoint GET /api/llm/providers
    Quando o usuário consulta o status dos providers
    Então a resposta inclui exatamente os providers da allowlist de quarentena
    E cada provider tem campo "usage" com estatísticas
    E nenhum API key é vazado no payload
