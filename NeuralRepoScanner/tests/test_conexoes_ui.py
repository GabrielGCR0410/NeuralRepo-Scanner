"""Aba Conexões no navegador: index.html e script_v4.js reais, app real.

Mesmo harness dos testes de UI das etapas 3/4: as chamadas /api/* que não têm
mock vão para o app FastAPI de verdade, com o arquivo de conexões isolado por
teste (fixture `isolado` de test_conexoes.py).

Cobre o painel "Onde a inferência roda" (host local ou host remoto pela
Tailscale), a janela "Host remoto pela Tailscale", que só grava ao salvar (PUT
/api/conexoes/tailscale), o painel do host local, as chaves do OpenRouter e a
permissão de nuvem. A janela recarrega o estado do servidor a cada abertura e
só abre se o pedido ainda valer (sem troca de aba, "Host local (padrão)", Esc
ou digitação em outro campo durante a espera); durante o salvamento, o
conteúdo dela fica travado. O ID na Tailscale é o IP 100.x.y.z ou o nome
completo .ts.net: o "Testar" recusa o nome curto sem chamar o servidor. O
hermetic_test_env define um host remoto no .env (porta morta do loopback): sem
escolha salva, é ele que aparece em uso.
"""
from __future__ import annotations

import json
import re

import pytest

from tests.test_conexoes import CHAVE, CHAVE_2, isolado  # noqa: F401 — fixture autouse
from tests.test_etapa2_router_frontend_ui import (  # noqa: F401 — fixtures
    ORIGEM, _CABECALHOS_DESCARTADOS, cliente_app, navegador,
)
from tests.test_etapa3_router_frontend_ui import abrir_pagina  # noqa: F401 — fixture

HOSTIL = "<img src=x onerror=window.__xss=1>"
ESTE = "pc-do-grupo.tail1234.ts.net"
ROTA_TAILSCALE = "/api/conexoes/tailscale"
LINHAS = "#tailscaleDispositivos .tailscale-dispositivo"
SUCESSO_GPU_LAB = "Em uso: gpu-lab, pela Tailscale. Se ele não responder, a análise usa o host local."
# A mensagem do servidor (configuracao_local._MSG_NOME_CURTO), que o "Testar" repete.
NOME_CURTO = ("Use o IP 100.x.y.z ou o nome completo terminado em .ts.net (como mini-pc.tail1234.ts.net). "
              "Um nome curto pode ser achado na rede de casa quando a Tailscale está desligada.")
STATUS_DA_JANELA_COM_ERRO = "() => document.getElementById('tailscaleStatus').classList.contains('erro')"


def _abrir_aba(sessao):
    sessao.page.click("#tabBtnConexoes")
    sessao.esperar("() => document.querySelector('#conexoesHosts').children.length > 0")


def _janela_aberta(sessao) -> bool:
    return sessao.page.evaluate("() => document.getElementById('conexoesTailscaleDialog').open")


def _esperar_janela(sessao, aberta: bool = True):
    sessao.esperar("() => document.getElementById('conexoesTailscaleDialog').open === "
                   + ("true" if aberta else "false"))


def _linha(sessao, i: int):
    return sessao.page.locator(LINHAS).nth(i)


def _foco(sessao) -> str:
    """data-campo do elemento com o foco (campos das linhas) ou, sem ele, o id."""
    return sessao.page.evaluate("() => document.activeElement.dataset.campo || document.activeElement.id || ''")


def _esperar_modo(sessao, modo: str):
    """Espera o rádio do modo ("local" ou "remoto") ficar marcado, e o outro não.

    Quem acerta os rádios ao fechar a janela é o evento close, que chega depois
    de ela fechar (o Chromium já devolve o foco a quem abriu dentro do close())."""
    marcado, outro = (("conexoesModoLocal", "conexoesModoRemoto") if modo == "local"
                      else ("conexoesModoRemoto", "conexoesModoLocal"))
    sessao.esperar(f"() => document.getElementById('{marcado}').checked"
                   f" && !document.getElementById('{outro}').checked")


def _corpos_do_put(sessao) -> list:
    """Corpos dos PUT da janela, guardados conforme saem da página."""
    corpos: list = []
    sessao.page.on("request", lambda r: corpos.append(r.post_data_json)
                   if r.method == "PUT" and r.url.endswith(ROTA_TAILSCALE) else None)
    return corpos


def _gravado(arquivo) -> dict:
    return json.loads(arquivo.read_text(encoding="utf-8"))


def _reter_cargas(sessao) -> list:
    """Segura as próximas GET /api/conexoes: as rotas ficam na lista."""
    retidas: list = []
    sessao.page.route("**/api/conexoes", lambda route, req: retidas.append(route))
    return retidas


def _soltar_cargas(sessao, retidas):
    sessao.page.unroute("**/api/conexoes")
    for route in retidas:
        route.fallback()


def _cargas_respondidas(sessao) -> int:
    return sum(1 for r in sessao.respostas if r == ("GET", "/api/conexoes", 200))


def _esperar_status_da_aba(sessao, texto: str):
    sessao.esperar(f"() => document.querySelector('#conexoesStatus').textContent === {json.dumps(texto)}")


def _salvar_pelo_servico(dispositivos, ativo):
    from backend.services import conexoes
    linhas = [{"id": None, "nome": nome, "endereco": endereco, "porta": porta}
              for nome, endereco, porta in dispositivos]
    estado = conexoes.salvar_tailscale(ESTE, linhas, ativo)
    return [h["id"] for h in estado["hosts_remotos"] if h["origem"] == "interface"]


def test_aba_so_carrega_quando_aberta(abrir_pagina):
    sessao = abrir_pagina()
    assert ("GET", "/api/conexoes") not in sessao.requisicoes
    _abrir_aba(sessao)
    assert ("GET", "/api/conexoes") in sessao.requisicoes
    assert sessao.dialogos == [] and sessao.erros_pagina == []


# ------------------------------------------------- onde a inferência roda

@pytest.mark.parametrize("abrir, fechar", [("radio", "esc"), ("botao", "cancelar")])
def test_janela_fecha_sem_gravar_e_o_radio_volta_ao_do_servidor(abrir_pagina, isolado, abrir, fechar):
    from backend.services import conexoes
    conexoes.usar_host("nenhum")  # o host local em uso
    antes = isolado.read_text(encoding="utf-8")
    sessao = abrir_pagina()
    _abrir_aba(sessao)
    p = sessao.page
    grupo = p.get_by_role("radiogroup", name="Onde a inferência roda")
    assert grupo.get_by_role("radio").count() == 2
    assert grupo.get_by_role("radio", name="Host local (padrão)").is_checked()
    assert not grupo.get_by_role("radio", name="Host remoto pela Tailscale").is_checked()
    assert p.inner_text("#conexoesEmUso").startswith("Em uso: host local (")

    abridor = "conexoesModoRemoto" if abrir == "radio" else "conexoesAbrirTailscale"
    p.click(f"#{abridor}")
    _esperar_janela(sessao)
    assert p.get_by_role("dialog", name="Host remoto pela Tailscale").is_visible()
    if abrir == "radio":
        assert p.is_checked("#conexoesModoRemoto")  # marcado enquanto a janela está aberta
    # Sem dispositivo salvo: uma linha vazia, já marcada para uso, e o foco no
    # primeiro campo obrigatório vazio.
    assert p.locator(LINHAS).count() == 1
    linha = p.get_by_role("group", name=re.compile(r"^dispositivo 1$", re.IGNORECASE))
    assert linha.get_by_role("radio", name="Usar").is_checked()
    assert linha.get_by_label("Porta do Ollama").input_value() == "11434"
    assert _foco(sessao) == "tailscaleEsteDispositivo"
    p.get_by_label("Este dispositivo (ID na Tailscale)").fill(ESTE)
    linha.get_by_label("ID na Tailscale").fill("100.64.0.10")

    if fechar == "esc":
        p.keyboard.press("Escape")
    else:
        p.get_by_role("dialog").get_by_role("button", name="Cancelar", exact=True).click()
    _esperar_janela(sessao, aberta=False)
    _esperar_modo(sessao, "local")
    assert _foco(sessao) == abridor
    assert ("PUT", ROTA_TAILSCALE) not in sessao.requisicoes
    assert isolado.read_text(encoding="utf-8") == antes
    assert sessao.dialogos == [] and sessao.erros_pagina == []


def test_setas_no_grupo_de_radios_abrem_a_janela_e_nada_muda_ao_fechar(abrir_pagina):
    from backend.services import conexoes
    conexoes.usar_host("nenhum")
    sessao = abrir_pagina()
    _abrir_aba(sessao)
    p = sessao.page
    p.focus("#conexoesModoLocal")
    p.keyboard.press("ArrowDown")  # escolher pelo teclado também abre a janela
    _esperar_janela(sessao)
    assert _foco(sessao) == "tailscaleEsteDispositivo"
    p.keyboard.press("Escape")
    _esperar_janela(sessao, aberta=False)
    _esperar_modo(sessao, "local")
    assert ("POST", "/api/conexoes/hosts/nenhum/usar") not in sessao.requisicoes
    assert ("PUT", ROTA_TAILSCALE) not in sessao.requisicoes
    assert sessao.dialogos == [] and sessao.erros_pagina == []


def test_salvar_dois_dispositivos_e_usar_o_segundo(abrir_pagina, isolado):
    from backend.services import conexoes
    conexoes.usar_host("nenhum")
    sessao = abrir_pagina()
    corpos = _corpos_do_put(sessao)
    _abrir_aba(sessao)
    p = sessao.page
    p.get_by_role("radio", name="Host remoto pela Tailscale").click()
    _esperar_janela(sessao)

    p.get_by_label("Este dispositivo (ID na Tailscale)").fill(ESTE)
    primeira = _linha(sessao, 0)
    primeira.get_by_label("Nome (opcional)").fill(HOSTIL)
    primeira.get_by_label("ID na Tailscale").fill("100.64.0.10")
    p.get_by_role("button", name="Adicionar dispositivo").click()
    segunda = _linha(sessao, 1)
    assert segunda.locator("[data-campo=endereco]").evaluate("el => el === document.activeElement")
    assert not segunda.get_by_role("radio", name="Usar").is_checked()
    segunda.get_by_label("ID na Tailscale").fill("gpu-lab.tail1234.ts.net")
    segunda.get_by_label("Porta do Ollama").fill("11500")
    segunda.get_by_role("radio", name="Usar").check()
    assert not primeira.get_by_role("radio", name="Usar").is_checked()
    assert corpos == []  # nada vai ao servidor antes de salvar
    p.get_by_role("button", name="Salvar e usar o selecionado").click()

    _esperar_janela(sessao, aberta=False)
    sessao.esperar("() => document.querySelector('#conexoesStatus').classList.contains('ok')")
    assert p.inner_text("#conexoesStatus") == SUCESSO_GPU_LAB
    assert corpos == [{"este_dispositivo": ESTE, "ativo": 1, "carregados": [], "dispositivos": [
        {"id": None, "nome": HOSTIL, "endereco": "100.64.0.10", "porta": 11434},
        {"id": None, "nome": "", "endereco": "gpu-lab.tail1234.ts.net", "porta": 11500},
    ]}]
    _esperar_modo(sessao, "remoto")
    assert _foco(sessao) == "conexoesModoRemoto"

    em_uso = p.locator("#conexoesHosts .conexao-item.em-uso")
    assert em_uso.locator(".conexao-nome").inner_text() == "gpu-lab"
    assert "gpu-lab.tail1234.ts.net, porta 11500" in em_uso.inner_text()
    hostil = p.locator("#conexoesHosts .conexao-item", has_text="100.64.0.10")
    assert hostil.locator(".conexao-nome").inner_text() == HOSTIL
    # No painel, o dispositivo só tem Usar e Testar: editar e remover ficam na janela.
    assert sorted(hostil.locator("button").all_inner_texts()) == ["Testar", "Usar"]
    assert p.inner_text("#conexoesEmUso").startswith(
        "Em uso: gpu-lab (gpu-lab.tail1234.ts.net, porta 11500). Se ele não responder, "
        "a análise usa o host local (")
    assert p.evaluate("() => window.__xss") is None
    assert p.locator("#conexoesTab img").count() == 0

    gravado = _gravado(isolado)
    assert gravado["tailscale_este_dispositivo"] == ESTE
    assert [h["url"] for h in gravado["hosts_remotos"]] == [
        "http://100.64.0.10:11434", "http://gpu-lab.tail1234.ts.net:11500"]
    assert gravado["host_remoto_ativo"] == gravado["hosts_remotos"][1]["id"]
    assert sessao.dialogos == [] and sessao.erros_pagina == []


