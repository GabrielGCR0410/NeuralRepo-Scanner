"""Painel "Custo computacional no dispositivo" — frontend real em Chromium headless.

Mesmo harness das etapas 3/4 (`test_etapa3_router_frontend_ui.py`): `index.html` +
`script_v4.js` REAIS, rede interceptada, `/api/device/metrics` mockado por teste.

Cobre: KPIs e detalhes a partir do snapshot do servidor, texto vindo do servidor
escapado (nome de modelo hostil), pausa do polling fora da aba Nova Análise, falha
do servidor sem alert e o cache-busting do script/CSS.
"""
from __future__ import annotations

import re
import time
from pathlib import Path

import pytest

from tests.test_etapa2_router_frontend_ui import ORIGEM, cliente_app, navegador  # noqa: F401 — fixtures
from tests.test_etapa3_router_frontend_ui import abrir_pagina  # noqa: F401 — fixture

_HTML = Path(__file__).resolve().parents[1] / "frontend" / "index.html"
_ROTA = r"/api/device/metrics"
GB = 1024 ** 3


def _snapshot(**extra) -> dict:
    base = {
        "timestamp": time.time(),
        "plataforma": "win32",
        "nucleos": 16,
        "memoria": {"total_bytes": 32 * GB, "disponivel_bytes": 8 * GB, "usada_bytes": 24 * GB,
                    "uso_pct": 75.0, "processo_bytes": 512 * 1024 * 1024},
        "cpu": {"sistema_pct": 41.0, "processo_pct": 3.0},
        "gpus": [{"nome": "RTX 4070", "vram_total_bytes": 12 * GB, "vram_usada_bytes": 9 * GB,
                  "vram_pct": 75.0, "uso_pct": 88.0}],
        "modelos": [{"host": "pc-remoto", "nome": "qwen2.5:14b", "tamanho_bytes": 10 * GB,
                     "vram_bytes": 7 * GB, "ram_bytes": 3 * GB, "gpu_pct": 70.0,
                     "parametros": "14.8B", "quantizacao": "Q4_K_M", "contexto": None,
                     "expira_em": None}],
        "hosts": [{"host": "pc-remoto", "online": True},
                  {"host": "Este computador", "online": False}],
        "geracao": {
            "janela_min": 30, "amostras": 3, "falhas": 0, "falhas_com_custo": 0,
            "falhas_por_tipo": {}, "segundos_em_falhas": 0, "tokens_gerados": 900,
            "tokens_s_mediana": 12.4, "tokens_s_ultimo": 12.9, "prefill_tokens_s_mediana": 410.0,
            "ttft_s_mediana": 1.8, "duracao_s_mediana": 25.0, "carga_s_ultima": 0.02,
            "historico": [
                {"ts": time.time() - 60 * i, "provider": "ollama", "modelo": "qwen2.5:14b",
                 "host": "pc-remoto", "ok": True, "tipo": "ok", "duracao_s": 25.0, "ttft_s": 1.8,
                 "tokens": 300, "tokens_prompt": 2000, "tokens_s": v, "prefill_tokens_s": 410.0,
                 "carga_s": 0.02, "fonte": "ollama"}
                for i, v in enumerate([11.8, 12.4, 12.9])
            ],
            "em_andamento": [],
        },
        "impacto": {"nivel": "moderado", "segundos_por_1000_tokens": 80.6,
                    "com_dados_de_geracao": True,
                    "motivos": [{"nivel": "moderado",
                                 "texto": "qwen2.5:14b (pc-remoto) tem 30% do modelo fora da GPU."}]},
        "coleta_ms": 2.0,
    }
    base.update(extra)
    return base


def _texto(sessao, seletor: str) -> str:
    return sessao.page.locator(seletor).inner_text()


def _esperar_painel(sessao):
    sessao.esperar("() => document.getElementById('deviceUpdated').textContent.startsWith('Atualizado')")


def test_painel_mostra_ram_vram_velocidade_e_impacto(abrir_pagina):
    sessao = abrir_pagina({("GET", _ROTA): lambda req: (200, _snapshot())})
    _esperar_painel(sessao)

    assert "24,0 GB" in _texto(sessao, "#deviceKpiRam") and "de 32,0 GB" in _texto(sessao, "#deviceKpiRam")
    vram = _texto(sessao, "#deviceKpiVram")
    assert "7,0 GB" in vram and "3,0 GB fora da GPU" in vram and "9,0 GB de 12,0 GB" in vram
    gen = _texto(sessao, "#deviceKpiGen")
    assert "12,4" in gen and "tokens/s" in gen and "1º token em 1,8 s" in gen
    assert sessao.page.locator("#deviceKpiGen svg polyline").count() == 1
    impacto = _texto(sessao, "#deviceKpiImpact")
    assert "Moderado" in impacto and "30% do modelo fora da GPU" in impacto
    assert sessao.page.locator("#devicePanel").get_attribute("data-impacto") == "moderado"
    medidor = sessao.page.locator("#deviceKpiRam [data-campo='medidor']")
    assert medidor.get_attribute("role") == "meter" and medidor.get_attribute("aria-valuenow") == "75"
    assert sessao.dialogos == []


def test_detalhes_abrem_com_motivos_modelos_e_historico(abrir_pagina):
    sessao = abrir_pagina({("GET", _ROTA): lambda req: (200, _snapshot())})
    _esperar_painel(sessao)
    assert "hidden" in sessao.page.locator("#deviceDetails").get_attribute("class")

    sessao.page.click("#deviceDetailsBtn")

    assert sessao.page.locator("#deviceDetailsBtn").get_attribute("aria-expanded") == "true"
    assert "30% do modelo fora da GPU" in _texto(sessao, "#deviceReasons")
    assert "Q4_K_M" in _texto(sessao, "#deviceModels")
    assert sessao.page.locator("#deviceHistory tbody tr").count() == 3
    sistema = _texto(sessao, "#deviceSystem")
    assert "41%" in sistema and "pc-remoto: online" in sistema
    assert "Este computador: sem resposta" in sistema


