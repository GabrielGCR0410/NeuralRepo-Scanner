"""Sprint 49 Bloco 2 — Órfãos do Tracer realimentam score + disclaimer (TDD).

Problema: `requisitos_orfaos` (requisito SEM evidência no código — o único
sinal automático de possível alucinação) não realimentava nada: não rebaixava
o score do Reviewer, não anotava o Blueprint. Pior: o score era proporcional
ao VOLUME extraído, então conteúdo alucinado AUMENTAVA a confiança.

Fix sob teste:
- `ReviewerAgent(..., tracer=)`: penalidade determinística
  `min(30, orfaos*3)` no score + apêndice "Requisitos sem evidência no
  código" no confidence_report (montado FORA do LLM).
- `WriterAgent(..., tracer=)`: §19 ganha linhas de rastreabilidade, a MESMA
  penalidade no score e disclaimer 🔴 quando `orfaos > 0`.
- Orchestrator passa `arts["tracer"]` para Writer (fase 5) e Reviewer (fase 6).
Regressão zero: `tracer=None` → score e relatório idênticos aos atuais.
"""
from __future__ import annotations

import pytest

import backend.reversa_agents as ra
import backend.reversa_orchestrator as orch_mod
from backend.reversa_agents import ReviewerAgent, WriterAgent
from backend.reversa_orchestrator import ReversaOrchestrator


@pytest.fixture(autouse=True)
def _llm_mockado(monkeypatch):
    """Nenhum teste deste arquivo pode tocar LLM real: o shim devolve texto fixo."""
    monkeypatch.setattr(ra, "_call_ollama_text", lambda *a, **k: "relatorio sintetico do llm")
    monkeypatch.setattr(ra, "_call_ollama", lambda *a, **k: {})


def _excavation_base() -> dict:
    """2 módulos (14) + 2 regras (8) + 1 entidade (6) = score_base 28."""
    return {
        "modules": [{"nome": "billing"}, {"nome": "auth"}],
        "regras_negocio": ["Fatura deve ser validada", "Papel define acesso"],
        "entidades": [{"nome": "Invoice"}],
        "adrs": [],
    }


def _tracer_com_orfaos(orfaos: int, cobertos: int = 1) -> dict:
    rows = [
        {"requisito": "Entidade: Invoice", "tipo": "Entidade",
         "evidencias": [{"arquivo": "billing/invoice.py", "linha": 1, "nome": "Invoice", "tipo": "class"}]},
    ] * cobertos + [
        {"requisito": f"Regra fantasma numero {i}", "tipo": "Regra de Negócio", "evidencias": []}
        for i in range(orfaos)
    ]
    return {
        "traceability_matrix_md": "## Matriz",
        "total_requisitos": cobertos + orfaos,
        "requisitos_cobertos": cobertos,
        "requisitos_orfaos": orfaos,
        "rows": rows,
    }


def _roda_reviewer(tracer=None, excavation=None) -> dict:
    return ReviewerAgent(
        {"sistema_resumo": "sistema teste", "total_arquivos": 10},
        excavation if excavation is not None else _excavation_base(),
        {},
        {"sdd_md": "# SDD\nconteudo"},
        {},
        tracer=tracer,
    ).run()


# ---------------------------------------------------------------------------
# Reviewer — penalidade determinística por órfão
# ---------------------------------------------------------------------------

def test_reviewer_penaliza_score_por_orfaos():
    """5 órfãos × 3 pontos = -15: score 28 → 13. Inverte o incentivo perverso
    (antes, regra alucinada só AUMENTAVA o score)."""
    sem = _roda_reviewer(tracer=None)
    com = _roda_reviewer(tracer=_tracer_com_orfaos(5))
    assert sem["score_geral"] == 28
    assert com["score_geral"] == 13


def test_reviewer_penalidade_capada_em_30():
    excavation = {
        "modules": [{"nome": f"m{i}"} for i in range(5)],      # 35
        "regras_negocio": [f"regra {i}" for i in range(5)],     # 20
        "entidades": [{"nome": f"E{i}"} for i in range(3)],     # 18 → base 73
        "adrs": [],
    }
    res = _roda_reviewer(tracer=_tracer_com_orfaos(50), excavation=excavation)
    assert res["score_geral"] == 73 - 30  # cap em 30, nunca mais


def test_reviewer_sem_tracer_mantem_score_base():
    """Regressão zero: sem tracer (None) e com tracer vazio ({}), o score é o
    base de sempre."""
    assert _roda_reviewer(tracer=None)["score_geral"] == 28
    assert _roda_reviewer(tracer={})["score_geral"] == 28


