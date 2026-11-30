"""Etapa 4 (runners) — ciclo de vida das tasks de background e upload de .doc.

Achados:
- data-routers#14: `cleanup_old_background_tasks` nunca apagava tasks 'cancelled'
  (231 linhas acumuladas na cópia do banco) e apagava tasks até ~1 dia ANTES dos 7 dias:
  o limite ia como texto ISO com 'T' e o ORM grava 'YYYY-MM-DD HH:MM:SS' — como
  ' ' < 'T', toda linha do dia do corte contava como mais velha.
- data-routers#15: a varredura do TTL em GET /api/status iterava
  `_completed_task_seen_at` sem trava enquanto outra requisição inseria nele —
  'dictionary changed size during iteration' (HTTP 500).
- data-routers#16: tasks 'cancelled' nunca iniciavam o TTL e ficavam em
  `active_tasks` (com o `repos`/`result` inteiro) até reiniciar o servidor.
- data-routers#18: '.doc' estava na lista de formatos de /api/analyze_file, mas um
  .doc de verdade (Word 97-2003, OLE2) sempre falhava com
  'Erro ao ler DOCX: File is not a zip file'.
"""
from __future__ import annotations

import datetime
import io
import threading
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker


# ---------------------------------------------------------------------------
# data-routers#14 — limpeza de tasks antigas
# ---------------------------------------------------------------------------

@pytest.fixture
def banco_tasks(tmp_path, monkeypatch):
    import backend.database as db_mod
    engine = create_engine(f"sqlite:///{tmp_path / 'tasks.db'}", connect_args={"check_same_thread": False})
    db_mod.Base.metadata.create_all(bind=engine)
    monkeypatch.setattr(db_mod, "engine", engine)
    return engine, sessionmaker(bind=engine, autoflush=False, autocommit=False)


def _agora() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def _inserir_orm(sessao, task_id: str, status: str, idade_dias: float) -> None:
    import backend.database as db_mod
    quando = _agora() - datetime.timedelta(days=idade_dias)
    db = sessao()
    try:
        db.add(db_mod.BackgroundTask(task_id=task_id, status=status, created_at=quando, updated_at=quando))
        db.commit()
    finally:
        db.close()


def _inserir_iso_t(engine, task_id: str, status: str, idade_dias: float) -> None:
    """Formato que o recover_interrupted_tasks antigo gravava ('T' + fuso)."""
    quando = (_agora() - datetime.timedelta(days=idade_dias)).isoformat()
    with engine.connect() as conn:
        conn.execute(text("INSERT INTO background_tasks (task_id, status, progress, message, result_json, error, "
                          "created_at, updated_at) VALUES (:t, :s, 0, '', '', '', :q, :q)"),
                     {"t": task_id, "s": status, "q": quando})
        conn.commit()


def _ids(engine) -> set:
    with engine.connect() as conn:
        return {r[0] for r in conn.execute(text("SELECT task_id FROM background_tasks"))}


def test_cleanup_apaga_todos_os_terminais_antigos_e_so_eles(banco_tasks):
    from backend.database import cleanup_old_background_tasks
    engine, sessao = banco_tasks
    # Mesmo dia do corte (6,5 dias): antes era apagado quase 1 dia antes da hora.
    _inserir_orm(sessao, "jovem-completed", "completed", 6.5)
    _inserir_orm(sessao, "jovem-error", "error", 6.5)
    _inserir_orm(sessao, "jovem-cancelled", "cancelled", 6.5)
    _inserir_orm(sessao, "recente", "completed", 2)
    _inserir_orm(sessao, "velho-completed", "completed", 10)
    _inserir_orm(sessao, "velho-interrupted", "interrupted", 10)
    _inserir_orm(sessao, "velho-cancelled", "cancelled", 30)
    _inserir_orm(sessao, "velho-running", "running", 30)  # não terminal: fica
    _inserir_iso_t(engine, "velho-t", "interrupted", 10)
    _inserir_iso_t(engine, "jovem-t", "interrupted", 6.5)

    removidas = cleanup_old_background_tasks(days=7)

    assert _ids(engine) == {"jovem-completed", "jovem-error", "jovem-cancelled", "recente",
                            "velho-running", "jovem-t"}
    assert removidas == 4


