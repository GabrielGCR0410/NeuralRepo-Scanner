"""Etapa 4 (brokers_arquivos) — brokers que escrevem nos Radars/Roadmaps do usuário.

Sempre sobre uma CÓPIA do Projetos_Demo em tmp; LLM, GitHub, HF e banco falsos.

Achados cobertos:

  * brokers#21 — radar/roadmap/translate percorriam PROJECTS_PATH inteiro com
    `os.walk` sem lista de exclusão: Radars/Roadmaps arquivados em 'Versões
    Antigas'/'Versoes_Antigas' e dentro de node_modules/.venv/_workspaces eram
    processados — e reescritos.
"""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from backend import radar_broker, roadmap_broker, translate_broker

_DEMO = Path(__file__).resolve().parents[2] / "Projetos_Demo"

pytestmark = pytest.mark.skipif(not _DEMO.is_dir(), reason="Projetos_Demo ausente")


class _SemBanco:
    """Sessão falsa: nenhuma linha no banco, nada gravado."""

    def query(self, *a, **k):
        return self

    def filter(self, *a, **k):
        return self

    def limit(self, *a, **k):
        return self

    def all(self):
        return []

    def add(self, *a, **k):
        pass

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


@pytest.fixture
def portfolio(tmp_path, monkeypatch):
    """Cópia do Projetos_Demo + brokers apontados para ela, sem rede nem LLM."""
    destino = tmp_path / "portfolio"
    shutil.copytree(_DEMO, destino)
    for mod in (radar_broker, roadmap_broker, translate_broker):
        monkeypatch.setattr(mod, "PROJECTS_PATH", str(destino))
    # radar
    monkeypatch.setattr(radar_broker, "_find_solutions", lambda feature, cb, idx, total: [
        {"nome": "RepoFake", "descricao": "Descrição fake", "url": "https://github.com/o/r", "stars": 1}])
    # roadmap
    monkeypatch.setattr(roadmap_broker, "SessionLocal", _SemBanco)
    monkeypatch.setattr(roadmap_broker, "_call_ollama", lambda *a, **k: {"success": True, "data": ["q1"]})
    monkeypatch.setattr(roadmap_broker, "search_github", lambda q, limit=5: [])
    monkeypatch.setattr(roadmap_broker, "search_huggingface", lambda q, limit=3: [
        {"name": "hf/x", "html_url": "https://huggingface.co/hf/x", "description": "d", "stars": 1}])
    monkeypatch.setattr(roadmap_broker, "get_repo_details", lambda url: {"error": "offline"})
    monkeypatch.setattr(roadmap_broker, "_rerankar_solucoes", lambda s, *a, **k: s)
    monkeypatch.setattr(roadmap_broker, "traduzir_solucoes_para_ptbr", lambda s: s)
    monkeypatch.setattr(roadmap_broker, "read_local_context", lambda *a, **k: "")
    return destino


def _escrever(caminho: Path, texto: str) -> Path:
    caminho.parent.mkdir(parents=True, exist_ok=True)
    caminho.write_text(texto, encoding="utf-8", newline="")
    return caminho


_RADAR_PENDENTE = "# Radar arquivado\n\n- [ ] Funcionalidade antiga pendente\n"
_ROADMAP_PENDENTE = (
    "# Roadmap arquivado\n\n### Pedido do Velho: [Coisa antiga]\n\n"
    "- **Desafio A**: Preciso de algo antigo.\n\n**Status**: Aberto\n"
)
_BLOCO_VERIFICADOR = (
    "## Soluções do Verificador [01/01/2025 10:00]\n\n"
    "Para a funcionalidade \"x\":\n\nRepositório \"1\"\nNome: old-lib\n"
    "Descrição: An old library\nLink: https://github.com/o/old\n"
)
_ARQUIVADAS = (
    "App_Financas_Pessoais/Versões Antigas/2025/Old",
    "App_Financas_Pessoais/VERSÕES ANTIGAS/v1",
    "Sistema_Biblioteca/Versoes_Antigas/v0",
    "Sistema_Biblioteca/versoes antigas/v0",
    "Assistente_Estudos_IA/frontend/node_modules/pkg",
    "Assistente_Estudos_IA/.venv/lib",
    "Assistente_Estudos_IA/venv/lib",
    "_workspaces/upload_x",
    "Sistema_Biblioteca/.git/refs",
)


