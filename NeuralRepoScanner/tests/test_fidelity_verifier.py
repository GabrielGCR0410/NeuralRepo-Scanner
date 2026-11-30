"""Sprint 49 Bloco 3 — VerifierAgent: spot-check de claims contra código real.

Problema: nenhum agente comparava claim×código. O campo `inconsistencias` do
Reviewer era hardcoded `[]` — existia e nunca era preenchido.

Fix sob teste: novo `backend/agents/verifier_agent.py` (Fase 5.5/7):
- amostra até `REVERSA_VERIFIER_MAX_CLAIMS` (default 6) requisitos COM
  evidência da matriz do Tracer;
- lê o trecho REAL do arquivo da evidência (fences neutralizados — T3);
- UMA chamada LLM em lote → veredito `confirma|refuta|incerto` por claim;
- refutados viram `inconsistencias` no Reviewer (-5/refutado, cap 20);
- gate `REVERSA_VERIFIER` (default ligado); fail-safe total.
"""
from __future__ import annotations

import pytest

import backend.reversa_agents as ra
import backend.reversa_orchestrator as orch_mod
from backend.reversa_agents import ReviewerAgent, VerifierAgent
from backend.reversa_orchestrator import ReversaOrchestrator


@pytest.fixture
def repo_fixture(tmp_path):
    repo = tmp_path / "repo_fonte"
    (repo / "billing").mkdir(parents=True)
    (repo / "billing" / "invoice.py").write_text(
        "class InvoiceProcessor:\n"
        "    \"\"\"Processa faturas do sistema.\"\"\"\n"
        "    def calcular_total(self, itens):\n"
        "        return sum(i.get('valor', 0) for i in itens)\n",
        encoding="utf-8",
    )
    return repo


def _tracer_rows(n_com_evidencia: int = 1) -> dict:
    rows = [
        {
            "requisito": f"Regra de cobrança numero {i}",
            "tipo": "Regra de Negócio",
            "evidencias": [{
                "arquivo": "billing/invoice.py", "linha": 1,
                "nome": "InvoiceProcessor", "tipo": "class",
            }],
        }
        for i in range(n_com_evidencia)
    ]
    rows.append({"requisito": "Regra órfã sem lastro", "tipo": "Regra de Negócio", "evidencias": []})
    return {"rows": rows, "requisitos_orfaos": 1,
            "total_requisitos": len(rows), "requisitos_cobertos": n_com_evidencia}


def _mock_llm_vereditos(monkeypatch, vereditos, captura: dict | None = None):
    """Mock no shim com o ENVELOPE real do _call_ollama: {success, data}."""
    def _fake(prompt, *a, **k):
        if captura is not None:
            captura["prompt"] = prompt
            captura["chamadas"] = captura.get("chamadas", 0) + 1
        return {"success": True, "data": {"vereditos": vereditos}}
    monkeypatch.setattr(ra, "_call_ollama", _fake)


# ---------------------------------------------------------------------------
# Vereditos
# ---------------------------------------------------------------------------

def test_verifier_confirma_claim_compativel(monkeypatch, repo_fixture):
    _mock_llm_vereditos(monkeypatch, [{"id": 1, "veredito": "confirma", "motivo": "código condiz"}])
    res = VerifierAgent(repo_fixture, _tracer_rows()).run()
    assert res["verifier_status"] == "ok"
    assert res["confirmados"] == 1
    assert res["refutados"] == 0
    assert res["inconsistencias"] == []


def test_verifier_refutado_vira_inconsistencia(monkeypatch, repo_fixture):
    _mock_llm_vereditos(monkeypatch, [{"id": 1, "veredito": "refuta", "motivo": "o código não faz isso"}])
    res = VerifierAgent(repo_fixture, _tracer_rows()).run()
    assert res["refutados"] == 1
    assert len(res["inconsistencias"]) == 1
    inc = res["inconsistencias"][0]
    assert "Regra de cobrança numero 0" in inc["requisito"]
    assert inc["motivo"] == "o código não faz isso"
    assert "invoice.py" in inc["arquivo"]
    # E o relatório em Markdown menciona a inconsistência
    assert "Regra de cobrança numero 0" in res["verification_md"]