def test_reabrir_mostra_os_dados_e_remover_apaga_ao_salvar(abrir_pagina, isolado):
    ids = _salvar_pelo_servico([(HOSTIL, "100.64.0.10", None),
                                ("", "gpu-lab.tail1234.ts.net", 11500)], ativo=1)
    sessao = abrir_pagina()
    corpos = _corpos_do_put(sessao)
    _abrir_aba(sessao)
    p = sessao.page
    p.get_by_role("button", name="Dispositivos na Tailscale…").click()
    _esperar_janela(sessao)

    assert p.input_value("#tailscaleEsteDispositivo") == ESTE
    assert [_linha(sessao, i).get_attribute("data-id") for i in range(p.locator(LINHAS).count())] == ids
    linhas = p.evaluate("""() => [...document.querySelectorAll('#tailscaleDispositivos .tailscale-dispositivo')]
        .map(l => ({titulo: l.querySelector('.tailscale-dispositivo-titulo').textContent,
                    usar: l.querySelector('[data-campo=ativo]').checked,
                    nome: l.querySelector('[data-campo=nome]').value,
                    sugestao: l.querySelector('[data-campo=nome]').placeholder,
                    endereco: l.querySelector('[data-campo=endereco]').value,
                    porta: l.querySelector('[data-campo=porta]').value}))""")
    assert linhas == [
        {"titulo": "Dispositivo 1", "usar": False, "nome": HOSTIL, "sugestao": "Automático se vazio",
         "endereco": "100.64.0.10", "porta": "11434"},
        {"titulo": "Dispositivo 2", "usar": True, "nome": "", "sugestao": "Automático: gpu-lab",
         "endereco": "gpu-lab.tail1234.ts.net", "porta": "11500"},
    ]
    assert p.evaluate("() => window.__xss") is None
    assert p.locator("#conexoesTailscaleDialog img").count() == 0

    _linha(sessao, 0).get_by_role("button", name="Remover").click()
    assert p.locator(LINHAS).count() == 1
    assert _linha(sessao, 0).locator(".tailscale-dispositivo-titulo").text_content() == "Dispositivo 1"
    assert _foco(sessao) == "endereco"  # a linha que ficou no lugar
    assert corpos == [] and len(_gravado(isolado)["hosts_remotos"]) == 2  # só sai ao salvar

    p.get_by_role("button", name="Salvar e usar o selecionado").click()
    _esperar_janela(sessao, aberta=False)
    assert _foco(sessao) == "conexoesAbrirTailscale"
    assert corpos == [{"este_dispositivo": ESTE, "ativo": 0, "carregados": ids, "dispositivos": [
        {"id": ids[1], "nome": "", "endereco": "gpu-lab.tail1234.ts.net", "porta": 11500}]}]
    sessao.esperar("() => document.querySelector('#conexoesStatus').classList.contains('ok')")
    assert p.inner_text("#conexoesStatus") == SUCESSO_GPU_LAB
    assert HOSTIL not in p.inner_text("#conexoesHosts")
    gravado = _gravado(isolado)
    assert [h["id"] for h in gravado["hosts_remotos"]] == [ids[1]]
    assert gravado["host_remoto_ativo"] == ids[1]
    assert sessao.dialogos == [] and sessao.erros_pagina == []


def test_host_local_deixa_de_usar_o_remoto_na_hora(abrir_pagina, isolado):
    _salvar_pelo_servico([("GPU do lab", "100.64.0.10", None)], ativo=0)
    sessao = abrir_pagina()
    _abrir_aba(sessao)
    p = sessao.page
    assert p.is_checked("#conexoesModoRemoto")
    assert p.inner_text("#conexoesEmUso").startswith("Em uso: GPU do lab (100.64.0.10, porta 11434).")

    p.get_by_role("radio", name="Host local (padrão)").check()
    sessao.esperar("() => document.querySelector('#conexoesStatus').textContent === 'Inferência no host local.'")
    assert p.is_checked("#conexoesModoLocal") and not p.is_checked("#conexoesModoRemoto")
    assert p.locator("#conexoesHosts .conexao-item.em-uso").count() == 0
    assert p.inner_text("#conexoesEmUso").startswith("Em uso: host local (")
    assert not _janela_aberta(sessao)
    assert ("POST", "/api/conexoes/hosts/nenhum/usar") in sessao.requisicoes
    gravado = _gravado(isolado)
    assert gravado["host_remoto_ativo"] == "nenhum"
    assert [h["url"] for h in gravado["hosts_remotos"]] == ["http://100.64.0.10:11434"]  # continua salvo
    assert sessao.dialogos == [] and sessao.erros_pagina == []


def test_lista_do_painel_usa_e_testa_cada_dispositivo(abrir_pagina, isolado):
    ids = _salvar_pelo_servico([("GPU do lab", "100.64.0.10", None)], ativo=None)
    pedidos = []

    def _testar(req):
        pedidos.append(req.post_data_json["url"])
        return 200, {"ok": False, "url": pedidos[-1], "erro": "O host recusou ou não foi encontrado.",
                     "nome_sugerido": "Host remoto", "na_tailscale": True}

    sessao = abrir_pagina({("POST", r"/api/conexoes/testar"): _testar})
    _abrir_aba(sessao)
    p = sessao.page
    gpu = p.locator("#conexoesHosts .conexao-item", has_text="GPU do lab")
    env = p.locator("#conexoesHosts .conexao-item", has_text=".env")
    assert sorted(gpu.locator("button").all_inner_texts()) == ["Testar", "Usar"]
    assert env.locator(".conexao-selo", has_text=".env").count() == 1
    assert sorted(env.locator("button").all_inner_texts()) == ["Testar", "Usar"]  # sem Editar e Apagar

    gpu.get_by_role("button", name="Testar").click()
    sessao.esperar("() => document.querySelector('#conexoesHosts .conexoes-resultado.erro')")
    assert pedidos == ["http://100.64.0.10:11434"]
    resultado = gpu.locator(".conexoes-resultado").inner_text()
    assert "Confira se a Tailscale está ligada nos dois dispositivos" in resultado
    assert "O endereço é da Tailscale." in resultado

    gpu.get_by_role("button", name="Usar").click()
    sessao.esperar("() => document.querySelector('#conexoesStatus').classList.contains('ok')")
    assert p.inner_text("#conexoesStatus") == ("Em uso: GPU do lab. Se ele não responder, "
                                               "a análise usa o host local.")
    assert p.is_checked("#conexoesModoRemoto")
    assert p.inner_text("#conexoesEmUso").startswith("Em uso: GPU do lab (100.64.0.10, porta 11434).")
    assert _gravado(isolado)["host_remoto_ativo"] == ids[0]
    assert not _janela_aberta(sessao)
    assert sessao.dialogos == [] and sessao.erros_pagina == []


def test_resultado_do_testar_some_quando_o_endereco_do_dispositivo_muda(abrir_pagina, isolado):
    """O resultado do "Testar" vale para o endereço testado. Se o usuário corrige
    o endereço pela janela e salva, a falha do endereço antigo não fica embaixo
    do dispositivo com o endereço novo."""
    _salvar_pelo_servico([("GPU do lab", "100.64.0.10", None)], ativo=None)

    def _testar(req):
        return 200, {"ok": False, "url": req.post_data_json["url"], "erro": "O host recusou ou não foi encontrado.",
                     "nome_sugerido": "Host remoto", "na_tailscale": True}

    sessao = abrir_pagina({("POST", r"/api/conexoes/testar"): _testar})
    _abrir_aba(sessao)
    p = sessao.page
    gpu = p.locator("#conexoesHosts .conexao-item", has_text="GPU do lab")
    gpu.get_by_role("button", name="Testar").click()
    sessao.esperar("() => document.querySelector('#conexoesHosts .conexoes-resultado.erro')")
    assert "http://100.64.0.10:11434" in gpu.locator(".conexoes-resultado").inner_text()

    p.click("#conexoesAbrirTailscale")
    _esperar_janela(sessao)
    p.fill("#tailscaleEsteDispositivo", "100.64.0.1")
    linha = p.locator("#tailscaleDispositivos .tailscale-dispositivo").first
    linha.locator("[data-campo=endereco]").fill("100.64.0.30")
    linha.locator("input[name=tailscaleAtivo]").check()
    p.click("#tailscaleSalvar")
    _esperar_janela(sessao, aberta=False)
    sessao.esperar("() => document.querySelector('#conexoesHosts .conexao-valor').textContent.includes('100.64.0.30')")

    assert [h["url"] for h in _gravado(isolado)["hosts_remotos"]] == ["http://100.64.0.30:11434"]
    assert gpu.locator(".conexoes-resultado").inner_text() == ""  # antes: a falha do endereço antigo
    assert sessao.dialogos == [] and sessao.erros_pagina == []