def test_reviewer_report_lista_orfaos_deterministicamente():
    """O apêndice é montado FORA do LLM: os textos dos órfãos têm que estar no
    confidence_report mesmo com o LLM devolvendo texto fixo."""
    res = _roda_reviewer(tracer=_tracer_com_orfaos(3))
    report = res["confidence_report_md"]
    assert "sem evidência no código" in report
    assert "Regra fantasma numero 0" in report
    assert "Regra fantasma numero 2" in report


# ---------------------------------------------------------------------------
# Writer — §19 com rastreabilidade + disclaimer
# ---------------------------------------------------------------------------

def _roda_writer(tracer=None) -> str:
    res = WriterAgent(
        {"sistema_resumo": "sistema teste", "_repo_url": "", "_repo_name": "repo_t", "total_arquivos": 10},
        _excavation_base(),
        {},
        detective={},
        explorer={},
        extract_soul={},
        clarify={},
        security_audit={},
        privacy_audit={},
        tracer=tracer,
    ).run()
    return res["blueprint_md"]


def test_writer_s19_inclui_linhas_rastreabilidade():
    bp = _roda_writer(tracer=_tracer_com_orfaos(2, cobertos=3))
    assert "Requisitos rastreados (Tracer)" in bp
    assert "| 5 |" in bp  # total
    assert "| 3 |" in bp  # cobertos
    assert "| 2 |" in bp  # órfãos


def test_writer_s19_disclaimer_quando_ha_orfaos():
    bp = _roda_writer(tracer=_tracer_com_orfaos(2))
    assert "sem evidência no código" in bp
    assert "traceability_matrix.md" in bp
    assert "🔴" in bp


def test_writer_s19_sem_disclaimer_quando_zero_orfaos():
    bp = _roda_writer(tracer=_tracer_com_orfaos(0, cobertos=3))
    assert "traceability_matrix.md" not in bp.split("## 19.")[1].split("## 20.")[0] or \
        "possível alucinação" not in bp
    # Sem órfão não pode haver acusação de alucinação
    assert "possível alucinação" not in bp


def test_writer_score_s19_penalizado_por_orfaos():
    """Mesma penalidade do Reviewer (consistência Writer×Reviewer):
    base 28 − 4 órfãos × 3 = 16."""
    bp_sem = _roda_writer(tracer=None)
    bp_com = _roda_writer(tracer=_tracer_com_orfaos(4))
    assert "**Score Geral:** 28/100" in bp_sem  # regressão zero
    assert "**Score Geral:** 16/100" in bp_com


# ---------------------------------------------------------------------------
# Plumbing do pipeline — tracer chega a Writer e Reviewer
# ---------------------------------------------------------------------------

def test_pipeline_passa_tracer_para_writer_e_reviewer(monkeypatch, tmp_path):
    captura: dict = {}

    class _Stub:
        def __init__(self, *a, **k):
            pass

        def run(self):
            return {}

    class _StubTracer(_Stub):
        def run(self):
            return _tracer_com_orfaos(2)

    class _StubWriter:
        def __init__(self, *a, **k):
            captura["writer_kwargs"] = k

        def run(self):
            return {"blueprint_md": "# Blueprint stub real o suficiente para o D-4 aceitar sem rebaixar."}

    class _StubReviewer:
        def __init__(self, *a, **k):
            captura["reviewer_kwargs"] = k

        def run(self):
            return {"score_geral": 50}

    for nome in ("ScoutAgent", "ArchaeologistAgent", "DetectiveAgent", "ExplorerAgent",
                 "ExtractSoulAgent", "ClarifyAgent", "ChroniclerAgent", "ArchitectAgent",
                 "SecurityAuditorAgent", "PrivacyAuditorAgent", "ReconstructorAgent",
                 "DataMasterAgent", "DesignSystemAgent", "VisorAgent"):
        monkeypatch.setattr(orch_mod, nome, _Stub)
    monkeypatch.setattr(orch_mod, "TracerAgent", _StubTracer)
    monkeypatch.setattr(orch_mod, "WriterAgent", _StubWriter)
    monkeypatch.setattr(orch_mod, "ReviewerAgent", _StubReviewer)

    repo = tmp_path / "repo_fake"
    repo.mkdir()
    (repo / "main.py").write_text("print('x')\n", encoding="utf-8")

    orch = ReversaOrchestrator(
        workspace_dir=tmp_path / "ws", sdd_base=tmp_path / "sdd", state_base=tmp_path / "st",
    )
    orch.execute_full_pipeline(
        repo_url="", local_path=str(repo), doc_level="blueprint_only", skip_independent=True,
    )

    assert captura["writer_kwargs"].get("tracer", {}).get("requisitos_orfaos") == 2
    assert captura["reviewer_kwargs"].get("tracer", {}).get("requisitos_orfaos") == 2
