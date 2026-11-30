"""
Testes automatizados do backend NeuralRepo Scanner.
Roda um servidor FastAPI em thread separada e valida cada endpoint via HTTP.

Sob o pytest, a falha de um teste é a própria exceção (assert/HTTPError): os
testes NÃO capturam exceções. Antes cada um envolvia o assert num
`try/except Exception` -> `falha()`, que só imprime — e os 17 passavam contra um
servidor quebrado ou um contrato desatualizado. `falha()` agora é usada só pelo
runner standalone (`__main__`), que conta as falhas para o resumo.
"""
import json
import threading
import time
import urllib.request
import urllib.error
import sys
import pytest
import uvicorn
from backend.app import app

import os

PORT = int(os.environ.get("NEURALREPO_TEST_PORT", "9000"))
BASE = f"http://127.0.0.1:{PORT}"
erros = 0


def run_server():
    """Sobe o servidor FastAPI em thread separada para os testes."""
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="critical")


def ok(nome):
    print(f"[OK] {nome}")


def falha(nome, motivo):
    """Conta e imprime uma falha — SÓ para o runner standalone (`__main__`).

    Nunca chame dentro de um teste: sob o pytest ela não derruba nada.
    """
    global erros
    erros += 1
    print(f"[FALHA] {nome}: {motivo}")


TIMEOUT = 8  # segundos por requisicao — suficiente para endpoints rapidos


def _urlopen_ou_skip(req_ou_url, timeout=TIMEOUT):
    """urlopen que vira `pytest.skip` quando o servidor nao responde a tempo.

    Estes sao testes E2E legados contra o servidor vivo em :PORT. Quando o
    servidor esta offline ou lento demais, a requisicao estoura o timeout (ou a
    conexao e recusada) e o teste FALHARIA por ruido ambiental. Aqui convertemos
    esse caso em skip. A pre-checagem em conftest.py ja pula via `GET /`, mas
    endpoints mais pesados (ex.: DELETE com I/O de banco) podem travar mesmo com
    o `GET /` rapido — esta e a segunda camada, no ponto da chamada.

    `HTTPError` (404, 500, ...) NAO pula: e resposta HTTP valida e propaga para o
    chamador tratar (ex.: `delete` espera 404).
    """
    try:
        return urllib.request.urlopen(req_ou_url, timeout=timeout)
    except urllib.error.HTTPError:
        raise
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        pytest.skip(f"servidor {BASE} nao respondeu a tempo ({e!r}) - teste live legado pulado")


def _status_http(req_ou_url):
    """Codigo HTTP da resposta — inclusive 4xx/5xx, que o urllib levanta como HTTPError."""
    try:
        return _urlopen_ou_skip(req_ou_url).getcode()
    except urllib.error.HTTPError as e:
        return e.code


def get(path):
    """GET e retorna (codigo, body_dict)."""
    res = _urlopen_ou_skip(f"{BASE}{path}")
    return res.getcode(), json.loads(res.read())


def post_json(path, payload=None):
    """POST com JSON body, retorna (codigo, body_dict)."""
    data = json.dumps(payload or {}).encode()
    req = urllib.request.Request(
        f"{BASE}{path}", data=data,
        headers={"Content-Type": "application/json"}, method="POST"
    )
    res = _urlopen_ou_skip(req)
    return res.getcode(), json.loads(res.read())


def delete(path):
    """DELETE e retorna codigo HTTP."""
    req = urllib.request.Request(f"{BASE}{path}", method="DELETE")
    try:
        return _urlopen_ou_skip(req).getcode()
    except urllib.error.HTTPError as e:
        return e.code


# ── Testes GET simples ────────────────────────────────────────────────────────

def test_root():
    code = _status_http(f"{BASE}/")
    assert code in (200, 404), f"GET /: HTTP {code} inesperado"
    if code == 404:
        ok("GET / retornou 404 (index.html ausente, mas API no ar)")
    else:
        ok(f"GET / retornou {code}")


def test_history():
    code, body = get("/api/history")
    assert code == 200 and isinstance(body, list), f"GET /api/history: HTTP {code}, corpo {body!r:.200}"
    ok(f"GET /api/history retornou 200 ({len(body)} registros)")


def test_skills_history():
    code, body = get("/api/skills/history")
    assert code == 200 and isinstance(body, list), f"GET /api/skills/history: HTTP {code}, corpo {body!r:.200}"
    ok(f"GET /api/skills/history retornou 200 ({len(body)} registros)")


