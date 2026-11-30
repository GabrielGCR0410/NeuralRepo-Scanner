"""Testes de integridade do Radar (H-4) — backend.radar_integrator.

Cobrem a correção do bug em que conteúdo gerado por LLM
(description/applicability/warnings/item_name) era interpolado CRU no Markdown
do Radar e corrompia/truncava o arquivo:

  - o regex de substituição ``## \\[name\\].*?---`` (DOTALL) truncava no
    PRIMEIRO ``---``; um campo do LLM contendo uma linha ``---`` literal
    fazia a substituição "comer" o separador injetado e apagar/corromper a
    entrada vizinha;
  - um campo com ``## Falso`` forjava um cabeçalho de entrada;
  - a escrita não era atômica (``open(..., "w")`` direto sobre o radar).

A correção: ``_sanitize`` neutraliza separadores/headings nos campos do LLM,
``_localizar_bloco_existente`` delimita a entrada por marcador HTML-comment
(ou, retrocompatível, pelo próximo ``## [`` / EOF, NUNCA no primeiro ``---``)
e ``_escrita_atomica`` grava via temp + ``os.replace``.

Determinísticos: usam ``tmp_path`` e ``monkeypatch`` de
``backend.radar_integrator.PROJECTS_PATH`` (air-gapped, sem rede).
"""
from __future__ import annotations

import os

import pytest

import backend.radar_integrator as ri
from backend.radar_integrator import (
    ENTRY_END_MARKER,
    _sanitize,
    update_project_radar,
)


# ---------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------
@pytest.fixture
def projeto(tmp_path, monkeypatch):
    """Cria um projeto fake em tmp_path e aponta PROJECTS_PATH para ele.

    O módulo faz ``from backend.config import PROJECTS_PATH`` (cópia local no
    namespace do módulo), então monkeypatchamos o atributo do PRÓPRIO módulo
    ``backend.radar_integrator`` — não ``backend.config``.
    """
    nome_projeto = "MeuProjeto"
    proj_dir = tmp_path / nome_projeto
    proj_dir.mkdir()
    monkeypatch.setattr(ri, "PROJECTS_PATH", str(tmp_path))
    radar_path = proj_dir / f"Radar_de_Reaproveitamento_{nome_projeto}.md"
    return nome_projeto, radar_path


def _contar_ocorrencias(texto: str, agulha: str) -> int:
    return texto.count(agulha)


# ---------------------------------------------------------------------
# _sanitize
# ---------------------------------------------------------------------
def test_sanitize_neutraliza_separador_horizontal():
    """Uma linha que seja só '---' (ou '***'/'___') não pode sobreviver como <hr>."""
    for sep in ("---", "***", "___", "- - -", "-----"):
        out = _sanitize(f"antes\n{sep}\ndepois")
        # Nenhuma linha do resultado pode ser um separador horizontal puro.
        for linha in out.split("\n"):
            assert ri._HR_LINE_RE.match(linha) is None, (sep, repr(linha))
        assert "antes" in out and "depois" in out


def test_sanitize_remove_prefixo_de_heading():
    """'## Falso' não pode permanecer como cabeçalho ATX."""
    out = _sanitize("## Falso titulo")
    assert not out.lstrip().startswith("#")
    assert "Falso titulo" in out


def test_sanitize_none_e_vazio():
    assert _sanitize(None) == ""
    assert _sanitize("") == ""