def test_resultado_do_testar_do_painel_continua_depois_de_abrir_a_janela(abrir_pagina, isolado):
    """A janela recarrega o estado a cada abertura, e a carga redesenha a lista
    do painel. O resultado do "Testar" de um dispositivo continua na tela. Com
    o teste ainda em andamento, o "Testando..." continua, o segundo clique não
    pede outro teste, e a resposta aparece quando chega, no item de mesmo id."""
    _salvar_pelo_servico([("GPU do lab", "100.64.0.10", None), ("Mini PC", "100.64.0.20", None)], ativo=None)

    def _testar(req):
        return 200, {"ok": True, "url": req.post_data_json["url"], "versao": "0.9.9", "erro": None,
                     "nome_sugerido": "gpu-lab", "na_tailscale": True}

    sessao = abrir_pagina({("POST", r"/api/conexoes/testar"): _testar})
    _abrir_aba(sessao)
    p = sessao.page
    gpu = p.locator("#conexoesHosts .conexao-item", has_text="GPU do lab")
    resultado = gpu.locator(".conexoes-resultado")
    outro = p.locator("#conexoesHosts .conexao-item", has_text="Mini PC").locator(".conexoes-resultado")
    respondeu = "Respondeu: Ollama 0.9.9 em http://100.64.0.10:11434. O endereço é da Tailscale."
    com_resposta = ("() => [...document.querySelectorAll('#conexoesHosts .conexoes-resultado.ok')]"
                    ".some(r => r.textContent.startsWith('Respondeu'))")

    def _abrir_e_fechar_a_janela():
        cargas = _cargas_respondidas(sessao)
        p.click("#conexoesAbrirTailscale")
        _esperar_janela(sessao)
        p.keyboard.press("Escape")
        _esperar_janela(sessao, aberta=False)
        sessao.esperar_que(lambda: _cargas_respondidas(sessao) == cargas + 1)

    gpu.get_by_role("button", name="Testar").click()
    sessao.esperar(com_resposta)
    assert resultado.inner_text() == respondeu
    _abrir_e_fechar_a_janela()
    assert resultado.inner_text() == respondeu
    assert "ok" in resultado.get_attribute("class").split()
    assert outro.inner_text() == ""

    # O teste demora (um host fora do alcance leva alguns segundos), e o
    # usuário abre a janela enquanto espera.
    retidos = []
    p.route("**/api/conexoes/testar", lambda route, req: retidos.append(route))
    gpu.get_by_role("button", name="Testar").click()
    sessao.esperar_que(lambda: len(retidos) == 1)
    assert resultado.inner_text() == "Testando..."
    _abrir_e_fechar_a_janela()
    assert resultado.inner_text() == "Testando..."
    gpu.get_by_role("button", name="Testar").click()  # um teste por vez em cada item
    p.wait_for_timeout(200)
    assert len(retidos) == 1
    p.unroute("**/api/conexoes/testar")
    for rota in retidos:
        rota.fallback()
    sessao.esperar(com_resposta)
    assert resultado.inner_text() == respondeu
    assert outro.inner_text() == ""

    # Com a resposta na tela, o item aceita um teste novo.
    pedidos = sessao.contar("POST", "/api/conexoes/testar")
    gpu.get_by_role("button", name="Testar").click()
    sessao.esperar_que(lambda: sessao.contar("POST", "/api/conexoes/testar") == pedidos + 1)
    sessao.esperar(com_resposta)
    assert sessao.dialogos == [] and sessao.erros_pagina == []


def test_com_o_host_do_env_em_uso_a_janela_avisa_e_salvar_troca_para_o_dispositivo(abrir_pagina, isolado):
    sessao = abrir_pagina()
    _abrir_aba(sessao)
    p = sessao.page
    assert p.is_checked("#conexoesModoRemoto")  # o host do .env está em uso
    p.click("#conexoesModoRemoto")  # já marcado: o clique abre a janela mesmo assim
    _esperar_janela(sessao)
    assert "host remoto do arquivo .env" in p.inner_text("#tailscaleStatus")

    p.fill("#tailscaleEsteDispositivo", ESTE)
    _linha(sessao, 0).locator("[data-campo=endereco]").fill("mini-pc.tail1234.ts.net")
    p.click("#tailscaleSalvar")
    _esperar_janela(sessao, aberta=False)
    _esperar_modo(sessao, "remoto")
    assert p.inner_text("#conexoesStatus").startswith("Em uso: mini-pc, pela Tailscale.")
    gravado = _gravado(isolado)
    assert gravado["host_remoto_ativo"] == gravado["hosts_remotos"][0]["id"]

    # O host do .env continua na lista e volta a ser usado pelo botão dele.
    p.locator("#conexoesHosts .conexao-item", has_text=".env").get_by_role("button", name="Usar").click()
    sessao.esperar("() => [...document.querySelectorAll('#conexoesHosts .conexao-item.em-uso')]"
                   ".some(i => i.innerText.includes('.env'))")
    assert _gravado(isolado)["host_remoto_ativo"] is None
    assert p.is_checked("#conexoesModoRemoto")
    assert sessao.dialogos == [] and sessao.erros_pagina == []


# ------------------------------------------------------- erros na janela

def test_ip_fora_da_tailscale_da_erro_na_janela_sem_gravar(abrir_pagina, isolado):
    sessao = abrir_pagina()
    corpos = _corpos_do_put(sessao)
    _abrir_aba(sessao)
    p = sessao.page
    p.click("#conexoesAbrirTailscale")
    _esperar_janela(sessao)
    p.fill("#tailscaleEsteDispositivo", ESTE)
    endereco = _linha(sessao, 0).locator("[data-campo=endereco]")
    nome = _linha(sessao, 0).locator("[data-campo=nome]")
    endereco.fill("192.168.1.10")
    nome.fill("PC da sala")
    p.click("#tailscaleSalvar")

    sessao.esperar("() => document.getElementById('tailscaleStatus').classList.contains('erro')")
    status = p.locator("#tailscaleStatus")
    assert status.inner_text().startswith("Dispositivo 1: esse IP não é da Tailscale.")
    assert status.get_attribute("role") == "alert"
    assert ("PUT", ROTA_TAILSCALE, 400) in sessao.respostas
    assert _janela_aberta(sessao)
    # Nada do que foi digitado se perde; o campo com o problema fica marcado e com o foco.
    assert p.input_value("#tailscaleEsteDispositivo") == ESTE
    assert endereco.input_value() == "192.168.1.10" and nome.input_value() == "PC da sala"
    assert endereco.get_attribute("aria-invalid") == "true"
    assert endereco.evaluate("el => el === document.activeElement")
    assert not isolado.exists()
    assert sessao.dialogos == [] and sessao.erros_pagina == []

    endereco.fill("100.64.0.10")  # corrigido: deixa de aparecer como inválido
    assert endereco.get_attribute("aria-invalid") is None
    p.click("#tailscaleSalvar")
    _esperar_janela(sessao, aberta=False)
    assert len(corpos) == 2 and _gravado(isolado)["hosts_remotos"][0]["nome"] == "PC da sala"


def test_porta_invalida_e_dispositivo_sem_marcar_param_na_janela(abrir_pagina, isolado):
    _salvar_pelo_servico([("GPU do lab", "100.64.0.10", None)], ativo=None)  # host local em uso
    antes = isolado.read_text(encoding="utf-8")
    sessao = abrir_pagina()
    _abrir_aba(sessao)
    p = sessao.page
    assert p.is_checked("#conexoesModoLocal")
    p.click("#conexoesModoRemoto")
    _esperar_janela(sessao)
    usar = _linha(sessao, 0).locator("[data-campo=ativo]")
    assert not usar.is_checked()  # o host local está em uso: nenhum dispositivo marcado

    p.click("#tailscaleSalvar")
    sessao.esperar("() => document.getElementById('tailscaleStatus').textContent === 'Escolha qual dispositivo usar.'")
    assert usar.evaluate("el => el === document.activeElement")

    usar.check()
    porta = _linha(sessao, 0).locator("[data-campo=porta]")
    porta.fill("70000")
    p.click("#tailscaleSalvar")
    sessao.esperar("() => document.getElementById('tailscaleStatus').textContent"
                   " === 'Dispositivo 1: use uma porta de 1 a 65535.'")
    assert porta.get_attribute("aria-invalid") == "true"
    assert porta.evaluate("el => el === document.activeElement")
    assert ("PUT", ROTA_TAILSCALE) not in sessao.requisicoes
    assert isolado.read_text(encoding="utf-8") == antes
    assert sessao.dialogos == [] and sessao.erros_pagina == []


def test_arquivo_ilegivel_da_409_na_janela_e_nada_e_gravado(abrir_pagina, isolado):
    isolado.write_text('{"hosts_remotos": [', encoding="utf-8")
    sessao = abrir_pagina()
    p = sessao.page
    p.click("#tabBtnConexoes")
    sessao.esperar("() => document.querySelector('#conexoesStatus').textContent.includes('Corrija ou apague')")
    assert p.is_checked("#conexoesModoLocal")  # modo seguro: só o host local
    p.click("#conexoesModoRemoto")
    _esperar_janela(sessao)
    p.fill("#tailscaleEsteDispositivo", ESTE)
    _linha(sessao, 0).locator("[data-campo=endereco]").fill("100.64.0.12")
    cargas = sessao.contar("GET", "/api/conexoes")
    p.click("#tailscaleSalvar")

    sessao.esperar_que(lambda: ("PUT", ROTA_TAILSCALE, 409) in sessao.respostas)
    sessao.esperar_que(lambda: sessao.contar("GET", "/api/conexoes") > cargas)  # a aba recarrega
    assert "Corrija ou apague" in p.inner_text("#tailscaleStatus")
    assert p.locator("#tailscaleStatus").get_attribute("role") == "alert"
    assert _janela_aberta(sessao)
    assert _linha(sessao, 0).locator("[data-campo=endereco]").input_value() == "100.64.0.12"
    assert isolado.read_text(encoding="utf-8") == '{"hosts_remotos": ['

    p.keyboard.press("Escape")
    _esperar_janela(sessao, aberta=False)
    _esperar_modo(sessao, "local")
    assert isolado.read_text(encoding="utf-8") == '{"hosts_remotos": ['
    assert sessao.dialogos == [] and sessao.erros_pagina == []


def test_dispositivo_apagado_em_outra_aba_volta_como_novo(abrir_pagina, isolado):
    """Outra aba apagou o dispositivo com a janela aberta: o 404 aparece na janela,
    a aba recarrega e a linha vira dispositivo novo, gravado no "Salvar" seguinte."""
    from backend.services import conexoes
    _salvar_pelo_servico([("GPU do lab", "100.64.0.10", None)], ativo=0)
    sessao = abrir_pagina()
    _abrir_aba(sessao)
    p = sessao.page
    p.click("#conexoesAbrirTailscale")
    _esperar_janela(sessao)
    conexoes.salvar_tailscale(ESTE, [], None)  # a outra aba
    p.click("#tailscaleSalvar")

    sessao.esperar_que(lambda: ("PUT", ROTA_TAILSCALE, 404) in sessao.respostas)
    sessao.esperar("() => !document.querySelector('#tailscaleDispositivos .tailscale-dispositivo').dataset.id")
    assert p.inner_text("#tailscaleStatus").startswith("Item não encontrado.")
    assert "volta como dispositivo novo" in _linha(sessao, 0).locator("[data-resultado]").inner_text()
    assert _janela_aberta(sessao)

    p.click("#tailscaleSalvar")
    _esperar_janela(sessao, aberta=False)
    gravado = _gravado(isolado)
    assert [(h["url"], h["nome"]) for h in gravado["hosts_remotos"]] == [("http://100.64.0.10:11434", "GPU do lab")]
    assert gravado["host_remoto_ativo"] == gravado["hosts_remotos"][0]["id"]
    assert sessao.dialogos == [] and sessao.erros_pagina == []


def test_dispositivo_salvo_em_outra_aba_nao_some_ao_salvar(abrir_pagina, isolado):
    """A janela manda os ids que carregou: o dispositivo que outra aba salvou
    depois que ela abriu continua salvo."""
    from backend.services import conexoes
    ids = _salvar_pelo_servico([("GPU do lab", "100.64.0.10", None)], ativo=0)
    sessao = abrir_pagina()
    corpos = _corpos_do_put(sessao)
    _abrir_aba(sessao)
    p = sessao.page
    p.click("#conexoesAbrirTailscale")
    _esperar_janela(sessao)
    conexoes.salvar_tailscale(ESTE, [  # a outra aba
        {"id": ids[0], "nome": "GPU do lab", "endereco": "100.64.0.10", "porta": 11434},
        {"id": None, "nome": "Servidor", "endereco": "100.64.0.11", "porta": None}], 1)
    _linha(sessao, 0).locator("[data-campo=nome]").fill("GPU renomeada")
    p.click("#tailscaleSalvar")

    _esperar_janela(sessao, aberta=False)
    assert corpos[0]["carregados"] == ids
    gravado = _gravado(isolado)
    assert [h["nome"] for h in gravado["hosts_remotos"]] == ["GPU renomeada", "Servidor"]
    assert gravado["host_remoto_ativo"] == ids[0]
    sessao.esperar("() => document.querySelector('#conexoesHosts').innerText.includes('Servidor')")
    assert sessao.dialogos == [] and sessao.erros_pagina == []