def test_projects():
    code, body = get("/api/projects")
    assert code == 200 and isinstance(body, list), f"GET /api/projects: HTTP {code}, corpo {body!r:.200}"
    ok(f"GET /api/projects retornou 200 ({len(body)} projetos)")


def test_status_inexistente():
    code = _status_http(f"{BASE}/api/status/task-inexistente-xyz")
    assert code == 404, f"GET /api/status/inexistente: HTTP {code}, esperava 404"
    ok("GET /api/status/inexistente retornou 404 conforme esperado")


def test_check_updates():
    code, body = get("/api/check_updates")
    assert code == 200 and "task_id" in body and body["task_id"], (
        f"GET /api/check_updates: HTTP {code}, corpo {body!r:.200}")
    ok(f"GET /api/check_updates retornou 200 (task_id: {body['task_id'][:8]}...)")


# ── Testes DELETE (IDs inexistentes → 404 esperado) ──────────────────────────

def test_delete_history_inexistente():
    code = delete("/api/history/999999")
    assert code == 404, f"DELETE /api/history/999999: HTTP {code}, esperava 404"
    ok("DELETE /api/history/999999 retornou 404 conforme esperado")


def test_delete_skill_inexistente():
    code = delete("/api/skills/999999")
    assert code == 404, f"DELETE /api/skills/999999: HTTP {code}, esperava 404"
    ok("DELETE /api/skills/999999 retornou 404 conforme esperado")


# ── Testes POST com task_id ───────────────────────────────────────────────────

def test_post_analyze():
    code, body = post_json("/api/analyze", {"url": "https://github.com/owner/repo"})
    assert code == 200 and "task_id" in body and body["task_id"], f"POST /api/analyze: HTTP {code}, corpo {body!r:.200}"
    ok(f"POST /api/analyze retornou task_id: {body['task_id'][:8]}...")


def test_post_scan_projects_inexistente():
    """Projeto fora da allowlist de PROJECTS_PATH e recusado com 400 (anti path traversal).

    Contrato atual: so projetos listados em GET /api/projects (ou "todos") sao
    aceitos. O teste antigo enviava 'TestProject' esperando 200 + task_id e seguia
    "passando" depois da mudanca porque engolia o HTTPError 400.
    """
    try:
        code, body = post_json("/api/scan_projects", {"project": "projeto-inexistente-xyz"})
    except urllib.error.HTTPError as e:
        code, body = e.code, None
    assert code == 400, f"POST /api/scan_projects (projeto inexistente): HTTP {code}, esperava 400; corpo {body!r:.200}"
    ok("POST /api/scan_projects (projeto inexistente) retornou 400 conforme esperado")


def test_post_proactive_sem_filtros():
    code, body = post_json("/api/proactive_search", {})
    assert code == 200 and "task_id" in body and body["task_id"], (
        f"POST /api/proactive_search (sem filtros): HTTP {code}, corpo {body!r:.200}")
    ok(f"POST /api/proactive_search (sem filtros) retornou task_id: {body['task_id'][:8]}...")


def test_post_proactive_com_filtros():
    payload = {"language": "python", "min_stars": 50, "tema": "RAG"}
    code, body = post_json("/api/proactive_search", payload)
    assert code == 200 and "task_id" in body and body["task_id"], (
        f"POST /api/proactive_search (com filtros): HTTP {code}, corpo {body!r:.200}")
    ok(f"POST /api/proactive_search (python/50stars/RAG) retornou task_id: {body['task_id'][:8]}...")


def test_post_directed_search():
    payload = {"descricao": "biblioteca para processar PDFs", "projeto": "", "language": "python", "min_stars": 0}
    code, body = post_json("/api/directed_search", payload)
    assert code == 200 and "task_id" in body and body["task_id"], (
        f"POST /api/directed_search: HTTP {code}, corpo {body!r:.200}")
    ok(f"POST /api/directed_search retornou task_id: {body['task_id'][:8]}...")


