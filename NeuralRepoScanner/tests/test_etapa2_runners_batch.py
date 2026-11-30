"""Etapa 2 (runners) — robustez do lote: teto R2 por repo que corta de verdade.

Achado:
- llm-analyzer#12: o teto wall-clock por repo (R2) de analyze_file_runner nunca cortava.
  `with ThreadPoolExecutor(...) as _ex: _ex.submit(...).result(timeout)` — no timeout o
  `__exit__` chama shutdown(wait=True) e ESPERA a análise lenta terminar; depois o
  TimeoutError joga fora o resultado pronto e o repo vira 'Timeout ... Repo pulado'.
  O lote ficava preso o tempo todo (o oposto do objetivo do R2) e a análise boa era
  descartada.
"""
from __future__ import annotations

import threading
import time

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


@pytest.fixture
def banco(tmp_path, monkeypatch):
    """SQLite só deste teste (runners e persistência de tasks usam SessionLocal)."""
    import backend.database as db_mod
    engine = create_engine(f"sqlite:///{tmp_path / 'lote.db'}",
                           connect_args={"check_same_thread": False})
    db_mod.Base.metadata.create_all(bind=engine)
    sessao = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(db_mod, "SessionLocal", sessao)
    return sessao


@pytest.fixture
def runner_isolado(monkeypatch):
    """Sem rede, sem radar e sem a Reversa em background disparada no fim do lote."""
    import backend.app as app_mod
    monkeypatch.setattr(app_mod, "read_local_context", lambda base_path=None: "ctx")
    monkeypatch.setattr(app_mod, "get_repo_details",
                        lambda url: {"name": url.rstrip("/").split("/")[-1]})
    monkeypatch.setattr(app_mod, "extract_projects_from_text", lambda texto: [])
    monkeypatch.setattr(app_mod, "update_project_radar", lambda **k: None)
    monkeypatch.setattr(app_mod, "_reversa_lista_runner", lambda *a, **k: None)
    return app_mod


def _dados(nome: str) -> dict:
    return {"repositorio": nome, "descricao_simplificada": f"desc {nome}",
            "seguro": "Sim", "nivel_risco": "Baixo", "aplicabilidade": "", "cuidados_implementacao": ""}


def _nomes_no_banco(sessao) -> set:
    import backend.database as db_mod
    db = sessao()
    try:
        return {r.nome for r in db.query(db_mod.RepositorioAnalisado).all()}
    finally:
        db.close()


def _task(tid):
    from backend.state import active_tasks
    return active_tasks[tid]


@pytest.fixture
def tid():
    import uuid
    from backend.state import active_tasks
    t = f"t-etapa2-lote-{uuid.uuid4().hex[:8]}"
    yield t
    active_tasks.pop(t, None)


# ---------------------------------------------------------------------------
# llm-analyzer#12 — R2
# ---------------------------------------------------------------------------

def test_r2_teto_por_repo_corta_sem_esperar_a_analise_lenta(banco, runner_isolado, tid, monkeypatch):
    import backend.config as cfg
    liberar = threading.Event()

    def _lenta(details, ctx, *a, **k):
        liberar.wait(5)  # "modelo em CPU": só termina quando o teste liberar (ou 5s)
        return {"data": _dados(details["name"])}

    monkeypatch.setattr(cfg, "REPO_ANALYSIS_TIMEOUT_S", 0.3)
    monkeypatch.setattr(runner_isolado, "analyze_repository", _lenta)
    urls = ["https://github.com/o/lento1", "https://github.com/o/lento2"]
    t0 = time.monotonic()
    try:
        runner_isolado.analyze_file_runner(tid, "lista.txt", urls, [])
        duracao = time.monotonic() - t0
    finally:
        liberar.set()  # solta as threads-worker abandonadas

    # Antes: ~10s (cada repo esperava os 5s da análise lenta). Agora: ~2 x 0.3s
    # (folga larga para máquina carregada).
    assert duracao < 4.0, f"o lote ficou preso na análise lenta ({duracao:.1f}s)"
    repos = _task(tid)["repos"]
    for u in urls:
        assert repos[u]["status"] == "error"
        assert "Timeout" in repos[u]["error"]
    assert _task(tid)["status"] == "completed"


def test_r2_analise_que_termina_depois_do_teto_nao_e_descartada(banco, runner_isolado, tid, monkeypatch):
    """O worker abandonado no timeout não é morto; se a análise dele terminar enquanto o
    lote ainda roda, o resultado é aproveitado (não jogado fora)."""
    import backend.config as cfg
    r1_liberado = threading.Event()
    r1_thread = {}

    def _analise(details, ctx, *a, **k):
        if details["name"] == "demorado":
            r1_thread["t"] = threading.current_thread()
            r1_liberado.wait(5)
            return {"data": _dados("demorado")}
        # 2º repo: libera o 1º (já abandonado pelo teto) e só devolve depois que o
        # worker dele encerrar — o executor já recebeu shutdown, então a thread sai
        # logo após gravar o resultado no future (determinístico, sem sleep).
        r1_liberado.set()
        r1_thread["t"].join(5)
        return {"data": _dados(details["name"])}

    monkeypatch.setattr(cfg, "REPO_ANALYSIS_TIMEOUT_S", 0.5)
    monkeypatch.setattr(runner_isolado, "analyze_repository", _analise)
    urls = ["https://github.com/o/demorado", "https://github.com/o/rapido"]
    try:
        runner_isolado.analyze_file_runner(tid, "lista.txt", urls, [])
    finally:
        r1_liberado.set()

    task = _task(tid)
    assert task["repos"][urls[0]]["status"] == "done", task["repos"][urls[0]]
    assert _nomes_no_banco(banco) == {"demorado", "rapido"}
    analisados = {r["url"] for r in task["result"]["repos_analisados"]}
    assert analisados == set(urls)
    # O timeout provisório do 1º repo não fica no relatório de erros.
    assert not [e for e in task["result"]["errors"] if e["item"] == urls[0]], task["result"]["errors"]


def test_r2_worker_da_analise_enxerga_a_task_corrente(banco, runner_isolado, tid, monkeypatch):
    """A análise roda na thread-worker do teto; o cancel-check e a telemetria da camada
    LLM dependem de `current_task_id` chegar lá (copy_context)."""
    from backend.state import current_task_id
    vistos = []

    def _analise(details, ctx, *a, **k):
        vistos.append(current_task_id.get())
        return {"data": _dados(details["name"])}

    monkeypatch.setattr(runner_isolado, "analyze_repository", _analise)
    runner_isolado.analyze_file_runner(tid, "lista.txt", ["https://github.com/o/ctx"], [])
    assert vistos == [tid]
