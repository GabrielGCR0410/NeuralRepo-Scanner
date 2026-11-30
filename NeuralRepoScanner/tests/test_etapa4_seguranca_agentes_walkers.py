"""Etapa 4 — walkers dos agentes da Reversa (backend/agents/).

xcut-contracts#16: o modo "código recuperado" (safe_extract) deixa de podar
build/dist/out — o código de um app Electron debundlado vive em .vite/build/ —,
mas só code_graph e local_surveyor o consultavam: os coletores dos agentes
(_coletar_arquivos, DataMaster, DesignSystem, Visor) seguiam podando e o código
estava no grafo mas não no contexto do LLM.

agents-a#1: junction de volta para a raiz (ou ancestral dentro dela) fazia todo
walker dos agentes recursar (64 cópias do mesmo arquivo com uma; exponencial com
duas). Já corrigido na etapa 3 (agents-b#20, `prune_walk_dirs` não segue
redirecionamento); aqui o teste de TODOS os walkers dos agentes com duas junctions.

agents-b#19: o índice de basenames do Verifier andava por node_modules/.git sem
poda e gastava o teto de 40 mil arquivos antes de chegar em src/.

Tudo em tmp_path; sem LLM.
"""
from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

import pytest

from backend.agents import _helpers
from backend.agents import verifier_agent as verifier_mod
from backend.agents.archaeologist_agent import ArchaeologistAgent
from backend.agents.data_master_agent import DataMasterAgent
from backend.agents.design_system_agent import DesignSystemAgent
from backend.agents.detective_agent import DetectiveAgent
from backend.agents.visor_agent import VisorAgent
from backend.unpackers.safe_extract import reset_recovered_code_mode, set_recovered_code_mode


@pytest.fixture
def modo_recuperado():
    token = set_recovered_code_mode(True)
    try:
        yield
    finally:
        reset_recovered_code_mode(token)


@pytest.fixture
def electron_recuperado(tmp_path):
    """App Electron debundlado: o código real vive sob .vite/build/ e build/."""
    repo = tmp_path / "app"
    (repo / ".vite" / "build").mkdir(parents=True)
    (repo / "package.json").write_text('{"name": "app", "main": ".vite/build/main.js"}', encoding="utf-8")
    (repo / ".vite" / "build" / "main.js").write_text(
        "function criarJanela() { return new BrowserWindow({width: 800}); }\n", encoding="utf-8")
    (repo / "build" / "db").mkdir(parents=True)
    (repo / "build" / "db" / "schema.sql").write_text("CREATE TABLE fatura (id INT);\n", encoding="utf-8")
    (repo / "build" / "styles").mkdir(parents=True)
    (repo / "build" / "styles" / "app.css").write_text(".btn { color: #ff0000; }\n", encoding="utf-8")
    (repo / "build" / "screenshots").mkdir(parents=True)
    (repo / "build" / "screenshots" / "tela.png").write_bytes(b"\x89PNG\r\n")
    return repo


def _rels(repo: Path, caminhos) -> set[str]:
    return {Path(p).relative_to(repo).as_posix() for p in caminhos}


# ---------------------------------------------------------------------------
# xcut-contracts#16
# ---------------------------------------------------------------------------

def test_coletar_arquivos_inclui_build_em_modo_recuperado(electron_recuperado, modo_recuperado):
    arquivos = _rels(electron_recuperado, _helpers._coletar_arquivos(electron_recuperado))
    assert ".vite/build/main.js" in arquivos
    contexto = _helpers._montar_contexto(electron_recuperado, _helpers._coletar_arquivos(electron_recuperado))
    assert "criarJanela" in contexto


def test_coletar_arquivos_fora_do_modo_continua_podando_build(electron_recuperado):
    arquivos = _rels(electron_recuperado, _helpers._coletar_arquivos(electron_recuperado))
    assert ".vite/build/main.js" not in arquivos
    assert "package.json" in arquivos


def test_agentes_independentes_respeitam_o_modo(electron_recuperado, modo_recuperado):
    assert "CREATE TABLE fatura" in DataMasterAgent(electron_recuperado, {}, {})._coletar_artefatos_de_dados()
    assert "#ff0000" in DesignSystemAgent(electron_recuperado, {})._coletar_estilos()
    assert "build/screenshots/tela.png" in _rels(electron_recuperado, VisorAgent(electron_recuperado, {})._listar_imagens())


def test_agentes_independentes_fora_do_modo_podam_build(electron_recuperado):
    assert DataMasterAgent(electron_recuperado, {}, {})._coletar_artefatos_de_dados() == ""
    assert DesignSystemAgent(electron_recuperado, {})._coletar_estilos() == ""
    assert VisorAgent(electron_recuperado, {})._listar_imagens() == []


# ---------------------------------------------------------------------------
# agents-a#1 — duas junctions de volta para a raiz
# ---------------------------------------------------------------------------