# ---------------------------------------------------------------------
# H-4 caso 1: campo do LLM com '---' e '## Falso' não corrompe entrada vizinha
# ---------------------------------------------------------------------
def test_campo_llm_com_separador_nao_corrompe_entrada_vizinha(projeto):
    """LLM com 'description' contendo '---' e '## Falso' NÃO apaga a 2ª entrada.

    Arranjo: duas entradas adjacentes (formato novo, com marcador). Atualizamos
    a PRIMEIRA com um payload malicioso do LLM. A SEGUNDA entrada deve continuar
    intacta e a substituição deve atingir só o bloco-alvo.
    """
    nome_projeto, radar_path = projeto

    # Entrada vizinha (a que NÃO pode ser tocada).
    update_project_radar(
        nome_projeto, "Vizinho", "https://github.com/org/vizinho",
        {
            "descricao_simplificada": "Descricao do vizinho intacta",
            "aplicabilidade": "Aplicacao do vizinho",
            "cuidados_implementacao": "Cuidados do vizinho",
            "nivel_risco": "Baixo", "seguro": "Sim", "atualizado_em": "2026-01-01",
        },
    )
    # Entrada-alvo, primeira versão benigna.
    update_project_radar(
        nome_projeto, "Alvo", "https://github.com/org/alvo",
        {
            "descricao_simplificada": "Versao inicial",
            "aplicabilidade": "App inicial",
            "cuidados_implementacao": "Cuidado inicial",
            "nivel_risco": "Baixo", "seguro": "Sim", "atualizado_em": "2026-01-01",
        },
    )

    conteudo_antes = radar_path.read_text(encoding="utf-8")
    assert "Descricao do vizinho intacta" in conteudo_antes
    assert "Versao inicial" in conteudo_antes

    # Atualiza o ALVO com payload do LLM que tenta forjar a estrutura.
    payload_malicioso = "Texto legitimo\n---\n## Falso\nmais texto"
    update_project_radar(
        nome_projeto, "Alvo", "https://github.com/org/alvo",
        {
            "descricao_simplificada": payload_malicioso,
            "aplicabilidade": "App atualizado",
            "cuidados_implementacao": "Cuidado atualizado",
            "nivel_risco": "Medio", "seguro": "Sim", "atualizado_em": "2026-06-06",
        },
    )

    conteudo = radar_path.read_text(encoding="utf-8")

    # 1) A entrada vizinha permanece intacta.
    assert "Descricao do vizinho intacta" in conteudo
    assert "Aplicacao do vizinho" in conteudo
    assert _contar_ocorrencias(conteudo, "## [Vizinho]") == 1

    # 2) O alvo foi atualizado (campos novos presentes, antigos sumiram).
    assert "App atualizado" in conteudo
    assert "Versao inicial" not in conteudo
    assert _contar_ocorrencias(conteudo, "## [Alvo]") == 1  # não duplicou

    # 3) O payload não introduziu um cabeçalho forjado nem um separador puro.
    assert "## Falso" not in conteudo
    # Não existe linha que seja um separador horizontal solto criado pelo payload
    # dentro do corpo dos campos (o marcador de fim de entrada é HTML-comment).
    linhas = conteudo.split("\n")
    # Garante que ambas as entradas continuam delimitadas pelo marcador.
    assert _contar_ocorrencias(conteudo, ENTRY_END_MARKER) == 2


# ---------------------------------------------------------------------
# H-4 caso 2: atualização de entrada LEGADA (terminada em '---') in-place
# ---------------------------------------------------------------------
def test_atualizacao_entrada_legada_com_tres_tracos_nao_duplica(projeto):
    """Radar legado (entrada terminada em '---', sem marcador) atualiza in-place.

    Documenta o comportamento NOVO esperado: a localização retrocompatível
    encontra a entrada legada por nome/URL e delimita o fim no próximo '## ['
    ou EOF — não no primeiro '---' — substituindo sem duplicar.
    """
    nome_projeto, radar_path = projeto

    # Escreve um radar no formato ANTIGO (sem marcador HTML-comment), com DUAS
    # entradas adjacentes terminadas em '---'.
    legado = (
        "# Radar de Reaproveitamento — MeuProjeto\n\n"
        "## [Alvo](https://github.com/org/alvo)\n"
        "- **Status de Segurança:** Sim (Risco: Baixo)\n"
        "- **Descrição:** Versao legada\n"
        "- **Aplicabilidade:** App legado\n"
        "- **Cuidados na Implementação:** Cuidado legado\n"
        "- **Data de Análise:** 2025-01-01\n\n"
        "---\n\n"
        "## [Vizinho](https://github.com/org/vizinho)\n"
        "- **Status de Segurança:** Sim (Risco: Baixo)\n"
        "- **Descrição:** Vizinho legado intacto\n\n"
        "---\n"
    )
    radar_path.write_text(legado, encoding="utf-8")

    # Atualiza a entrada legada 'Alvo'.
    ok = update_project_radar(
        nome_projeto, "Alvo", "https://github.com/org/alvo",
        {
            "descricao_simplificada": "Versao nova",
            "aplicabilidade": "App novo",
            "cuidados_implementacao": "Cuidado novo",
            "nivel_risco": "Alto", "seguro": "Nao", "atualizado_em": "2026-06-06",
        },
    )
    assert ok is True

    conteudo = radar_path.read_text(encoding="utf-8")

    # Não duplicou o cabeçalho do alvo.
    assert _contar_ocorrencias(conteudo, "## [Alvo]") == 1
    # Substituiu in-place (versao antiga sumiu, nova presente).
    assert "Versao legada" not in conteudo
    assert "Versao nova" in conteudo
    # Entrada vizinha legada permaneceu intacta.
    assert "Vizinho legado intacto" in conteudo
    assert _contar_ocorrencias(conteudo, "## [Vizinho]") == 1