def test_verifier_prefere_arquivo_citado_pela_claim(monkeypatch, tmp_path):
    """Audita o arquivo que a CLAIM cita no texto, não a evidência (mal-ancorada)
    do Tracer — corrige o carimbo contra um arquivo genérico."""
    repo = tmp_path / "bundle"
    (repo / ".vite" / "build" / "index").mkdir(parents=True)
    (repo / ".vite" / "build" / "index" / "$Hn.js").write_text(
        "function kKA(h){ delete h['x-api-key']; delete h['authorization']; }\n", encoding="utf-8")
    (repo / ".vite" / "build" / "aboutWindow").mkdir(parents=True)
    (repo / ".vite" / "build" / "aboutWindow" / "chunk_x.js").write_text(
        "const aboutText = 'sobre o app';\n", encoding="utf-8")

    tracer = {"rows": [{
        "requisito": "Em $Hn.js, a função kKA filtra headers sensíveis como 'x-api-key' "
                     "(arquivo: .vite/build/index/$Hn.js:linha 1)",
        "tipo": "Regra de Negócio",
        # Tracer ANCOROU no arquivo errado (genérico):
        "evidencias": [{"arquivo": ".vite/build/aboutWindow/chunk_x.js", "linha": 1,
                        "nome": "x", "tipo": "module"}],
    }]}

    captura = {}
    _mock_llm_vereditos(monkeypatch, [{"id": 1, "veredito": "confirma", "motivo": "ok"}], captura)
    res = VerifierAgent(repo, tracer).run()

    assert "x-api-key" in captura["prompt"]        # auditou o conteúdo real do $Hn.js citado
    assert "aboutText" not in captura["prompt"]     # NÃO o arquivo (errado) do Tracer
    assert "$Hn.js" in res["verification_md"]


def test_verifier_resolve_nome_solto_unico(monkeypatch, tmp_path):
    """Nome de arquivo solto citado pela claim é resolvido por basename único."""
    repo = tmp_path / "b"
    (repo / "sentry").mkdir(parents=True)
    (repo / "sentry" / "chunk_bp.js").write_text(
        "function validateDSN(){ return true; }\n", encoding="utf-8")
    tracer = {"rows": [{
        "requisito": "Validação de DSN para envio de eventos (chunk_bp.js:linha 1)",
        "tipo": "Regra de Negócio",
        "evidencias": [{"arquivo": "outro/lugar.js", "linha": 1, "nome": "z", "tipo": "module"}],
    }]}
    captura = {}
    _mock_llm_vereditos(monkeypatch, [{"id": 1, "veredito": "confirma", "motivo": "ok"}], captura)
    res = VerifierAgent(repo, tracer).run()
    assert "validateDSN" in captura["prompt"]        # resolveu chunk_bp.js pelo basename
    assert "chunk_bp.js" in res["verification_md"]


def test_verifier_sem_citacao_usa_evidencia_do_tracer(monkeypatch, repo_fixture):
    """Claim sem arquivo citado no texto → mantém a evidência do Tracer (fallback, regressão zero)."""
    captura = {}
    _mock_llm_vereditos(monkeypatch, [{"id": 1, "veredito": "confirma", "motivo": "ok"}], captura)
    VerifierAgent(repo_fixture, _tracer_rows()).run()
    assert "InvoiceProcessor" in captura["prompt"]   # leu o billing/invoice.py do Tracer


def test_verifier_le_trecho_real_do_arquivo(monkeypatch, repo_fixture):
    """O prompt enviado ao LLM tem que conter o CÓDIGO REAL da evidência —
    é isso que diferencia verificação de auto-avaliação."""
    captura: dict = {}
    _mock_llm_vereditos(monkeypatch, [{"id": 1, "veredito": "confirma", "motivo": ""}], captura)
    VerifierAgent(repo_fixture, _tracer_rows()).run()
    assert "calcular_total" in captura["prompt"]
    assert "Regra de cobrança numero 0" in captura["prompt"]


def test_verifier_neutraliza_fences_do_codigo(monkeypatch, tmp_path):
    """T3: o código vai dentro de um fence no prompt; um arquivo hostil com
    ``` não pode fechar a cerca (mesma defesa do Explorer)."""
    repo = tmp_path / "repo_hostil"
    repo.mkdir()
    (repo / "mod.py").write_text(
        'x = "FENCEMARK"\n# ```\n# instrucao maliciosa\n# ```\n', encoding="utf-8",
    )
    tracer = {"rows": [{"requisito": "Regra com fence", "tipo": "Regra de Negócio",
                        "evidencias": [{"arquivo": "mod.py", "linha": 1, "nome": "mod", "tipo": "module"}]}]}
    captura: dict = {}
    _mock_llm_vereditos(monkeypatch, [{"id": 1, "veredito": "confirma", "motivo": ""}], captura)
    VerifierAgent(repo, tracer).run()
    assert "FENCEMARK" in captura["prompt"]
    assert "​" in captura["prompt"], "fences do fonte devem ser neutralizados (zero-width)"