def test_recover_interrupted_grava_no_formato_do_orm(banco_tasks):
    from backend.database import recover_interrupted_tasks
    engine, sessao = banco_tasks
    _inserir_orm(sessao, "rodando", "running", 0.1)
    assert recover_interrupted_tasks() == 1
    with engine.connect() as conn:
        status, bruto = conn.execute(text("SELECT status, updated_at FROM background_tasks")).one()
    assert status == "interrupted"
    assert "T" not in str(bruto) and "+" not in str(bruto), bruto  # mesmo formato do ORM
    import backend.database as db_mod
    db = sessao()
    try:
        lido = db.query(db_mod.BackgroundTask).one().updated_at
    finally:
        db.close()
    assert abs((lido - _agora().replace(tzinfo=None)).total_seconds()) < 60


# ---------------------------------------------------------------------------
# data-routers#16 — tasks canceladas também saem da memória (TTL)
# ---------------------------------------------------------------------------

@pytest.fixture
def ttl_curto(monkeypatch):
    import backend.routers.analyze as analyze_mod
    monkeypatch.setattr(analyze_mod, "_COMPLETED_TTL_SECONDS", 0, raising=False)


def _nova_task(status: str = "pending") -> str:
    from backend.state import active_tasks
    tid = f"t-etapa4-ttl-{uuid.uuid4().hex[:8]}"
    active_tasks[tid] = {"status": status, "progress": 0, "message": "m", "result": None, "error": None,
                         "repos": {"https://github.com/o/r": {"status": "done", "data": {"x": 1}}}}
    return tid


def _expirar(tid: str) -> None:
    """Envelhece a 1ª leitura da task e força a varredura (outra consulta qualquer)."""
    from backend.routers.analyze import get_task_status
    from backend.state import _completed_task_seen_at
    if tid in _completed_task_seen_at:
        _completed_task_seen_at[tid] -= datetime.timedelta(hours=1)
    try:
        get_task_status(f"inexistente-{uuid.uuid4().hex[:6]}")
    except Exception:
        pass  # 404 esperado — só queremos a varredura


def test_task_cancelada_e_encerrada_pelo_runner_sai_da_memoria():
    import backend.app as app_mod
    from backend.routers.analyze import cancel_task, get_task_status
    from backend.state import active_tasks

    tid = _nova_task()
    try:
        assert cancel_task(tid)["cancelled"] is True
        app_mod._cancelada_antes_de_iniciar(tid)  # o runner vê o cancel e encerra
        assert get_task_status(tid)["status"] == "cancelled"
        _expirar(tid)
        assert tid not in active_tasks, "task cancelada ficou para sempre em active_tasks"
    finally:
        active_tasks.pop(tid, None)


def test_task_cancelada_com_runner_ainda_rodando_nao_sai_da_memoria():
    """Cancelamento cooperativo: o runner ainda está na chamada LLM. Se a task sumisse
    de active_tasks, is_cancelled() viraria False e o runner GRAVARIA o resultado."""
    from backend.routers.analyze import cancel_task, get_task_status
    from backend.state import active_tasks, is_cancelled

    tid = _nova_task("running")
    try:
        assert cancel_task(tid)["cancelled"] is True
        assert get_task_status(tid)["status"] == "cancelled"
        _expirar(tid)
        assert tid in active_tasks and is_cancelled(tid)
        # O runner termina (qualquer status final é coagido a 'cancelled')...
        from backend.state import atualizar_task
        atualizar_task(tid, {"status": "completed", "progress": 100})
        get_task_status(tid)
        _expirar(tid)
        assert tid not in active_tasks  # ...e só então o TTL a remove
    finally:
        active_tasks.pop(tid, None)


def test_task_concluida_continua_saindo_pelo_ttl():
    from backend.routers.analyze import get_task_status
    from backend.state import active_tasks
    tid = _nova_task("completed")
    try:
        get_task_status(tid)
        _expirar(tid)
        assert tid not in active_tasks
    finally:
        active_tasks.pop(tid, None)


