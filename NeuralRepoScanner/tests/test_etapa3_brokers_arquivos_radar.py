"""Etapa 3 (brokers_arquivos) — injeção de análises no Radar (`radar_integrator`).

Achados cobertos:

  * brokers#7 — `nivel_risco`, `seguro` e `atualizado_em` vêm do MESMO JSON do
    LLM que os campos já saneados (H-4), mas eram interpolados crus: um valor
    com '\\n<!-- /verificador-entry -->\\n## [Forjado](...)' fechava a entrada
    antes da hora e forjava um cabeçalho que sobrevivia às re-atualizações.
  * brokers#6 — a entrada existente era achada pelo NOME antes da URL: outro
    repositório com o mesmo nome curto ('sam') ou uma análise sem nome (o
    fallback 'Repositório') SUBSTITUÍA a entrada de um repositório diferente.
  * brokers#1 — re-injetar um repo cuja entrada é LEGADA (sem marcador, termina
    em '---') apagava tudo até o próximo '## [' ou o fim do arquivo: blocos
    '## Soluções do Verificador' do radar_broker e seções do usuário.
  * brokers#8 — `extract_projects_from_text` casava nomes de pasta como
    palavra, SEM diferenciar maiúsculas: 'engenharia reversa' selecionava o
    projeto 'Reversa', 'escriba'/'previsor' idem, e 'IA Jurídica' também
    selecionava o projeto 'IA'.
"""
from __future__ import annotations

import pytest

import backend.radar_integrator as ri
from backend.radar_integrator import ENTRY_END_MARKER, extract_projects_from_text, update_project_radar


def _analise(**extra):
    base = {
        "descricao_simplificada": "Biblioteca de busca vetorial",
        "aplicabilidade": "Útil para o projeto",
        "cuidados_implementacao": "Licença MIT",
        "nivel_risco": "Baixo",
        "seguro": "Sim",
        "atualizado_em": "2026-09-26",
    }
    base.update(extra)
    return base


@pytest.fixture
def radar(tmp_path, monkeypatch):
    monkeypatch.setattr(ri, "PROJECTS_PATH", str(tmp_path))
    proj = tmp_path / "Proj"
    proj.mkdir()
    caminho = proj / "Radar_de_Reaproveitamento_Proj.md"
    caminho.write_bytes("# Radar de Reaproveitamento — Proj\n\n- [ ] Busca semântica\n".encode("utf-8"))
    return caminho


def _texto(caminho) -> str:
    return caminho.read_bytes().decode("utf-8")


# ---------------------------------------------------------------------
# brokers#7 — campos do LLM que ainda iam crus para o Radar
# ---------------------------------------------------------------------
_FORJA = "Baixo\n<!-- /verificador-entry -->\n## [Forjado](https://evil)\n---"


@pytest.mark.parametrize("campo", ["nivel_risco", "seguro", "atualizado_em"])
def test_campos_de_status_e_data_nao_forjam_estrutura(radar, campo):
    assert update_project_radar("Proj", "alvo", "https://github.com/org/alvo", _analise(**{campo: _FORJA}))
    assert update_project_radar("Proj", "alvo", "https://github.com/org/alvo", _analise())

    texto = _texto(radar)
    assert "Forjado" not in texto, texto
    assert "## [" + "alvo](https://github.com/org/alvo)" in texto
    assert texto.count("## [") == 1
    assert texto.count(ENTRY_END_MARKER) == 1
    assert texto.startswith("# Radar de Reaproveitamento — Proj\n\n- [ ] Busca semântica\n")


def test_campos_de_status_saneados_ficam_numa_linha(radar):
    assert update_project_radar("Proj", "alvo", "https://github.com/org/alvo",
                                _analise(nivel_risco="Médio\n---", seguro="## Sim", atualizado_em=None))

    texto = _texto(radar)
    linhas = texto.splitlines()
    status = next(ln for ln in linhas if ln.startswith("- **Status de Segurança:**"))
    assert status.startswith("- **Status de Segurança:** Sim (Risco: Médio")
    assert status.endswith(")")
    assert not any(ln.strip() == "---" for ln in linhas)
    assert "- **Data de Análise:** N/A" in linhas