# ---------------------------------------------------------------------
# H-4 caso 3: nova entrada termina com o marcador HTML-comment
# ---------------------------------------------------------------------
def test_nova_entrada_termina_com_marcador(projeto):
    """Uma entrada nova (radar inexistente) termina com o marcador HTML-comment."""
    nome_projeto, radar_path = projeto

    ok = update_project_radar(
        nome_projeto, "Novo", "https://github.com/org/novo",
        {
            "descricao_simplificada": "Descricao",
            "aplicabilidade": "App",
            "cuidados_implementacao": "Cuidado",
            "nivel_risco": "Baixo", "seguro": "Sim", "atualizado_em": "2026-06-06",
        },
    )
    assert ok is True
    assert radar_path.exists()

    conteudo = radar_path.read_text(encoding="utf-8")
    assert ENTRY_END_MARKER in conteudo
    assert "## [Novo](https://github.com/org/novo)" in conteudo
    # O marcador deve vir DEPOIS do cabeçalho da entrada.
    assert conteudo.index(ENTRY_END_MARKER) > conteudo.index("## [Novo]")


# ---------------------------------------------------------------------
# H-4 caso 4: escrita atômica — conteúdo final válido e completo
# ---------------------------------------------------------------------
def test_escrita_e_atomica_sem_temporarios_residuais(projeto):
    """A escrita usa temp + os.replace; conteúdo final completo, sem .tmp residual."""
    nome_projeto, radar_path = projeto

    # Duas atualizações em sequência.
    for i in range(2):
        update_project_radar(
            nome_projeto, f"Item{i}", f"https://github.com/org/item{i}",
            {
                "descricao_simplificada": f"Descricao {i}",
                "aplicabilidade": f"App {i}",
                "cuidados_implementacao": f"Cuidado {i}",
                "nivel_risco": "Baixo", "seguro": "Sim", "atualizado_em": "2026-06-06",
            },
        )

    radar_dir = radar_path.parent
    # Nenhum temporário residual (prefixo .radar_, sufixo .tmp) deve permanecer.
    residuais = [p for p in os.listdir(radar_dir) if p.startswith(".radar_") and p.endswith(".tmp")]
    assert residuais == [], f"temporários residuais: {residuais}"

    # Conteúdo final completo e válido: ambas as entradas presentes e fechadas.
    conteudo = radar_path.read_text(encoding="utf-8")
    assert "## [Item0]" in conteudo and "## [Item1]" in conteudo
    assert _contar_ocorrencias(conteudo, ENTRY_END_MARKER) == 2
    assert "Descricao 0" in conteudo and "Descricao 1" in conteudo


def test_escrita_atomica_preserva_original_em_falha(projeto, monkeypatch):
    """Se a escrita do temp falhar, o radar original não é truncado/corrompido.

    Simula falha em os.replace APÓS o radar já existir com conteúdo; o original
    deve permanecer íntegro e nenhum temp deve ficar para trás.
    """
    nome_projeto, radar_path = projeto

    # Cria uma entrada válida primeiro.
    update_project_radar(
        nome_projeto, "Existente", "https://github.com/org/existente",
        {
            "descricao_simplificada": "Conteudo original integro",
            "aplicabilidade": "App", "cuidados_implementacao": "Cuidado",
            "nivel_risco": "Baixo", "seguro": "Sim", "atualizado_em": "2026-06-06",
        },
    )
    original = radar_path.read_text(encoding="utf-8")
    assert "Conteudo original integro" in original

    # Força os.replace a falhar na PRÓXIMA atualização.
    def _replace_falha(src, dst):
        raise OSError("falha simulada de replace")

    monkeypatch.setattr(ri.os, "replace", _replace_falha)

    ok = update_project_radar(
        nome_projeto, "Existente", "https://github.com/org/existente",
        {
            "descricao_simplificada": "Conteudo NOVO que nao deve aparecer",
            "aplicabilidade": "App", "cuidados_implementacao": "Cuidado",
            "nivel_risco": "Alto", "seguro": "Nao", "atualizado_em": "2026-06-07",
        },
    )
    # A função engole a exceção e retorna False (não propaga).
    assert ok is False

    # O radar original permanece íntegro.
    depois = radar_path.read_text(encoding="utf-8")
    assert depois == original
    assert "Conteudo NOVO que nao deve aparecer" not in depois

    # Nenhum temporário residual.
    residuais = [p for p in os.listdir(radar_path.parent) if p.startswith(".radar_") and p.endswith(".tmp")]
    assert residuais == []