# ---------------------------------------------------------------------------
# data-routers#15 — varredura do TTL concorrente com a 1ª leitura de outra task
# ---------------------------------------------------------------------------

class _DictComIntruso(dict):
    """Dict do TTL cujo `items()` para no meio da iteração e deixa OUTRA thread fazer a
    1ª leitura de uma task recém-finalizada (a inserção concorrente do bug). Torna a
    corrida determinística — no servidor real ela depende do escalonador (rara)."""

    def items(self):
        intruso, self.intruso = getattr(self, "intruso", None), None
        for i, par in enumerate(dict.items(self)):
            yield par
            if i == 0 and intruso is not None:
                t = threading.Thread(target=intruso)
                t.start()
                t.join(0.5)  # com a trava, a outra requisição espera a varredura acabar
                self.thread_intrusa = t


def test_status_concorrente_nao_estoura_dict_changed_size(monkeypatch):
    import backend.routers.analyze as analyze_mod
    import backend.state as state_mod
    from backend.routers.analyze import get_task_status
    from backend.state import active_tasks

    agora = _agora()
    dic = _DictComIntruso({"antiga-1": agora, "antiga-2": agora})
    monkeypatch.setattr(state_mod, "_completed_task_seen_at", dic)
    monkeypatch.setattr(analyze_mod, "_completed_task_seen_at", dic)

    nova = _nova_task("completed")
    erros_intruso: list = []

    def _primeira_leitura_de_outra_task():
        try:
            get_task_status(nova)  # insere `nova` no dict do TTL
        except Exception as e:  # pragma: no cover - diagnóstico
            erros_intruso.append(repr(e))

    dic.intruso = _primeira_leitura_de_outra_task
    alvo = _nova_task("completed")
    try:
        assert get_task_status(alvo)["status"] == "completed"  # antes: RuntimeError -> 500
        getattr(dic, "thread_intrusa").join(5)
        assert erros_intruso == []
        assert nova in dic and alvo in dic  # as duas 1ªs leituras iniciaram o TTL
    finally:
        active_tasks.pop(nova, None)
        active_tasks.pop(alvo, None)


# ---------------------------------------------------------------------------
# data-routers#18 — .doc legado (OLE2) tem mensagem clara
# ---------------------------------------------------------------------------

_OLE2 = bytes.fromhex("D0CF11E0A1B11AE1") + b"\x00" * 504 + b"https://github.com/owner/repo " * 4


@pytest.fixture
def client(monkeypatch):
    from fastapi.testclient import TestClient
    import backend.app as app_mod
    monkeypatch.setattr(app_mod, "analyze_file_runner", lambda *a, **k: None)
    return TestClient(app_mod.app)


def test_upload_de_doc_legado_explica_que_nao_e_suportado(client):
    r = client.post("/api/analyze_file", files={"file": ("legado.doc", io.BytesIO(_OLE2), "application/msword")})
    assert r.status_code == 400, r.text
    detalhe = r.json()["detail"]
    assert "zip" not in detalhe.lower(), detalhe
    assert ".doc" in detalhe and ".docx" in detalhe and "97-2003" in detalhe, detalhe


def test_formato_nao_suportado_nao_anuncia_doc(client):
    r = client.post("/api/analyze_file", files={"file": ("x.rtf", io.BytesIO(b"texto qualquer"), "text/rtf")})
    assert r.status_code == 400
    detalhe = r.json()["detail"]
    assert ".docx" in detalhe and ".doc," not in detalhe and not detalhe.rstrip().endswith(".doc"), detalhe


def test_docx_renomeado_para_doc_continua_aceito(client):
    import docx
    buf = io.BytesIO()
    d = docx.Document()
    d.add_paragraph("Veja https://github.com/owner/repo para detalhes.")
    d.save(buf)
    r = client.post("/api/analyze_file", files={"file": ("renomeado.doc", io.BytesIO(buf.getvalue()), "application/msword")})
    assert r.status_code == 200, r.text
    assert r.json()["urls"] == ["https://github.com/owner/repo"]
