"""Etapa 4 (validator_sistema) — regressões do repo-validator
(`backend/services/repo_validator.py` + `backend/routers/validate.py`).

- services-misc#20: package.json que é JSON válido mas NÃO é objeto (`[1,2]`, `null`,
  `"str"`, `42`) — ou com `dependencies`/`scripts` de outro tipo — dava AttributeError
  em `detectar_stack`/`_ler_scripts_perigosos` (só ValueError/OSError eram tratados):
  /api/validate/plan e /run respondiam 500 "Erro interno" num repo de terceiro.
- services-misc#7: o "cwd CONTIDO no cache isolado" do docstring era um no-op
  (`caminho_contido(base, base)` é sempre True). Validar uma pasta LOCAL no lugar é
  intencional (a UI convida "caminho local de uma pasta"), mas `repo_dir` vazio virava
  `Path('').resolve()` = CWD do servidor: /api/validate/run {"aprovado": true} criava
  `.validator-venv` e rodava `pip install -e .` na raiz da própria v1 (e o /plan
  planejava sobre ela).
- services-misc#26: /api/validate/plan não tinha `require_admin` (o docstring do router
  dizia "read-only, offline, seguro"), mas com alvo owner/repo ele CLONA (rede + escrita
  no cache) quando VALIDATOR_ALLOW_NETWORK=true — um peer remoto (bind além do
  loopback) fazia o servidor clonar repositórios arbitrários, onde /run e /cleanup dão 403.
- services-misc#24: /api/validate/run fazia `int(payload['timeout'])` sem validar: "10m",
  "abc", "1e3" ou [1] davam 500 "Erro interno" (traceback no log) em vez de 4xx, e um
  timeout negativo passava calado.
- services-misc#25: `clonar(atualizar=True)` (o "salvo atualizar" do docstring) sempre
  falhava — rodava `git clone` no dir do cache já existente e não vazio ("destination
  path ... already exists and is not an empty directory").
- services-misc#15: `registrar_avaliacao` fazia read-modify-write do evaluations.json
  sem lock e com `write_text` (trunca e depois escreve): duas validações em background
  terminando juntas perdiam entradas, e uma leitura "rasgada" (ou um arquivo corrompido)
  virava `[]` — a gravação seguinte apagava TODO o histórico anterior.
"""
from __future__ import annotations

import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

import backend.config as config
import backend.services.repo_validator as rv
from backend.unpackers.decompilers.external_tool import ToolResult


@pytest.fixture(autouse=True)
def _cache_em_tmp(tmp_path, monkeypatch):
    """Cache de clones e histórico do validador num diretório temporário."""
    monkeypatch.setenv("VALIDATOR_CACHE_DIR", str(tmp_path / "vcache"))


@pytest.fixture
def client():
    from backend.app import app
    return TestClient(app)


# ----------------------------- services-misc#20 -----------------------------

_PKG_NAO_OBJETO = ["[1, 2]", "null", '"str"', "42", "true"]
_PKG_CAMPOS_TORTOS = ['{"dependencies": ["jest"], "scripts": ["postinstall"]}',
                      '{"devDependencies": "vitest", "scripts": "rm -rf /"}',
                      '{"dependencies": 7, "scripts": null}']