@pytest.fixture
def arquivados(portfolio):
    """Radars/Roadmaps pendentes em pastas que os brokers NÃO devem tocar."""
    criados = []
    for i, pasta in enumerate(_ARQUIVADAS):
        base = portfolio / pasta
        criados.append(_escrever(base / f"Radar_de_Reaproveitamento_{i}.md",
                                 _RADAR_PENDENTE + "\n" + _BLOCO_VERIFICADOR))
        criados.append(_escrever(base / f"Roadmap_de_Necessidades_{i}.md", _ROADMAP_PENDENTE))
    return {p: p.read_bytes() for p in criados}


def _caminhos(res: dict) -> set:
    return {item["path"] for chave in ("processados", "ignorados", "erros") for item in res.get(chave, [])}


# ---------------------------------------------------------------------
# brokers#21 — arquivos e árvores vendorizadas ficam de fora
# ---------------------------------------------------------------------
def test_radar_broker_nao_toca_versoes_antigas_nem_vendor(portfolio, arquivados):
    res = radar_broker.scan_and_process_radars()
    tocados = _caminhos(res)
    assert not tocados & {str(p) for p in arquivados}
    assert len(res["processados"]) == 3  # os três Radars ativos do Demo
    for p, antes in arquivados.items():
        assert p.read_bytes() == antes, p


def test_roadmap_broker_nao_toca_versoes_antigas_nem_vendor(portfolio, arquivados):
    res = roadmap_broker.scan_and_process_roadmaps()
    assert not _caminhos(res) & {str(p) for p in arquivados}
    assert len(res["processados"]) >= 3
    for p, antes in arquivados.items():
        assert p.read_bytes() == antes, p


def test_translate_broker_nao_toca_versoes_antigas_nem_vendor(portfolio, arquivados, monkeypatch):
    enviados = []
    monkeypatch.setattr(translate_broker, "_translate_text_to_ptbr",
                        lambda t: enviados.append(t) or f"PT {t}")
    res = translate_broker.translate_existing_responses()
    assert not _caminhos(res) & {str(p) for p in arquivados}
    assert "old-lib" not in enviados and "An old library" not in enviados
    for p, antes in arquivados.items():
        assert p.read_bytes() == antes, p


def test_projeto_com_nome_parecido_continua_varrido(portfolio):
    # Só o NOME exato da pasta é ignorado: 'Versões Antigas do Site' é projeto.
    radar = _escrever(portfolio / "Versões Antigas do Site" / "Radar_de_Reaproveitamento_S.md",
                      "- [ ] Algo novo\n")
    res = radar_broker.scan_and_process_radars()
    assert str(radar) in {p["path"] for p in res["processados"]}


# ---------------------------------------------------------------------
# brokers#16 — '- [ ]' só no início da linha, sem duplicatas na rodada
# ---------------------------------------------------------------------
_RADAR_BIB = "Sistema_Biblioteca/Radar_de_Reaproveitamento_Sistema_Biblioteca.md"


def test_funcionalidade_repetida_gera_um_bloco_so(portfolio, monkeypatch):
    buscadas = []
    monkeypatch.setattr(radar_broker, "_find_solutions", lambda f, cb, i, t: buscadas.append(f) or [
        {"nome": "R", "descricao": "d", "url": "https://github.com/o/r", "stars": 1}])
    radar = portfolio / _RADAR_BIB
    radar.write_text(radar.read_text(encoding="utf-8") + "- [ ] Leitura de código de barras/ISBN pela câmera do celular\n",
                     encoding="utf-8", newline="")
    radar_broker.scan_and_process_radars()
    texto = radar.read_text(encoding="utf-8")
    assert texto.count('Para a funcionalidade "Leitura de código de barras/ISBN pela câmera do celular"') == 1
    assert buscadas.count("Leitura de código de barras/ISBN pela câmera do celular") == 1


def test_checkbox_dentro_de_descricao_injetada_nao_vira_funcionalidade(portfolio, monkeypatch):
    buscadas = []
    monkeypatch.setattr(radar_broker, "_find_solutions", lambda f, cb, i, t: buscadas.append(f) or [
        {"nome": "R", "descricao": "d - [ ] fake pending", "url": "https://github.com/o/r", "stars": 1}])
    radar = portfolio / _RADAR_BIB
    radar_broker.scan_and_process_radars()
    depois_1 = radar.read_bytes()
    assert "Descrição: d - [ ] fake pending" in depois_1.decode("utf-8")

    buscadas.clear()
    res = radar_broker.scan_and_process_radars()
    assert buscadas == []
    assert str(radar) not in {p["path"] for p in res["processados"]}
    assert radar.read_bytes() == depois_1


