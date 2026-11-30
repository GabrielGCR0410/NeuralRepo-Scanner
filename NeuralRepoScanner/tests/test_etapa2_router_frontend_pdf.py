"""Regressão (etapa 2 / router_frontend) — botão "PDF" do card do histórico.

Achados reversa-router#0, services-misc#1 e frontend#1 (o MESMO bug, relatado
por três grupos): o handler do botão fazia um `fetch(url, {method: 'HEAD'})` de
pré-checagem. A rota `/api/reversa/blueprint/{repo}/pdf` é só-GET (o APIRoute do
FastAPI não acrescenta HEAD) e o HEAD caía no `app.mount('/', StaticFiles)` → 404.
O handler então refazia um GET (gerando o PDF à toa), chamava `.json()` sobre o
PDF, falhava e mostrava "Erro ao exportar PDF: HTTP 404" — o PDF nunca chegava ao
usuário, mesmo com o export funcionando.

Correção (frontend): um ÚNICO GET; se a resposta for `application/pdf`, o próprio
corpo recebido é baixado (blob) com o nome do arquivo; senão o `detail` do backend
vira o alerta. Sem HEAD e sem gerar o PDF duas vezes.

Aqui ficam as duas pontas SEM navegador:
  * o contrato da rota de que o novo handler depende (GET → PDF anexo; Blueprint
    ausente → 404 JSON com `detail`);
  * a checagem estática de que o handler não voltou a depender de HEAD.
O clique real no botão (Chromium headless contra o app real) está em
`test_etapa2_router_frontend_ui.py`.
"""
from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

_V1 = Path(__file__).resolve().parents[1]
_JS = _V1 / "frontend" / "script_v4.js"

_BLUEPRINT_MINIMO = (
    "# Blueprint Reversa\n\n"
    "## 2. Stack Tecnológico Completo\n\n"
    "| Camada | Tecnologia | Versao | Proposito | Confianca |\n"
    "|--------|------------|--------|-----------|-----------|\n"
    "| Stack | Python 3.12 | - | - | 🟡 |\n"
)


@pytest.fixture
def repo_com_blueprint():
    """Cria um Blueprint no sdd_base (hermético, em tmp) e remove ao final."""
    from backend.reversa_orchestrator import get_default_orchestrator

    repo = "_etapa2_rf_pdf_contrato"
    pasta = get_default_orchestrator().sdd_base / repo
    pasta.mkdir(parents=True, exist_ok=True)
    (pasta / f"Blueprint_Reversa_{repo}.md").write_text(_BLUEPRINT_MINIMO, encoding="utf-8")
    try:
        yield repo
    finally:
        shutil.rmtree(pasta, ignore_errors=True)


def _handler_do_botao_pdf() -> str:
    """Trecho do createRepoCard que liga o botão `.export-pdf-btn`."""
    js = _JS.read_text(encoding="utf-8")
    inicio = js.index("querySelector('.export-pdf-btn')")
    fim = js.index("querySelector('.synthetic-prompt-btn')", inicio)
    return js[inicio:fim]


# ---------------------------------------------------------------------------
# Ponta do frontend (estática)
# ---------------------------------------------------------------------------

def test_handler_pdf_nao_depende_de_head():
    """Nenhuma rota da API responde HEAD: a pré-checagem sempre dava 404."""
    bloco = _handler_do_botao_pdf()
    assert not re.search(r"method\s*:\s*['\"`]HEAD['\"`]", bloco), (
        "o botão PDF voltou a fazer pré-checagem com HEAD")


def test_handler_pdf_valida_content_type_da_resposta():
    """O corpo só é tratado como PDF quando o backend diz que é PDF."""
    bloco = _handler_do_botao_pdf()
    assert "application/pdf" in bloco


# ---------------------------------------------------------------------------
# Ponta do backend (contrato de que o handler depende)
# ---------------------------------------------------------------------------

def test_rota_pdf_get_devolve_pdf_como_anexo(repo_com_blueprint):
    from backend.services.pdf_exporter import can_export

    if not can_export().get("any"):
        pytest.skip("nenhum backend de PDF instalado (weasyprint/reportlab)")
    from backend.app import app

    r = TestClient(app).get(f"/api/reversa/blueprint/{repo_com_blueprint}/pdf")

    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "application/pdf"
    assert r.content.startswith(b"%PDF")
    assert f'filename="Blueprint_Reversa_{repo_com_blueprint}.pdf"' in r.headers["content-disposition"]


def test_rota_pdf_blueprint_ausente_devolve_404_json_com_detail():
    """O alerta do botão mostra este `detail` (em vez de um "HTTP 404" genérico)."""
    from backend.app import app

    r = TestClient(app).get("/api/reversa/blueprint/_etapa2_rf_sem_blueprint/pdf")

    assert r.status_code == 404
    assert r.headers["content-type"].startswith("application/json")
    assert "Blueprint não encontrado" in r.json()["detail"]
    # Frase para o usuário, sem o caminho da pasta no disco do servidor.
    detalhe = r.json()["detail"]
    assert "Engenharia Reversa" in detalhe
    assert "_reversa_sdd" not in detalhe and "\\" not in detalhe and ":/" not in detalhe
