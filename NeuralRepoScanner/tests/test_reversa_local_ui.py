"""TDD (RED) — UI de Reversa Local na aba "Nova Análise".

Feature "Reversa Local UI": campo de caminho + botão para varrer a pasta de
instalação de um programa e gerar a documentação. Plano: reversa-local-ui.md.

Como o frontend é Vanilla JS sem runner de teste (air-gapped, sem build
toolchain), o contrato dos elementos de UI + fios JS é validado por ASSERÇÃO
ESTÁTICA sobre os arquivos. RED agora (elementos não existem) → `xfail(strict)`:
a suíte segue VERDE. Ao implementar, viram XPASS e o `strict` obriga remover o
marcador.

Contrato de IDs/nomes (definidos pelo TDD, a implementação deve casar):
  - index.html: #localReversaPanel, #localPathInput, #localScanBtn (dentro de #analyzeTab)
  - script_v4.js: função startLocalScan; fetch /api/reversa/scan_local com doc_level "completo";
                  fluxo /api/reversa/authorize_path
"""
from __future__ import annotations

from pathlib import Path

_FRONT = Path(__file__).resolve().parents[1] / "frontend"


def _ler(nome: str) -> str:
    return (_FRONT / nome).read_text(encoding="utf-8", errors="ignore")


def test_index_tem_campo_de_caminho_e_botao_local():
    html = _ler("index.html")
    assert 'id="localReversaPanel"' in html
    assert 'id="localPathInput"' in html
    assert 'id="localScanBtn"' in html


def test_campo_local_esta_dentro_da_aba_nova_analise():
    html = _ler("index.html")
    inicio = html.index('id="analyzeTab"')
    fim = html.index('id="historyTab"')
    bloco = html[inicio:fim]
    assert 'id="localPathInput"' in bloco
    assert 'id="localScanBtn"' in bloco


def test_js_dispara_scan_local_com_doc_level_completo():
    js = _ler("script_v4.js")
    assert "startLocalScan" in js
    assert "/api/reversa/scan_local" in js
    assert ('"completo"' in js) or ("'completo'" in js)


def test_js_tem_fluxo_de_autorizacao_de_pasta():
    js = _ler("script_v4.js")
    assert "/api/reversa/authorize_path" in js