@pytest.mark.parametrize("conteudo", _PKG_NAO_OBJETO + _PKG_CAMPOS_TORTOS)
def test_package_json_que_nao_e_objeto_degrada_sem_quebrar(tmp_path, conteudo):
    """Gatilho do achado: o repo alvo é de terceiro — manifesto torto degrada (sem
    framework, sem scripts), não derruba o discovery."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "package.json").write_text(conteudo, encoding="utf-8")

    stack = rv.detectar_stack(repo)
    assert stack["linguagem"] == "javascript/typescript"   # ainda é um projeto JS
    assert stack["test_framework"] is None
    assert rv._ler_scripts_perigosos(repo) == []


def test_package_json_valido_continua_detectando_framework_e_scripts(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "package.json").write_text(
        '{"devDependencies": {"vitest": "1"}, "scripts": {"postinstall": "node x.js"}}',
        encoding="utf-8")
    assert rv.detectar_stack(repo)["test_framework"] == "vitest"
    assert rv._ler_scripts_perigosos(repo) == ["package.json[postinstall]: node x.js"]


def test_endpoint_plan_com_package_json_lista_nao_da_500(tmp_path, monkeypatch, client):
    """Pelo endpoint (o caminho da UI 'Validar Repositório' → Plano)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "package.json").write_text("[1, 2]", encoding="utf-8")
    monkeypatch.setattr(rv, "gerar_plano", lambda stack, resumo="": "## plano")

    r = client.post("/api/validate/plan", json={"repo_dir": str(repo)})

    assert r.status_code == 200, r.text                    # antes: 500 "Erro interno"
    assert r.json()["status"] == "plano_pronto"
    assert r.json()["stack"]["linguagem"] == "javascript/typescript"


# ----------------------------- services-misc#7 -----------------------------

def _gates_ligados(monkeypatch) -> list:
    """EXEC + REDE ligados e `run_external_tool` falso que só GRAVA o comando."""
    monkeypatch.setenv("VALIDATOR_ALLOW_EXEC", "true")
    monkeypatch.setenv("VALIDATOR_ALLOW_NETWORK", "true")
    chamadas: list = []

    def _fake(cmd, *, cwd=None, timeout=120, **k):
        chamadas.append((list(cmd), str(cwd)))
        return ToolResult(ok=True, returncode=0)
    monkeypatch.setattr(rv, "run_external_tool", _fake)
    return chamadas


@pytest.mark.parametrize("repo_dir", ["", "   "], ids=["vazio", "so_espacos"])
def test_executar_com_repo_dir_vazio_nao_roda_no_cwd_do_servidor(monkeypatch, repo_dir):
    """Gatilho do achado: repo_dir vazio → antes rodava venv/pip install no CWD (a v1)."""
    chamadas = _gates_ligados(monkeypatch)

    out = rv.executar(repo_dir, aprovado=True)

    assert out["status"] == "erro"
    assert "vazio" in out["motivo"]
    assert chamadas == []


@pytest.mark.parametrize("raiz", ["V1_ROOT", "APP_ROOT"])
def test_executar_recusa_a_propria_instalacao(monkeypatch, raiz):
    """O check de containment deixa de ser tautologia: a própria instalação do NeuralRepo
    (ou uma pasta que a contenha) nunca vira cwd de `pip install`/testes de terceiro."""
    chamadas = _gates_ligados(monkeypatch)

    out = rv.executar(str(getattr(config, raiz)), aprovado=True)

    assert out["status"] == "erro"
    assert "própria instalação" in out["motivo"]
    assert chamadas == []


