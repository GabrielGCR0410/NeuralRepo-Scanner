"""Teste de regressão para o débito D-3.

Garante que ``_reversa_single_runner`` (runner da rota
``POST /api/reversa/analyze_by_id/{repo_id}``) persista a coluna ``soul_md``
no ``RepositorioAnalisado``, assim como o ``analyze_task_runner`` já propaga
``soul_md`` (ver ``backend/app.py``, linha ~235, e
``backend/services/repo_persistence.py``, mapa ``_REPO_FIELD_MAP``).

Contexto do débito: ``_reversa_single_runner`` grava ~18 colunas Reversa com
atribuições explícitas ``repo.<campo> = rev_data.get(...)``, mas a linha de
``soul_md`` estava faltando. Resultado: repositórios cuja Reversa era disparada
por ``analyze_by_id`` ficavam com ``soul_md`` vazio no banco, divergindo do
caminho padrão (``/api/analyze`` com Reversa).

Estratégia (mesma usada em ``test_sprint41_system_controls``): faz monkeypatch
de ``backend.database.SessionLocal`` e ``backend.reversa_orchestrator
.get_default_orchestrator`` por dublês, executa o runner de verdade e inspeciona
o objeto ``repo`` capturado. Sem o fix o teste FALHA (``repo.soul_md`` continua
no valor inicial); com o fix PASSA.
"""
from __future__ import annotations

import importlib
import types


class _FakeQuery:
    """Dublê de ``Query`` do SQLAlchemy: ``filter(...).first()`` devolve o repo fixo."""

    def __init__(self, repo):
        self._repo = repo

    def filter(self, *args, **kwargs):  # noqa: D401 - assinatura compatível
        return self

    def first(self):
        return self._repo


class _FakeSession:
    """Dublê mínimo de sessão: ``query`` devolve o repo; registra ``commit``/``close``."""

    def __init__(self, repo):
        self._repo = repo
        self.commits = 0
        self.closed = False

    def query(self, *args, **kwargs):
        return _FakeQuery(self._repo)

    def commit(self):
        self.commits += 1

    def rollback(self):
        pass

    def close(self):
        self.closed = True


class _FakeOrchestrator:
    """Dublê do orquestrador: ``execute_full_pipeline`` retorna o ``rev_data`` fixo."""

    def __init__(self, rev_data):
        self._rev_data = rev_data

    def execute_full_pipeline(self, url, on_progress=None, doc_level=None, **kwargs):
        # **kwargs tolera os parâmetros opcionais que o método real foi ganhando
        # (ex.: should_cancel da Pendência 2) sem o dublê precisar reespelhar a
        # assinatura inteira; as asserções do teste continuam idênticas.
        if on_progress:
            on_progress("etapa de teste")
        return self._rev_data


def _executar_runner(monkeypatch, rev_data, repo):
    """Roda ``_reversa_single_runner`` com SessionLocal e orquestrador dublados."""
    app_module = importlib.import_module("backend.app")
    fake_db = _FakeSession(repo)

    # _reversa_single_runner faz os imports DENTRO da função:
    #   from backend.database import SessionLocal
    #   from backend.reversa_orchestrator import get_default_orchestrator
    # então o patch precisa ser no módulo de origem.
    monkeypatch.setattr("backend.database.SessionLocal", lambda: fake_db)
    monkeypatch.setattr(
        "backend.reversa_orchestrator.get_default_orchestrator",
        lambda: _FakeOrchestrator(rev_data),
    )

    app_module._reversa_single_runner(
        task_id="t-d3", url="https://example.com/r.git", doc_level="full", repo_id=1
    )
    return fake_db


def test_reversa_single_runner_persiste_soul_md(monkeypatch):
    """D-3: dado um rev_data com ``soul_md``, a coluna deve ser gravada no repo."""
    rev_data = {
        "status": "Sucesso",
        "soul_md": "## Alma do Projeto\nDNA estratégico extraído pelo ExtractSoul.",
        "regras_negocio": {},
    }
    # repo "vazio" — começa sem soul_md (cenário típico de analyze_by_id)
    repo = types.SimpleNamespace(
        c4_mermaid_diagram="", erd_mermaid_diagram="", regras_negocio_json="",
        reconstruction_plan_md="", confidence_report_md="", sdd_spec_md="",
        reversa_state_json="", domain_md="", state_machines_md="",
        permissions_md="", data_master_md="", design_system_md="", visor_md="",
        openapi_md="", user_stories_md="", reversa_doc_level="",
        reversa_status="", reversa_artifacts_dir="", soul_md="",
    )

    fake_db = _executar_runner(monkeypatch, rev_data, repo)

    # A correção D-3 deve propagar soul_md para o objeto persistido.
    assert repo.soul_md == rev_data["soul_md"], (
        "soul_md não foi gravado por _reversa_single_runner (débito D-3): "
        "analyze_by_id deixaria a coluna vazia no banco."
    )
    # Sanidade: a persistência foi efetivada e a sessão fechada.
    assert fake_db.commits >= 1
    assert fake_db.closed is True


def test_reversa_single_runner_preserva_soul_md_quando_ausente(monkeypatch):
    """Se o pipeline não retorna ``soul_md``, o valor já existente é preservado.

    O padrão das colunas Reversa é ``repo.X = rev_data.get('X', '') or repo.X``,
    portanto um ``soul_md`` ausente/vazio não pode apagar o que já está no banco.
    """
    rev_data = {"status": "Sucesso", "regras_negocio": {}}  # sem soul_md
    repo = types.SimpleNamespace(
        c4_mermaid_diagram="", erd_mermaid_diagram="", regras_negocio_json="",
        reconstruction_plan_md="", confidence_report_md="", sdd_spec_md="",
        reversa_state_json="", domain_md="", state_machines_md="",
        permissions_md="", data_master_md="", design_system_md="", visor_md="",
        openapi_md="", user_stories_md="", reversa_doc_level="",
        reversa_status="", reversa_artifacts_dir="", soul_md="valor-anterior",
    )

    _executar_runner(monkeypatch, rev_data, repo)

    assert repo.soul_md == "valor-anterior"