def test_janela_espera_a_carga_da_aba_para_abrir(abrir_pagina, isolado):
    """O rádio clicado antes de GET /api/conexoes responder: a janela espera o
    estado do servidor. Aberta sem ele, mostrava a lista vazia, e salvar apagava
    os dispositivos salvos."""
    ids = _salvar_pelo_servico([("GPU do lab", "100.64.0.10", None),
                                ("Servidor", "gpu-lab.tail1234.ts.net", 11500)], ativo=0)
    sessao = abrir_pagina()
    p = sessao.page
    retidas = []
    p.route("**/api/conexoes", lambda route, req: retidas.append(route))
    p.click("#tabBtnConexoes")
    sessao.esperar_que(lambda: len(retidas) == 1)
    p.click("#conexoesModoRemoto")
    # A espera tem aviso na aba: sem ele, parecia que o clique não fez nada.
    sessao.esperar("() => document.querySelector('#conexoesStatus').textContent === 'Carregando os dispositivos...'")
    assert not _janela_aberta(sessao) and p.locator(LINHAS).count() == 0
    assert len(retidas) == 1  # a janela espera a carga da aba, sem pedir outra

    p.unroute("**/api/conexoes")
    retidas[0].fallback()
    _esperar_janela(sessao)
    assert p.inner_text("#conexoesStatus") == ""
    assert p.input_value("#tailscaleEsteDispositivo") == ESTE
    assert [_linha(sessao, i).get_attribute("data-id") for i in range(p.locator(LINHAS).count())] == ids
    assert p.is_checked("#conexoesModoRemoto")
    p.keyboard.press("Escape")
    _esperar_janela(sessao, aberta=False)
    assert ("PUT", ROTA_TAILSCALE) not in sessao.requisicoes
    assert [h["id"] for h in _gravado(isolado)["hosts_remotos"]] == ids
    assert sessao.dialogos == [] and sessao.erros_pagina == []


def test_janela_nao_abre_sem_o_estado_do_servidor(abrir_pagina, isolado):
    """A carga da aba falhou: o clique tenta de novo e, sem resposta boa, a janela
    não abre e o erro fica na aba. Com o servidor de volta, ela abre com o salvo,
    e a mensagem da falha sai da aba."""
    _salvar_pelo_servico([("GPU do lab", "100.64.0.10", None)], ativo=0)
    antes = isolado.read_bytes()
    falhas = [1, 1]  # a carga da aba e a nova tentativa do clique

    def _get(route, req):
        if falhas:
            falhas.pop()
            return route.fulfill(status=500, content_type="application/json", body='{"detail": "falhou"}')
        return route.fallback()

    sessao = abrir_pagina()
    p = sessao.page
    p.route("**/api/conexoes", _get)
    p.click("#tabBtnConexoes")
    sessao.esperar("() => document.querySelector('#conexoesStatus').textContent.includes('Não foi possível carregar')")
    p.click("#conexoesModoRemoto")
    sessao.esperar_que(lambda: not falhas)
    p.wait_for_timeout(300)
    assert not _janela_aberta(sessao)
    assert not p.is_checked("#conexoesModoRemoto") and not p.is_checked("#conexoesModoLocal")
    assert p.inner_text("#conexoesStatus") == "Não foi possível carregar as conexões: falhou"

    p.click("#conexoesModoRemoto")
    _esperar_janela(sessao)
    assert p.locator(LINHAS).count() == 1 and _linha(sessao, 0).get_attribute("data-id")
    assert p.input_value("#tailscaleEsteDispositivo") == ESTE
    assert p.inner_text("#conexoesStatus") == ""  # a carga deu certo: o erro dela não vale mais
    p.keyboard.press("Escape")
    _esperar_janela(sessao, aberta=False)
    assert p.inner_text("#conexoesStatus") == ""
    assert isolado.read_bytes() == antes
    assert sessao.dialogos == [] and sessao.erros_pagina == []


# --------------------------- a janela só abre se o pedido ainda valer

def test_trocar_de_aba_durante_a_carga_nao_abre_a_janela(abrir_pagina, isolado):
    """O usuário foi para outra aba enquanto a janela esperava a carga. Aberta com
    a aba escondida, ela não aparecia, mas travava a página inteira."""
    _salvar_pelo_servico([("GPU do lab", "100.64.0.10", None)], ativo=None)  # host local em uso
    sessao = abrir_pagina()
    p = sessao.page
    retidas = _reter_cargas(sessao)
    p.click("#tabBtnConexoes")
    sessao.esperar_que(lambda: len(retidas) == 1)
    p.click("#conexoesModoRemoto")
    p.click("#tabBtnHistory")
    _soltar_cargas(sessao, retidas)
    sessao.esperar_que(lambda: _cargas_respondidas(sessao) == 1)
    p.wait_for_timeout(300)
    assert not _janela_aberta(sessao)
    # A página continua respondendo: o campo de busca do Histórico recebe o texto.
    p.click("#historySearchInput", timeout=3000)
    p.keyboard.type("gpu")
    assert p.input_value("#historySearchInput") == "gpu"

    p.click("#tabBtnConexoes")
    sessao.esperar_que(lambda: _cargas_respondidas(sessao) == 2)
    p.wait_for_timeout(300)
    assert not _janela_aberta(sessao)
    _esperar_modo(sessao, "local")
    assert ("PUT", ROTA_TAILSCALE) not in sessao.requisicoes
    assert sessao.dialogos == [] and sessao.erros_pagina == []


def test_escolher_o_host_local_durante_a_carga_nao_abre_a_janela(abrir_pagina, isolado):
    """A janela recarrega o estado antes de abrir. Se, nessa espera, o usuário
    escolhe "Host local (padrão)", ela não abre depois: abria com o rádio do host
    remoto marcado, contra o servidor, que já usava o host local."""
    _salvar_pelo_servico([("GPU do lab", "100.64.0.10", None)], ativo=0)  # o dispositivo em uso
    sessao = abrir_pagina()
    _abrir_aba(sessao)
    p = sessao.page
    retidas = _reter_cargas(sessao)
    p.click("#conexoesModoRemoto")
    sessao.esperar_que(lambda: len(retidas) == 1)  # a janela pede o estado atual
    p.click("#conexoesModoLocal")
    _esperar_status_da_aba(sessao, "Inferência no host local.")
    _soltar_cargas(sessao, retidas)
    sessao.esperar_que(lambda: _cargas_respondidas(sessao) == 2)
    p.wait_for_timeout(300)
    assert not _janela_aberta(sessao)
    _esperar_modo(sessao, "local")
    assert p.inner_text("#conexoesStatus") == "Inferência no host local."
    assert _gravado(isolado)["host_remoto_ativo"] == "nenhum"
    assert ("PUT", ROTA_TAILSCALE) not in sessao.requisicoes
    assert sessao.dialogos == [] and sessao.erros_pagina == []


def test_janela_nao_toma_o_foco_de_quem_digita_em_outro_campo(abrir_pagina, isolado):
    """Durante a espera, o usuário foi digitar em outro campo: a janela não abre, e
    o resto do texto continua indo para o campo dele."""
    sessao = abrir_pagina()
    p = sessao.page
    retidas = _reter_cargas(sessao)
    p.click("#tabBtnConexoes")
    sessao.esperar_que(lambda: len(retidas) == 1)
    p.click("#conexoesModoRemoto")
    p.click("#conexoesChaveNome")
    p.keyboard.type("Conta")
    _soltar_cargas(sessao, retidas)
    sessao.esperar_que(lambda: _cargas_respondidas(sessao) == 1)
    p.wait_for_timeout(300)
    p.keyboard.type(" do grupo")
    assert not _janela_aberta(sessao)
    assert p.input_value("#conexoesChaveNome") == "Conta do grupo"
    assert p.input_value("#tailscaleEsteDispositivo") == ""
    assert _foco(sessao) == "conexoesChaveNome"
    _esperar_modo(sessao, "remoto")  # o host do .env continua em uso
    assert sessao.dialogos == [] and sessao.erros_pagina == []


def test_esc_durante_a_carga_desiste_da_janela(abrir_pagina, isolado):
    sessao = abrir_pagina()
    _abrir_aba(sessao)
    p = sessao.page
    retidas = _reter_cargas(sessao)
    p.click("#conexoesAbrirTailscale")
    _esperar_status_da_aba(sessao, "Carregando os dispositivos...")
    p.keyboard.press("Escape")
    _esperar_status_da_aba(sessao, "")  # o aviso sai junto com o pedido
    _soltar_cargas(sessao, retidas)
    sessao.esperar_que(lambda: _cargas_respondidas(sessao) == 2)
    p.wait_for_timeout(300)
    assert not _janela_aberta(sessao)

    p.click("#conexoesAbrirTailscale")  # um pedido novo abre normalmente
    _esperar_janela(sessao)
    assert _foco(sessao) == "tailscaleEsteDispositivo"
    assert sessao.dialogos == [] and sessao.erros_pagina == []


def test_carga_lida_antes_do_host_local_nao_desfaz_a_escolha(abrir_pagina, isolado, cliente_app):
    """O servidor lê o arquivo e só depois resolve os nomes dos dispositivos, o
    que pode levar 1 s. Uma carga lida antes de "Host local (padrão)" e entregue
    depois dele traz o estado de antes: ela não pode desfazer a escolha na tela."""
    _salvar_pelo_servico([("GPU do lab", "100.64.0.10", None)], ativo=0)
    sessao = abrir_pagina()
    _abrir_aba(sessao)
    p = sessao.page
    lidas = []
    p.route("**/api/conexoes", lambda route, req: lidas.append((route, cliente_app.get("/api/conexoes"))))
    p.click("#tabBtnConexoes")  # a aba recarrega
    sessao.esperar_que(lambda: len(lidas) == 1)
    p.unroute("**/api/conexoes")
    p.click("#conexoesModoLocal")
    _esperar_status_da_aba(sessao, "Inferência no host local.")
    route, resp = lidas[0]
    assert resp.json()["host_remoto_em_uso"]["id"] != "nenhum"  # o estado de antes da escolha
    with p.expect_response("**/api/conexoes"):
        route.fulfill(status=resp.status_code, body=resp.content,
                      headers={k: v for k, v in resp.headers.items()
                               if k.lower() not in _CABECALHOS_DESCARTADOS})
    p.wait_for_timeout(300)
    _esperar_modo(sessao, "local")
    assert p.inner_text("#conexoesEmUso").startswith("Em uso: host local (")
    assert p.locator("#conexoesHosts .conexao-item.em-uso").count() == 0
    assert _gravado(isolado)["host_remoto_ativo"] == "nenhum"
    assert sessao.dialogos == [] and sessao.erros_pagina == []