def test_executar_pasta_local_de_projeto_continua_funcionando(tmp_path, monkeypatch):
    """Controle: validar uma pasta LOCAL no lugar é o fluxo intencional da UI."""
    repo = tmp_path / "MeuApp"
    repo.mkdir()
    (repo / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    chamadas = _gates_ligados(monkeypatch)

    out = rv.executar(str(repo), aprovado=True)

    assert out["status"] == "ok"
    assert chamadas and all(cwd == str(repo.resolve()) for _cmd, cwd in chamadas)


def test_planejar_com_repo_dir_vazio_nao_planeja_o_cwd(monkeypatch):
    monkeypatch.setattr(rv, "gerar_plano", lambda stack, resumo="": pytest.fail("planejou o CWD"))
    out = rv.planejar("")
    assert out["status"] == "erro"
    assert "vazio" in out["motivo"]


def test_endpoints_com_repo_dir_ausente_nao_tocam_o_cwd(monkeypatch, client):
    """Pela API (a UI bloqueia o campo vazio, a API não): /run {"aprovado": true} sem
    repo_dir e /plan {}."""
    chamadas = _gates_ligados(monkeypatch)
    monkeypatch.setattr(rv, "gerar_plano", lambda stack, resumo="": pytest.fail("planejou o CWD"))

    run = client.post("/api/validate/run", json={"aprovado": True})
    plan = client.post("/api/validate/plan", json={})

    assert run.status_code == 200 and run.json()["status"] == "erro"
    assert plan.status_code == 200 and plan.json()["status"] == "erro"
    assert chamadas == []
    assert rv.ler_historico() == []                    # nada foi para o histórico


# ----------------------------- services-misc#26 -----------------------------

def _clone_gravado(monkeypatch) -> list:
    """Rede do validador ligada e um `git clone` falso que só cria o dir e GRAVA a chamada."""
    monkeypatch.setenv("VALIDATOR_ALLOW_NETWORK", "true")
    monkeypatch.setattr(rv, "gerar_plano", lambda stack, resumo="": "## plano")
    clones: list = []

    def _fake(cmd, *, cwd=None, timeout=120, **k):
        clones.append(list(cmd))
        from pathlib import Path
        Path(cmd[-1]).mkdir(parents=True, exist_ok=True)
        return ToolResult(ok=True, returncode=0)
    monkeypatch.setattr(rv, "run_external_tool", _fake)
    return clones


def _cliente_remoto():
    """Peer fora do loopback (ex.: tailnet com o bind alargado) — o caso do achado."""
    from backend.app import app
    return TestClient(app, client=("100.64.0.7", 50000))


def test_plan_que_clona_exige_admin_para_peer_remoto(monkeypatch):
    """Gatilho do achado: antes 200 plano_pronto + `git clone` executado; /run já dava 403."""
    clones = _clone_gravado(monkeypatch)

    r = _cliente_remoto().post("/api/validate/plan", json={"repo_dir": "someone/huge-repo"})

    assert r.status_code == 403, r.text
    assert clones == []


def test_plan_que_clona_exige_o_token_quando_configurado(monkeypatch, client):
    """Com ADMIN_TOKEN no .env, clonar pelo /plan exige o X-Admin-Token (como /run)."""
    import backend.config as cfg
    clones = _clone_gravado(monkeypatch)
    monkeypatch.setattr(cfg, "ADMIN_TOKEN", "segredo-de-teste")

    sem = client.post("/api/validate/plan", json={"repo_dir": "owner/repo"})
    com = client.post("/api/validate/plan", json={"repo_dir": "owner/repo"},
                      headers={"X-Admin-Token": "segredo-de-teste"})

    assert sem.status_code == 401
    assert com.status_code == 200 and com.json()["status"] == "plano_pronto"
    assert len(clones) == 1                                   # só o autorizado clonou


def test_plan_que_clona_continua_funcionando_no_loopback(monkeypatch, client):
    """Controle: a UI local (loopback, ADMIN_TOKEN vazio = padrão) segue clonando."""
    clones = _clone_gravado(monkeypatch)

    r = client.post("/api/validate/plan", json={"repo_dir": "https://github.com/owner/repo"})

    assert r.status_code == 200 and r.json()["status"] == "plano_pronto"
    assert clones and clones[0][:2] == ["git", "clone"]


def test_plan_de_pasta_local_continua_sem_admin(tmp_path, monkeypatch):
    """Pasta local é read-only/offline: o /plan dela não passa a exigir admin."""
    clones = _clone_gravado(monkeypatch)
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "go.mod").write_text("module x\n", encoding="utf-8")

    r = _cliente_remoto().post("/api/validate/plan", json={"repo_dir": str(repo)})

    assert r.status_code == 200 and r.json()["status"] == "plano_pronto"
    assert clones == []


def test_docstring_do_router_nao_promete_offline_para_o_clone():
    import backend.routers.validate as vmod
    linha = next(ln for ln in vmod.__doc__.splitlines() if "/api/validate/plan" in ln)
    assert "offline, seguro" not in linha


