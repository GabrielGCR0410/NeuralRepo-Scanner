"""Regressão (etapa 4 / router_frontend) — export do Blueprint em PDF.

Achados:
  * services-misc#21 — qualquer falha de gravação/renderização de um backend
    INSTALADO (ex.: o PDF anterior aberto num leitor → PermissionError; erro de
    layout do reportlab) virava "Nenhum backend PDF disponível. Instale: pip
    install ..." — mensagem errada por construção, já que o endpoint só chega ao
    export depois de `can_export()['any']`.
  * services-misc#12 — dois exports simultâneos do MESMO Blueprint escreviam no
    mesmo `Blueprint_Reversa_<repo>.pdf` que o outro request estava servindo por
    `FileResponse`: respostas 200 com PDF vazio ou truncado. Agora cada request
    renderiza num arquivo temporário próprio e serve os bytes que renderizou; a
    cópia ao lado do Blueprint é trocada por `os.replace` (nunca meio-escrita).
"""
from __future__ import annotations

import os
import stat
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

_BLUEPRINT = "# Blueprint Reversa\n\n## 1. Visão\n\nConteúdo do Blueprint.\n" + ("Linha de texto. " * 40)


@pytest.fixture
def cliente():
    from backend.app import app

    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def pasta():
    """Pasta de artefatos com um Blueprint no sdd_base hermético."""
    import shutil

    from backend.reversa_orchestrator import get_default_orchestrator

    base = get_default_orchestrator().sdd_base
    p = base / "e4rfpdf"
    p.mkdir(parents=True, exist_ok=True)
    (p / "Blueprint_Reversa_e4rfpdf.md").write_text(_BLUEPRINT, encoding="utf-8")
    yield p
    for f in p.glob("*"):
        try:
            os.chmod(f, stat.S_IWRITE | stat.S_IREAD)
        except OSError:
            pass
    shutil.rmtree(p, ignore_errors=True)


def _sobras(p: Path) -> list[str]:
    """Arquivos temporários de render deixados na pasta."""
    return sorted(f.name for f in p.iterdir() if f.name not in (
        "Blueprint_Reversa_e4rfpdf.md", "Blueprint_Reversa_e4rfpdf.pdf"))


# ---------------------------------------------------------------------------
# services-misc#21 — a mensagem de erro é a falha real, não "instale o backend"
# ---------------------------------------------------------------------------

def test_md_to_pdf_com_permissao_negada_devolve_o_motivo(tmp_path, monkeypatch):
    from backend.services import pdf_exporter

    def _negado(_md, output, _t):
        raise PermissionError(13, "Permission denied", str(output))

    monkeypatch.setattr(pdf_exporter, "_export_weasyprint", lambda *a: (_ for _ in ()).throw(ImportError("x")))
    monkeypatch.setattr(pdf_exporter, "_export_reportlab", _negado)

    r = pdf_exporter.md_to_pdf("# T", tmp_path / "out.pdf")

    assert r["success"] is False
    assert "Instale" not in r["error"]  # antes: "Nenhum backend PDF disponível. Instale: ..."
    assert "Permissão negada" in r["error"] and "out.pdf" in r["error"]
    assert "aberto em outro programa" in r["error"]


def test_md_to_pdf_com_erro_de_render_devolve_o_erro_do_backend(tmp_path, monkeypatch):
    from backend.services import pdf_exporter

    monkeypatch.setattr(pdf_exporter, "_export_weasyprint", lambda *a: (_ for _ in ()).throw(ImportError("x")))
    monkeypatch.setattr(pdf_exporter, "_export_reportlab",
                        lambda *a: (_ for _ in ()).throw(ValueError("LayoutError: tabela larga demais")))

    r = pdf_exporter.md_to_pdf("# T", tmp_path / "out.pdf")

    assert r["success"] is False
    assert "Instale" not in r["error"]
    assert "reportlab" in r["error"] and "tabela larga demais" in r["error"]


def test_md_to_pdf_weasyprint_falha_e_reportlab_resolve(tmp_path, monkeypatch):
    from backend.services import pdf_exporter

    monkeypatch.setattr(pdf_exporter, "_export_weasyprint", lambda *a: (_ for _ in ()).throw(OSError("cairo")))
    monkeypatch.setattr(pdf_exporter, "_export_reportlab",
                        lambda md, out, t: {"success": True, "path": str(out), "backend": "reportlab",
                                            "size_bytes": 1, "error": ""})

    assert pdf_exporter.md_to_pdf("# T", tmp_path / "out.pdf")["success"] is True


def test_md_to_pdf_sem_nenhum_backend_continua_pedindo_instalacao(tmp_path, monkeypatch):
    from backend.services import pdf_exporter

    monkeypatch.setattr(pdf_exporter, "_export_weasyprint", lambda *a: (_ for _ in ()).throw(ImportError("x")))
    monkeypatch.setattr(pdf_exporter, "_export_reportlab", lambda *a: (_ for _ in ()).throw(ImportError("y")))

    r = pdf_exporter.md_to_pdf("# T", tmp_path / "out.pdf")

    assert r["success"] is False and "Instale" in r["error"]