def test_reabrir_a_janela_mostra_a_lista_atual(abrir_pagina, isolado):
    """Outra aba salvou um dispositivo com a janela aberta. A linha igual a ele é
    recusada com o pedido de fechar e abrir de novo, e a janela reaberta mostra a
    lista atual: ela recarrega o estado do servidor a cada abertura."""
    from backend.services import conexoes
    ids = _salvar_pelo_servico([("GPU do lab", "100.64.0.10", None)], ativo=0)
    sessao = abrir_pagina()
    _abrir_aba(sessao)
    p = sessao.page
    p.click("#conexoesAbrirTailscale")
    _esperar_janela(sessao)
    estado = conexoes.salvar_tailscale(ESTE, [  # a outra aba
        {"id": ids[0], "nome": "GPU do lab", "endereco": "100.64.0.10", "porta": None},
        {"id": None, "nome": "Servidor", "endereco": "100.64.0.11", "porta": None}], 0)
    servidor = [h["id"] for h in estado["hosts_remotos"] if h["origem"] == "interface"][1]
    p.click("#tailscaleAdicionar")
    _linha(sessao, 1).locator("[data-campo=endereco]").fill("100.64.0.11")
    p.click("#tailscaleSalvar")
    sessao.esperar(STATUS_DA_JANELA_COM_ERRO)
    assert p.inner_text("#tailscaleStatus") == ("Dispositivo 2: esse endereço foi salvo em outra aba ou janela. "
                                                "Feche esta janela e abra de novo para ver a lista atual.")
    assert _linha(sessao, 1).locator("[data-campo=endereco]").get_attribute("aria-invalid") == "true"

    p.keyboard.press("Escape")
    _esperar_janela(sessao, aberta=False)
    p.click("#conexoesAbrirTailscale")
    _esperar_janela(sessao)
    assert [_linha(sessao, i).get_attribute("data-id") for i in range(p.locator(LINHAS).count())] == [
        ids[0], servidor]
    assert _linha(sessao, 1).locator("[data-campo=nome]").input_value() == "Servidor"
    assert "Servidor" in p.inner_text("#conexoesHosts")  # o painel atrás da janela também
    p.click("#tailscaleSalvar")  # sem mudança: a mesma lista
    _esperar_janela(sessao, aberta=False)
    assert [h["id"] for h in _gravado(isolado)["hosts_remotos"]] == [ids[0], servidor]
    assert sessao.dialogos == [] and sessao.erros_pagina == []


def test_este_dispositivo_igual_a_um_salvo_em_outra_aba_e_recusado(abrir_pagina, isolado):
    """Outra aba salvou um dispositivo com o ID que a janela agora dá a "Este
    dispositivo". A janela não o via: o servidor recusa e pede para reabrir, e o
    erro vai para "Este dispositivo". Reaberta, a linha dele cai na regra de
    sempre."""
    from backend.services import conexoes
    ids = _salvar_pelo_servico([("GPU do lab", "100.64.0.10", None)], ativo=0)
    sessao = abrir_pagina()
    _abrir_aba(sessao)
    p = sessao.page
    p.click("#conexoesAbrirTailscale")
    _esperar_janela(sessao)
    conexoes.salvar_tailscale(ESTE, [  # a outra aba
        {"id": ids[0], "nome": "GPU do lab", "endereco": "100.64.0.10", "porta": None},
        {"id": None, "nome": "Servidor", "endereco": "100.64.0.11", "porta": None}], 0)
    antes = isolado.read_bytes()
    p.fill("#tailscaleEsteDispositivo", "100.64.0.11")
    p.click("#tailscaleSalvar")
    sessao.esperar(STATUS_DA_JANELA_COM_ERRO)
    assert p.inner_text("#tailscaleStatus") == ("Um dispositivo salvo em outra aba ou janela tem o ID deste "
                                                "dispositivo. Feche esta janela e abra de novo para ver a "
                                                "lista atual.")
    assert p.get_attribute("#tailscaleEsteDispositivo", "aria-invalid") == "true"
    assert _foco(sessao) == "tailscaleEsteDispositivo"

    p.keyboard.press("Escape")
    _esperar_janela(sessao, aberta=False)
    p.click("#conexoesAbrirTailscale")
    _esperar_janela(sessao)
    assert p.input_value("#tailscaleEsteDispositivo") == ESTE  # o salvo, e não o que foi digitado
    p.fill("#tailscaleEsteDispositivo", "100.64.0.11")
    p.click("#tailscaleSalvar")
    sessao.esperar(STATUS_DA_JANELA_COM_ERRO)
    assert p.inner_text("#tailscaleStatus") == "Dispositivo 2: é este mesmo dispositivo. Para ele, use o host local."
    assert _linha(sessao, 1).locator("[data-campo=endereco]").get_attribute("aria-invalid") == "true"
    assert isolado.read_bytes() == antes  # nada foi gravado
    assert sessao.dialogos == [] and sessao.erros_pagina == []


def test_cancelar_e_esc_esperam_o_salvamento_terminar(abrir_pagina, isolado):
    """Com o PUT em andamento, fechar não desfaria a gravação: "Cancelar" fica
    travado e o Esc não fecha a janela."""
    from backend.services import conexoes
    conexoes.usar_host("nenhum")
    sessao = abrir_pagina()
    p = sessao.page
    retidos = []
    p.route("**" + ROTA_TAILSCALE, lambda route, req: retidos.append(route))
    _abrir_aba(sessao)
    p.click("#conexoesModoRemoto")
    _esperar_janela(sessao)
    p.fill("#tailscaleEsteDispositivo", ESTE)
    _linha(sessao, 0).locator("[data-campo=endereco]").fill("100.64.0.10")
    p.click("#tailscaleSalvar")
    sessao.esperar_que(lambda: len(retidos) == 1)
    assert p.is_disabled("#tailscaleCancelar")
    p.keyboard.press("Escape")
    sessao.esperar("() => document.getElementById('tailscaleStatus').textContent === 'Aguarde: ainda salvando.'")
    assert _janela_aberta(sessao)
    assert _gravado(isolado)["host_remoto_ativo"] == "nenhum"

    p.unroute("**" + ROTA_TAILSCALE)
    retidos[0].fallback()
    _esperar_janela(sessao, aberta=False)
    sessao.esperar("() => document.querySelector('#conexoesStatus').classList.contains('ok')")
    assert p.inner_text("#conexoesStatus").startswith("Em uso: ")
    assert not p.is_disabled("#tailscaleCancelar")
    _esperar_modo(sessao, "remoto")
    assert [h["url"] for h in _gravado(isolado)["hosts_remotos"]] == ["http://100.64.0.10:11434"]
    assert sessao.dialogos == [] and sessao.erros_pagina == []


def test_campos_ficam_travados_durante_o_salvamento(abrir_pagina, isolado):
    """Com o PUT em andamento, nada na janela muda. Uma linha removida ou um campo
    trocado agora não iria no pedido (a janela fecharia sem gravá-los), e o erro
    de uma linha cairia em outra."""
    _salvar_pelo_servico([("GPU do lab", "100.64.0.10", None)], ativo=0)
    sessao = abrir_pagina()
    corpos = _corpos_do_put(sessao)
    _abrir_aba(sessao)
    p = sessao.page
    p.click("#conexoesAbrirTailscale")
    _esperar_janela(sessao)
    for endereco in ("mini-pc", "100.64.0.30"):  # o nome curto, o servidor recusa
        p.click("#tailscaleAdicionar")
        p.locator(LINHAS).last.locator("[data-campo=endereco]").fill(endereco)
    retidos = []
    p.route("**" + ROTA_TAILSCALE, lambda route, req: retidos.append(route))
    p.locator(LINHAS).last.locator("[data-campo=endereco]").press("Enter")  # Enter num campo também salva
    sessao.esperar_que(lambda: len(retidos) == 1)
    controles = p.evaluate("""() => [...document.querySelectorAll('#tailscaleCampos input, #tailscaleCampos button')]
        .map(c => ({campo: c.dataset.campo || c.dataset.acao || c.id, travado: c.matches(':disabled')}))""")
    assert len(controles) == 1 + 3 * 6 + 1, controles  # este, 3 linhas (4 campos e 2 botões) e Adicionar
    assert [c["campo"] for c in controles if not c["travado"]] == []
    p.evaluate("() => document.querySelector('#tailscaleDispositivos [data-acao=remover]').click()")
    assert p.locator(LINHAS).count() == 3  # nem um clique de script remove a linha

    p.unroute("**" + ROTA_TAILSCALE)
    retidos[0].fallback()
    sessao.esperar(STATUS_DA_JANELA_COM_ERRO)
    assert p.inner_text("#tailscaleStatus").startswith("Dispositivo 2: use o IP 100.x.y.z")
    endereco = _linha(sessao, 1).locator("[data-campo=endereco]")
    assert endereco.input_value() == "mini-pc" and endereco.get_attribute("aria-invalid") == "true"
    assert endereco.evaluate("el => el === document.activeElement")
    assert not p.locator("#tailscaleCampos").evaluate("el => el.disabled")
    assert not p.is_disabled("#tailscaleEsteDispositivo") and not p.is_disabled("#tailscaleAdicionar")
    assert [d["endereco"] for d in corpos[0]["dispositivos"]] == ["100.64.0.10", "mini-pc", "100.64.0.30"]
    assert sessao.dialogos == [] and sessao.erros_pagina == []


def test_falha_de_rede_ao_salvar_explica_em_portugues(abrir_pagina, isolado):
    sessao = abrir_pagina()
    p = sessao.page
    p.route("**" + ROTA_TAILSCALE, lambda route, req: route.abort())
    _abrir_aba(sessao)
    p.click("#conexoesAbrirTailscale")
    _esperar_janela(sessao)
    p.fill("#tailscaleEsteDispositivo", ESTE)
    _linha(sessao, 0).locator("[data-campo=endereco]").fill("100.64.0.10")
    p.click("#tailscaleSalvar")
    sessao.esperar("() => document.getElementById('tailscaleStatus').classList.contains('erro')")
    assert p.inner_text("#tailscaleStatus") == ("O servidor não respondeu. Confira se ele está rodando "
                                                "e tente de novo.")
    assert _janela_aberta(sessao) and not isolado.exists()
    assert sessao.dialogos == [] and sessao.erros_pagina == []


# ------------------------------------------------- testar e montar a lista

def test_testar_uma_linha_monta_a_url_e_explica_o_resultado(abrir_pagina):
    pedidos = []

    def _testar(req):
        url = req.post_data_json["url"]
        pedidos.append(url)
        if "fd7a" in url:
            return 200, {"ok": False, "url": url, "erro": "O host não respondeu (tempo esgotado).",
                         "nome_sugerido": "Host remoto", "na_tailscale": True}
        return 200, {"ok": True, "url": url, "versao": "0.9.0", "erro": None,
                     "nome_sugerido": "mini-pc", "na_tailscale": False}

    sessao = abrir_pagina({("POST", r"/api/conexoes/testar"): _testar})
    _abrir_aba(sessao)
    p = sessao.page
    p.click("#conexoesAbrirTailscale")
    _esperar_janela(sessao)

    primeira = _linha(sessao, 0)
    primeira.locator("[data-campo=endereco]").fill("fd7a:115c:a1e0::1")
    primeira.locator("[data-campo=porta]").fill("11500")
    primeira.get_by_role("button", name="Testar").click()
    sessao.esperar("() => document.querySelectorAll('#tailscaleDispositivos [data-resultado]')[0]"
                   ".classList.contains('erro')")
    assert pedidos == ["http://[fd7a:115c:a1e0::1]:11500"]
    texto = primeira.locator("[data-resultado]").inner_text()
    assert texto.startswith("O host não respondeu (tempo esgotado).")
    assert ("Confira se a Tailscale está ligada nos dois dispositivos e se o Ollama do outro "
            "aceita conexões pela Tailscale.") in texto
    assert "O endereço é da Tailscale." in texto

    p.click("#tailscaleAdicionar")
    segunda = _linha(sessao, 1)
    segunda.locator("[data-campo=endereco]").fill("mini-pc.tail1234.ts.net")
    segunda.get_by_role("button", name="Testar").click()
    sessao.esperar("() => document.querySelectorAll('#tailscaleDispositivos [data-resultado]')[1]"
                   ".textContent.startsWith('Respondeu')")
    assert pedidos[1] == "http://mini-pc.tail1234.ts.net:11434"
    texto = segunda.locator("[data-resultado]").inner_text()
    assert "Respondeu: Ollama 0.9.0 em http://mini-pc.tail1234.ts.net:11434." in texto
    assert "Nome sugerido: mini-pc." in texto  # o campo Nome está vazio
    assert "Esse nome não aponta para um IP da Tailscale: o tráfego não passaria por ela." in texto
    assert "aviso" in segunda.locator("[data-resultado]").get_attribute("class").split()

    # ID com a porta junto: a janela explica sem chamar o servidor.
    segunda.locator("[data-campo=endereco]").fill("mini-pc.tail1234.ts.net:11434")
    segunda.get_by_role("button", name="Testar").click()
    sessao.esperar("() => document.querySelectorAll('#tailscaleDispositivos [data-resultado]')[1]"
                   ".textContent.includes('a porta tem campo próprio')")
    assert len(pedidos) == 2
    assert ("PUT", ROTA_TAILSCALE) not in sessao.requisicoes
    assert sessao.dialogos == [] and sessao.erros_pagina == []