# ----------------------------- services-misc#24 -----------------------------

@pytest.mark.parametrize("timeout", ["10m", "abc", "1e3", [1], {"s": 1}, 2.5, True, 0, -5, 3601])
def test_run_com_timeout_invalido_da_422_sem_executar(monkeypatch, client, tmp_path, timeout):
    """Gatilho do achado: antes 500 (ValueError/TypeError no int()) ou aceito calado (-5)."""
    chamadas = _gates_ligados(monkeypatch)

    r = client.post("/api/validate/run",
                    json={"repo_dir": str(tmp_path), "aprovado": True, "timeout": timeout})

    assert r.status_code == 422, r.text
    assert "timeout" in r.text
    assert chamadas == []


@pytest.mark.parametrize("timeout", ["VALOR-DIGITADO-456", "y" * 100, 987654321])
def test_422_do_timeout_nao_repete_o_valor_recebido(monkeypatch, client, tmp_path, timeout):
    """A mensagem é fixa: o valor recebido não volta na resposta."""
    chamadas = _gates_ligados(monkeypatch)
    r = client.post("/api/validate/run",
                    json={"repo_dir": str(tmp_path), "aprovado": True, "timeout": timeout})
    assert r.status_code == 422, r.text
    assert r.json()["detail"] == ("timeout inválido: informe um inteiro de segundos entre 1 e 3600 "
                                  "(padrão 600).")
    assert str(timeout)[:20] not in r.text
    assert chamadas == []


@pytest.mark.parametrize("timeout,esperado", [(None, 600), ("", 600), (30, 30), ("45", 45),
                                              (60.0, 60), (3600, 3600)])
def test_run_com_timeout_valido_chega_ao_executar(monkeypatch, client, tmp_path, timeout, esperado):
    visto = {}

    def _fake_executar(repo_dir, *, aprovado=False, timeout=600, on_progress=None):
        visto["timeout"] = timeout
        return {"status": "bloqueado", "motivo": "teste"}
    monkeypatch.setattr(rv, "executar", _fake_executar)
    corpo = {"repo_dir": str(tmp_path), "aprovado": True}
    if timeout is not None:
        corpo["timeout"] = timeout

    r = client.post("/api/validate/run", json=corpo)

    assert r.status_code == 200, r.text
    assert visto["timeout"] == esperado


# ----------------------------- services-misc#25 -----------------------------

def _git_clone_como_o_real(monkeypatch) -> list:
    """`git clone` falso com a regra do git real: destino existente e NÃO vazio → falha."""
    monkeypatch.setenv("VALIDATOR_ALLOW_NETWORK", "true")
    clones: list = []

    def _fake(cmd, *, cwd=None, timeout=120, **k):
        from pathlib import Path
        dest = Path(cmd[-1])
        if dest.exists() and any(dest.iterdir()):
            return ToolResult(ok=False, returncode=128, stderr=(
                f"fatal: destination path '{dest}' already exists and is not an empty directory.\n"))
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "VERSAO").write_text(f"clone {len(clones) + 1}", encoding="utf-8")
        clones.append(list(cmd))
        return ToolResult(ok=True, returncode=0)
    monkeypatch.setattr(rv, "run_external_tool", _fake)
    return clones


def test_clonar_atualizar_reclona_o_cache_existente(monkeypatch):
    """Gatilho do achado: 1º clone ok, 2º reuso, atualizar=True → antes 'erro' do git."""
    clones = _git_clone_como_o_real(monkeypatch)

    primeiro = rv.clonar("Owner/Repo")
    (rv.cache_base() / "Owner-Repo" / "lixo_da_versao_antiga.txt").write_text("x", encoding="utf-8")
    reuso = rv.clonar("Owner/Repo")
    atualizado = rv.clonar("Owner/Repo", atualizar=True)

    assert primeiro["status"] == "ok" and reuso["status"] == "reuso"
    assert atualizado["status"] == "ok", atualizado
    assert atualizado["reused"] is False and len(clones) == 2
    dest = rv.cache_base() / "Owner-Repo"
    assert (dest / "VERSAO").read_text(encoding="utf-8") == "clone 2"     # é o clone novo
    assert not (dest / "lixo_da_versao_antiga.txt").exists()              # nada do antigo