# ---------------------------------------------------------------------
# H-4 caso 5: marcador de fim de entrada FORJADO num campo do LLM não
# trunca o bloco nem deixa órfão na re-atualização (BYPASS CONFIRMADO)
# ---------------------------------------------------------------------
def test_marcador_forjado_em_campo_llm_nao_deixa_orfao(projeto):
    """Campo do LLM com o literal ``ENTRY_END_MARKER`` inline não corrompe o Radar.

    BYPASS CONFIRMADO (H-4): ``_sanitize`` neutralizava '---'/'***'/'___' e
    headings '## ', mas NÃO o literal ``<!-- /verificador-entry -->``. Um campo
    com esse marcador forjado sobrevivia cru; na re-atualização da MESMA entrada,
    ``content.find(ENTRY_END_MARKER)`` casava o marcador FORJADO inline em vez do
    fim real → 'resto-real' ficava órfão e a entrada vizinha podia ser corrompida.

    Arranjo: entrada-alvo com 'descricao_simplificada' contendo
    ``inicio <!-- /verificador-entry --> resto-real`` + uma 2ª entrada vizinha.
    A re-atualização da 1ª entrada NÃO pode deixar 'resto-real' pendurado nem
    apagar/corromper a vizinha, e a contagem de ENTRY_END_MARKER no arquivo final
    deve corresponder ao nº de entradas (sem marcador extra forjado).
    """
    nome_projeto, radar_path = projeto

    # 0) Sanidade: _sanitize sozinho já elimina o literal do marcador.
    saneado = _sanitize("inicio <!-- /verificador-entry --> resto-real")
    assert ENTRY_END_MARKER not in saneado
    assert "<!--" not in saneado and "-->" not in saneado
    assert "inicio" in saneado and "resto-real" in saneado

    # 1) Entrada vizinha (não pode ser tocada).
    update_project_radar(
        nome_projeto, "Vizinho", "https://github.com/org/vizinho",
        {
            "descricao_simplificada": "Descricao do vizinho intacta",
            "aplicabilidade": "Aplicacao do vizinho",
            "cuidados_implementacao": "Cuidados do vizinho",
            "nivel_risco": "Baixo", "seguro": "Sim", "atualizado_em": "2026-01-01",
        },
    )

    # 2) Entrada-alvo, 1ª versão JÁ com o marcador forjado no campo do LLM.
    payload_forjado = "inicio <!-- /verificador-entry --> resto-real"
    update_project_radar(
        nome_projeto, "Alvo", "https://github.com/org/alvo",
        {
            "descricao_simplificada": payload_forjado,
            "aplicabilidade": "App inicial",
            "cuidados_implementacao": "Cuidado inicial",
            "nivel_risco": "Baixo", "seguro": "Sim", "atualizado_em": "2026-01-01",
        },
    )

    conteudo_antes = radar_path.read_text(encoding="utf-8")
    # O marcador forjado não sobreviveu — só há 2 marcadores reais (2 entradas).
    assert _contar_ocorrencias(conteudo_antes, ENTRY_END_MARKER) == 2
    assert "Descricao do vizinho intacta" in conteudo_antes

    # 3) Re-atualiza a MESMA entrada-alvo (o gatilho do bypass original).
    update_project_radar(
        nome_projeto, "Alvo", "https://github.com/org/alvo",
        {
            "descricao_simplificada": "descricao definitiva do alvo",
            "aplicabilidade": "App atualizado",
            "cuidados_implementacao": "Cuidado atualizado",
            "nivel_risco": "Medio", "seguro": "Sim", "atualizado_em": "2026-06-06",
        },
    )

    conteudo = radar_path.read_text(encoding="utf-8")

    # 4) A contagem de marcadores corresponde ao nº de entradas (2) — sem extra.
    assert _contar_ocorrencias(conteudo, ENTRY_END_MARKER) == 2

    # 5) Não ficou órfão: 'resto-real' (do payload forjado) sumiu na atualização.
    assert "resto-real" not in conteudo
    # E a nova descrição está presente; o alvo não duplicou.
    assert "descricao definitiva do alvo" in conteudo
    assert _contar_ocorrencias(conteudo, "## [Alvo]") == 1

    # 6) A entrada vizinha permanece intacta (não foi apagada/corrompida).
    assert "Descricao do vizinho intacta" in conteudo
    assert "Aplicacao do vizinho" in conteudo
    assert _contar_ocorrencias(conteudo, "## [Vizinho]") == 1


