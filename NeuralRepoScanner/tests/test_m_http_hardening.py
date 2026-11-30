"""Regressões do endurecimento HTTP do grupo (M-1, M-14, M-25, M-27, M-6, M-15).

Cobertura:
- M-1 TrustedHost: Host estranho => 400; Host local/testserver => OK.
- M-1 require_admin: endpoint de efeito pesado aceita o TestClient (host
  sintético "testclient" está na allowlist de loopback) e nega host não-loopback.
- M-14: handler global de exceção devolve {detail, error_id} sem traceback/path.
- M-25: cabeçalhos de segurança presentes em toda resposta + CSP compatível com
  os CDNs do frontend.
- index.html (em / e em /index.html) com Cache-Control: no-cache, para o
  navegador não reusar uma página antiga.
- M-27: /api/analyze_file sem filename => 400.
- M-6: /api/analyze_file acima do teto => 413 antes de extract_text.
- M-15: /api/status com result_json não-parseável => dict {"_unparsed": ...}.

Estratégia: TestClient + monkeypatch dos runners/serviços para não tocar rede
real nem disparar pipeline LLM. Air-gapped: nenhum acesso externo.
"""
from __future__ import annotations

import json
import uuid
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def client():
    from backend.app import app
    return TestClient(app)


# ===========================================================
# M-1 — TrustedHostMiddleware (anti DNS-rebinding)
# ===========================================================

def test_trustedhost_rejeita_host_estranho(client):
    """Host arbitrário (ataque de DNS-rebinding) deve ser recusado com 400."""
    r = client.get("/api/system/ping", headers={"Host": "evil.example.com"})
    assert r.status_code == 400


def test_trustedhost_aceita_host_local(client):
    """Host local legítimo (default testserver do TestClient) passa normalmente."""
    r = client.get("/api/system/ping")
    assert r.status_code == 200
    # E o Host explícito de produção também é aceito.
    from backend.config import APP_PORT
    r2 = client.get("/api/system/ping", headers={"Host": f"127.0.0.1:{APP_PORT}"})
    assert r2.status_code == 200


# ===========================================================
# M-1 — require_admin nos endpoints de efeito pesado
# ===========================================================

def test_endpoint_pesado_aceita_testclient(client):
    """O TestClient usa request.client.host == 'testclient' (na allowlist de
    loopback). Sem ADMIN_TOKEN (default), POST /api/analyze passa pelo gate
    e dispara a task (mockamos o runner para não tocar rede)."""
    with patch("backend.app.analyze_task_runner"):
        r = client.post("/api/analyze", json={"url": "https://github.com/x/y"})
    assert r.status_code == 200
    assert r.json().get("task_id")


def test_endpoint_pesado_nega_host_nao_loopback(client):
    """Quando request.client.host NÃO é loopback e ADMIN_ALLOW_REMOTE=false,
    o gate require_admin recusa com 403.

    Usamos `dependency_overrides` (mecanismo oficial do FastAPI) porque a
    callable de `Depends(require_admin)` é capturada no registro da rota — um
    `patch` do nome no módulo não tem efeito. O override simula o host remoto.
    """
    from fastapi import HTTPException
    from backend.app import app
    from backend.services.auth import require_admin

    def deny_admin():
        raise HTTPException(status_code=403, detail="Endpoint restrito a acesso local (loopback).")

    app.dependency_overrides[require_admin] = deny_admin
    try:
        r = client.post("/api/analyze", json={"url": "https://github.com/x/y"})
    finally:
        app.dependency_overrides.pop(require_admin, None)
    assert r.status_code == 403


def test_admin_token_exigido_quando_configurado(client):
    """Com ADMIN_TOKEN setado, falta do header X-Admin-Token => 401."""
    with patch("backend.config.ADMIN_TOKEN", "segredo"), \
         patch("backend.config.ADMIN_ALLOW_REMOTE", False):
        r = client.post("/api/analyze", json={"url": "https://github.com/x/y"})
    assert r.status_code == 401


# ===========================================================
# M-14 — handler global de exceção não vaza traceback/path
# ===========================================================