def test_clonar_atualizar_sem_cache_e_um_clone_normal(monkeypatch):
    clones = _git_clone_como_o_real(monkeypatch)
    out = rv.clonar("Owner/Repo", atualizar=True)
    assert out["status"] == "ok" and len(clones) == 1


# ----------------------------- services-misc#15 -----------------------------

def _json_dumps_lento(monkeypatch, atraso_s: float = 0.02) -> None:
    """Alarga a janela entre a leitura e a gravação (a serialização) para a corrida do
    achado aparecer SEMPRE, não só em ~98% das rodadas como na sonda."""
    original = json.dumps

    def _lento(*a, **k):
        time.sleep(atraso_s)
        return original(*a, **k)
    monkeypatch.setattr(json, "dumps", _lento)


def _em_paralelo(n: int, alvo) -> None:
    barreira = threading.Barrier(n)

    def _rodar(i):
        barreira.wait()
        alvo(i)
    threads = [threading.Thread(target=_rodar, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)


def test_registros_concorrentes_nao_perdem_entradas(monkeypatch):
    """Gatilho do achado: N validações (background, threadpool) terminando juntas."""
    rv.historico_path().write_text(json.dumps([{"repo": f"antigo/{i}"} for i in range(50)]),
                                   encoding="utf-8")
    _json_dumps_lento(monkeypatch)

    _em_paralelo(12, lambda i: rv.registrar_avaliacao({"repo": f"novo/{i}", "verdict": "OK"}))

    hist = json.loads(rv.historico_path().read_text(encoding="utf-8"))
    repos = {e["repo"] for e in hist}
    assert {f"antigo/{i}" for i in range(50)} <= repos         # nada do histórico sumiu
    assert {f"novo/{i}" for i in range(12)} <= repos           # nenhuma entrada nova perdida
    assert len(hist) == 62


def test_historico_ilegivel_nao_e_apagado_pela_gravacao_seguinte():
    """Arquivo corrompido (vírgula sobrando, gravação interrompida) virava [] e a
    gravação seguinte o sobrescrevia só com a entrada nova: o conteúdo antigo sumia."""
    corrompido = '[\n  {"repo": "o/r1", "verdict": "RECOMMENDED"},\n]\n'
    rv.historico_path().write_text(corrompido, encoding="utf-8")

    rv.registrar_avaliacao({"repo": "o/r2", "verdict": "CONDITIONAL"})

    assert rv.ler_historico() == [{"repo": "o/r2", "verdict": "CONDITIONAL"}]
    backups = list(rv.cache_base().glob("evaluations.corrompido-*.json"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == corrompido   # preservado byte a byte


def test_gravacao_e_atomica_leitor_nunca_ve_json_pela_metade(monkeypatch):
    """Leitores concorrentes (GET /api/validate/history) nunca pegam o arquivo truncado."""
    rv.historico_path().write_text(json.dumps([{"repo": f"antigo/{i}", "pad": "x" * 200}
                                               for i in range(200)]), encoding="utf-8")
    parar = threading.Event()
    vistos: list = []

    def _ler():
        while not parar.is_set():
            vistos.append(len(rv.ler_historico()))
    leitores = [threading.Thread(target=_ler) for _ in range(3)]
    for t in leitores:
        t.start()
    try:
        _em_paralelo(8, lambda i: rv.registrar_avaliacao({"repo": f"novo/{i}"}))
    finally:
        parar.set()
        for t in leitores:
            t.join(10)

    assert vistos and min(vistos) >= 200          # nunca [] (leitura rasgada) nem menos
    assert len(rv.ler_historico()) == 208