def test_checkbox_no_meio_da_frase_nao_e_funcionalidade():
    texto = ("- [ ] Busca full-text\n"
             "  - [ ] Sub-item indentado\n"
             "Para marcar, use a sintaxe - [ ] tarefa para marcar\n"
             "- [x] Feita\n"
             "- [ ] Busca full-text\n")
    assert radar_broker._get_pending_features(texto) == ["Busca full-text", "Sub-item indentado"]


# ---------------------------------------------------------------------
# brokers#25 — lista de consultas vazia do LLM cai na descrição do desafio
# ---------------------------------------------------------------------
_ROADMAP_BIB = "Sistema_Biblioteca/Roadmap_de_Necessidades_Sistema_Biblioteca.md"


@pytest.mark.parametrize("dados", [[], [None, 1, "   "], ["  "]], ids=["vazia", "sem-strings", "branca"])
def test_lista_vazia_do_llm_ainda_busca_pelo_desafio(portfolio, monkeypatch, dados):
    gh, hf = [], []
    monkeypatch.setattr(roadmap_broker, "_call_ollama", lambda *a, **k: {"success": True, "data": dados})
    monkeypatch.setattr(roadmap_broker, "search_github", lambda q, limit=5: gh.append(q) or [])
    monkeypatch.setattr(roadmap_broker, "search_huggingface", lambda q, limit=3: hf.append(q) or [
        {"name": "hf/auth", "html_url": "https://huggingface.co/hf/auth", "description": "d", "stars": 1}])
    roadmap = portfolio / _ROADMAP_BIB

    roadmap_broker.scan_and_process_roadmaps()

    desafios = [q for q in gh if "OAuth2" in q or "lembretes" in q]
    assert len(desafios) == 2 and gh == hf  # um por desafio, GitHub e HF
    texto = roadmap.read_text(encoding="utf-8")
    assert "Nenhuma sugestão encontrada" not in texto
    assert "https://huggingface.co/hf/auth" in texto


def test_consultas_do_llm_ignoram_itens_invalidos(portfolio, monkeypatch):
    gh = []
    monkeypatch.setattr(roadmap_broker, "_call_ollama",
                        lambda *a, **k: {"success": True, "data": [None, " oauth2 jwt ", "", 3]})
    monkeypatch.setattr(roadmap_broker, "search_github", lambda q, limit=5: gh.append(q) or [])
    roadmap_broker.scan_and_process_roadmaps()
    assert set(gh) == {"oauth2 jwt"}


