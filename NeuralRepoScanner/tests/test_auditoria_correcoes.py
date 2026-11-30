"""Regressão das correções da auditoria de segurança.

Cada bloco aqui trava um achado que foi corrigido, para que ele não volte:

- A1 (alta): endpoints de escrita/efeito pesado exigem `require_admin` (fecha
      CSRF e acesso sem token quando o servidor é exposto).
- A2 (alta): a denylist de `authorize_path` protege o sistema de arquivos
      também em POSIX (antes era montada só de variáveis do Windows e ficava
      VAZIA no Linux do Dockerfile).
- A3 (média): o processo se recusa a subir com `ADMIN_ALLOW_REMOTE=true` e um
      `ADMIN_TOKEN` vazio/fraco.
- A4 (média): `csv_to_html.py` escapa os campos do CSV e valida o esquema das
      URLs.
- A5 (baixa): o IP de tailnet saiu dos defaults versionados.

Air-gapped: nada aqui toca a rede. O que precisa de processo próprio (A3, que é
validado no import de `backend.config`) roda em subprocesso.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

V1 = Path(__file__).resolve().parent.parent


@pytest.fixture
def client_admin():
    """TestClient da app real.

    O host sintético do TestClient ("testclient") está na allowlist de loopback e
    o cliente não manda `Sec-Fetch-Site`, então `require_admin` o trata como o
    uso local legítimo — é assim que o resto da suíte exercita estes endpoints.
    """
    from backend.app import app

    return TestClient(app)


@pytest.fixture(autouse=True)
def _isola_estado_global():
    """Snapshot/restore do estado mutável de módulo (a suíte roda em ordem aleatória)."""
    from backend.routers import reversa as r

    roots = set(getattr(r, "_RUNTIME_ALLOWED_ROOTS", set()))
    deny = list(getattr(r, "_AUTHORIZE_DENYLIST", []))
    conteineres = list(getattr(r, "_AUTHORIZE_CONTAINER_ROOTS", []))
    yield
    if hasattr(r, "_RUNTIME_ALLOWED_ROOTS"):
        r._RUNTIME_ALLOWED_ROOTS.clear()
        r._RUNTIME_ALLOWED_ROOTS.update(roots)
    if hasattr(r, "_AUTHORIZE_DENYLIST"):
        r._AUTHORIZE_DENYLIST[:] = deny
    if hasattr(r, "_AUTHORIZE_CONTAINER_ROOTS"):
        r._AUTHORIZE_CONTAINER_ROOTS[:] = conteineres


# ===========================================================================
# A1 — superfície de escrita fechada por require_admin
# ===========================================================================

# Rotas que alteram estado ou disparam trabalho pesado. Todas devem passar por
# `require_admin`, que é quem concentra loopback + anti-CSRF + token.
ROTAS_DE_ESCRITA_PROTEGIDAS = {
    ("POST", "/api/analyze"),
    ("POST", "/api/analyze_file"),
    ("POST", "/api/update_all"),
    ("GET", "/api/check_updates"),
    ("POST", "/api/scan_projects"),
    ("POST", "/api/proactive_search"),
    ("POST", "/api/directed_search"),
    ("POST", "/api/process_roadmaps"),
    ("POST", "/api/process_radars"),
    ("POST", "/api/push_suggestions"),
    ("POST", "/api/translate_responses"),
    ("POST", "/api/skills/scan"),
    ("POST", "/api/skills/update_all"),
    ("DELETE", "/api/skills/{skill_id}"),
    ("DELETE", "/api/history/{repo_id}"),
    ("PUT", "/api/history/{repo_id}/tags"),
    ("POST", "/api/history/cleanup"),
    ("POST", "/api/search/rebuild_index"),
    ("POST", "/api/search/rebuild_embeddings"),
    ("POST", "/api/benchmark/run"),
    ("POST", "/api/reversa/analyze_by_id/{repo_id}"),
    ("POST", "/api/reversa/chat/{repo_name}"),
    ("POST", "/api/reversa/clarify/{repo_name}"),
    ("POST", "/api/reversa/open_folder"),
    ("POST", "/api/system/shutdown"),
    ("POST", "/api/system/restart"),
    # Aba Conexões: decidem para onde vai o código analisado (host, chave, nuvem).
    ("GET", "/api/conexoes"),
    ("POST", "/api/conexoes/hosts"),
    ("PUT", "/api/conexoes/hosts/{item_id}"),
    ("DELETE", "/api/conexoes/hosts/{item_id}"),
    ("POST", "/api/conexoes/hosts/{item_id}/usar"),
    ("POST", "/api/conexoes/chaves"),
    ("PUT", "/api/conexoes/chaves/{item_id}"),
    ("DELETE", "/api/conexoes/chaves/{item_id}"),
    ("POST", "/api/conexoes/chaves/{item_id}/usar"),
    ("PUT", "/api/conexoes/host-local"),
    ("PUT", "/api/conexoes/nuvem"),
    ("POST", "/api/conexoes/testar"),
    ("PUT", "/api/conexoes/tailscale"),
}


def _rotas_com_require_admin():
    """{(metodo, path)} das rotas que declaram `require_admin` como dependência."""
    from backend.app import app

    encontradas = set()
    for rota in app.routes:
        dependant = getattr(rota, "dependant", None)
        if dependant is None:
            continue
        nomes = {getattr(d.call, "__name__", "") for d in dependant.dependencies}
        if "require_admin" not in nomes:
            continue
        for metodo in getattr(rota, "methods", set()) or set():
            encontradas.add((metodo, rota.path))
    return encontradas


@pytest.mark.parametrize("metodo,path", sorted(ROTAS_DE_ESCRITA_PROTEGIDAS))
def test_rota_de_escrita_exige_require_admin(metodo, path):
    """Cada rota de efeito declara `require_admin`.

    Sem ela a rota fica sem a checagem anti-CSRF (uma página de outra origem
    dispara um POST simples, sem preflight) e sem a de loopback (um par da rede
    a invoca quando ADMIN_ALLOW_REMOTE está ligado).
    """
    assert (metodo, path) in _rotas_com_require_admin(), (
        f"{metodo} {path} perdeu a dependência require_admin"
    )


def test_requisicao_de_outra_origem_e_recusada(client_admin):
    """CSRF: com `Sec-Fetch-Site` de outra origem, a rota responde 403.

    `same-site` também é recusado: outro serviço em 127.0.0.1 (outra porta) é
    same-site para o navegador e não é esta aplicação.
    """
    for origem in ("cross-site", "same-site"):
        resp = client_admin.post(
            "/api/skills/scan", headers={"Sec-Fetch-Site": origem},
        )
        assert resp.status_code == 403, (origem, resp.status_code)


def test_requisicao_da_propria_ui_continua_passando(client_admin):
    """A UI real (same-origin, sem token) não pode ter sido quebrada pela guarda."""
    resp = client_admin.post(
        "/api/skills/scan", headers={"Sec-Fetch-Site": "same-origin"},
    )
    assert resp.status_code == 200


# ===========================================================================
# A2 — sandbox de arquivos protegido também em POSIX
# ===========================================================================

def test_denylist_nao_fica_vazia_em_posix():
    """Em POSIX a denylist precisa ter conteúdo.

    Antes ela era montada só de `SystemRoot`/`SystemDrive`: em Linux saía vazia
    e `authorize_path` liberava qualquer pasta do sistema.
    """
    from backend.routers import reversa as r

    if os.name == "nt":
        pytest.skip("cobertura POSIX; no Windows vale a lista de SystemRoot")
    deny = r._build_authorize_denylist()
    assert deny, "denylist vazia em POSIX — o sandbox não protege nada"
    assert any(d == "/etc" or d.startswith("/etc") for d in deny)


@pytest.mark.skipif(os.name == "nt", reason="caminhos POSIX")
@pytest.mark.parametrize("critico", ["/etc", "/root", "/proc", "/sys", "/boot"])
def test_raiz_critica_posix_e_negada(critico):
    """Raiz de sistema (e sua subárvore) nunca é autorizável."""
    from backend.routers import reversa as r

    deny = r._build_authorize_denylist()
    assert any(r._sob_root(critico, raiz) for raiz in deny), critico


@pytest.mark.skipif(os.name == "nt", reason="caminhos POSIX")
@pytest.mark.parametrize("topo", ["/", "/home", "/opt", "/usr"])
def test_raiz_de_topo_nao_e_autorizavel_inteira(topo):
    """`/` e afins são raiz-CONTÊINER: a raiz inteira não, subpastas sim."""
    from backend.routers import reversa as r

    conteineres = r._build_authorize_container_roots()
    assert topo in conteineres, f"{topo} deveria ser raiz-contêiner"


@pytest.mark.skipif(os.name == "nt", reason="caminhos POSIX")
def test_pasta_de_programa_instalado_continua_autorizavel():
    """A correção não pode matar o caso de uso: reverter um app instalado.

    `/usr` e `/opt` inteiros são contêiner, mas uma subpasta específica passa.
    """
    from backend.routers import reversa as r

    deny = r._build_authorize_denylist()
    conteineres = r._build_authorize_container_roots()
    for alvo in ("/opt/MeuApp", "/usr/lib/firefox"):
        assert not any(r._sob_root(alvo, raiz) for raiz in deny), alvo
        assert alvo not in conteineres, alvo


def test_diretorio_temporario_nunca_e_negado():
    """Uma raiz que contenha o temp do sistema sai da denylist.

    No macOS o temp fica sob `/var/folders/...`; negar `/var` inteiro bloquearia
    workspaces de upload e as pastas da própria suíte de testes.
    """
    import tempfile

    from backend.routers import reversa as r

    temp = str(Path(tempfile.gettempdir()).resolve()).lower()
    deny = r._build_authorize_denylist()
    assert not any(r._sob_root(temp, raiz) for raiz in deny)


@pytest.mark.skipif(os.name == "nt", reason="caminhos POSIX")
def test_authorize_path_recusa_pasta_critica_pela_api(client_admin):
    """Ponta a ponta: o endpoint responde 403 para uma raiz crítica."""
    resp = client_admin.post("/api/reversa/authorize_path", json={"path": "/etc"})
    assert resp.status_code == 403
    assert "crítica" in resp.json().get("detail", "").lower()


# ===========================================================================
# A3 — startup recusa exposição remota sem token
# ===========================================================================

_IMPRIME_CONFIG = (
    "import backend.config as c; print('OK', c.ADMIN_ALLOW_REMOTE, len(c.ADMIN_TOKEN))"
)


def _importar_config(env_extra: dict) -> subprocess.CompletedProcess:
    """Importa `backend.config` num processo limpo com o ambiente dado."""
    env = dict(os.environ)
    env["NEURALREPO_SKIP_DOTENV"] = "1"
    for chave in ("ADMIN_TOKEN", "ADMIN_ALLOW_REMOTE"):
        env.pop(chave, None)
    env.update(env_extra)
    return subprocess.run(
        [sys.executable, "-c", _IMPRIME_CONFIG], cwd=str(V1), env=env,
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
    )


def test_uso_local_padrao_continua_subindo():
    """Sem acesso remoto, o token segue opcional — o uso single-user não muda."""
    r = _importar_config({})
    assert r.returncode == 0, r.stderr[-800:]


def test_local_com_token_curto_continua_subindo():
    """A exigência de token forte é só para exposição remota."""
    r = _importar_config({"ADMIN_TOKEN": "123"})
    assert r.returncode == 0, r.stderr[-800:]


@pytest.mark.parametrize("token", ["", "123", "curto", "coloque-seu-token"])
def test_remoto_sem_token_forte_recusa_subir(token):
    """`ADMIN_ALLOW_REMOTE=true` sem token forte aborta o processo.

    Vazio e curto caem no piso de tamanho; 'coloque-seu-token' é um valor de
    exemplo, conhecido publicamente.
    """
    r = _importar_config({"ADMIN_ALLOW_REMOTE": "true", "ADMIN_TOKEN": token})
    assert r.returncode != 0, f"subiu exposto com token {token!r}"
    assert "ConfiguracaoInsegura" in r.stderr
    assert "ADMIN_TOKEN" in r.stderr


def test_remoto_com_token_forte_sobe():
    """Configuração correta continua funcionando."""
    r = _importar_config(
        {"ADMIN_ALLOW_REMOTE": "true", "ADMIN_TOKEN": "Xq7fB2mVn8sLp4Rt9WkZaC3e"}  # pragma: allowlist secret
    )
    assert r.returncode == 0, r.stderr[-800:]
    assert r.stdout.strip().startswith("OK True")


# ===========================================================================
# A4 — csv_to_html.py escapa a saída
# ===========================================================================

def _carregar_csv_to_html():
    """Importa o módulo sem executar o corpo (ele roda a conversão no import)."""
    import ast
    import types

    fonte = (V1 / "csv_to_html.py").read_text(encoding="utf-8")
    arvore = ast.parse(fonte)
    # Mantém só os imports e as funções auxiliares; o corpo do script (que abre o
    # CSV de produção em D:\) fica de fora.
    arvore.body = [
        n for n in arvore.body
        if isinstance(n, (ast.Import, ast.ImportFrom, ast.FunctionDef, ast.Assign))
        and not (isinstance(n, ast.Assign)
                 and any(getattr(t, "id", "") in ("csv_file", "html_file", "html_template")
                         for t in n.targets))
    ]
    modulo = types.ModuleType("csv_to_html_parcial")
    exec(compile(arvore, "csv_to_html.py", "exec"), modulo.__dict__)  # nosec B102
    return modulo


@pytest.mark.parametrize("payload,proibido", [
    ("<script>alert(1)</script>", "<script>"),
    ('"><img src=x onerror=alert(1)>', "<img"),
    ("R&D <b>", "<b>"),
])
def test_campo_do_csv_e_escapado(payload, proibido):
    """Texto de análise (não confiável) nunca vira marcação no HTML gerado."""
    m = _carregar_csv_to_html()
    saida = m._esc(payload)
    assert proibido not in saida
    assert "&lt;" in saida or "&amp;" in saida


@pytest.mark.parametrize("url", [
    "javascript:alert(1)", "JavaScript:alert(1)", "data:text/html,<script>",
    "vbscript:msgbox", "file:///etc/passwd",
])
def test_url_com_esquema_perigoso_vira_ancora_morta(url):
    """Só http/https chegam ao href; o resto vira '#'."""
    m = _carregar_csv_to_html()
    assert m._url_segura(url) == "#", url


@pytest.mark.parametrize("url", [
    "https://github.com/exemplo/repo", "http://exemplo.org/x",
])
def test_url_legitima_e_preservada(url):
    m = _carregar_csv_to_html()
    assert m._url_segura(url) == url


# ===========================================================================
# A5 — sem endereço de rede privada nos defaults versionados
# ===========================================================================

def test_default_do_host_ollama_nao_tem_ip_fixo():
    """O default do host remoto é vazio; o endereço vem do `.env` de cada um."""
    fonte = (V1 / "backend" / "config.py").read_text(encoding="utf-8")
    assert '"OLLAMA_REMOTO_URL", ""' in fonte.replace("'", '"')


# URL apontando para a faixa CGNAT/Tailscale (100.64.0.0/10). O padrão não traz
# o IP que vazou, para o próprio teste não voltar a publicá-lo.
_URL_TAILNET = re.compile(
    r"https?://100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}")


@pytest.mark.parametrize("alvo", ["backend/config.py", ".env.example"])
def test_nenhum_ip_de_tailnet_versionado(alvo):
    """Nenhum endereço de tailnet volta aos defaults."""
    texto = (V1 / alvo).read_text(encoding="utf-8-sig")
    assert not _URL_TAILNET.search(texto), alvo