def test_testar_na_janela_usa_a_url_salva_do_dispositivo(abrir_pagina):
    """Um host salvo antes da janela, com https, é testado pela URL salva, que o
    servidor mantém ao salvar. Com o ID ou a porta trocados, vale a URL nova."""
    from backend.services import conexoes
    conexoes.adicionar_host("https://ollama.exemplo.com:8443", "Servidor antigo", usar=False)
    pedidos = []

    def _testar(req):
        pedidos.append(req.post_data_json["url"])
        return 200, {"ok": False, "url": pedidos[-1], "erro": "O host recusou ou não foi encontrado.",
                     "nome_sugerido": "Host remoto", "na_tailscale": None}

    sessao = abrir_pagina({("POST", r"/api/conexoes/testar"): _testar})
    _abrir_aba(sessao)
    p = sessao.page
    p.click("#conexoesAbrirTailscale")
    _esperar_janela(sessao)
    linha = _linha(sessao, 0)
    livre = "() => !document.querySelector('#tailscaleDispositivos [data-resultado]').dataset.testando"
    passos = [("ollama.exemplo.com", "8443"), ("ollama.exemplo.com", "8444"),
              ("ollama.exemplo.com", "8443"), ("mini-pc.tail1234.ts.net", "8443")]
    for n, (endereco, porta) in enumerate(passos, start=1):
        linha.locator("[data-campo=endereco]").fill(endereco)
        linha.locator("[data-campo=porta]").fill(porta)
        linha.get_by_role("button", name="Testar").click()
        sessao.esperar_que(lambda n=n: len(pedidos) == n)
        sessao.esperar(livre)  # um teste por vez em cada linha
    assert pedidos == ["https://ollama.exemplo.com:8443", "http://ollama.exemplo.com:8444",
                       "https://ollama.exemplo.com:8443", "http://mini-pc.tail1234.ts.net:8443"]
    assert sessao.dialogos == [] and sessao.erros_pagina == []


def test_testar_na_janela_compara_o_ipv6_como_o_servidor(abrir_pagina):
    """Com colchetes, por extenso, em maiúsculas ou com o ponto final, o IPv6 é o
    mesmo ID para o servidor, que mantém a URL salva (https): o "Testar" também a
    usa. Numa linha nova, a URL do teste leva o ID na forma em que o servidor o
    grava, e o IPv4 escrito como IPv6 volta a ser o IPv4."""
    from backend.services import conexoes
    conexoes.adicionar_host("https://[fd7a:115c:a1e0::1]:8443", "Servidor antigo", usar=False)
    pedidos = []

    def _testar(req):
        pedidos.append(req.post_data_json["url"])
        return 200, {"ok": False, "url": pedidos[-1], "erro": "O host recusou ou não foi encontrado.",
                     "nome_sugerido": "Host remoto", "na_tailscale": True}

    sessao = abrir_pagina({("POST", r"/api/conexoes/testar"): _testar})
    _abrir_aba(sessao)
    p = sessao.page
    p.click("#conexoesAbrirTailscale")
    _esperar_janela(sessao)
    p.click("#tailscaleAdicionar")

    def _testar_linha(i, endereco, porta):
        linha = _linha(sessao, i)
        linha.locator("[data-campo=endereco]").fill(endereco)
        linha.locator("[data-campo=porta]").fill(porta)
        n = len(pedidos)
        linha.get_by_role("button", name="Testar").click()
        sessao.esperar_que(lambda: len(pedidos) == n + 1)
        sessao.esperar(f"() => !document.querySelectorAll('#tailscaleDispositivos [data-resultado]')[{i}]"
                       ".dataset.testando")
        return pedidos[-1]

    for escrito in ("fd7a:115c:a1e0::1", "[fd7a:115c:a1e0::1]", "fd7a:115c:a1e0:0:0:0:0:1", "FD7A:115C:A1E0::1."):
        assert _testar_linha(0, escrito, "8443") == "https://[fd7a:115c:a1e0::1]:8443", escrito
    assert _testar_linha(0, "fd7a:115c:a1e0:0:0:0:0:1", "8444") == "http://[fd7a:115c:a1e0::1]:8444"
    assert _testar_linha(1, "[FD7A:115C:A1E0:0::2]", "") == "http://[fd7a:115c:a1e0::2]:11434"
    assert _testar_linha(1, "::ffff:100.64.0.10", "11500") == "http://100.64.0.10:11500"
    assert sessao.dialogos == [] and sessao.erros_pagina == []


def test_nome_curto_e_recusado_na_janela(abrir_pagina, isolado):
    """O ID é o IP 100.x.y.z ou o nome completo .ts.net: com a Tailscale
    desligada, o nome curto pode ser achado na rede de casa. O "Testar" o recusa
    sem chamar o servidor, com a mesma mensagem que o servidor dá ao salvar."""
    pedidos = []

    def _testar(req):
        pedidos.append(req.post_data_json["url"])
        return 200, {"ok": True, "url": pedidos[-1], "versao": "0.9.0", "erro": None,
                     "nome_sugerido": "mini-pc", "na_tailscale": True}

    sessao = abrir_pagina({("POST", r"/api/conexoes/testar"): _testar})
    _abrir_aba(sessao)
    p = sessao.page
    p.click("#conexoesAbrirTailscale")
    _esperar_janela(sessao)
    p.fill("#tailscaleEsteDispositivo", ESTE)
    linha = _linha(sessao, 0)
    resultado = linha.locator("[data-resultado]")
    for curto in ("mini-pc", "MINI-PC.", " pc-do-grupo "):
        resultado.evaluate("el => { el.textContent = ''; }")
        linha.locator("[data-campo=endereco]").fill(curto)
        linha.get_by_role("button", name="Testar").click()
        sessao.esperar(f"() => document.querySelector('#tailscaleDispositivos [data-resultado]').textContent"
                       f" === {json.dumps(NOME_CURTO)}")
        assert "erro" in resultado.get_attribute("class").split(), curto
    assert pedidos == []

    p.click("#tailscaleSalvar")  # ao salvar, o servidor recusa com a mesma mensagem, na linha
    sessao.esperar(STATUS_DA_JANELA_COM_ERRO)
    assert p.inner_text("#tailscaleStatus") == "Dispositivo 1: u" + NOME_CURTO[1:]
    endereco = linha.locator("[data-campo=endereco]")
    assert endereco.get_attribute("aria-invalid") == "true"
    assert endereco.evaluate("el => el === document.activeElement")
    assert not isolado.exists()

    endereco.fill("mini-pc.tail1234.ts.net")  # o nome completo passa
    linha.get_by_role("button", name="Testar").click()
    sessao.esperar_que(lambda: pedidos == ["http://mini-pc.tail1234.ts.net:11434"])
    sessao.esperar("() => !document.querySelector('#tailscaleDispositivos [data-resultado]').dataset.testando")
    p.click("#tailscaleSalvar")
    _esperar_janela(sessao, aberta=False)
    assert [h["url"] for h in _gravado(isolado)["hosts_remotos"]] == ["http://mini-pc.tail1234.ts.net:11434"]
    assert sessao.dialogos == [] and sessao.erros_pagina == []


def test_este_dispositivo_salvo_com_nome_curto_e_recusado_ao_salvar(abrir_pagina, isolado):
    """Um "Este dispositivo" curto, salvo antes da regra do nome completo, aparece
    na janela. Ao salvar, o servidor o recusa, e o erro vai para esse campo."""
    _salvar_pelo_servico([("GPU do lab", "100.64.0.10", None)], ativo=0)
    dados = _gravado(isolado)
    dados["tailscale_este_dispositivo"] = "pc-do-grupo"  # como ficou gravado antes da regra
    isolado.write_text(json.dumps(dados), encoding="utf-8")
    antes = isolado.read_bytes()
    sessao = abrir_pagina()
    _abrir_aba(sessao)
    p = sessao.page
    p.click("#conexoesAbrirTailscale")
    _esperar_janela(sessao)
    assert p.input_value("#tailscaleEsteDispositivo") == "pc-do-grupo"
    p.click("#tailscaleSalvar")
    sessao.esperar(STATUS_DA_JANELA_COM_ERRO)
    assert p.inner_text("#tailscaleStatus") == NOME_CURTO
    assert p.get_attribute("#tailscaleEsteDispositivo", "aria-invalid") == "true"
    assert _foco(sessao) == "tailscaleEsteDispositivo"
    assert isolado.read_bytes() == antes

    p.fill("#tailscaleEsteDispositivo", ESTE)
    p.click("#tailscaleSalvar")
    _esperar_janela(sessao, aberta=False)
    assert _gravado(isolado)["tailscale_este_dispositivo"] == ESTE
    assert sessao.dialogos == [] and sessao.erros_pagina == []


def test_adicionar_dispositivo_para_em_50_linhas(abrir_pagina):
    sessao = abrir_pagina()
    _abrir_aba(sessao)
    p = sessao.page
    p.click("#conexoesAbrirTailscale")
    _esperar_janela(sessao)
    p.evaluate("() => { for (let i = 0; i < 60; i++) document.getElementById('tailscaleAdicionar').click(); }")
    assert p.locator(LINHAS).count() == 50
    assert p.is_disabled("#tailscaleAdicionar")
    assert p.locator(LINHAS).last.locator(".tailscale-dispositivo-titulo").text_content() == "Dispositivo 50"
    p.locator(LINHAS).last.get_by_role("button", name="Remover").click()
    assert p.locator(LINHAS).count() == 49 and not p.is_disabled("#tailscaleAdicionar")


