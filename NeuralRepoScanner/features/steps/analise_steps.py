"""Step definitions PT-BR — Aceitação BDD.

Mapeamento 1:1 aos cenários de `analise_repositorio.feature`.
"""
from behave import given, when, then


# ---------------------------------------------------------------------
# Contexto
# ---------------------------------------------------------------------

@given("que o servidor está rodando localmente")
def step_servidor_rodando(context):
    """TestClient ja foi inicializado em environment.before_all."""
    assert context.client is not None


@given("o histórico de análises está disponível")
def step_historico_disponivel(context):
    response = context.client.get("/api/history")
    assert response.status_code == 200, f"Expected 200, got {response.status_code}"


# ---------------------------------------------------------------------
# Cenário 1: URL inválida
# ---------------------------------------------------------------------

@given('uma URL malformada "{url}"')
def step_url_malformada(context, url):
    context.url_alvo = url


@when("o usuário envia POST /api/analyze com a URL")
def step_post_analyze(context):
    context.response = context.client.post(
        "/api/analyze", json={"url": context.url_alvo}
    )


@then("o servidor responde com status 200 ou 422")
def step_status_200_ou_422(context):
    assert context.response.status_code in (200, 422), (
        f"Status inesperado: {context.response.status_code}"
    )


@then("a URL é recusada sem gerar análise")
def step_url_recusada_sem_analise(context):
    """A URL inválida não vira análise — pelos dois caminhos de recusa aceitos:

    - 422: recusada na validação do request, sem task criada;
    - 200: a task criada TEM de terminar em erro (o runner recusa o provedor), nunca
      em análise concluída, e nenhum repositório é gravado para a URL.

    Antes o passo ("não dispara task em background") só conferia
    `isinstance(body, dict) or status == 422` — sempre verdadeiro para um JSON 200 —
    e passaria até com a URL inválida analisada (achado tests-infra#10). O TestClient
    só devolve a resposta depois de rodar as background tasks: a task já terminou aqui.
    """
    resp = context.response
    body = resp.json()
    if resp.status_code == 422:
        assert not (isinstance(body, dict) and body.get("task_id")), (
            f"422 não deveria criar task: {body}")
        return
    task_id = body.get("task_id") if isinstance(body, dict) else None
    assert task_id, f"200 sem task_id nem recusa: {body}"
    status = context.client.get(f"/api/status/{task_id}")
    assert status.status_code == 200, f"status da task: HTTP {status.status_code}"
    task = status.json()
    assert task.get("status") == "error", f"URL inválida não foi recusada pelo runner: {task}"
    assert task.get("error"), f"task em erro sem motivo: {task}"
    historico = context.client.get("/api/history").json()
    gravados = [r for r in historico if isinstance(r, dict) and r.get("url") == context.url_alvo]
    assert not gravados, f"URL inválida gravada no histórico: {gravados}"


# ---------------------------------------------------------------------
# Cenário 2: Path traversal em analyze_local
# ---------------------------------------------------------------------

@given('um path malicioso "{path}"')
def step_path_malicioso(context, path):
    context.path_alvo = path


@given("uma pasta do sistema que existe e fica fora do sandbox")
def step_pasta_do_sistema(context):
    """Pasta que existe em qualquer sistema: a resposta tem de ser a recusa por
    estar fora do sandbox, e não "Path não existe" (o que acontecia no Linux e
    no macOS com C:\\Windows\\System32)."""
    import os

    if os.name == "nt":
        context.path_alvo = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
    else:
        context.path_alvo = "/etc"


@when("o usuário envia POST /api/reversa/analyze_local com esse path")
def step_post_analyze_local(context):
    context.response = context.client.post(
        "/api/reversa/analyze_local", json={"path": context.path_alvo}
    )


@then("o servidor responde com status 400")
def step_status_400(context):
    assert context.response.status_code == 400, (
        f"Status inesperado: {context.response.status_code} — corpo: {context.response.text[:200]}"
    )


@then('a mensagem indica "{texto}"')
def step_mensagem_contem(context, texto):
    body_str = context.response.text.lower()
    assert texto.lower() in body_str, (
        f"Mensagem não contém '{texto}': {context.response.text[:300]}"
    )


# ---------------------------------------------------------------------
# Cenário 3: Telemetria LLM
# ---------------------------------------------------------------------

@given("o endpoint GET /api/llm/providers")
def step_endpoint_providers(context):
    context.endpoint = "/api/llm/providers"


@when("o usuário consulta o status dos providers")
def step_get_providers(context):
    context.response = context.client.get(context.endpoint)


@then("a resposta inclui exatamente os providers da allowlist de quarentena")
def step_providers_da_allowlist(context):
    # Sprint 42.A (Quarentena de PI): só os providers de LLM_ALLOWED_PROVIDERS
    # entram no registry. O cenário antigo esperava os 7 providers pré-quarentena.
    from backend.config import QUARANTINE_ALLOWED_PROVIDERS
    assert context.response.status_code == 200
    data = context.response.json()
    nomes = {p["name"] for p in data["providers"]}
    esperados = set(QUARANTINE_ALLOWED_PROVIDERS)
    assert nomes == esperados, f"Diferenca: esperado={esperados}, veio={nomes}"


@then('cada provider tem campo "usage" com estatísticas')
def step_provider_tem_usage(context):
    data = context.response.json()
    for p in data["providers"]:
        assert "usage" in p, f"Provider {p['name']} sem campo usage"


@then("nenhum API key é vazado no payload")
def step_sem_vazamento_key(context):
    body_str = context.response.text.lower()
    proibidos = ["sk-or-v1-", "sk-ant-", "nvapi-", "ghp_", "hf_", "xai-"]
    for prefixo in proibidos:
        assert prefixo not in body_str, f"API key vazou (prefixo {prefixo})"