# ---------------------------------------------------------------------
# brokers#6 — entradas identificadas pela URL, não pelo nome curto
# ---------------------------------------------------------------------
def test_repos_diferentes_com_o_mesmo_nome_ficam_em_entradas_separadas(radar):
    assert update_project_radar("Proj", "sam", "https://github.com/facebookresearch/sam",
                                _analise(descricao_simplificada="SAM da Meta"))
    assert update_project_radar("Proj", "sam", "https://github.com/other/sam",
                                _analise(descricao_simplificada="Outro sam"))

    texto = _texto(radar)
    assert "## [sam](https://github.com/facebookresearch/sam)" in texto
    assert "## [sam](https://github.com/other/sam)" in texto
    assert "SAM da Meta" in texto and "Outro sam" in texto
    assert texto.count(ENTRY_END_MARKER) == 2


def test_fallback_repositorio_nao_mistura_analises_sem_nome(radar):
    assert update_project_radar("Proj", "Repositório", "https://github.com/a/one", _analise(descricao_simplificada="um"))
    assert update_project_radar("Proj", "Repositório", "https://github.com/b/two", _analise(descricao_simplificada="dois"))

    texto = _texto(radar)
    assert "(https://github.com/a/one)" in texto and "(https://github.com/b/two)" in texto
    assert texto.count(ENTRY_END_MARKER) == 2


def test_mesma_url_com_outro_nome_atualiza_no_lugar(radar):
    assert update_project_radar("Proj", "sam", "https://github.com/facebookresearch/sam", _analise(descricao_simplificada="v1"))
    assert update_project_radar("Proj", "segment-anything", "https://github.com/facebookresearch/sam",
                                _analise(descricao_simplificada="v2"))

    texto = _texto(radar)
    assert texto.count("(https://github.com/facebookresearch/sam)") == 1
    assert "## [segment-anything](https://github.com/facebookresearch/sam)" in texto
    assert "v1" not in texto and "v2" in texto


def test_url_prefixo_de_outra_nao_casa(radar):
    """'.../org/ab' não pode casar o cabeçalho de '.../org/abc'."""
    assert update_project_radar("Proj", "abc", "https://github.com/org/abc", _analise(descricao_simplificada="abc"))
    assert update_project_radar("Proj", "ab", "https://github.com/org/ab", _analise(descricao_simplificada="ab!"))

    texto = _texto(radar)
    assert "## [abc](https://github.com/org/abc)" in texto and "## [ab](https://github.com/org/ab)" in texto


def test_entrada_legada_da_skill_com_chave_antiga_e_achada_pelo_nome(radar):
    """Skill cuja chave (item_url) mudou de formato continua sendo a MESMA entrada."""
    radar.write_bytes(radar.read_bytes() + (
        "\n## [Resumo Jurídico](Proj/SKILL.md)\n- **Descrição:** antiga\n\n---\n").encode("utf-8"))

    assert update_project_radar("Proj", "Resumo Jurídico", "Proj/skills/resumo/SKILL.md#Resumo Jurídico",
                                _analise(descricao_simplificada="nova"))

    texto = _texto(radar)
    assert texto.count("## [Resumo Jurídico]") == 1
    assert "antiga" not in texto and "nova" in texto


# ---------------------------------------------------------------------
# brokers#1 — entrada legada não engole o que vem depois dela
# ---------------------------------------------------------------------
_LEGADA = (
    "## [pdfplumber](https://github.com/jsvine/pdfplumber)\n"
    "- **Status de Segurança:** Sim (Risco: Baixo)\n"
    "- **Descrição:** Versão legada\n"
    "- **Aplicabilidade:** App legado\n"
    "- **Cuidados na Implementação:** Cuidado legado\n"
    "- **Data de Análise:** 2025-01-01\n"
    "\n"
    "---\n"
)

_DEPOIS = (
    "\n"
    "## Soluções do Verificador [01/09/2026 10:00]\n"
    "\n"
    "Para a funcionalidade \"Busca semântica\":\n"
    "\n"
    "Repositório \"1\"\n"
    "Nome: tesseract\n"
    "Link: https://github.com/tesseract-ocr/tesseract\n"
    "\n"
    "## Notas do usuário\n"
    "Não remover: decisão da reunião de setembro.\n"
)