@pytest.mark.parametrize("largura", [1280, 375])
def test_janela_cabe_na_largura_sem_rolagem_horizontal(abrir_pagina, largura):
    _salvar_pelo_servico([("Estação de trabalho do laboratório de redes",
                           "estacao-do-laboratorio-de-redes.tail1234.ts.net", None),
                          ("", "fd7a:115c:a1e0:ab12:4843:cd96:6258:b240", 11500)], ativo=0)
    sessao = abrir_pagina(viewport={"width": largura, "height": 800})
    _abrir_aba(sessao)
    p = sessao.page
    p.click("#conexoesAbrirTailscale")
    _esperar_janela(sessao)
    p.click("#tailscaleAdicionar")
    p.click("#tailscaleSalvar")  # a linha nova vazia: erro do servidor no rodapé
    sessao.esperar("() => document.getElementById('tailscaleStatus').classList.contains('erro')")
    medidas = p.evaluate("""() => {
        const d = document.getElementById('conexoesTailscaleDialog');
        const r = d.getBoundingClientRect();
        const fora = [...d.querySelectorAll('*')].filter(el => {
            const c = el.getBoundingClientRect();
            return c.width > 0 && (c.left < r.left - 0.5 || c.right > r.right + 0.5);
        }).map(el => el.id || el.className || el.tagName);
        const foco = document.activeElement;
        return {esquerda: r.left, direita: innerWidth - r.right, rolagem: d.scrollWidth - d.clientWidth,
                pagina: document.documentElement.scrollWidth, fora,
                foco: foco.dataset.campo || foco.id, foco_embaixo: foco.getBoundingClientRect().bottom,
                rodape_em_cima: document.querySelector('.tailscale-rodape').getBoundingClientRect().top};
    }""")
    assert medidas["esquerda"] >= 15.5 and medidas["direita"] >= 15.5, medidas
    assert medidas["rolagem"] <= 0 and medidas["fora"] == [], medidas
    assert medidas["pagina"] <= largura, medidas
    # O campo do erro (o ID da linha nova) fica à vista, e não atrás do rodapé fixo.
    assert p.inner_text("#tailscaleStatus") == "Dispositivo 3: informe o ID na Tailscale."
    assert medidas["foco"] == "endereco" and medidas["foco_embaixo"] <= medidas["rodape_em_cima"], medidas


def _medir_painel(sessao) -> dict:
    """Largura da página e elementos da aba que passam da borda direita dela
    ou cujo texto vaza da própria caixa."""
    return sessao.page.evaluate("""() => {
        const aba = document.getElementById('conexoesTab').getBoundingClientRect();
        const fora = [...document.querySelectorAll('#conexoesTab .conexoes-painel *')].filter(el => {
            const c = el.getBoundingClientRect();
            const textoVaza = el.tagName !== 'INPUT' && el.scrollWidth > el.clientWidth + 1;
            return c.width > 0 && (c.right > aba.right + 0.5 || textoVaza);
        }).map(el => el.id || el.className || el.tagName);
        return {pagina: document.documentElement.scrollWidth, fora};
    }""")


def test_painel_cabe_em_375_px_com_nome_longo_e_url_de_ipv6(abrir_pagina):
    nome = "Estacao" + "X" * 53  # 60 caracteres, sem espaço
    _salvar_pelo_servico([(nome, "fd7a:115c:a1e0:ab12:4843:cd96:6258:b240", 11500)], ativo=None)

    def _testar(req):
        return 200, {"ok": False, "url": req.post_data_json["url"], "erro": "O host recusou ou não foi encontrado.",
                     "nome_sugerido": "Host remoto", "na_tailscale": True}

    sessao = abrir_pagina({("POST", r"/api/conexoes/testar"): _testar}, viewport={"width": 375, "height": 812})
    _abrir_aba(sessao)
    p = sessao.page
    item = p.locator("#conexoesHosts .conexao-item", has_text="porta 11500")
    item.get_by_role("button", name="Testar").click()
    sessao.esperar("() => document.querySelector('#conexoesHosts .conexoes-resultado.erro')")
    medidas = _medir_painel(sessao)
    assert medidas["pagina"] <= 375 and medidas["fora"] == [], medidas

    item.get_by_role("button", name="Usar").click()
    sessao.esperar("() => document.querySelector('#conexoesStatus').classList.contains('ok')")
    assert nome in p.inner_text("#conexoesStatus") and nome in p.inner_text("#conexoesEmUso")
    medidas = _medir_painel(sessao)
    assert medidas["pagina"] <= 375 and medidas["fora"] == [], medidas


# ------------------------------------------------------------- host local

_IGNORADO = ('{origem} não é um endereço deste computador e foi ignorado. O host local em uso é {url}. '
             'Para usar o Ollama de outra máquina, escolha "Host remoto pela Tailscale" na aba Conexões.')


def test_host_local_e_sempre_este_computador(abrir_pagina, monkeypatch):
    """O host local só pode ser este computador, e a ajuda diz isso. Com o
    endereço de outra máquina no .env, o servidor ignora o valor: o painel
    mostra em uso o padrão e avisa, com a frase do servidor. O aviso continua
    enquanto o .env estiver assim, sempre com o endereço que vale."""
    from backend import config
    monkeypatch.setattr(config, "VALORES_DO_ENV",
                        {**config.VALORES_DO_ENV, "OLLAMA_LOCAL_URL": "http://100.64.0.5:11434"})
    sessao = abrir_pagina()
    _abrir_aba(sessao)
    p = sessao.page
    painel = p.locator("#conexoesTab .conexoes-painel", has=p.locator("#conexoesFormLocal"))
    assert "O endereço é sempre deste computador: 127.0.0.1 ou localhost" in painel.inner_text()
    assert p.inner_text("#conexoesLocalOrigem").startswith("Em uso: http://127.0.0.1:11434 (")
    assert p.inner_text("#conexoesLocalOrigem").endswith("Usando o padrão.")
    assert p.get_attribute("#conexoesLocalUrl", "placeholder") == "http://127.0.0.1:11434"
    aviso = p.locator("#conexoesLocalAviso")
    do_env = "O OLLAMA_LOCAL_URL do .env"
    assert aviso.is_visible()
    assert aviso.inner_text() == _IGNORADO.format(origem=do_env, url="http://127.0.0.1:11434")
    assert "100.64.0.5" not in p.inner_text("#conexoesTab")

    p.fill("#conexoesLocalUrl", "100.64.0.6")  # outra máquina: o servidor recusa
    p.click("#conexoesFormLocal button[type=submit]")
    sessao.esperar("() => document.querySelector('#conexoesStatus').classList.contains('erro')")
    assert p.inner_text("#conexoesStatus").startswith("O host local precisa ser este computador")
    assert aviso.inner_text() == _IGNORADO.format(origem=do_env, url="http://127.0.0.1:11434")

    p.fill("#conexoesLocalUrl", "127.0.0.1:11500")
    p.click("#conexoesFormLocal button[type=submit]")
    _esperar_status_da_aba(sessao, "Host local salvo.")
    assert p.inner_text("#conexoesLocalOrigem").startswith("Em uso: http://127.0.0.1:11500 (")
    assert aviso.inner_text() == _IGNORADO.format(origem=do_env, url="http://127.0.0.1:11500")
    assert sessao.dialogos == [] and sessao.erros_pagina == []


def test_host_local_salvo_em_outra_maquina_some_do_campo_e_o_aviso_sai_ao_salvar(abrir_pagina, isolado):
    """Um arquivo de antes da regra, com o host local em outra máquina: o
    endereço não aparece no campo nem em uso, o painel avisa, e salvar o host
    local (aqui, só o nome) tira o endereço do arquivo e o aviso da tela."""
    isolado.write_text(json.dumps({"versao": 2, "hosts_remotos": [], "host_remoto_ativo": "nenhum",
                                   "host_local": {"url": "http://192.168.1.10:11434"}}), encoding="utf-8")
    sessao = abrir_pagina()
    _abrir_aba(sessao)
    p = sessao.page
    aviso = p.locator("#conexoesLocalAviso")
    assert aviso.inner_text() == _IGNORADO.format(origem="O host local salvo em configuracao_local.json",
                                                  url="http://127.0.0.1:19")
    assert p.input_value("#conexoesLocalUrl") == ""
    assert p.inner_text("#conexoesLocalOrigem").startswith("Em uso: http://127.0.0.1:19 (")
    assert "192.168.1.10" not in p.inner_text("#conexoesTab")

    p.fill("#conexoesLocalNome", "Meu PC")
    p.click("#conexoesFormLocal button[type=submit]")
    _esperar_status_da_aba(sessao, "Host local salvo.")
    assert aviso.inner_text() == "" and not aviso.is_visible()
    assert _gravado(isolado)["host_local"] == {"nome": "Meu PC"}
    assert sessao.dialogos == [] and sessao.erros_pagina == []


def test_abrir_a_janela_nao_apaga_o_que_foi_digitado_no_host_local(abrir_pagina, isolado):
    """A janela recarrega o estado a cada abertura. Essa carga não regrava os
    campos do painel "Host local" que o usuário alterou e não salvou; um campo
    que ele não tocou segue o servidor. O que a própria ação do host local
    devolve (Salvar, Enter e "Restaurar padrão") sempre aparece no campo."""
    from backend.services import conexoes
    sessao = abrir_pagina()
    _abrir_aba(sessao)
    p = sessao.page
    assert p.input_value("#conexoesLocalUrl") == ""

    conexoes.definir_host_local("127.0.0.1:11500", "PC do grupo")  # outra aba salvou
    p.click("#conexoesAbrirTailscale")
    _esperar_janela(sessao)
    p.keyboard.press("Escape")
    _esperar_janela(sessao, aberta=False)
    assert p.input_value("#conexoesLocalUrl") == "http://127.0.0.1:11500"  # campo não tocado: segue o servidor
    assert p.input_value("#conexoesLocalNome") == "PC do grupo"

    p.fill("#conexoesLocalUrl", "http://127.0.0.1:11600")
    p.fill("#conexoesLocalNome", "Meu PC")
    p.click("#conexoesAbrirTailscale")
    _esperar_janela(sessao)
    p.keyboard.press("Escape")
    _esperar_janela(sessao, aberta=False)
    p.click("#conexoesModoRemoto")  # pelo rádio também
    _esperar_janela(sessao)
    p.keyboard.press("Escape")
    _esperar_janela(sessao, aberta=False)
    sessao.esperar_que(lambda: _cargas_respondidas(sessao) == 4)
    assert p.input_value("#conexoesLocalUrl") == "http://127.0.0.1:11600"
    assert p.input_value("#conexoesLocalNome") == "Meu PC"

    p.fill("#conexoesLocalUrl", "127.0.0.1:11700 ")
    p.press("#conexoesLocalUrl", "Enter")
    _esperar_status_da_aba(sessao, "Host local salvo.")
    assert p.input_value("#conexoesLocalUrl") == "http://127.0.0.1:11700"  # a forma normalizada do servidor
    p.click("#conexoesLocalRestaurar")
    _esperar_status_da_aba(sessao, "Host local restaurado.")
    assert p.input_value("#conexoesLocalUrl") == "" and p.input_value("#conexoesLocalNome") == ""
    assert sessao.dialogos == [] and sessao.erros_pagina == []


def test_carga_durante_a_digitacao_no_host_local_nao_apaga_o_texto(abrir_pagina, isolado):
    """O usuário escolhe o host remoto e, durante a espera, vai digitar no campo
    do host local: a janela não abre, e a carga não apaga o texto dele."""
    sessao = abrir_pagina()
    _abrir_aba(sessao)
    p = sessao.page
    retidas = _reter_cargas(sessao)
    p.click("#conexoesModoRemoto")
    sessao.esperar_que(lambda: len(retidas) == 1)
    p.click("#conexoesLocalUrl")
    p.keyboard.type("http://127.0.0.1:1170")
    _soltar_cargas(sessao, retidas)
    sessao.esperar_que(lambda: _cargas_respondidas(sessao) == 2)
    p.wait_for_timeout(300)
    p.keyboard.type("0")
    assert not _janela_aberta(sessao)
    assert p.input_value("#conexoesLocalUrl") == "http://127.0.0.1:11700"
    assert _foco(sessao) == "conexoesLocalUrl"
    assert sessao.dialogos == [] and sessao.erros_pagina == []


