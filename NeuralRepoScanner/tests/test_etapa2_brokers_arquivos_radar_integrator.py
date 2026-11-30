"""Etapa 2 (brokers_arquivos) — brokers#2: Radar duplicado para pasta com espaços.

Bug: `radar_integrator.update_project_radar` montava o nome do arquivo com o
nome CRU da pasta (`Radar_de_Reaproveitamento_Projeto Delta.md`). A convenção
do portfólio (e dos Roadmaps) troca espaço por `_`
(`Radar_de_Reaproveitamento_Projeto_Delta.md`), então o Radar do usuário nunca
era achado e o integrador criava um SEGUNDO arquivo, que passava a receber
todas as injeções automáticas.

Correção: antes de criar, procura o Radar existente pelas duas grafias (raiz e
um nível abaixo) e, por fim, qualquer `Radar_de_Reaproveitamento*.md` na raiz
do projeto; arquivo novo nasce com a grafia com `_`. A gravação preserva os
bytes (e os fins de linha) do conteúdo do usuário fora da entrada injetada.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

import backend.radar_integrator as ri
from backend.radar_integrator import ENTRY_END_MARKER, extract_projects_from_text, update_project_radar

_DEMO = Path(__file__).resolve().parents[2] / "Projetos_Demo"

_RADAR_USUARIO = (
    "# Radar de Reaproveitamento — Projeto Delta\n"
    "\n"
    "- [ ] Busca semântica nas atas\n"
    "- [x] Exportar PDF\n"
)

_ANALISE = {
    "descricao_simplificada": "Biblioteca de busca vetorial",
    "aplicabilidade": "Útil para o Projeto Delta",
    "cuidados_implementacao": "Licença MIT",
    "nivel_risco": "Baixo",
    "seguro": "Sim",
    "atualizado_em": "2026-09-26",
}


@pytest.fixture
def portfolio(tmp_path, monkeypatch):
    monkeypatch.setattr(ri, "PROJECTS_PATH", str(tmp_path))
    return tmp_path


def _arquivos(pasta: Path) -> list:
    return sorted(str(p.relative_to(pasta)) for p in pasta.rglob("*") if p.is_file())


def _injetar(nome_projeto="Projeto Delta"):
    return update_project_radar(nome_projeto, "vetorial", "https://github.com/org/vetorial", dict(_ANALISE))


# ---------------------------------------------------------------------
# Gatilho do achado
# ---------------------------------------------------------------------
def test_pasta_com_espacos_atualiza_o_radar_com_underscore(portfolio):
    proj = portfolio / "Projeto Delta"
    proj.mkdir()
    radar = proj / "Radar_de_Reaproveitamento_Projeto_Delta.md"
    radar.write_bytes(_RADAR_USUARIO.encode("utf-8"))

    assert _injetar() is True

    # Nenhum Radar paralelo "Radar_de_Reaproveitamento_Projeto Delta.md".
    assert _arquivos(proj) == ["Radar_de_Reaproveitamento_Projeto_Delta.md"]
    conteudo = radar.read_bytes()
    # O conteúdo do usuário continua lá, byte a byte; a entrada foi anexada.
    assert conteudo.startswith(_RADAR_USUARIO.encode("utf-8"))
    assert conteudo.decode("utf-8").count("## [vetorial](https://github.com/org/vetorial)") == 1


def test_segunda_injecao_nao_duplica_nem_cria_arquivo(portfolio):
    proj = portfolio / "Projeto Delta"
    proj.mkdir()
    radar = proj / "Radar_de_Reaproveitamento_Projeto_Delta.md"
    radar.write_bytes(_RADAR_USUARIO.encode("utf-8"))

    assert _injetar() is True
    depois_1 = radar.read_bytes()
    assert _injetar() is True

    assert radar.read_bytes() == depois_1
    assert _arquivos(proj) == ["Radar_de_Reaproveitamento_Projeto_Delta.md"]
    assert depois_1.decode("utf-8").count(ENTRY_END_MARKER) == 1


def test_radar_em_subpasta_com_underscore_e_encontrado(portfolio):
    """Versão ativa em subpasta: o Radar com '_' um nível abaixo é o alvo."""
    sub = portfolio / "Projeto Delta" / "Projeto_Delta_v2"
    sub.mkdir(parents=True)
    radar = sub / "Radar_de_Reaproveitamento_Projeto_Delta.md"
    radar.write_bytes(_RADAR_USUARIO.encode("utf-8"))

    assert _injetar() is True

    assert _arquivos(portfolio / "Projeto Delta") == [
        os.path.join("Projeto_Delta_v2", "Radar_de_Reaproveitamento_Projeto_Delta.md")
    ]
    assert "## [vetorial]" in radar.read_text(encoding="utf-8")


def test_par_duplicado_prefere_o_radar_do_usuario(portfolio):
    """Portfólio real já tem pares duplicados: a grafia com '_' (do usuário) vence."""
    proj = portfolio / "Projeto Delta"
    proj.mkdir()
    radar_usuario = proj / "Radar_de_Reaproveitamento_Projeto_Delta.md"
    radar_usuario.write_bytes(_RADAR_USUARIO.encode("utf-8"))
    paralelo = proj / "Radar_de_Reaproveitamento_Projeto Delta.md"
    paralelo.write_bytes(b"# Radar de Reaproveitamento \xe2\x80\x94 Projeto Delta\n\nantigo\n")
    antes_paralelo = paralelo.read_bytes()

    assert _injetar() is True

    assert "## [vetorial]" in radar_usuario.read_text(encoding="utf-8")
    assert paralelo.read_bytes() == antes_paralelo


def test_radar_com_nome_generico_na_raiz_e_reaproveitado(portfolio):
    proj = portfolio / "Projeto Delta"
    proj.mkdir()
    radar = proj / "Radar_de_Reaproveitamento.md"
    radar.write_bytes(_RADAR_USUARIO.encode("utf-8"))

    assert _injetar() is True

    assert _arquivos(proj) == ["Radar_de_Reaproveitamento.md"]
    assert "## [vetorial]" in radar.read_text(encoding="utf-8")


def test_sem_radar_cria_com_underscore(portfolio):
    proj = portfolio / "Projeto Delta"
    proj.mkdir()

    assert _injetar() is True

    assert _arquivos(proj) == ["Radar_de_Reaproveitamento_Projeto_Delta.md"]


def test_radar_crlf_do_usuario_continua_crlf_e_intacto(portfolio):
    proj = portfolio / "Projeto Delta"
    proj.mkdir()
    radar = proj / "Radar_de_Reaproveitamento_Projeto_Delta.md"
    original = _RADAR_USUARIO.replace("\n", "\r\n").encode("utf-8")
    radar.write_bytes(original)

    assert _injetar() is True
    assert _injetar() is True   # re-injeção substitui a entrada no lugar

    conteudo = radar.read_bytes()
    assert conteudo.startswith(original)
    entrada = conteudo[len(original):]
    assert b"## [vetorial]" in entrada
    # Nenhum LF solto no trecho novo: tudo em CRLF, como o resto do arquivo.
    assert entrada.count(b"\n") == entrada.count(b"\r\n")
    assert conteudo.decode("utf-8").count(ENTRY_END_MARKER) == 1


# ---------------------------------------------------------------------
# Ponta a ponta — cópia de Projetos_Demo com uma pasta renomeada com espaço
# ---------------------------------------------------------------------
@pytest.mark.skipif(not _DEMO.is_dir(), reason="Projetos_Demo ausente")
def test_ponta_a_ponta_demo_pasta_com_espaco(tmp_path, monkeypatch):
    portfolio = tmp_path / "Projetos_Demo"
    shutil.copytree(_DEMO, portfolio)
    # Convenção do portfólio real: pasta com espaço, arquivos com '_'.
    (portfolio / "Sistema_Biblioteca").rename(portfolio / "Sistema Biblioteca")
    monkeypatch.setattr(ri, "PROJECTS_PATH", str(portfolio))

    pasta = portfolio / "Sistema Biblioteca"
    radar = pasta / "Radar_de_Reaproveitamento_Sistema_Biblioteca.md"
    antes = {p: (pasta / p).read_bytes() for p in _arquivos(pasta)}

    mencionados = extract_projects_from_text("Serve para o Sistema Biblioteca (busca no acervo).")
    assert mencionados == ["Sistema Biblioteca"]

    for _ in range(2):
        for proj in mencionados:
            assert update_project_radar(proj, "meilisearch", "https://github.com/meilisearch/meilisearch",
                                        dict(_ANALISE)) is True
        depois = {p: (pasta / p).read_bytes() for p in _arquivos(pasta)}
        # Nenhum arquivo novo; só o Radar do usuário mudou.
        assert set(depois) == set(antes)
        for nome, dados in antes.items():
            if nome != radar.name:
                assert depois[nome] == dados, nome
        assert depois[radar.name].startswith(antes[radar.name])
        assert depois[radar.name].decode("utf-8").count("## [meilisearch]") == 1
