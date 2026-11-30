"""Regressão (etapa 4 / router_frontend) — fluxos do frontend em Chromium headless.

Mesmo harness das etapas 2/3 (`test_etapa2_router_frontend_ui.py` /
`test_etapa3_router_frontend_ui.py`): `index.html` + `script_v4.js` REAIS, rede 100%
interceptada (mesma origem → app FastAPI via `TestClient`; CDNs → stubs; resto
abortado), endpoints de background/LLM mockados por teste.

Achados cobertos:
  * frontend#18 — "Aprovar e Rodar" executava o repo_dir do último plano com o
    rótulo do campo EDITADO depois (resultado de A gravado como B);
  * frontend#14 — com a varredura de inicialização desligada (padrão) um alerta de
    zeros bloqueava TODA carga; o relatório real repetia a cada recarga; e (bug que
    a etapa 3 registrou) ao terminar a varredura escondia o painel de progresso de
    OUTRO fluxo em andamento;
  * frontend#20 — título do upload com entidades HTML ("R&amp;D");
  * frontend#17 — no modal do AI Prompt, "Quick" não fazia nada depois do "LLM";
  * frontend#15 — "Reavaliar todos" com um lote já em andamento (dedup) quebrava
    com TypeError em vez de reanexar;
  * frontend#16 — aceitar/dispensar uma atualização que falhava sumia com a linha
    do banner em silêncio;
  * frontend#19 — o banner de atualizações cobria os botões do servidor.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from tests.test_etapa2_router_frontend_ui import ORIGEM, cliente_app, navegador  # noqa: F401 — fixtures
from tests.test_etapa3_router_frontend_ui import _Sessao, _card, _status, abrir_pagina  # noqa: F401

_V1 = Path(__file__).resolve().parents[1]
_JS = _V1 / "frontend" / "script_v4.js"
_HTML = _V1 / "frontend" / "index.html"


@pytest.fixture
def abrir_crua(navegador, cliente_app):  # noqa: F811
    """Abre a página SEM esperar a varredura de inicialização terminar (o
    `abrir_pagina` da etapa 3 espera o painel sumir)."""
    sessoes: list[_Sessao] = []

    def _abrir(mocks=None, **opcoes) -> _Sessao:
        sessao = _Sessao(navegador, cliente_app, mocks or {}, **opcoes)
        sessoes.append(sessao)
        sessao.page.goto(ORIGEM + "/")
        sessao.esperar("() => document.readyState === 'complete'")
        return sessao

    yield _abrir
    for sessao in sessoes:
        sessao.fechar()


def _visivel(sessao, seletor: str) -> bool:
    return "hidden" not in (sessao.page.locator(seletor).get_attribute("class") or "").split()


# ---------------------------------------------------------------------------
# frontend#18 — "Aprovar e Rodar" usa o alvo PLANEJADO
# ---------------------------------------------------------------------------

def _mocks_validador(corpos_run: list):
    def _plan(req):
        alvo = json.loads(req.post_data)["repo_dir"]
        return 200, {"status": "plano_pronto", "repo_dir": f"C:\\resolvido\\{alvo}",
                     "stack": {"linguagem": "Python"}, "plano_md": f"Plano de {alvo}"}

    def _run(req):
        corpos_run.append(json.loads(req.post_data))
        return 200, {"status": "ok", "veredito": "APROVADO", "report_md": "ok"}

    return {("POST", r"/api/validate/plan"): _plan, ("POST", r"/api/validate/run"): _run}


def test_editar_o_alvo_depois_do_plano_exige_planejar_de_novo(abrir_pagina):
    corpos = []
    sessao = abrir_pagina(_mocks_validador(corpos))
    sessao.page.click("#tabBtnCapacidades")
    sessao.page.fill("#validatorInput", "proj A")
    sessao.page.click("#validatorPlanBtn")
    sessao.esperar("() => !document.getElementById('validatorRunBtn').disabled")

    sessao.page.fill("#validatorInput", "proj B")  # edita sem planejar de novo

    assert sessao.page.is_disabled("#validatorRunBtn")  # antes: continuava habilitado
    sessao.page.click("#validatorPlanBtn")
    sessao.esperar("() => !document.getElementById('validatorRunBtn').disabled")
    sessao.page.click("#validatorRunBtn")
    sessao.esperar_que(lambda: corpos)
    assert corpos[0]["repo_dir"] == "C:\\resolvido\\proj B"
    assert corpos[0]["repo"] == "proj B"


def test_rodar_manda_o_rotulo_do_alvo_planejado(abrir_pagina):
    corpos = []
    sessao = abrir_pagina(_mocks_validador(corpos))
    sessao.page.click("#tabBtnCapacidades")
    sessao.page.fill("#validatorInput", "proj A")
    sessao.page.click("#validatorPlanBtn")
    sessao.esperar("() => !document.getElementById('validatorRunBtn').disabled")
    # o campo muda por script (sem evento 'input') — o rótulo ainda é o do plano
    sessao.page.eval_on_selector("#validatorInput", "el => { el.value = 'proj B'; }")

    sessao.page.click("#validatorRunBtn")
    sessao.esperar_que(lambda: corpos)

    assert corpos[0] == {"repo_dir": "C:\\resolvido\\proj A", "aprovado": True, "repo": "proj A",
                         "cleanup": False}  # antes: repo = "proj B" com o repo_dir de A


# ---------------------------------------------------------------------------
# frontend#14 — relatório de inicialização
# ---------------------------------------------------------------------------

_RELATORIO = {"roadmaps": {"processados": ["a", "b"], "ignorados": []},
              "radares": {"processados": ["r"], "ignorados": ["x"]},
              "atualizacoes": {"repos_atualizados": 3, "skills_novas": 1}}


def _startup(corpo, status=200):
    return {("GET", r"/api/status/startup"): lambda req: (status, corpo)}


def test_varredura_desligada_nao_mostra_alerta_de_zeros(abrir_crua):
    # Mesmo cuidado do test_startup_404 (abaixo): sem dublar /api/device/metrics,
    # a rota real atrasa a 1ª resposta do startup e o 2º GET sai antes dela.
    sessao = abrir_crua({
        **_startup({"status": "completed", "progress": 100, "result": {"skipped": True},
                    "message": "Varredura de startup desabilitada", "error": None}),
        ("GET", r"/api/device/metrics"): lambda req: (503, {"detail": "fora deste teste"}),
    })
    sessao.esperar_que(lambda: sessao.contar("GET", "/api/status/startup") >= 1)
    sessao.page.wait_for_timeout(1500)

    assert not sessao.dialogos, sessao.dialogos  # antes: "=== RELATÓRIO DE INICIALIZAÇÃO === ... 0"
    assert not _visivel(sessao, "#loadingState")
    assert sessao.contar("GET", "/api/status/startup") == 1  # parou de consultar


def test_relatorio_real_aparece_uma_vez_por_processo_do_servidor(abrir_crua):
    sessao = abrir_crua(_startup({"status": "completed", "progress": 100, "result": _RELATORIO,
                                  "message": "ok", "error": None}))
    sessao.esperar_que(lambda: sessao.dialogos, timeout_s=8)
    assert "RELATÓRIO DE INICIALIZAÇÃO" in sessao.dialogos[0]
    assert "REPOS ATUALIZADOS: 3" in sessao.dialogos[0]

    sessao.page.reload()
    sessao.esperar("() => document.readyState === 'complete'")
    sessao.esperar_que(lambda: sessao.contar("GET", "/api/status/startup") >= 2)
    sessao.page.wait_for_timeout(1500)

    assert len(sessao.dialogos) == 1, sessao.dialogos  # antes: o mesmo alerta a cada recarga


def test_startup_404_para_de_consultar_e_libera_o_painel(abrir_crua):
    # O painel de custo pede /api/device/metrics no carregamento. A rota real leva
    # cerca de 2 s no Windows (os hosts Ollama dos testes não respondem) e, como as
    # rotas são atendidas uma por vez, o 2º GET do startup saía antes do 404.
    sessao = abrir_crua({
        **_startup({"detail": "Tarefa não encontrada no escopo local"}, status=404),
        ("GET", r"/api/device/metrics"): lambda req: (503, {"detail": "fora deste teste"}),
    })
    sessao.esperar_que(lambda: sessao.contar("GET", "/api/status/startup") >= 1)
    sessao.page.wait_for_timeout(2000)

    assert sessao.contar("GET", "/api/status/startup") == 1  # antes: consultava a cada 800ms para sempre
    assert not _visivel(sessao, "#loadingState")


def test_fim_da_varredura_nao_esconde_o_painel_de_outro_fluxo(abrir_crua):
    """Varredura de inicialização rodando + o usuário inicia uma análise: quando a
    varredura termina, o painel (e a barra) continuam sendo da análise."""
    estado = {"startup": 0}

    def _startup_resp(req):
        estado["startup"] += 1
        if estado["startup"] < 6:
            return 200, _status("running", progress=10 * estado["startup"], message="Varrendo roadmaps...")
        return 200, {"status": "completed", "progress": 100, "message": "ok", "error": None,
                     "result": {"skipped": True}}

    sessao = abrir_crua({
        ("GET", r"/api/status/startup"): _startup_resp,
        ("POST", r"/api/analyze"): lambda req: (200, {"task_id": "an-e4", "status": "pending"}),
        ("GET", r"/api/status/an-e4"): lambda req: (200, _status("running", progress=37,
                                                                 message="Analisando o repositório")),
    })
    sessao.esperar_que(lambda: estado["startup"] >= 2)
    assert _visivel(sessao, "#loadingState")  # a varredura mostra o progresso dela

    sessao.page.fill("#repoUrl", "https://github.com/octocat/Hello-World")
    sessao.page.click("#analyzeBtn")
    sessao.esperar_que(lambda: sessao.contar("GET", "/api/status/an-e4") >= 1)
    sessao.esperar_que(lambda: estado["startup"] >= 6, timeout_s=15)  # varredura terminou
    sessao.page.wait_for_timeout(1200)

    assert _visivel(sessao, "#loadingState")  # antes: escondido no meio da análise
    assert "Analisando o repositório" in sessao.page.inner_text("#loadingText")
    assert sessao.page.inner_text("#progressPercent") == "37%"  # a barra é da análise


def test_varredura_rodando_mostra_o_progresso_no_painel_livre(abrir_crua):
    estado = {"n": 0}

    def _startup_resp(req):
        estado["n"] += 1
        if estado["n"] < 4:
            return 200, _status("running", progress=25, message="Varrendo radares...")
        return 200, {"status": "completed", "progress": 100, "message": "ok", "error": None,
                     "result": {"skipped": True}}

    sessao = abrir_crua({("GET", r"/api/status/startup"): _startup_resp})
    sessao.esperar_que(lambda: estado["n"] >= 2)

    assert _visivel(sessao, "#loadingState")
    assert "Varrendo radares" in sessao.page.inner_text("#loadingText")
    sessao.esperar_que(lambda: not _visivel(sessao, "#loadingState"), timeout_s=8)


# ---------------------------------------------------------------------------
# frontend#20 — título do upload sem entidades HTML
# ---------------------------------------------------------------------------

def test_titulo_do_upload_mostra_o_nome_do_arquivo_como_texto(abrir_pagina):
    sessao = abrir_pagina({
        ("POST", r"/api/analyze_file"): lambda req: (200, {"task_id": "af-e4", "urls": ["https://github.com/a/b"]}),
        ("GET", r"/api/status/af-e4"): lambda req: (200, _status("running")),
    })
    sessao.page.set_input_files("#fileInput", files=[
        {"name": "R&D <links>.txt", "mimeType": "text/plain", "buffer": b"https://github.com/a/b"}])
    sessao.esperar("() => !document.getElementById('fileResults').classList.contains('hidden')")

    assert sessao.page.inner_text("#fileResultsTitle") == '"R&D <links>.txt"'  # antes: "R&amp;D &lt;links&gt;.txt"
    assert sessao.page.locator("#fileResultsTitle *").count() == 0  # continua texto puro


# ---------------------------------------------------------------------------
# frontend#17 — AI Prompt: "Quick" depois do "LLM polido"
# ---------------------------------------------------------------------------

def test_modal_do_prompt_volta_para_quick_depois_do_llm(abrir_pagina):
    pedidos = []

    def _prompt(req):
        modo = parse_qs(urlsplit(req.url).query).get("mode", ["quick"])[0]
        pedidos.append(modo)
        return 200, {"mode": modo, "prompt": f"PROMPT-{modo.upper()}", "char_count": 10,
                     "sections_used": ["stack"], "fallback_reason": None}

    historico = [_card(941, "e4prompt", "https://github.com/o/e4prompt", "C:\\x\\_reversa_sdd\\e4prompt")]
    sessao = abrir_pagina({("GET", r"/api/history"): lambda req: (200, historico),
                           ("GET", r"/api/reversa/synthetic_prompt/e4prompt"): _prompt})
    sessao.page.click("#tabBtnHistory")
    sessao.page.locator(".history-card .synthetic-prompt-btn").first.click()
    texto = sessao.page.locator("#syntheticPromptText")
    texto.wait_for(state="visible", timeout=10000)
    assert texto.input_value() == "PROMPT-QUICK"

    sessao.page.click(".prompt-mode-btn[data-mode='llm']")
    sessao.esperar("() => document.getElementById('syntheticPromptText').value === 'PROMPT-LLM'")
    sessao.page.click(".prompt-mode-btn[data-mode='quick']")
    sessao.esperar("() => document.getElementById('syntheticPromptText').value === 'PROMPT-QUICK'",
                   timeout_ms=8000)  # antes: continuava PROMPT-LLM (clique ignorado)

    assert pedidos == ["quick", "llm", "quick"]
    sessao.page.click(".prompt-mode-btn[data-mode='quick']")  # já é o modo exibido: não refaz
    sessao.page.wait_for_timeout(500)
    assert pedidos == ["quick", "llm", "quick"]


# ---------------------------------------------------------------------------
# frontend#15 — "Reavaliar todos" com um lote já em andamento (dedup)
# ---------------------------------------------------------------------------

_REPOS_LOTE = {
    "https://github.com/e4/um": {"status": "completed", "data": {"nivel_risco": "Baixo", "seguro": "Sim"}},
    "https://github.com/e4/dois": {"status": "analyzing"},
    "https://github.com/e4/tres": {"status": "pending"},
}


@pytest.mark.parametrize("corpo_dedup", [
    {"task_id": "ua-rodando", "dedup": True, "message": "Já existe uma operação 'update_all' em andamento.",
     "urls": list(_REPOS_LOTE), "total_items": 3},
    {"task_id": "ua-rodando", "dedup": True, "message": "Já existe uma operação 'update_all' em andamento."},
], ids=["com_urls", "sem_urls"])
def test_reavaliar_todos_reanexa_ao_lote_em_andamento(abrir_pagina, corpo_dedup):
    sessao = abrir_pagina({
        ("GET", r"/api/history"): lambda req: (200, [_card(1, "b", "https://github.com/a/b")]),
        ("POST", r"/api/update_all"): lambda req: (200, corpo_dedup),
        ("GET", r"/api/status/ua-rodando"): lambda req: (200, _status("running", repos=_REPOS_LOTE)),
    })
    sessao.page.click("#tabBtnHistory")
    sessao.page.click("#updateAllBtn")

    sessao.esperar_que(lambda: sessao.contar("GET", "/api/status/ua-rodando") >= 2, timeout_s=8)
    sessao.esperar("() => document.querySelectorAll('#fileResultsBody .repo-row').length === 3")
    sessao.page.wait_for_timeout(300)

    assert not [d for d in sessao.dialogos if "Erro" in d], sessao.dialogos  # antes: TypeError (urls.length)
    assert not sessao.erros_pagina, sessao.erros_pagina
    assert "em andamento" in sessao.page.inner_text("#fileResultsTitle")
    assert "1/3 analisados" in sessao.page.inner_text("#fileRepoCounter")
    assert sessao.page.is_disabled("#updateAllBtn")  # acompanhando o lote


# ---------------------------------------------------------------------------
# frontend#16 / frontend#19 — banner de atualizações
# ---------------------------------------------------------------------------

_ATUALIZADOS = [
    {"repo_id": 999999, "nome": "e4-removido", "url": "https://github.com/o/e4-removido", "re_disponivel": True},
    {"repo_id": 7, "nome": "e4-ok", "url": "https://github.com/o/e4-ok", "re_disponivel": True},
    {"repo_id": 8, "nome": "e4-ocupado", "url": "https://github.com/o/e4-ocupado", "re_disponivel": True},
]


def _mocks_banner(extra=None):
    def _accept(req):
        rid = int(urlsplit(req.url).path.rsplit("/", 1)[-1])
        if rid == 999999:
            return 404, {"detail": "Repositorio com ID 999999 nao encontrado."}
        if rid == 8:
            return 409, {"detail": "Já há um pipeline Reversa em andamento para este repositório (task t-8)."}
        return 200, {"repo_id": rid, "accepted": True, "task_id": "t-ok", "renamed_to": None}

    mocks = {
        ("GET", r"/api/check_updates"): lambda req: (200, {"task_id": "cu-e4", "dedup": False}),
        ("GET", r"/api/status/cu-e4"): lambda req: (200, {"status": "completed", "progress": 100, "message": "",
                                                           "error": None, "result": {"atualizados": _ATUALIZADOS}}),
        ("POST", r"/api/reversa/accept_update/\d+"): _accept,
    }
    mocks.update(extra or {})
    return mocks


def _linha_do_banner(sessao, rid: int):
    return sessao.page.locator(f"#updates-banner .update-item[data-repo-id='{rid}']")


def test_aceitar_atualizacao_que_falha_mantem_a_linha_com_o_motivo(abrir_pagina):
    sessao = abrir_pagina(_mocks_banner())
    _linha_do_banner(sessao, 999999).wait_for(state="visible", timeout=10000)

    _linha_do_banner(sessao, 999999).locator(".mini-btn--accept").click()
    _linha_do_banner(sessao, 7).locator(".mini-btn--accept").click()
    _linha_do_banner(sessao, 8).locator(".mini-btn--accept").click()
    sessao.esperar_que(lambda: sessao.contar("POST", "/api/reversa/accept_update/8") == 1)
    sessao.page.wait_for_timeout(500)

    removido = _linha_do_banner(sessao, 999999)
    assert removido.count() == 1  # antes: removida em silêncio
    assert "nao encontrado" in removido.locator(".update-item__erro").inner_text()
    assert not removido.locator(".mini-btn--accept").is_disabled()  # pode tentar de novo / dispensar
    assert "em andamento" in _linha_do_banner(sessao, 8).locator(".update-item__erro").inner_text()
    assert "Eng. Reversa iniciada" in _linha_do_banner(sessao, 7).inner_text()


def test_dispensar_que_falha_tambem_mantem_a_linha(abrir_pagina):
    sessao = abrir_pagina(_mocks_banner())
    linha = _linha_do_banner(sessao, 999999)
    linha.wait_for(state="visible", timeout=10000)

    linha.locator(".mini-btn--decline").click()
    sessao.esperar_que(lambda: linha.locator(".update-item__erro").count() == 1)

    assert "dispensar" in linha.locator(".update-item__erro").inner_text()


def test_dispensar_com_sucesso_remove_a_linha(abrir_pagina):
    sessao = abrir_pagina(_mocks_banner())
    linha = _linha_do_banner(sessao, 7)
    linha.wait_for(state="visible", timeout=10000)

    linha.locator(".mini-btn--decline").click()
    sessao.esperar_que(lambda: linha.count() == 0)


@pytest.mark.parametrize("viewport", [{"width": 1280, "height": 800}, {"width": 600, "height": 800}],
                         ids=["desktop", "estreito"])
def test_banner_de_atualizacoes_nao_cobre_os_controles_do_servidor(abrir_pagina, viewport):
    sessao = abrir_pagina(_mocks_banner(), viewport=viewport)
    sessao.page.locator("#updates-banner").wait_for(state="visible", timeout=10000)
    sessao.page.wait_for_timeout(400)  # animação slideDown

    for botao in ("#restartServerBtn", "#shutdownServerBtn"):
        acertou = sessao.page.eval_on_selector(botao, """el => {
            const r = el.getBoundingClientRect();
            const alvo = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
            return !!alvo && el.contains(alvo);
        }""")
        assert acertou, f"{botao} coberto pelo banner"  # antes: o clique caía no #updates-banner
        sessao.page.click(botao, trial=True, timeout=3000)
    assert sessao.page.locator("#updates-banner").is_visible()  # o banner continua à vista


# ---------------------------------------------------------------------------
# Cache-busting (o navegador não pode servir o script/CSS antigos)
# ---------------------------------------------------------------------------

def test_index_referencia_as_versoes_novas_do_script_e_do_css():
    html = _HTML.read_text(encoding="utf-8")
    assert int(re.search(r'script_v4\.js\?v=(\d+)', html).group(1)) >= 21
    assert int(re.search(r'style\.css\?v=(\d+)', html).group(1)) >= 17