def test_carga_nao_fecha_a_edicao_aberta_de_uma_chave(abrir_pagina, isolado):
    """Uma carga (abrir a janela ou voltar à aba) redesenha as listas do painel:
    a edição aberta de uma chave continua aberta, com o que foi digitado e com o
    foco no mesmo campo. Salvar fecha a edição."""
    from backend.services import conexoes
    conexoes.adicionar_chave(CHAVE, "Chave A")
    sessao = abrir_pagina()
    _abrir_aba(sessao)
    p = sessao.page

    def _item():
        return p.locator("#conexoesChaves .conexao-item", has_text="Chave A")

    _item().get_by_role("button", name="Editar").click()
    _item().locator("[data-campo=nome]").fill("Nome novo")
    p.click("#conexoesAbrirTailscale")
    _esperar_janela(sessao)
    p.keyboard.press("Escape")
    _esperar_janela(sessao, aberta=False)
    sessao.esperar_que(lambda: _cargas_respondidas(sessao) == 2)
    assert _item().locator(".conexao-edicao").is_visible()
    assert _item().locator("[data-campo=nome]").input_value() == "Nome novo"

    retidas = _reter_cargas(sessao)
    p.click("#tabBtnConexoes")  # voltar à aba recarrega
    sessao.esperar_que(lambda: len(retidas) == 1)
    _item().locator("[data-campo=nome]").click()
    p.keyboard.press("End")
    p.keyboard.type(" do")
    _soltar_cargas(sessao, retidas)
    sessao.esperar_que(lambda: _cargas_respondidas(sessao) == 3)
    p.wait_for_timeout(300)
    p.keyboard.type(" grupo")
    assert _item().locator("[data-campo=nome]").input_value() == "Nome novo do grupo"
    assert _foco(sessao) == "nome"

    _item().get_by_role("button", name="Salvar").click()
    _esperar_status_da_aba(sessao, "Alterações salvas.")
    item = p.locator("#conexoesChaves .conexao-item", has_text="Nome novo do grupo")
    assert not item.locator(".conexao-edicao").is_visible()
    item.get_by_role("button", name="Editar").click()
    assert item.locator("[data-campo=nome]").input_value() == "Nome novo do grupo"  # o valor do servidor
    assert sessao.dialogos == [] and sessao.erros_pagina == []


# ------------------------------------------------------- chaves e nuvem

def test_chave_aparece_so_mascarada_e_o_campo_e_limpo(abrir_pagina):
    sessao = abrir_pagina()
    _abrir_aba(sessao)
    p = sessao.page
    assert p.locator("#conexoesChaveValor").get_attribute("type") == "password"

    p.fill("#conexoesChaveValor", CHAVE)
    p.click("#conexoesFormChave button[type=submit]")
    sessao.esperar("() => document.querySelectorAll('#conexoesChaves .conexao-item').length === 1")
    assert "sk-or-…cdef" in p.locator("#conexoesChaves").inner_text()
    assert CHAVE not in p.content() and "0123456789abcdef" not in p.content()
    assert p.input_value("#conexoesChaveValor") == ""


def test_permitir_nuvem_pede_confirmacao(abrir_pagina):
    from backend.services import conexoes
    conexoes.definir_nuvem(False)  # a suíte roda com a nuvem permitida (hermetic_test_env)
    recusar = abrir_pagina(dialogos_respostas=lambda tipo, msg: False)
    _abrir_aba(recusar)
    assert not recusar.page.is_checked("#conexoesNuvem")
    recusar.page.click("#conexoesNuvem")
    recusar.esperar_que(lambda: recusar.dialogos)
    assert "nuvem" in recusar.dialogos[0].lower()
    assert not recusar.page.is_checked("#conexoesNuvem")
    assert ("PUT", "/api/conexoes/nuvem") not in recusar.requisicoes

    aceitar = abrir_pagina()
    _abrir_aba(aceitar)
    aceitar.page.click("#conexoesNuvem")
    aceitar.esperar("() => document.querySelector('#conexoesNuvemOrigem').textContent.startsWith('Nuvem permitida')")
    assert ("PUT", "/api/conexoes/nuvem") in aceitar.requisicoes
    assert any("nuvem" in d.lower() for d in aceitar.dialogos)


def test_aba_llm_segue_a_permissao_de_nuvem_desta_aba(abrir_pagina):
    """Com a rota real de GET /api/llm/providers. Com a nuvem desligada, a aba
    LLM mostra só o Ollama e o LM Studio e não cita provedor de nuvem. Depois
    de permitir a nuvem aqui, o provedor de nuvem permitido aparece lá."""
    from backend import config
    from backend.services import conexoes
    conexoes.definir_nuvem(False)  # a suíte roda com a nuvem permitida (hermetic_test_env)
    sessao = abrir_pagina()
    p = sessao.page
    nomes = "#llmProvidersList .llm-provider-card h3"

    p.click("#tabBtnLlm")
    p.locator(nomes).first.wait_for(state="visible", timeout=15000)
    assert sorted(p.locator(nomes).all_text_contents()) == ["lmstudio", "ollama"]
    texto = p.inner_text("#llmTab").lower()
    assert "só os provedores locais aparecem" in texto
    for nuvem in ("openrouter", "nvidia", "xai", "openai", "google"):
        assert nuvem not in texto, nuvem

    _abrir_aba(sessao)
    p.click("#conexoesNuvem")
    sessao.esperar("() => document.querySelector('#conexoesNuvemOrigem').textContent.startsWith('Nuvem permitida')")
    p.click("#tabBtnLlm")
    sessao.esperar(f"() => [...document.querySelectorAll('{nomes}')].some(h => h.textContent === 'openrouter')")
    assert sorted(p.locator(nomes).all_text_contents()) == sorted(config.QUARANTINE_ALLOWED_PROVIDERS)
    assert sessao.erros_pagina == []


def test_chaves_editar_usar_nao_usar_e_apagar(abrir_pagina, isolado):
    """A lista de chaves: Editar e Salvar, Usar, "Não usar chave" e Apagar, com a
    confirmação recusada e depois aceita."""
    from backend.services import conexoes
    conexoes.adicionar_chave(CHAVE, "Conta A")
    conexoes.adicionar_chave(CHAVE_2, "Conta B", usar=False)
    respostas = [False, True]  # o primeiro "Apagar" é recusado
    sessao = abrir_pagina(dialogos_respostas=lambda tipo, msg: respostas.pop(0))
    _abrir_aba(sessao)
    p = sessao.page
    status = "() => document.querySelector('#conexoesStatus').textContent === {!r}"

    def _item(nome):
        return p.locator("#conexoesChaves .conexao-item", has_text=nome)

    def _chaves():
        g = _gravado(isolado)
        ativa = g["chave_openrouter_ativa"]
        return [(c["nome"], c["id"] == ativa) for c in g["chaves_openrouter"]], ativa

    _item("Conta A").get_by_role("button", name="Editar").click()
    _item("Conta A").locator("[data-campo=nome]").fill("Conta do grupo")
    _item("Conta A").get_by_role("button", name="Salvar").click()
    sessao.esperar(status.format("Alterações salvas."))
    assert _chaves()[0] == [("Conta do grupo", True), ("Conta B", False)]
    assert _gravado(isolado)["chaves_openrouter"][0]["api_key"] == CHAVE  # a chave não mudou

    _item("Conta B").get_by_role("button", name="Usar").click()
    sessao.esperar(status.format("Em uso: Conta B."))
    assert _chaves()[0] == [("Conta do grupo", False), ("Conta B", True)]
    assert _item("Conta B").get_attribute("class").split().count("em-uso") == 1

    p.click("#conexoesNenhumaChave")
    sessao.esperar(status.format("Nenhuma chave em uso."))
    assert _chaves()[1] == "nenhum" and p.is_disabled("#conexoesNenhumaChave")
    assert p.locator("#conexoesChaves .conexao-item.em-uso").count() == 0

    _item("Conta B").get_by_role("button", name="Apagar").click()
    sessao.esperar_que(lambda: len(sessao.dialogos) == 1)
    p.wait_for_timeout(200)
    assert len(_gravado(isolado)["chaves_openrouter"]) == 2  # confirmação recusada: nada muda
    _item("Conta B").get_by_role("button", name="Apagar").click()
    sessao.esperar(status.format('"Conta B" apagado.'))
    assert _chaves()[0] == [("Conta do grupo", False)]
    assert sessao.dialogos == ['confirm: Apagar "Conta B"? Esta ação não pode ser desfeita.'] * 2
    assert CHAVE not in p.content() and CHAVE_2 not in p.content()
    assert sessao.erros_pagina == []


def test_nova_chave_sai_do_campo_quando_a_edicao_falha(abrir_pagina):
    from backend.services import conexoes
    conexoes.adicionar_chave(CHAVE, "Conta do grupo")
    sessao = abrir_pagina()
    _abrir_aba(sessao)
    p = sessao.page
    item = p.locator("#conexoesChaves .conexao-item", has_text="Conta do grupo")
    item.locator("button[data-acao=editar]").click()
    item.locator("[data-campo=valor]").fill("chave com espaco")
    item.locator("button[data-acao=salvar]").click()
    sessao.esperar("() => document.querySelector('#conexoesStatus').classList.contains('erro')")
    assert item.locator("[data-campo=valor]").input_value() == ""


def test_mensagem_do_arquivo_ilegivel_sai_quando_o_servidor_volta_ao_normal(abrir_pagina, isolado):
    from backend import config
    isolado.write_text('{"hosts_remotos": [', encoding="utf-8")
    sessao = abrir_pagina()
    sessao.page.click("#tabBtnConexoes")
    sessao.esperar("() => document.querySelector('#conexoesStatus').textContent.includes('Corrija ou apague')")
    isolado.unlink()
    config.ERRO_CONFIG_LOCAL = ""  # o que o reinício faz
    sessao.page.click("#tabBtnConexoes")
    sessao.esperar("() => document.querySelector('#conexoesStatus').textContent === ''")


def test_caixa_da_nuvem_mostra_o_estado_do_servidor_depois_do_409(abrir_pagina, isolado):
    """Arquivo quebrado com a aba aberta: desmarcar a nuvem dá 409, o servidor já
    entrou no modo seguro e a caixa não pode voltar a aparecer marcada."""
    from backend.services import conexoes
    conexoes.definir_nuvem(True)
    sessao = abrir_pagina()
    _abrir_aba(sessao)
    assert sessao.page.is_checked("#conexoesNuvem")
    isolado.write_text("{ quebrado", encoding="utf-8")
    sessao.page.click("#conexoesNuvem")
    sessao.esperar("() => document.querySelector('#conexoesStatus').textContent.includes('Corrija ou apague')")
    sessao.esperar("() => document.querySelector('#conexoesNuvemOrigem').textContent.startsWith('Somente local')")
    sessao.page.wait_for_timeout(300)  # o handler da caixa termina depois da recarga
    assert not sessao.page.is_checked("#conexoesNuvem")
    assert sessao.page.inner_text("#conexoesNuvemOrigem").startswith("Somente local")
