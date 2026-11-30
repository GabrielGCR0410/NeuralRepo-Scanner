"""Etapa 4 (runners) — runners de background de `backend/app.py` (achados baixos).

Achados:
- app-core#17: `analyze_task_runner` (POST /api/analyze com with_reversa=true) gravava
  reversa_status='Sucesso' para um pipeline Reversa 'Parcial' (os demais runners já
  gravavam o status real desde a etapa 2).
- app-core#16: `check_updates_runner` tratava um repo SEM baseline de commit
  (hash_ultimo_commit vazio — nenhum runner de análise o grava) como 'atualizado',
  com pendência de RE (update_pendente=True) já na 1ª verificação.
- app-core#19: `update_all_runner` fazia o progresso voltar (60 fixo por item contra
  10+80*i/total) e o status 'completed' por repo não levava `data` — a tabela do lote
  mostrava 'Analisado ⚠️' vazio em vez do novo veredito.
- app-core#18: na fila Reversa, depois do teto wall-clock de um item, o worker
  abandonado continuava reescrevendo message/current_id da task (inclusive depois de
  'completed') e o pipeline dele seguia rodando em paralelo ao item seguinte.
"""
from __future__ import annotations

import threading
import time
import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


@pytest.fixture
def banco(tmp_path, monkeypatch):
    import backend.database as db_mod
    engine = create_engine(f"sqlite:///{tmp_path / 'etapa4_runners.db'}",
                           connect_args={"check_same_thread": False})
    db_mod.Base.metadata.create_all(bind=engine)
    sessao = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(db_mod, "SessionLocal", sessao)
    return sessao


@pytest.fixture
def tid():
    from backend.state import active_tasks
    t = f"t-etapa4-runners-{uuid.uuid4().hex[:8]}"
    active_tasks[t] = {"status": "pending", "progress": 0, "message": "Aguardando fila...",
                       "result": None, "error": None}
    yield t
    active_tasks.pop(t, None)


def _linha(sessao, url: str):
    import backend.database as db_mod
    db = sessao()
    try:
        return db.query(db_mod.RepositorioAnalisado).filter_by(url=url).first()
    finally:
        db.close()


def _add_repo(sessao, url: str, **campos) -> int:
    import backend.database as db_mod
    db = sessao()
    try:
        r = db_mod.RepositorioAnalisado(url=url, nome=campos.pop("nome", "repo"), descricao="antes", **campos)
        db.add(r)
        db.commit()
        return r.id
    finally:
        db.close()


_ANALISE = {
    "repositorio": "parcial", "descricao_simplificada": "desc nova", "seguro": "Sim",
    "nivel_risco": "Baixo", "observacoes_seguranca": "", "aplicabilidade": "",
    "cuidados_implementacao": "",
}


# ---------------------------------------------------------------------------
# app-core#17 — 'Parcial' não vira 'Sucesso' em analyze_task_runner
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("status", ["Parcial", "Sucesso"])
def test_analyze_com_reversa_grava_o_status_real_do_pipeline(banco, tid, monkeypatch, status):
    import backend.app as app_mod
    import backend.reversa_orchestrator as orch_mod

    class _Orq:
        def execute_full_pipeline(self, *a, **k):
            return {"status": status, "doc_level": "completo", "c4_context": "C4Context",
                    "reconstruction_plan_md": "# Plano", "artifacts_dir": ""}

    monkeypatch.setattr(orch_mod, "get_default_orchestrator", lambda: _Orq())
    monkeypatch.setattr(app_mod, "get_repo_details", lambda u: {"name": "parcial", "readme": ""})
    monkeypatch.setattr(app_mod, "read_local_context", lambda base_path=None: "ctx")
    monkeypatch.setattr(app_mod, "analyze_repository", lambda *a, **k: {"success": True, "data": dict(_ANALISE)})
    monkeypatch.setattr(app_mod, "extract_projects_from_text", lambda texto: [])

    url = f"https://github.com/acme/parcial-{uuid.uuid4().hex[:6]}"
    app_mod.analyze_task_runner(tid, url, with_reversa=True)

    from backend.state import active_tasks
    assert active_tasks[tid]["status"] == "completed", active_tasks[tid]
    assert _linha(banco, url).reversa_status == status