# ---------------------------------------------------------------------
# H-4 caso 6: item_url malicioso ('\n', ')', '<!--') não corrompe o header
# ---------------------------------------------------------------------
def test_item_url_malicioso_nao_corrompe_header(projeto):
    """``item_url`` com '\\n', ')' e '<!--' não forja header nem estrutura.

    ``item_url`` é interpolado cru em ``## [nome](url)``. Um ')' fecharia o link
    e injetaria conteúdo; '\\n' quebraria a linha do cabeçalho; '<!--' permitiria
    forjar o marcador de fim de entrada. ``_sanitize_url`` deve neutralizar tudo.
    """
    nome_projeto, radar_path = projeto

    # Entrada vizinha benigna (não pode ser afetada).
    update_project_radar(
        nome_projeto, "Vizinho", "https://github.com/org/vizinho",
        {
            "descricao_simplificada": "Vizinho intacto",
            "aplicabilidade": "App", "cuidados_implementacao": "Cuidado",
            "nivel_risco": "Baixo", "seguro": "Sim", "atualizado_em": "2026-01-01",
        },
    )

    url_maliciosa = (
        "https://github.com/org/alvo)\n## [Forjado](http://x"
        " <!-- /verificador-entry -->"
    )
    ok = update_project_radar(
        nome_projeto, "Alvo", url_maliciosa,
        {
            "descricao_simplificada": "Descricao do alvo",
            "aplicabilidade": "App", "cuidados_implementacao": "Cuidado",
            "nivel_risco": "Baixo", "seguro": "Sim", "atualizado_em": "2026-06-06",
        },
    )
    assert ok is True

    conteudo = radar_path.read_text(encoding="utf-8")

    # Nenhum '<!--'/'-->' órfão veio da URL: só os marcadores reais das entradas.
    assert _contar_ocorrencias(conteudo, ENTRY_END_MARKER) == 2
    assert "<!--" not in conteudo.replace(ENTRY_END_MARKER, "")
    assert "-->" not in conteudo.replace(ENTRY_END_MARKER, "")

    # O '## [Forjado]' embutido na URL NÃO virou um cabeçalho de entrada própria:
    # como o '\n' foi removido, ele permanece na MESMA linha do cabeçalho do Alvo
    # (nunca no início de uma linha) — logo não casa um header ATX real.
    linhas = conteudo.split("\n")
    assert not any(ln.lstrip().startswith("## [Forjado]") for ln in linhas)

    # Há exatamente um cabeçalho do alvo, numa única linha bem-formada, e o
    # único ')' presente é o do PRÓPRIO template (no fim da linha) — a URL não
    # conseguiu fechar o link cedo para injetar conteúdo depois dele.
    linhas_alvo = [ln for ln in linhas if ln.startswith("## [Alvo]")]
    assert len(linhas_alvo) == 1
    linha_alvo = linhas_alvo[0]
    assert linha_alvo.count(")") == 1 and linha_alvo.endswith(")")
    # O texto após o último '(' do link é tudo URL saneada (sem '\n'/')'/'<!--').
    assert "\n" not in linha_alvo

    # A entrada vizinha permanece intacta e única.
    assert "Vizinho intacto" in conteudo
    assert _contar_ocorrencias(conteudo, "## [Vizinho]") == 1
    assert _contar_ocorrencias(conteudo, "## [Alvo]") == 1