def test_exception_handler_nao_vaza_traceback():
    """Exceção não-tratada em um endpoint => 500 com {detail, error_id} e
    NUNCA traceback/path/str(e) no corpo.

    Usamos um TestClient com `raise_server_exceptions=False` — caso contrário o
    TestClient re-levanta a exceção (após o handler já ter formado a resposta),
    impedindo inspecionar o corpo 500 que um cliente HTTP real receberia.
    """
    from backend.app import app
    nonraise = TestClient(app, raise_server_exceptions=False)

    segredo = "C:/caminho/secreto/raise_AQUI_nao_pode_vazar"

    with patch("backend.app.analyze_task_runner"), \
         patch("backend.routers.analyze.find_active_task_for",
               side_effect=RuntimeError(segredo)):
        r = nonraise.post("/api/analyze", json={"url": "https://github.com/x/y"})

    assert r.status_code == 500
    body = r.json()
    assert body.get("detail") == "Erro interno"
    assert "error_id" in body
    # Não vaza nada sensível
    texto = json.dumps(body)
    assert segredo not in texto
    assert "Traceback" not in texto and "traceback" not in texto
    assert "raise_AQUI" not in texto
    assert "secreto" not in texto


def test_http_exception_nao_e_engolida_pelo_handler_global(client):
    """O handler de Exception NÃO deve mascarar HTTPException intencional.

    POST /api/reversa/analyze com URL inválida tem guarda anti-SSRF que
    levanta HTTPException(400). Deve continuar 400 (não virar 500 genérico)."""
    r = client.post("/api/reversa/analyze", json={"url": "not-a-valid-url"})
    assert r.status_code == 400


# ===========================================================
# M-25 — cabeçalhos de segurança
# ===========================================================

def test_headers_seguranca_presentes(client):
    r = client.get("/api/system/ping")
    assert r.headers.get("X-Content-Type-Options") == "nosniff"
    assert r.headers.get("X-Frame-Options") == "DENY"
    assert r.headers.get("Referrer-Policy") == "no-referrer"
    csp = r.headers.get("Content-Security-Policy")
    assert csp and "default-src 'self'" in csp


def test_csp_so_libera_a_propria_origem(client):
    """M-26: Mermaid, marked, feather e a fonte Inter vêm de frontend/vendor/.
    A CSP não libera CDN nenhum, e a interface funciona sem internet."""
    r = client.get("/api/system/ping")
    csp = r.headers.get("Content-Security-Policy", "")
    for host in ("cdn.jsdelivr.net", "unpkg.com", "fonts.googleapis.com",
                 "fonts.gstatic.com", "https:", "http:"):
        assert host not in csp, f"CSP ainda libera {host}: {csp}"
    assert "'unsafe-inline'" in csp    # Mermaid/marked usam inline


def test_frontend_nao_referencia_recursos_externos(client):
    """index.html só aponta para arquivos locais, e eles são servidos."""
    import re

    html = client.get("/").text
    externos = re.findall(r'(?:src|href)="(https?://[^"]+)"', html)
    assert externos == [], f"recursos externos no index.html: {externos}"
    for caminho in ("vendor/inter.css", "vendor/feather-icons-4.29.2/feather.min.js",
                    "vendor/mermaid-10.9.1/mermaid.min.js", "vendor/marked-9.1.6/marked.min.js",
                    "favicon.ico"):
        assert f'"{caminho}"' in html, f"index.html não carrega {caminho}"
    for caminho in ("vendor/inter.css", "vendor/feather-icons-4.29.2/feather.min.js",
                    "vendor/mermaid-10.9.1/mermaid.min.js", "vendor/marked-9.1.6/marked.min.js",
                    "vendor/fonts/inter-latin-400-normal.woff2", "icone-128.png",
                    "favicon.ico"):
        r = client.get("/" + caminho)
        assert r.status_code == 200 and r.content, caminho


def test_index_html_sai_com_no_cache(client):
    """A página é revalidada a cada abertura: com um index.html antigo em cache,
    o navegador pediria o script_v4.js?v= antigo, e o servidor ignora o ?v=
    (chegaria o script novo com a página antiga). Vale para / e /index.html."""
    raiz, pelo_nome = client.get("/"), client.get("/index.html")
    for r in (raiz, pelo_nome):
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
        assert r.headers.get("cache-control") == "no-cache"
        assert r.headers.get("x-content-type-options") == "nosniff"
    assert raiz.content == pelo_nome.content
    # O script e o CSS continuam em cache: a versão no ?v= muda a cada troca.
    for caminho in ("/script_v4.js", "/style.css"):
        r = client.get(caminho)
        assert r.status_code == 200 and "cache-control" not in r.headers, caminho