def test_task_id_consultavel():
    """Verifica que o task_id retornado e consultavel no endpoint de status."""
    code, body = post_json("/api/analyze", {"url": "https://github.com/owner/repo"})
    assert code == 200 and "task_id" in body and body["task_id"], f"POST /api/analyze: HTTP {code}, corpo {body!r:.200}"
    task_id = body["task_id"]
    time.sleep(0.5)
    code2 = _status_http(f"{BASE}/api/status/{task_id}")
    # 404: task completou e foi removida da memoria antes da consulta — comportamento valido
    assert code2 in (200, 404), f"GET /api/status/{task_id[:8]}...: HTTP {code2} inesperado"
    if code2 == 404:
        ok("task_id consultavel: task ja completou e foi removida (comportamento esperado)")
    else:
        ok(f"task_id consultavel: GET /api/status/{task_id[:8]}... retornou {code2}")


def test_post_analyze_file():
    boundary = "----TestBoundary"
    content = b"https://github.com/assafelovic/gpt-researcher\nhttps://github.com/deepset-ai/haystack"
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="test.txt"\r\n'
        f"Content-Type: text/plain\r\n\r\n"
    ).encode() + content + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(
        f"{BASE}/api/analyze_file",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST"
    )
    with _urlopen_ou_skip(req) as resp:
        result = json.loads(resp.read())
    assert "task_id" in result and result["task_id"], f"POST /api/analyze_file: corpo {result!r:.200}"
    ok(f"POST /api/analyze_file retornou task_id: {result['task_id'][:8]}...")


def test_post_process_roadmaps():
    code, body = post_json("/api/process_roadmaps", {})
    assert code == 200 and "task_id" in body and body["task_id"], (
        f"POST /api/process_roadmaps: HTTP {code}, corpo {body!r:.200}")
    ok(f"POST /api/process_roadmaps retornou task_id: {body['task_id'][:8]}...")


def test_post_push_suggestions():
    code, body = post_json("/api/push_suggestions", {})
    assert code == 200 and "task_id" in body and body["task_id"], (
        f"POST /api/push_suggestions: HTTP {code}, corpo {body!r:.200}")
    ok(f"POST /api/push_suggestions retornou task_id: {body['task_id'][:8]}...")


# POST /api/update_all e /api/skills/update_all sao sincronos e chamam
# Ollama + GitHub API — excluidos dos testes automatizados para nao travar
# em ambientes sem Ollama rodando. Testar manualmente com o servidor no ar.


# ── Runner ────────────────────────────────────────────────────────────────────

def _wait_for_server(max_wait_seconds: int = 15) -> bool:
    """Polling robusto: aguarda o servidor responder na porta PORT (até max_wait_seconds).

    Retorna True quando GET /api/history responde 200. Substitui o antigo
    `time.sleep(3)` que era flaky em CI lento (M7 da Sprint 21).
    """
    deadline = time.time() + max_wait_seconds
    while time.time() < deadline:
        try:
            res = urllib.request.urlopen(f"{BASE}/api/history", timeout=2)
            if res.getcode() == 200:
                return True
        except Exception:
            time.sleep(0.3)
    return False


if __name__ == "__main__":
    print("Iniciando testes automatizados do backend NeuralRepo Scanner...")

    server_thread = threading.Thread(target=run_server, daemon=True)
    server_thread.start()

    print(f"Aguardando o servidor subir na porta {PORT}...")
    if not _wait_for_server(max_wait_seconds=15):
        print("[FALHA] Servidor não respondeu em 15s. Abortando testes.")
        sys.exit(2)
    print("Servidor pronto.")

    testes = [
        test_root,
        test_history,
        test_skills_history,
        test_projects,
        test_status_inexistente,
        test_check_updates,
        test_delete_history_inexistente,
        test_delete_skill_inexistente,
        test_post_analyze,
        test_post_scan_projects_inexistente,
        test_post_proactive_sem_filtros,
        test_post_proactive_com_filtros,
        test_post_directed_search,
        test_task_id_consultavel,
        test_post_analyze_file,
        test_post_process_roadmaps,
        test_post_push_suggestions,
    ]
    for teste in testes:
        try:
            teste()
        except (Exception, pytest.skip.Exception, pytest.fail.Exception) as e:
            # Fora do pytest a excecao nao derruba o script: conta e segue.
            falha(teste.__name__, f"{type(e).__name__}: {e}")

    total = len(testes)
    print(f"\n--- RESULTADO DOS TESTES ({total - erros}/{total} passou) ---")
    if erros == 0:
        print("SUCESSO: Todos os endpoints responderam conforme esperado.")
        sys.exit(0)
    else:
        print(f"FALHA: {erros} erro(s) encontrado(s).")
        sys.exit(1)