@pytest.mark.parametrize("nl", ["\n", "\r\n"])
def test_reinjetar_entrada_legada_preserva_secoes_seguintes(radar, nl):
    original = ("# Radar\n\n" + _LEGADA + _DEPOIS).replace("\n", nl).encode("utf-8")
    radar.write_bytes(original)

    assert update_project_radar("Proj", "pdfplumber", "https://github.com/jsvine/pdfplumber",
                                _analise(descricao_simplificada="Versão nova"))

    depois = radar.read_bytes()
    texto = depois.decode("utf-8")
    assert "Versão nova" in texto and "Versão legada" not in texto
    # Tudo o que vinha depois do separador '---' da entrada continua, byte a byte.
    assert depois.endswith(_DEPOIS.replace("\n", nl).encode("utf-8"))
    assert texto.count("## [pdfplumber]") == 1
    if nl == "\r\n":
        assert texto.count("\n") == texto.count("\r\n")


def test_legada_sem_separador_termina_no_proximo_heading_de_qualquer_nivel(radar):
    legada_sem_sep = _LEGADA.replace("\n---\n", "")
    radar.write_bytes(("# Radar\n\n" + legada_sem_sep + _DEPOIS).encode("utf-8"))

    assert update_project_radar("Proj", "pdfplumber", "https://github.com/jsvine/pdfplumber", _analise())

    texto = _texto(radar)
    assert texto.endswith(_DEPOIS)
    assert "Versão legada" not in texto


def test_legada_com_separador_dentro_do_campo_nao_deixa_orfao(radar):
    """H-4 continua valendo: '---'/'## ' ANTES do último campo são conteúdo do LLM."""
    legada = _LEGADA.replace(
        "- **Descrição:** Versão legada\n",
        "- **Descrição:** Versão legada\n---\n## Falso\nresto-da-descricao\n",
    )
    radar.write_bytes(("# Radar\n\n" + legada + _DEPOIS).encode("utf-8"))

    assert update_project_radar("Proj", "pdfplumber", "https://github.com/jsvine/pdfplumber", _analise())

    texto = _texto(radar)
    assert "resto-da-descricao" not in texto and "## Falso" not in texto
    assert texto.endswith(_DEPOIS)


def test_legada_seguida_de_outra_entrada_continua_como_antes(radar):
    vizinha = "\n## [vizinho](https://github.com/org/vizinho)\n- **Descrição:** Vizinho intacto\n\n---\n"
    radar.write_bytes(("# Radar\n\n" + _LEGADA + vizinha).encode("utf-8"))

    assert update_project_radar("Proj", "pdfplumber", "https://github.com/jsvine/pdfplumber", _analise())
    assert update_project_radar("Proj", "pdfplumber", "https://github.com/jsvine/pdfplumber", _analise())

    texto = _texto(radar)
    assert texto.endswith(vizinha)
    assert texto.count("## [pdfplumber]") == 1


# ---------------------------------------------------------------------
# brokers#8 — só referências explícitas a projetos
# ---------------------------------------------------------------------
@pytest.fixture
def portfolio(tmp_path, monkeypatch):
    for nome in ("Buscador de Produtos e Descontos", "Reversa", "Escriba", "Previsor",
                 "IA Jurídica", "IA", "SymbioGenesis"):
        (tmp_path / nome).mkdir()
    monkeypatch.setattr(ri, "PROJECTS_PATH", str(tmp_path))
    return tmp_path


@pytest.mark.parametrize("texto,esperado", [
    ("Para o projeto 'Buscador de Produtos e Descontos'. Conhecimento útil sobre engenharia reversa.",
     ["Buscador de Produtos e Descontos"]),
    ("Útil para a IA Jurídica: um escriba e um previsor de prazos.", ["IA Jurídica"]),
    ("Serve à IA Jurídica e também ao projeto IA.", ["IA", "IA Jurídica"]),
    ("Pode ser usado no Reversa e no SymbioGenesis.", ["Reversa", "SymbioGenesis"]),
    ("Útil para o projeto 'reversa' (citado entre aspas).", ["Reversa"]),
    ("Nenhum projeto citado aqui: busca, escriba, previsor.", []),
])
def test_extract_projects_so_referencias_explicitas(portfolio, texto, esperado):
    assert extract_projects_from_text(texto) == esperado


def test_extract_projects_nao_casa_parte_de_palavra(portfolio):
    assert extract_projects_from_text("Reversal e IAs genéricas") == []