def test_texto_do_servidor_e_escapado(abrir_pagina):
    hostil = "<img src=x onerror=window.__xss=1>"
    snap = _snapshot()
    snap["modelos"][0]["nome"] = hostil
    snap["geracao"]["historico"][0]["modelo"] = hostil
    snap["impacto"]["motivos"][0]["texto"] = hostil
    sessao = abrir_pagina({("GET", _ROTA): lambda req: (200, snap)})
    _esperar_painel(sessao)
    sessao.page.click("#deviceDetailsBtn")

    assert hostil in _texto(sessao, "#deviceModels")
    assert hostil in _texto(sessao, "#deviceReasons")
    assert sessao.page.evaluate("() => window.__xss") is None
    assert sessao.page.locator("#devicePanel img").count() == 0


def test_polling_pausa_fora_da_aba_e_volta_na_hora(abrir_pagina):
    vivo = _snapshot()
    vivo["geracao"]["em_andamento"] = [{"provider": "ollama", "modelo": "qwen2.5:14b",
                                        "host": "pc-remoto", "decorrido_s": 4.0, "tokens": 40,
                                        "tokens_s": 13.2, "ttft_s": 1.1}]
    sessao = abrir_pagina({("GET", _ROTA): lambda req: (200, vivo)})
    _esperar_painel(sessao)
    assert "Gerando: 13,2 tokens/s" in _texto(sessao, "#deviceLive")
    # Com geração em andamento o painel consulta a cada 2,5 s.
    sessao.esperar_que(lambda: sessao.contar("GET", _ROTA) >= 2, timeout_s=6)

    sessao.page.click("#tabBtnHistory")
    antes = sessao.contar("GET", _ROTA)
    sessao.page.wait_for_timeout(3500)
    assert sessao.contar("GET", _ROTA) == antes  # pausado fora da aba

    sessao.page.click("#tabBtnAnalyze")
    sessao.esperar_que(lambda: sessao.contar("GET", _ROTA) == antes + 1, timeout_s=2)


def test_servidor_fora_do_ar_marca_o_painel_sem_alert(abrir_pagina):
    sessao = abrir_pagina({("GET", _ROTA): lambda req: (500, {"detail": "boom"})})
    sessao.esperar("() => document.getElementById('deviceUpdated').textContent === 'Sem resposta do servidor'")

    assert "stale" in sessao.page.locator("#devicePanel").get_attribute("class")
    assert sessao.dialogos == []


def test_index_referencia_as_versoes_do_painel():
    html = _HTML.read_text(encoding="utf-8")
    assert int(re.search(r'script_v4\.js\?v=(\d+)', html).group(1)) >= 22
    assert int(re.search(r'style\.css\?v=(\d+)', html).group(1)) >= 18


def _snapshot_textos_longos() -> dict:
    """Modelo inteiro na GPU e 7 gerações perdidas: subtextos de VRAM e de impacto longos."""
    snap = _snapshot()
    snap["gpus"][0].update(vram_total_bytes=8 * GB, vram_usada_bytes=6 * GB, vram_pct=75.0)
    snap["modelos"][0].update(vram_bytes=int(5.5 * GB), ram_bytes=0, gpu_pct=100.0)
    snap["impacto"]["motivos"] = [{
        "nivel": "moderado",
        "texto": ("7 tentativas de geração falharam (badjson: 6, timeout: 1), "
                  "com 4,2 min de processamento perdido."),
    }]
    return snap


@pytest.mark.parametrize("largura", [1440, 1280, 1100, 1024, 800, 600, 390])
def test_subtexto_dos_cards_aparece_inteiro(abrir_pagina, largura):
    """Regressão: o subtexto era cortado em 3 linhas (line-clamp) e escondia o fim do texto."""
    sessao = abrir_pagina({("GET", _ROTA): lambda req: (200, _snapshot_textos_longos())},
                          viewport={"width": largura, "height": 900})
    _esperar_painel(sessao)

    # O line-clamp só esconde visualmente: o texto continua no DOM, por isso a
    # verificação que importa é a geométrica, logo abaixo.
    assert "GPU desta máquina: 6,0 GB de 8,0 GB" in _texto(sessao, "#deviceKpiVram")
    assert "com 4,2 min de processamento perdido." in _texto(sessao, "#deviceKpiImpact")
    cortados = sessao.page.evaluate("""() =>
        [...document.querySelectorAll('#devicePanel .device-kpi, #devicePanel .device-kpi-sub')]
            .filter(el => el.scrollHeight > el.clientHeight + 1 || el.scrollWidth > el.clientWidth + 1)
            .map(el => `${el.closest('.device-kpi').id} .${el.className}: conteúdo `
                       + `${el.scrollWidth}x${el.scrollHeight} em ${el.clientWidth}x${el.clientHeight}`)""")
    assert cortados == []


@pytest.mark.parametrize("largura", [1280, 390])
def test_painel_cabe_na_largura_sem_rolagem_horizontal(abrir_pagina, largura):
    sessao = abrir_pagina({("GET", _ROTA): lambda req: (200, _snapshot())},
                          viewport={"width": largura, "height": 900})
    _esperar_painel(sessao)
    sessao.page.click("#deviceDetailsBtn")

    largura_doc = sessao.page.evaluate("() => document.documentElement.scrollWidth")
    assert largura_doc <= largura