def _criar_junction(link: Path, alvo: Path) -> bool:
    try:
        import _winapi
        _winapi.CreateJunction(str(alvo), str(link))
        return link.is_dir()
    except (ImportError, AttributeError, OSError):
        pass
    try:
        os.symlink(alvo, link, target_is_directory=True)
        return link.is_dir()
    except (OSError, NotImplementedError):
        return False


@pytest.fixture
def repo_em_laco(tmp_path):
    repo = tmp_path / "laco"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "only.py").write_text("# TODO: revisar\nclass Pedido:\n    pass\n", encoding="utf-8")
    (repo / "src" / "models.py").write_text("class User:\n    pass\n", encoding="utf-8")
    (repo / "src" / "app.css").write_text(".a { color: red; }\n", encoding="utf-8")
    (repo / "src" / "screenshot.png").write_bytes(b"\x89PNG\r\n")
    for nome in ("loop0", "loop1"):
        if not _criar_junction(repo / "src" / nome, repo):
            pytest.skip("junction/symlink de diretório indisponível")
    return repo


def _com_prazo(func, segundos: float = 20.0):
    """Roda `func` numa thread daemon; falha (sem travar a suíte) se passar do prazo."""
    saida: dict = {}

    def alvo():
        try:
            saida["valor"] = func()
        except BaseException as exc:  # noqa: BLE001 - repassa ao teste
            saida["erro"] = exc

    t = threading.Thread(target=alvo, daemon=True)
    t.start()
    t.join(segundos)
    assert not t.is_alive(), f"walker ainda rodando após {segundos}s (laço de junction)"
    if "erro" in saida:
        raise saida["erro"]
    return saida.get("valor")


@pytest.mark.skipif(sys.platform != "win32", reason="junction NTFS (Windows)")
def test_walkers_dos_agentes_nao_entram_em_laco(repo_em_laco):
    arquivos = _com_prazo(lambda: _helpers._coletar_arquivos(repo_em_laco))
    assert [p.name for p in arquivos].count("only.py") == 1

    arq = ArchaeologistAgent(repo_em_laco, {})
    _com_prazo(arq._identificar_cerebro)
    _com_prazo(lambda: arq._coletar_arquivos_clusters([repo_em_laco / "src"]))

    fixmes = _com_prazo(lambda: DetectiveAgent(repo_em_laco, {}, {})._coletar_todos_fixmes())
    assert str(fixmes).count("revisar") <= 1

    dados = _com_prazo(lambda: DataMasterAgent(repo_em_laco, {}, {})._coletar_artefatos_de_dados())
    assert dados.count("class User") == 1
    estilos = _com_prazo(lambda: DesignSystemAgent(repo_em_laco, {})._coletar_estilos())
    assert estilos.count("color: red") == 1
    imagens = _com_prazo(lambda: VisorAgent(repo_em_laco, {})._listar_imagens())
    assert len(imagens) == 1

    indice = _com_prazo(lambda: verifier_mod.VerifierAgent(repo_em_laco, {})._indice_basenames())
    assert len(indice.get("only.py", [])) == 1


# ---------------------------------------------------------------------------
# agents-b#19 — índice de basenames do Verifier sem poda
# ---------------------------------------------------------------------------

def test_indice_de_basenames_nao_gasta_o_teto_em_node_modules(tmp_path, monkeypatch):
    monkeypatch.setattr(verifier_mod, "_BN_INDEX_MAX_FILES", 50)
    repo = tmp_path / "proj"
    pkg = repo / "node_modules" / "pkg"
    pkg.mkdir(parents=True)
    for i in range(60):
        (pkg / f"f{i}.js").write_text("", encoding="utf-8")
    (repo / ".git").mkdir()
    (repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (repo / "src").mkdir()
    (repo / "src" / "other.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "src" / "cupom_rules.py").write_text("\n".join(f"l{i} = {i}" for i in range(1, 10)), encoding="utf-8")

    ag = verifier_mod.VerifierAgent(repo, {})
    row = {"requisito": "Cupom aplica desconto de 10% (cupom_rules.py:linha 5)",
           "evidencias": [{"arquivo": "src/other.py", "linha": 1, "nome": "x"}]}
    ev = ag._resolver_evidencia(row)
    assert ev["arquivo"].replace("\\", "/") == "src/cupom_rules.py"
    assert ev["linha"] == 5
    indice = ag._indice_basenames()
    assert "f0.js" not in indice and "head" not in indice


def test_indice_de_basenames_mantem_build_citavel(tmp_path):
    """Código recuperado vive em .vite/build/ — continua indexado."""
    repo = tmp_path / "app"
    (repo / ".vite" / "build" / "index").mkdir(parents=True)
    (repo / ".vite" / "build" / "index" / "chunk_bp.js").write_text("a\nb\n", encoding="utf-8")
    indice = verifier_mod.VerifierAgent(repo, {})._indice_basenames()
    assert "chunk_bp.js" in indice