def test_endpoint_com_falha_do_backend_mostra_a_falha_real(pasta, cliente, monkeypatch):
    from backend.services import pdf_exporter

    monkeypatch.setattr(pdf_exporter, "_export_weasyprint", lambda *a: (_ for _ in ()).throw(ImportError("x")))
    monkeypatch.setattr(pdf_exporter, "_export_reportlab",
                        lambda *a: (_ for _ in ()).throw(ValueError("LayoutError: flowable grande demais")))

    r = cliente.get("/api/reversa/blueprint/e4rfpdf/pdf")

    assert r.status_code == 500, r.text
    assert "flowable grande demais" in r.json()["detail"]
    assert "Instale" not in r.json()["detail"]
    assert _sobras(pasta) == []  # nenhum temporário esquecido


@pytest.mark.parametrize("bloqueio", ["somente_leitura", "aberto"])
def test_pdf_anterior_bloqueado_nao_impede_o_download(pasta, cliente, bloqueio):
    """O PDF anterior aberto num leitor (Windows) ou somente-leitura: antes 500
    "Nenhum backend PDF disponível. Instale..."; agora o download sai do render novo."""
    pytest.importorskip("reportlab")
    anterior = pasta / "Blueprint_Reversa_e4rfpdf.pdf"
    anterior.write_bytes(b"%PDF-antigo")
    handle = None
    if bloqueio == "somente_leitura":
        os.chmod(anterior, stat.S_IREAD)
    else:
        handle = open(anterior, "rb")  # no Windows, sem FILE_SHARE_DELETE: bloqueia o replace
    try:
        r = cliente.get("/api/reversa/blueprint/e4rfpdf/pdf")
    finally:
        if handle:
            handle.close()

    assert r.status_code == 200, r.text
    assert r.content.startswith(b"%PDF-1.") and r.content.rstrip().endswith(b"%%EOF")
    assert r.headers["content-type"] == "application/pdf"
    assert 'filename="Blueprint_Reversa_e4rfpdf.pdf"' in r.headers["content-disposition"]
    assert _sobras(pasta) == []


# ---------------------------------------------------------------------------
# services-misc#12 — exports simultâneos nunca servem PDF vazio/truncado
# ---------------------------------------------------------------------------

def test_pdf_servido_e_o_do_proprio_render_mesmo_com_outro_export_truncando(pasta, cliente, monkeypatch):
    """Determinístico: logo depois do render deste request, "outro export" do mesmo
    Blueprint começa e trunca `Blueprint_Reversa_<repo>.pdf` (o `open('wb')` do
    reportlab). Antes o `FileResponse` servia esse arquivo: 200 com 0 bytes."""
    from backend.services import pdf_exporter

    conteudo = b"%PDF-1.4\n" + os.urandom(150_000) + b"\n%%EOF\n"
    final = pasta / "Blueprint_Reversa_e4rfpdf.pdf"
    destinos = []

    def _render(_md, output, title="x"):
        destinos.append(Path(output))
        Path(output).write_bytes(conteudo)
        open(final, "wb").close()  # o export concorrente trunca o PDF final
        return {"success": True, "path": str(output), "backend": "fake", "size_bytes": len(conteudo), "error": ""}

    monkeypatch.setattr(pdf_exporter, "md_to_pdf", _render)

    r = cliente.get("/api/reversa/blueprint/e4rfpdf/pdf")

    assert r.status_code == 200, r.text
    assert r.content == conteudo  # antes: b"" (o arquivo truncado)
    assert destinos[0] != final and destinos[0].parent == pasta  # render num temporário próprio
    assert final.read_bytes() == conteudo  # a cópia ao lado do Blueprint é a completa
    assert _sobras(pasta) == []


def test_renders_simultaneos_usam_temporarios_distintos(pasta, cliente, monkeypatch):
    from backend.services import pdf_exporter

    destinos = []
    barreira = threading.Barrier(4, timeout=20)

    def _render(_md, output, title="x"):
        destinos.append(Path(output).name)
        barreira.wait()  # os 4 renders estão em andamento ao mesmo tempo
        Path(output).write_bytes(b"%PDF-1.4\n" + Path(output).name.encode() + b"\n%%EOF\n")
        return {"success": True, "path": str(output), "backend": "fake", "size_bytes": 1, "error": ""}

    monkeypatch.setattr(pdf_exporter, "md_to_pdf", _render)
    respostas = []

    def _baixar():
        respostas.append(cliente.get("/api/reversa/blueprint/e4rfpdf/pdf"))

    threads = [threading.Thread(target=_baixar) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)

    assert len(set(destinos)) == 4, destinos  # antes: os 4 no MESMO arquivo final
    assert [r.status_code for r in respostas] == [200] * 4
    corpos = {r.content for r in respostas}
    assert len(corpos) == 4  # cada request recebeu o PDF que ELE renderizou, inteiro
    assert all(c.startswith(b"%PDF-1.4\n") and c.endswith(b"%%EOF\n") for c in corpos)
    assert _sobras(pasta) == []


def test_exports_simultaneos_reais_devolvem_pdfs_completos(pasta, cliente):
    pytest.importorskip("reportlab")
    respostas = []

    def _baixar():
        respostas.append(cliente.get("/api/reversa/blueprint/e4rfpdf/pdf"))

    threads = [threading.Thread(target=_baixar) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(120)

    assert len(respostas) == 6
    for r in respostas:
        assert r.status_code == 200, r.text
        assert r.content.startswith(b"%PDF-1.") and r.content.rstrip().endswith(b"%%EOF"), len(r.content)
        assert int(r.headers["content-length"]) == len(r.content)
    assert (pasta / "Blueprint_Reversa_e4rfpdf.pdf").read_bytes().rstrip().endswith(b"%%EOF")
    assert _sobras(pasta) == []
