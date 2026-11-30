"""Security/Privacy Auditor (Sprint 46, Bloco B) — §20/§21 do Blueprint v2.1.

Híbrido determinístico + LLM: a base (checklist OWASP / inventário PII) é sempre
gerada, e o LLM só enriquece. Testes garantem que o determinístico sobrevive sem
LLM e que a aplicabilidade reflete os sinais do código. Tudo mockado.
"""
from __future__ import annotations

from backend.agents.security_auditor_agent import SecurityAuditorAgent
from backend.agents.privacy_auditor_agent import PrivacyAuditorAgent


def _mock_sec(monkeypatch, ret=""):
    monkeypatch.setattr("backend.agents.security_auditor_agent._call_ollama_text", lambda *a, **k: ret)


def _mock_priv(monkeypatch, ret=""):
    monkeypatch.setattr("backend.agents.privacy_auditor_agent._call_ollama_text", lambda *a, **k: ret)


# ===================== SecurityAuditor (§20) =====================
def test_security_gera_owasp_top10(monkeypatch):
    _mock_sec(monkeypatch)
    out = SecurityAuditorAgent({"tech_stack": ["Python"]}, {"modules": [{"nome": "x"}]}, {}).run()
    md = out["threat_model_md"]
    assert "OWASP Top 10 2025" in md
    for cod in ("A01", "A05", "A10"):
        assert cod in md


def test_security_aplicabilidade_reflete_sinais(monkeypatch):
    _mock_sec(monkeypatch)
    out = SecurityAuditorAgent({"tech_stack": ["Python"]}, {"modules": [{"nome": "x"}]},
                               {"permissions_md": "admin pode tudo"}).run()
    linha_a01 = [l for l in out["threat_model_md"].splitlines() if l.startswith("| A01")][0]
    assert "sim" in linha_a01  # tem auth -> Broken Access Control aplica


def test_security_llm_top10_quando_ha_ia(monkeypatch):
    _mock_sec(monkeypatch)
    out = SecurityAuditorAgent({"tech_stack": ["Python", "Ollama", "torch"]}, {}, {}).run()
    md = out["threat_model_md"]
    assert "LLM01" in md and "Prompt Injection" in md


def test_security_sem_ia_marca_lacuna(monkeypatch):
    _mock_sec(monkeypatch)
    out = SecurityAuditorAgent({"tech_stack": ["Python"]}, {}, {}).run()
    assert "nenhum componente de ia" in out["threat_model_md"].lower()


def test_security_deterministico_sobrevive_llm_falhando(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("llm down")
    monkeypatch.setattr("backend.agents.security_auditor_agent._call_ollama_text", boom)
    out = SecurityAuditorAgent({"tech_stack": ["Python"], "sistema_resumo": "X"}, {}, {}).run()
    assert "A01" in out["threat_model_md"]  # determinístico não depende do LLM


# ===================== PrivacyAuditor (§21) =====================
def test_privacy_detecta_pii(monkeypatch):
    _mock_priv(monkeypatch)
    arch = {"entidades": [{"nome": "Usuario", "atributos": ["email", "nome", "senha"]}]}
    out = PrivacyAuditorAgent(arch, {"sistema_resumo": "app"}).run()
    assert out["tem_pii"] is True
    assert "E-mail" in out["privacy_md"]


def test_privacy_sem_pii_vira_lacuna(monkeypatch):
    _mock_priv(monkeypatch)
    arch = {"entidades": [{"nome": "Pedido", "atributos": ["total", "quantidade"]}]}
    out = PrivacyAuditorAgent(arch, {}).run()
    assert out["tem_pii"] is False
    assert "🔴 LACUNA" in out["privacy_md"]


def test_privacy_marca_dado_sensivel(monkeypatch):
    _mock_priv(monkeypatch)
    arch = {"entidades": [{"nome": "Perfil", "atributos": ["raca", "religiao"]}]}
    out = PrivacyAuditorAgent(arch, {}).run()
    assert "Sensível" in out["privacy_md"]


def test_privacy_deterministico_sobrevive_llm_falhando(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("llm down")
    monkeypatch.setattr("backend.agents.privacy_auditor_agent._call_ollama_text", boom)
    arch = {"entidades": [{"nome": "Usuario", "atributos": ["email"]}]}
    out = PrivacyAuditorAgent(arch, {"sistema_resumo": "app"}).run()
    assert "E-mail" in out["privacy_md"]  # tabela determinística presente


# ===================== Integração com o Writer =====================
def test_writer_consome_audits_nas_secoes_20_21(monkeypatch):
    monkeypatch.setattr("backend.agents.writer_agent._call_ollama_text", lambda *a, **k: "")
    monkeypatch.setattr("backend.agents.security_auditor_agent._call_ollama_text", lambda *a, **k: "")
    monkeypatch.setattr("backend.agents.privacy_auditor_agent._call_ollama_text", lambda *a, **k: "")
    from backend.agents.writer_agent import WriterAgent

    scout = {"_repo_name": "r", "tech_stack": ["Python", "Ollama"], "sistema_resumo": "S"}
    arch = {"modules": [{"nome": "Core", "arquivo": "a.py"}],
            "entidades": [{"nome": "Usuario", "atributos": ["email"]}], "regras_negocio": [], "adrs": []}
    sec = SecurityAuditorAgent(scout, arch, {}).run()
    priv = PrivacyAuditorAgent(arch, scout).run()
    bp = WriterAgent(scout, arch, {}, security_audit=sec, privacy_audit=priv).run()["blueprint_md"]
    s20, s21 = bp.index("## 20."), bp.index("## 21.")
    assert "OWASP Top 10 2025" in bp[s20:s21]   # §20 veio do SecurityAuditor
    assert "E-mail" in bp[s21:]                  # §21 veio do PrivacyAuditor
