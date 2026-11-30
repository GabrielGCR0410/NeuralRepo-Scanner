"""Etapa 3 — testes dos pedidos cruzados resolvidos na integração."""
from __future__ import annotations


def test_refino_nativo_marca_o_modelo_como_local(monkeypatch):
    """Pedido cruzado do agente `llm` (llm-analyzer#13): o refino do pseudo-C do
    Ghidra passa local_model_hint=True — o binário do usuário nunca vai à nuvem."""
    import backend.llm_analyzer as A
    from backend.unpackers.decompilers import llm_refiner

    recebidos: dict = {}

    def _fake(prompt, model=None, num_predict=3000, local_model_hint=None):
        recebidos["hint"] = local_model_hint
        return "int main(void) { return 0; }"

    monkeypatch.setattr(A, "_call_ollama_text", _fake)
    llm_refiner._default_llm_call("pseudo", model="qualquer-modelo-desconhecido")
    assert recebidos["hint"] is True


def test_checklist_do_benchmark_desembrulha_objeto_em_lista(monkeypatch):
    """Pedido cruzado do agente `llm` (llm-providers#6): o checklist de segurança do
    benchmark aceita o objeto pedido embrulhado em `[...]` em vez de descartá-lo, e
    continua 'indisponivel' para formatos sem base (lista de vários itens, string)."""
    import backend.reversa_agents as ra
    from backend.services import skill_ab_benchmark as bench

    resposta = {"success": True, "data": [{"checks": {"validacao_input": True}, "cortes": ["removeu try/except"]}]}
    monkeypatch.setattr(ra, "_call_ollama", lambda *a, **k: resposta)
    out = bench.checklist_seguranca([("app.py", "print(1)")])
    assert out["status"] == "ok"
    assert out["checks"] == {"validacao_input": True}
    assert out["cortes"] == ["removeu try/except"]

    monkeypatch.setattr(ra, "_call_ollama", lambda *a, **k: {"success": True, "data": ["a", "b"]})
    assert bench.checklist_seguranca([("app.py", "print(1)")])["status"] == "indisponivel"


def test_check_updates_recusa_origem_estrangeira_e_aceita_a_propria_ui():
    """Pedido cruzado do agente `runners` (data-routers#5): GET /api/check_updates
    dispara um trabalho pesado (GitHub para todo o histórico) e estava fora do
    require_admin — a guarda CSRF de security#2 não o cobria."""
    from fastapi.testclient import TestClient

    import backend.app as app_module
    from backend.state import active_tasks

    antes = set(active_tasks)
    client = TestClient(app_module.app)
    r = client.get("/api/check_updates", headers={"Origin": "https://site-malicioso.example",
                                                   "Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403
    assert set(active_tasks) == antes  # nada foi disparado

    r2 = client.get("/api/check_updates", headers={"Sec-Fetch-Site": "same-origin"})
    assert r2.status_code == 200
    for tid in set(active_tasks) - antes:
        active_tasks.pop(tid, None)


def test_hook_de_segredos_explica_o_bloqueio_num_console_cp1252(tmp_path):
    """Guarda: o hook de segredos roda com stderr em cp1252 no Windows (pre-commit/
    console). O emoji do relatório sai como escape (errors='backslashreplace', padrão
    do stderr do Python) e a mensagem 'Commit BLOQUEADO' continua chegando ao usuário.
    (A falha vista na integração da etapa 3 era só a decodificação no TESTE.)"""
    import os
    import subprocess
    import sys
    from pathlib import Path

    script = Path(__file__).resolve().parent.parent / "scripts" / "check_critical_secrets.py"
    vazado = tmp_path / "vazado.py"
    vazado.write_text('CHAVE = "AKIA' + "ABCDEFGHIJKLMNOP" + '"\n', encoding="utf-8")
    env = {**os.environ, "PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"}
    r = subprocess.run([sys.executable, str(script), str(vazado)], capture_output=True,
                       encoding="cp1252", errors="replace", env=env, timeout=60)
    assert r.returncode == 1
    assert "UnicodeEncodeError" not in r.stderr
    assert "BLOQUEADO" in r.stderr


def _zip_minimo() -> bytes:
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("main.py", "print('ok')\n")
    return buf.getvalue()


def test_upload_respeita_a_reserva_formal_do_workspace(monkeypatch):
    """Pedido cruzado dos agentes brokers_arquivos/router_frontend (vcs-sources#11):
    o upload registra a reserva do workspace (reservar_workspace) e um novo upload
    com o mesmo nome, enquanto a task reservante está ativa, recebe 409 sem apagar
    a pasta — mesmo quando só a reserva formal o protege."""
    from pathlib import Path

    from fastapi.testclient import TestClient

    import backend.app as app_module
    import backend.archive_handler as ah
    import backend.reversa_orchestrator as ro
    from backend.state import active_tasks

    monkeypatch.setattr(app_module, "_local_scan_runner", lambda *a, **k: None)
    client = TestClient(app_module.app)

    r1 = client.post("/api/reversa/upload_archive",
                     files={"file": ("reserva_teste.zip", _zip_minimo(), "application/zip")})
    assert r1.status_code == 200, r1.text
    tid = r1.json()["task_id"]
    pasta = Path(r1.json()["extracted_dir"])
    assert ah._task_que_reservou(pasta) == tid  # a reserva foi registrada

    # Só a reserva formal protege: a task ativa não tem o campo upload_dir.
    active_tasks[tid] = {"status": "running", "progress": 10}
    sentinela = pasta / "ainda_lendo.txt"
    sentinela.write_text("scan em andamento", encoding="utf-8")
    try:
        r2 = client.post("/api/reversa/upload_archive",
                         files={"file": ("reserva_teste.zip", _zip_minimo(), "application/zip")})
        assert r2.status_code == 409, r2.text
        assert sentinela.exists()  # a pasta em uso não foi apagada
    finally:
        active_tasks.pop(tid, None)
        assert Path(ro.get_default_orchestrator().workspace_dir) in pasta.parents


def test_reversa_analyze_deduplica_so_contra_outro_pipeline_reversa(monkeypatch):
    """Pedido cruzado do agente `runners` (reversa-router#6 / xcut-contracts#7): uma
    análise RÁPIDA ativa da mesma URL não bloqueia o /api/reversa/analyze; um
    pipeline Reversa ativo, sim. E a task nasce com o alvo (fecha a janela 'pending')."""
    from fastapi.testclient import TestClient

    import backend.app as app_module
    import backend.routers.reversa as rev
    from backend.state import active_tasks, campos_de_alvo

    monkeypatch.setattr(rev, "_reversa_url_runner", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(app_module, "_reversa_url_runner", lambda *a, **k: None)
    url = "https://github.com/acme/projeto-dedup"
    client = TestClient(app_module.app)
    criadas: list[str] = []
    try:
        active_tasks["t-rapida"] = {"status": "running", **campos_de_alvo(url, "analyze")}
        r = client.post("/api/reversa/analyze", json={"url": url, "acknowledged_size_warning": True})
        assert r.status_code == 200, r.text
        assert r.json()["dedup"] is False  # análise rápida não é um pipeline Reversa
        nova = r.json()["task_id"]
        criadas.append(nova)
        assert active_tasks[nova].get("target_kinds") == ["reversa"]

        r2 = client.post("/api/reversa/analyze", json={"url": url + ".git", "acknowledged_size_warning": True})
        assert r2.json()["dedup"] is True and r2.json()["task_id"] == nova
    finally:
        for tid in ["t-rapida", *criadas]:
            active_tasks.pop(tid, None)