# ---------------------------------------------------------------------------
# app-core#15 — 'Falha' (Blueprint ausente) diz o motivo; cancel termina 'cancelled'
# (o cancelamento em si foi corrigido na etapa 3 — test_etapa3_runners_cancelamento)
# ---------------------------------------------------------------------------

class _OrqFalha:
    def __init__(self):
        self.sdd_base = "x"

    def execute_full_pipeline(self, *a, **k):
        return {"status": "Falha", "blueprint_ok": False, "doc_level": "completo",
                "artifacts_dir": "", "completed_phases": ["scout", "archaeologist"],
                "phase_errors": {"writer": "todos os providers falharam (timeout)"}}


@pytest.mark.parametrize("runner", ["url", "single"])
def test_reversa_falha_informa_as_fases_com_erro(banco, tid, monkeypatch, runner):
    import backend.app as app_mod
    import backend.reversa_orchestrator as orch_mod
    from backend.state import active_tasks

    monkeypatch.setattr(orch_mod, "get_default_orchestrator", lambda: _OrqFalha())
    if runner == "url":
        app_mod._reversa_url_runner(tid, "https://github.com/acme/falha", "completo")
    else:
        app_mod._reversa_single_runner(tid, "https://github.com/acme/falha", "completo")

    task = active_tasks[tid]
    assert task["status"] == "error"
    assert "Falha nao especificada" not in task["error"]
    assert "Blueprint" in task["error"]
    assert "writer" in task["error"] and "timeout" in task["error"], task["error"]


def test_reversa_fila_falha_grava_o_motivo_no_card(banco, tid, monkeypatch):
    import backend.app as app_mod
    import backend.reversa_orchestrator as orch_mod

    monkeypatch.setattr(orch_mod, "get_default_orchestrator", lambda: _OrqFalha())
    rid = _add_repo(banco, "https://github.com/acme/falha-fila", nome="falha-fila")
    app_mod._reversa_queue_runner(tid, [rid], "completo")

    status = _linha(banco, "https://github.com/acme/falha-fila").reversa_status
    assert status.startswith("Erro: ") and "Blueprint" in status, status


# ---------------------------------------------------------------------------
# app-core#16 — 1ª verificação de um repo sem baseline não é 'atualização'
# ---------------------------------------------------------------------------

@pytest.fixture
def externos_check(monkeypatch):
    import backend.app as app_mod
    chamadas = {"commits_since": [], "analyze_updates": []}
    monkeypatch.setattr(app_mod, "read_local_context", lambda base_path=None: "ctx")
    monkeypatch.setattr(app_mod, "get_latest_commit", lambda url: "sha-atual")
    monkeypatch.setattr(app_mod, "get_commits_since",
                        lambda url, prev: chamadas["commits_since"].append(prev) or ["c1: feat nova"])
    monkeypatch.setattr(app_mod, "analyze_updates", lambda nome, commits, ctx: chamadas["analyze_updates"].append(nome) or {
        "data": {"resumo_mudancas": "x", "impacto_nos_projetos": "y", "acao_recomendada": "z"}})
    return chamadas


@pytest.mark.parametrize("auto_reversa", [False, True])
def test_check_updates_sem_baseline_so_registra_o_commit(banco, tid, externos_check, monkeypatch, auto_reversa):
    import backend.app as app_mod
    import backend.config as cfg
    import backend.reversa_orchestrator as orch_mod
    from backend.state import active_tasks

    pipelines: list = []
    monkeypatch.setattr(cfg, "AUTO_REVERSA", auto_reversa, raising=False)
    monkeypatch.setattr(orch_mod, "get_default_orchestrator",
                        lambda: type("O", (), {"sdd_base": "x", "execute_full_pipeline":
                                               lambda self, *a, **k: pipelines.append(a) or {"status": "Erro"}})())
    url = "https://github.com/acme/recem-analisado"
    _add_repo(banco, url, nome="recem-analisado", hash_ultimo_commit="")

    app_mod.check_updates_runner(tid)

    res = active_tasks[tid]["result"]
    assert active_tasks[tid]["status"] == "completed", active_tasks[tid]
    assert res["atualizados"] == [], "repo sem baseline foi reportado como atualizado"
    assert [i["url"] for i in res["sem_novidades"]] == [url]
    linha = _linha(banco, url)
    assert linha.update_pendente is False or linha.update_pendente == 0
    assert linha.hash_ultimo_commit == "sha-atual", "a baseline do commit tem de ser registrada"
    assert linha.ultima_verificacao is not None
    assert pipelines == [], "nenhuma RE pode ser disparada sem atualização detectada"