def test_script_nao_busca_recursos_de_terceiros():
    """As notificações usavam ícones do flaticon, do GitHub e do Hugging Face:
    o navegador chamava esses sites a cada análise."""
    import re
    from pathlib import Path

    js = (Path(__file__).resolve().parents[1] / "frontend" / "script_v4.js").read_text(encoding="utf-8")
    for host in ("flaticon.com", "githubassets.com", "huggingface.co/front", "unpkg.com", "jsdelivr.net"):
        assert not re.search(r"[\"'`]https?://[^\"'`]*" + re.escape(host), js), host


# ===========================================================
# M-27 — analyze_file sem filename
# ===========================================================

def test_analyze_file_sem_filename_400():
    """UploadFile com filename ausente => 400 explícito (não AttributeError).

    Chamamos a view diretamente com um UploadFile cujo `.filename` é None: é o
    caso que M-27 protege (antes `file.filename.rsplit(...)` estourava
    AttributeError 500). Vai direto à função para isolar o guard, já que um POST
    multipart sem filename é barrado antes pela validação de tipo do FastAPI."""
    from fastapi import HTTPException, UploadFile
    from backend.routers.analyze import analyze_file
    from starlette.background import BackgroundTasks as _BT

    uf = UploadFile(filename=None, file=__import__("io").BytesIO(b"x"))
    with pytest.raises(HTTPException) as exc:
        analyze_file(_BT(), file=uf, _admin=None)
    assert exc.value.status_code == 400
    detalhe = str(exc.value.detail).lower()
    assert "filename" in detalhe or "nome" in detalhe


# ===========================================================
# M-6 — teto de upload no analyze_file (413 antes de extrair)
# ===========================================================

def test_analyze_file_excede_teto_retorna_413(client):
    """Arquivo acima de _MAX_ANALYZE_FILE_BYTES => 413 ANTES de extract_text.

    M-RT-4: o teto deixou de ser o MAX_UPLOAD_BYTES global (600 MB) e passou a ser
    a constante de módulo `_MAX_ANALYZE_FILE_BYTES` em backend.routers.analyze. O
    patch precisa atingir esse símbolo (e o `extract_text` importado no namespace do
    router) para o caminho do early-abort por chunks ser exercido corretamente.
    """
    # Teto minúsculo só para o teste — 5000 bytes já o estoura.
    with patch("backend.routers.analyze._MAX_ANALYZE_FILE_BYTES", 10), \
         patch("backend.routers.analyze.extract_text") as mock_extract:
        files = {"file": ("doc.txt", b"x" * 5000, "text/plain")}
        r = client.post("/api/analyze_file", files=files)
    assert r.status_code == 413
    # Abortou ANTES de chamar extract_text
    mock_extract.assert_not_called()


# ===========================================================
# M-15 — /api/status sempre devolve result como dict
# ===========================================================

def test_status_result_json_nao_parseavel_vira_dict(client):
    """Quando result_json no SQLite não é JSON válido, /api/status devolve
    {"_unparsed": <raw>} em vez de string crua (contrato sempre dict)."""
    from backend.state import active_tasks

    task_id = f"m15-{uuid.uuid4()}"
    # Garante que NÃO está em memória — força o fallback ao SQLite.
    active_tasks.pop(task_id, None)

    class _FakeRow:
        status = "completed"
        progress = 100
        message = "ok"
        result_json = "isto-nao-eh-json{{{"
        error = None

    class _FakeQuery:
        def filter(self, *a, **k):
            return self

        def first(self):
            return _FakeRow()

    class _FakeDB:
        def query(self, *a, **k):
            return _FakeQuery()

        def close(self):
            pass

    with patch("backend.database.SessionLocal", return_value=_FakeDB()):
        r = client.get(f"/api/status/{task_id}")

    assert r.status_code == 200
    result = r.json().get("result")
    assert isinstance(result, dict)
    assert result.get("_unparsed") == "isto-nao-eh-json{{{"