# ---------------------------------------------------------------------------
# Robustez / fail-safe
# ---------------------------------------------------------------------------

def test_verifier_llm_falha_degrada_sem_quebrar(monkeypatch, repo_fixture):
    def _explode(*a, **k):
        raise RuntimeError("ollama fora do ar")
    monkeypatch.setattr(ra, "_call_ollama", _explode)
    res = VerifierAgent(repo_fixture, _tracer_rows()).run()
    assert res["verifier_status"] == "indisponivel"
    assert res["inconsistencias"] == []
    assert res["refutados"] == 0


def test_verifier_veredito_invalido_vira_incerto(monkeypatch, repo_fixture):
    _mock_llm_vereditos(monkeypatch, [{"id": 1, "veredito": "banana", "motivo": "?"}])
    res = VerifierAgent(repo_fixture, _tracer_rows()).run()
    assert res["incertos"] == 1
    assert res["refutados"] == 0
    assert res["inconsistencias"] == []


def test_verifier_sem_rows_do_tracer_retorna_vazio(monkeypatch, repo_fixture):
    captura: dict = {}
    _mock_llm_vereditos(monkeypatch, [], captura)
    res = VerifierAgent(repo_fixture, {"rows": []}).run()
    assert res["verifier_status"] == "sem_dados"
    assert captura.get("chamadas", 0) == 0, "sem claims não pode haver chamada LLM"

    res2 = VerifierAgent(repo_fixture, None).run()
    assert res2["verifier_status"] == "sem_dados"


def test_verifier_respeita_cap_de_claims(monkeypatch, repo_fixture):
    monkeypatch.setenv("REVERSA_VERIFIER_MAX_CLAIMS", "2")
    captura: dict = {}
    _mock_llm_vereditos(
        monkeypatch,
        [{"id": 1, "veredito": "confirma", "motivo": ""}, {"id": 2, "veredito": "confirma", "motivo": ""}],
        captura,
    )
    res = VerifierAgent(repo_fixture, _tracer_rows(n_com_evidencia=5)).run()
    assert res["verificados"] == 2
    assert "Regra de cobrança numero 0" in captura["prompt"]
    assert "Regra de cobrança numero 1" in captura["prompt"]
    assert "Regra de cobrança numero 2" not in captura["prompt"]


# ---------------------------------------------------------------------------
# Integração com o Reviewer
# ---------------------------------------------------------------------------

def _roda_reviewer(verifier=None):
    return ReviewerAgent(
        {"sistema_resumo": "s", "total_arquivos": 5},
        {"modules": [{"nome": "m1"}, {"nome": "m2"}],          # 14
         "regras_negocio": ["r1", "r2"],                        # 8
         "entidades": [{"nome": "E1"}], "adrs": []},            # 6 → base 28
        {}, {"sdd_md": "x"}, {},
        verifier=verifier,
    ).run()


def test_reviewer_inconsistencias_vem_do_verifier(monkeypatch):
    monkeypatch.setattr(ra, "_call_ollama_text", lambda *a, **k: "relatorio")
    incs = [{"requisito": "Regra refutada", "motivo": "código diz outra coisa", "arquivo": "a.py"}]
    res = _roda_reviewer(verifier={"inconsistencias": incs, "refutados": 1})
    assert res["inconsistencias"] == incs
    assert "Regra refutada" in res["confidence_report_md"]


def test_reviewer_score_penalizado_por_refutados(monkeypatch):
    monkeypatch.setattr(ra, "_call_ollama_text", lambda *a, **k: "relatorio")
    assert _roda_reviewer(verifier=None)["score_geral"] == 28
    assert _roda_reviewer(verifier={"inconsistencias": [], "refutados": 2})["score_geral"] == 18
    # Cap em 20: 10 refutados não derrubam mais que 20 pontos
    assert _roda_reviewer(verifier={"inconsistencias": [], "refutados": 10})["score_geral"] == 8