def test_check_updates_com_baseline_continua_detectando_atualizacao(banco, tid, externos_check, monkeypatch, tmp_path):
    """Controle: com baseline (sha anterior conhecido e diferente) segue sendo atualização."""
    import backend.app as app_mod
    import backend.config as cfg
    import backend.reversa_orchestrator as orch_mod
    from backend.state import active_tasks

    monkeypatch.setattr(cfg, "AUTO_REVERSA", False, raising=False)
    monkeypatch.setattr(orch_mod, "get_default_orchestrator",
                        lambda: type("O", (), {"sdd_base": tmp_path / "sdd"})())
    url = "https://github.com/acme/com-baseline"
    _add_repo(banco, url, nome="com-baseline", hash_ultimo_commit="sha-antigo")

    app_mod.check_updates_runner(tid)

    res = active_tasks[tid]["result"]
    assert [i["url"] for i in res["atualizados"]] == [url]
    assert res["atualizados"][0]["re_pendente"] is True
    assert externos_check["commits_since"] == ["sha-antigo"]
    linha = _linha(banco, url)
    assert bool(linha.update_pendente) is True
    assert linha.hash_ultimo_commit == "sha-atual"


# ---------------------------------------------------------------------------
# app-core#19 — update_all: progresso monotônico e `data` no status do repo
# ---------------------------------------------------------------------------

def test_update_all_progresso_monotonico_e_status_com_data(banco, tid, monkeypatch):
    import backend.app as app_mod
    import backend.config as cfg
    import backend.state as state_mod
    from backend.state import active_tasks

    monkeypatch.setattr(cfg, "AUTO_REVERSA", False, raising=False)
    urls = [f"https://github.com/acme/ua-{i}-{uuid.uuid4().hex[:4]}" for i in range(5)]
    for u in urls:
        _add_repo(banco, u, nome=u.rsplit("/", 1)[-1])
    monkeypatch.setattr(app_mod, "read_local_context", lambda base_path=None: "ctx")
    monkeypatch.setattr(app_mod, "get_repo_details", lambda u: {"name": u.rsplit("/", 1)[-1], "readme": ""})
    monkeypatch.setattr(app_mod, "analyze_repository", lambda *a, **k: {"success": True, "data": dict(_ANALISE)})

    progressos: list = []
    original = state_mod.atualizar_task

    def _espiao(task_id, campos=None, **extra):
        todos = dict(campos or {}, **extra)
        if task_id == tid and "progress" in todos:
            progressos.append(todos["progress"])
        return original(task_id, campos, **extra)

    monkeypatch.setattr(app_mod, "atualizar_task", _espiao)
    app_mod.update_all_runner(tid, urls)

    assert active_tasks[tid]["status"] == "completed"
    assert progressos == sorted(progressos), f"progresso voltou: {progressos}"
    assert progressos[-1] == 100
    for u in urls:
        st = active_tasks[tid]["repos"][u]
        assert st["status"] == "completed", st
        assert st.get("data", {}).get("nivel_risco") == "Baixo", st
        assert st["data"].get("descricao_simplificada") == "desc nova"
        assert st.get("acao") == "reavaliado"


# ---------------------------------------------------------------------------
# app-core#18 — fila Reversa: worker abandonado pelo teto não reescreve a task
# ---------------------------------------------------------------------------