# ---------------------------------------------------------------------
# brokers#9 (já corrigido na etapa 3) — sugestões repetidas não duplicam blocos
# ---------------------------------------------------------------------
def test_push_suggestions_repetido_so_anexa_o_que_e_novo(portfolio, tmp_path, monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from backend import suggestion_engine
    from backend.database import Base, RepositorioAnalisado

    engine = create_engine(f"sqlite:///{tmp_path / 'sug.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    Sessao = sessionmaker(bind=engine)
    db = Sessao()
    for nome in ("fabric", "graphify"):
        db.add(RepositorioAnalisado(url=f"https://github.com/o/{nome}", nome=nome,
                                    descricao="auditado", nivel_risco="Baixo"))
    db.commit()
    db.close()
    monkeypatch.setattr(suggestion_engine, "SessionLocal", Sessao)
    monkeypatch.setattr(suggestion_engine, "PROJECTS_PATH", str(portfolio))
    sugestoes = [{"nome": "fabric", "justificativa": "j"}]
    monkeypatch.setattr(suggestion_engine, "_call_ollama",
                        lambda *a, **k: {"success": True, "data": list(sugestoes)})
    roadmap = portfolio / _ROADMAP_BIB

    def rodar():
        tarefas = {}
        suggestion_engine.generate_proactive_suggestions("t", tarefas)
        return tarefas["t"]["result"]["sugestoes_geradas"], roadmap.read_text(encoding="utf-8")

    n1, t1 = rodar()
    n2, t2 = rodar()
    assert (n1, n2) == (3, 0) and t2 == t1
    assert t1.count("## Sugestões de Melhoria Proativas") == 1

    sugestoes.append({"nome": "graphify", "justificativa": "k"})
    n3, t3 = rodar()
    assert n3 == 3 and t3.count("## Sugestões de Melhoria Proativas") == 2
    assert t3.count("- **fabric**:") == 1 and t3.count("- **graphify**:") == 1
    engine.dispose()


# ---------------------------------------------------------------------
# brokers#11 — tradução só dos campos do Verificador, numa linha limpa
# ---------------------------------------------------------------------
_RADAR_FIN = "App_Financas_Pessoais/Radar_de_Reaproveitamento_App_Financas_Pessoais.md"
_LINHAS_DO_USUARIO = (
    "Nome: Meu app de finanças\n"
    "Descrição: texto escrito pelo usuário, não pelo Verificador\n"
    "Descrição: A fast parser\n"  # igual a uma linha do Verificador, mas fora do bloco
)
_BLOCO_RADAR = (
    "\n## Soluções do Verificador [01/01/2026 10:00]\n\n"
    "Para a funcionalidade \"parser\":\n\n"
    "Repositório \"1\"\nNome: fast-parser\nDescrição: A fast parser\nLink: https://github.com/o/fp\n"
)


def _preambulo(valor: str) -> str:
    return f"Aqui está a tradução:\n\nPT[{valor}]\n\n---"


def test_traducao_nao_toca_linhas_do_usuario_e_limpa_a_resposta(portfolio, monkeypatch):
    enviados = []
    monkeypatch.setattr(translate_broker, "_translate_text_to_ptbr",
                        lambda v: enviados.append(v) or _preambulo(v))
    radar = portfolio / _RADAR_FIN
    original = radar.read_text(encoding="utf-8")
    radar.write_text(_LINHAS_DO_USUARIO + original + _BLOCO_RADAR, encoding="utf-8", newline="")

    translate_broker.translate_existing_responses()

    assert sorted(enviados) == ["A fast parser", "fast-parser"]
    texto = radar.read_text(encoding="utf-8")
    assert texto.startswith(_LINHAS_DO_USUARIO + original)  # usuário intacto, byte a byte
    assert texto.endswith('Repositório "1"\nNome: PT[fast-parser]\nDescrição: PT[A fast parser]\n'
                          'Link: https://github.com/o/fp\n')
    assert "Aqui está" not in texto and "---" not in texto


def test_roadmap_campos_do_verificador_sao_traduzidos(portfolio, monkeypatch):
    monkeypatch.setattr(translate_broker, "_translate_text_to_ptbr", lambda v: f"PT[{v}]")
    roadmap = portfolio / _ROADMAP_BIB
    bloco = ('\nRepositório "1"\nNome: authlib\nDescrição do Repositório (ou Skill): OAuth library\n'
             'Link de acesso: https://github.com/o/a\n')
    roadmap.write_text(roadmap.read_text(encoding="utf-8") + bloco, encoding="utf-8", newline="")
    translate_broker.translate_existing_responses()
    assert roadmap.read_text(encoding="utf-8").endswith(
        'Nome: PT[authlib]\nDescrição do Repositório (ou Skill): PT[OAuth library]\n'
        'Link de acesso: https://github.com/o/a\n')


@pytest.mark.parametrize("resposta,limpa", [
    ("Aqui está a tradução:\n\nUm analisador rápido\n\n---", "Um analisador rápido"),
    ("Aqui está a tradução: Um analisador rápido", "Um analisador rápido"),
    ("Tradução:\nUm analisador\nrápido", "Um analisador rápido"),
    ("Here is the translation:\n```\nUm analisador\n```", "Um analisador"),
    ("Tradução automática de legendas", "Tradução automática de legendas"),
    ("---\n\n", ""),
])
def test_limpeza_da_resposta_do_llm(resposta, limpa):
    assert translate_broker._limpar_traducao(resposta) == limpa


def test_resposta_so_com_preambulo_nao_altera_a_linha(portfolio, monkeypatch):
    monkeypatch.setattr(translate_broker, "_translate_text_to_ptbr", lambda v: "Aqui está a tradução:\n---")
    radar = portfolio / _RADAR_FIN
    radar.write_text(radar.read_text(encoding="utf-8") + _BLOCO_RADAR, encoding="utf-8", newline="")
    antes = radar.read_bytes()
    res = translate_broker.translate_existing_responses()
    assert radar.read_bytes() == antes
    assert str(radar) not in {p["path"] for p in res["processados"]}