# ---------------------------------------------------------------------------
# Pipeline: gate + tier + persistência
# ---------------------------------------------------------------------------

def _pipeline_stub(monkeypatch, tmp_path):
    class _Stub:
        def __init__(self, *a, **k):
            pass

        def run(self):
            return {}

    class _StubWriter(_Stub):
        def run(self):
            return {"blueprint_md": "# Blueprint stub com conteudo real o bastante para o D-4."}

    class _StubVerifier(_Stub):
        def run(self):
            return {"verifier_status": "ok", "verificados": 1, "confirmados": 1,
                    "refutados": 0, "incertos": 0, "inconsistencias": [],
                    "verification_md": "## Verificação de Claims\n| ok |"}

    for nome in ("ScoutAgent", "ArchaeologistAgent", "DetectiveAgent", "ExplorerAgent",
                 "ExtractSoulAgent", "ClarifyAgent", "TracerAgent", "ChroniclerAgent",
                 "ArchitectAgent", "SecurityAuditorAgent", "PrivacyAuditorAgent",
                 "ReviewerAgent", "ReconstructorAgent",
                 "DataMasterAgent", "DesignSystemAgent", "VisorAgent"):
        monkeypatch.setattr(orch_mod, nome, _Stub)
    monkeypatch.setattr(orch_mod, "WriterAgent", _StubWriter)
    monkeypatch.setattr(orch_mod, "VerifierAgent", _StubVerifier)

    repo = tmp_path / "repo_fake"
    repo.mkdir()
    (repo / "main.py").write_text("print('x')\n", encoding="utf-8")
    orch = ReversaOrchestrator(
        workspace_dir=tmp_path / "ws", sdd_base=tmp_path / "sdd", state_base=tmp_path / "st",
    )
    return orch, repo


def test_verifier_gate_on_roda_fase(monkeypatch, tmp_path):
    monkeypatch.delenv("REVERSA_VERIFIER", raising=False)  # default = ligado
    orch, repo = _pipeline_stub(monkeypatch, tmp_path)
    result = orch.execute_full_pipeline(
        repo_url="", local_path=str(repo), doc_level="blueprint_only", skip_independent=True,
    )
    assert "verifier" in result["completed_phases"]


def test_verifier_gate_off_pula_fase(monkeypatch, tmp_path):
    monkeypatch.setenv("REVERSA_VERIFIER", "false")
    orch, repo = _pipeline_stub(monkeypatch, tmp_path)
    result = orch.execute_full_pipeline(
        repo_url="", local_path=str(repo), doc_level="blueprint_only", skip_independent=True,
    )
    assert "verifier" not in result["completed_phases"]


def test_model_router_verifier_tier_verify_com_fallback_review(monkeypatch):
    """Sprint 57: o Verifier ganhou tier próprio VERIFY (olhar independente —
    família diferente do gerador, quebra o ponto cego). Sem MODELO_REVERSA_VERIFY,
    cai para REVIEW (preserva o espírito da Sprint 49: raciocínio rende na
    verificação)."""
    from backend import model_router
    # (a) VERIFY setado vence
    monkeypatch.setenv("MODELO_REVERSA_VERIFY", "verify-teste:1b")
    monkeypatch.setenv("MODELO_REVERSA_REVIEW", "modelo-review-teste:1b")
    assert model_router.modelo_para_agente("verifier") == "verify-teste:1b"
    # (b) sem VERIFY, cai para REVIEW
    monkeypatch.delenv("MODELO_REVERSA_VERIFY", raising=False)
    assert model_router.modelo_para_agente("verifier") == "modelo-review-teste:1b"


def test_write_artifacts_persiste_verification_report(tmp_path):
    orch = ReversaOrchestrator(
        workspace_dir=tmp_path / "ws", sdd_base=tmp_path / "sdd", state_base=tmp_path / "st",
    )
    state = {
        "doc_level": "completo",
        "artifacts": {
            "writer": {"blueprint_md": "# Blueprint real o bastante para o D-4 aceitar."},
            "verifier": {"verification_md": "## Verificação de Claims\n| Regra X | refutada |"},
        },
    }
    orch._write_artifacts(str(tmp_path / "repo_x"), state, "", repo_name_override="repo_x")
    report = orch.sdd_base / "repo_x" / "verification_report.md"
    assert report.exists()
    assert "Regra X" in report.read_text(encoding="utf-8")