def test_fila_reversa_worker_abandonado_nao_reescreve_a_task(banco, tid, monkeypatch):
    import backend.app as app_mod
    import backend.config as cfg
    import backend.reversa_orchestrator as orch_mod
    from backend.state import active_tasks

    monkeypatch.setattr(cfg, "REVERSA_PIPELINE_TIMEOUT_S", 1.5, raising=False)  # folga p/ CPU carregada
    lento = _add_repo(banco, "https://github.com/o/slow", nome="slow")
    rapido = _add_repo(banco, "https://github.com/o/fast", nome="fast")
    fim_do_lento = threading.Event()
    heartbeats_depois_do_cancel: list = []

    class _Orq:
        def execute_full_pipeline(self, url, on_progress=None, should_cancel=None, **k):
            if url.endswith("/slow"):
                for n in range(50):  # 5 s de heartbeats (o teto é 1,5 s)
                    time.sleep(0.1)
                    if should_cancel is not None and should_cancel():
                        heartbeats_depois_do_cancel.append(n)
                        break
                    on_progress(f"heartbeat {n}")
                fim_do_lento.set()
                return {"status": "Sucesso", "reconstruction_plan_md": "tarde demais"}
            on_progress("fast fase 1")
            return {"status": "Sucesso", "reconstruction_plan_md": "# ok", "doc_level": "completo"}

    monkeypatch.setattr(orch_mod, "get_default_orchestrator", lambda: _Orq())

    app_mod._reversa_queue_runner(tid, [lento, rapido], "completo")
    assert active_tasks[tid]["status"] == "completed"
    final = (dict(active_tasks[tid]["result"]), active_tasks[tid]["message"])
    assert final[0]["current_id"] is None and final[0]["done_ids"] == [rapido]

    # O worker do item que estourou o teto é abandonado (Python não mata threads)...
    assert fim_do_lento.wait(10), "o pipeline abandonado não terminou"
    time.sleep(0.2)
    # ...mas não pode mais escrever na task, e deve parar na fronteira seguinte.
    assert (active_tasks[tid]["result"], active_tasks[tid]["message"]) == final, \
        "o worker abandonado reescreveu a task depois de 'completed'"
    assert heartbeats_depois_do_cancel, "o pipeline abandonado não foi avisado para parar"


# ---------------------------------------------------------------------------
# Pedido cruzado (agente llm, etapa 4): analyze_file_runner, ramo Hugging Face — o
# progress_callback do worker abandonado pelo teto R2 não pode desfazer o Timeout.
# ---------------------------------------------------------------------------

def test_analyze_file_hf_callback_tardio_nao_desfaz_o_timeout(banco, tid, monkeypatch):
    import backend.app as app_mod
    import backend.config as cfg
    from backend.state import active_tasks

    monkeypatch.setattr(cfg, "REPO_ANALYSIS_TIMEOUT_S", 0.5, raising=False)
    monkeypatch.setattr(app_mod, "read_local_context", lambda base_path=None: "ctx")
    monkeypatch.setattr(app_mod, "get_hf_metadata", lambda url: {"name": "modelo"})
    url = f"https://huggingface.co/acme/modelo-{uuid.uuid4().hex[:6]}"
    durante: list = []
    tardio = threading.Event()

    def _hf_lento(details, ctx, progress_callback=None):
        progress_callback(7)  # 1º token: o item ainda está 'analyzing'
        durante.append(dict((active_tasks.get(tid) or {}).get("repos", {}).get(url) or {}))
        time.sleep(1.5)  # estoura o teto de 0,5 s
        progress_callback(512)  # fim do stream, já depois do Timeout
        tardio.set()
        return {"error": "tarde demais"}

    monkeypatch.setattr(app_mod, "analyze_hf_resource", _hf_lento)
    app_mod.analyze_file_runner(tid, "lista.txt", [url], [])

    assert durante and durante[0].get("status") == "analyzing"
    assert "7 tokens" in durante[0].get("message", ""), durante
    assert tardio.wait(10), "o worker abandonado não chegou ao callback tardio"
    time.sleep(0.1)
    item = active_tasks[tid]["repos"][url]
    assert item["status"] == "error", item
    assert "Timeout" in item.get("error", ""), item
