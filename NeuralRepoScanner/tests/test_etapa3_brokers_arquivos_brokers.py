"""Etapa 3 (brokers_arquivos) — escrita dos brokers nos Radars/Roadmaps do usuário.

Achados cobertos (LLM/GitHub/HF sempre falsos; arquivos em tmp):

  * brokers#22 — Radar/Roadmap em UTF-16 com BOM (saída padrão do `Out-File`
    do Windows PowerShell 5.1; há arquivos assim no portfólio real) não eram
    processados: todos os brokers liam com `encoding='utf-8'` estrito,
    `update_project_radar` devolvia False só com um log, `local_context`
    pulava o arquivo e `read_project_files` o lia como lixo intercalado de NUL.
    O `suggestion_engine` ainda ANEXAVA UTF-8 num arquivo UTF-16 (arquivo com
    codificação misturada).
  * brokers#23 (nota do integrador: PARCIAL na etapa 2) — o translate_broker
    ainda regravava o arquivo inteiro em modo texto: um .md LF virava CRLF.
  * brokers#5 — `update_project_radar` e o `suggestion_engine` gravavam SEM
    `lock_para_path`, e o translate_broker segurava um snapshot do arquivo
    durante todas as chamadas ao LLM: o que os outros dois gravavam nesse
    intervalo era sobrescrito (ambos relatando sucesso).
  * brokers#10 — lista do LLM malformada (strings em vez de objetos) deixava
    um bloco 'Sugestões de Melhoria Proativas' pela metade no Roadmap com a
    task 'completed'.
"""
from __future__ import annotations

import codecs
import difflib
import shutil
import threading
from pathlib import Path

import pytest

from backend import radar_broker, roadmap_broker, suggestion_engine, translate_broker
import backend.radar_integrator as ri

_DEMO = Path(__file__).resolve().parents[2] / "Projetos_Demo"


def _utf16(texto: str) -> bytes:
    return codecs.BOM_UTF16_LE + texto.encode("utf-16-le")


def _de_utf16(dados: bytes) -> str:
    assert dados.startswith(codecs.BOM_UTF16_LE), dados[:4]
    assert not dados[2:].startswith(codecs.BOM_UTF16_LE)  # BOM uma vez só
    return dados[2:].decode("utf-16-le")  # estrito: sem mistura de codificações


def _so_insercoes(antes: str, depois: str) -> list:
    """Linhas inseridas; falha se alguma linha do usuário mudou ou sumiu."""
    a = antes.splitlines(keepends=True)
    d = depois.splitlines(keepends=True)
    inseridas = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, d, autojunk=False).get_opcodes():
        assert op in ("equal", "insert"), (op, a[i1:i2], d[j1:j2])
        if op == "insert":
            inseridas.extend(d[j1:j2])
    return inseridas


# ---------------------------------------------------------------------
# Banco e LLM falsos (sugestões)
# ---------------------------------------------------------------------
@pytest.fixture
def banco_sugestoes(tmp_path, monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from backend.database import Base, RepositorioAnalisado

    engine = create_engine(f"sqlite:///{tmp_path / 'sug.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    Sessao = sessionmaker(bind=engine)
    db = Sessao()
    db.add(RepositorioAnalisado(url="https://github.com/org/repoa", nome="RepoA",
                                descricao="Biblioteca auditada", nivel_risco="Baixo"))
    db.commit()
    db.close()
    monkeypatch.setattr(suggestion_engine, "SessionLocal", Sessao)
    yield Sessao
    engine.dispose()


def _llm_sugestoes(monkeypatch, dados):
    chamadas = []

    def _fake(prompt, model=None, **_kw):
        chamadas.append(prompt)
        return {"success": True, "data": dados}

    monkeypatch.setattr(suggestion_engine, "_call_ollama", _fake)
    return chamadas


def _projeto(tmp_path, monkeypatch, nome="Proj"):
    proj = tmp_path / "portfolio" / nome
    proj.mkdir(parents=True)
    (proj / "README.md").write_text("Projeto de controle de estoque com API e relatórios.", encoding="utf-8")
    for mod in (suggestion_engine, translate_broker, ri, radar_broker, roadmap_broker):
        monkeypatch.setattr(mod, "PROJECTS_PATH", str(tmp_path / "portfolio"))
    return proj


# ---------------------------------------------------------------------
# brokers#22 — UTF-16 com BOM
# ---------------------------------------------------------------------
_RADAR_TXT = "# Radar — Proj\r\n\r\n- [ ] Busca semântica nas atas\r\n- [x] Exportar PDF\r\n"


def test_radar_broker_processa_radar_utf16_e_mantem_a_codificacao(tmp_path, monkeypatch):
    proj = _projeto(tmp_path, monkeypatch)
    radar = proj / "Radar_de_Reaproveitamento_Proj.md"
    original = _utf16(_RADAR_TXT)
    radar.write_bytes(original)
    monkeypatch.setattr(radar_broker, "_find_solutions", lambda feature, cb, idx, total: [
        {"nome": "RepoFake", "descricao": "Descrição com acento", "url": "https://github.com/o/r", "stars": 1}])

    res = radar_broker.scan_and_process_radars()

    assert res["erros"] == [] and [p["path"] for p in res["processados"]] == [str(radar)]
    depois = radar.read_bytes()
    assert depois.startswith(original)
    texto = _de_utf16(depois)
    assert 'Para a funcionalidade "Busca semântica nas atas":' in texto
    assert texto.count("\n") == texto.count("\r\n")

    res2 = radar_broker.scan_and_process_radars()
    assert res2["processados"] == [] and radar.read_bytes() == depois


def test_roadmap_broker_responde_pedido_em_roadmap_utf16(tmp_path, monkeypatch):
    proj = _projeto(tmp_path, monkeypatch)
    roadmap = proj / "Roadmap_de_Necessidades_Proj.md"
    texto_original = (
        "# Roadmap — Proj\r\n\r\n### Pedido do Proj: [Busca]\r\n\r\n"
        "- **Desafio A**: Preciso de busca full-text em português.\r\n\r\n**Status**: Aberto\r\n"
    )
    roadmap.write_bytes(_utf16(texto_original))

    class _SemBanco:
        def query(self, *a, **k):
            return self

        def filter(self, *a, **k):
            return self

        def limit(self, *a, **k):
            return self

        def all(self):
            return []

        def close(self):
            pass

    monkeypatch.setattr(roadmap_broker, "SessionLocal", _SemBanco)
    monkeypatch.setattr(roadmap_broker, "_call_ollama", lambda *a, **k: {"success": True, "data": ["full text search"]})
    monkeypatch.setattr(roadmap_broker, "search_github", lambda q, limit=5: [])
    monkeypatch.setattr(roadmap_broker, "search_huggingface", lambda q, limit=3: [
        {"name": "hf/busca", "html_url": "https://huggingface.co/hf/busca", "description": "d", "stars": 1}])
    monkeypatch.setattr(roadmap_broker, "_rerankar_solucoes", lambda s, *a, **k: s)
    monkeypatch.setattr(roadmap_broker, "traduzir_solucoes_para_ptbr", lambda s: s)
    monkeypatch.setattr(roadmap_broker, "read_local_context", lambda *a, **k: "")

    res = roadmap_broker.scan_and_process_roadmaps()

    assert res["erros"] == [] and len(res["processados"]) == 1
    depois = roadmap.read_bytes()
    texto = _de_utf16(depois)
    inseridas = _so_insercoes(texto_original, texto)
    assert sum("Atendendo ao pedido de '" in ln for ln in inseridas) == 1
    assert any("Link de acesso: https://huggingface.co/hf/busca" in ln for ln in inseridas)
    assert texto.count("\n") == texto.count("\r\n")

    res2 = roadmap_broker.scan_and_process_roadmaps()
    assert res2["processados"] == [] and roadmap.read_bytes() == depois


def test_update_project_radar_injeta_em_radar_utf16(tmp_path, monkeypatch):
    proj = _projeto(tmp_path, monkeypatch)
    radar = proj / "Radar_de_Reaproveitamento_Proj.md"
    original = _utf16(_RADAR_TXT)
    radar.write_bytes(original)
    analise = {"descricao_simplificada": "Busca", "aplicabilidade": "Proj", "cuidados_implementacao": "-",
               "nivel_risco": "Baixo", "seguro": "Sim", "atualizado_em": "2026-09-26"}

    assert ri.update_project_radar("Proj", "meili", "https://github.com/meilisearch/meilisearch", analise) is True
    depois = radar.read_bytes()
    assert ri.update_project_radar("Proj", "meili", "https://github.com/meilisearch/meilisearch", analise) is True

    assert radar.read_bytes() == depois
    assert depois.startswith(original)
    texto = _de_utf16(depois)
    assert texto.count("## [meili](https://github.com/meilisearch/meilisearch)") == 1
    assert texto.count("\n") == texto.count("\r\n")


def test_local_context_e_read_project_files_leem_utf16(tmp_path, monkeypatch):
    from backend.file_parser import find_repo_urls
    from backend.local_context import read_local_context
    from backend.project_scanner import read_project_files

    proj = _projeto(tmp_path, monkeypatch)
    (proj / "Roadmap_de_Necessidades_Proj.md").write_bytes(
        _utf16("# Roadmap\r\n\r\nUsar https://github.com/psf/requests para a API.\r\n"))
    (proj / "Blueprint_Proj.md").write_bytes(codecs.BOM_UTF8 + "# Blueprint com BOM UTF-8\n".encode("utf-8"))

    contexto = read_local_context(str(tmp_path / "portfolio"), max_chars=100000)
    assert "Usar https://github.com/psf/requests para a API." in contexto
    assert "# Blueprint com BOM UTF-8" in contexto
    assert "\x00" not in contexto and "\ufeff" not in contexto

    textos = {Path(f["caminho"]).name: f["texto"] for f in read_project_files(str(proj))}
    assert "\x00" not in textos["Roadmap_de_Necessidades_Proj.md"]
    assert find_repo_urls(textos["Roadmap_de_Necessidades_Proj.md"]) == ["https://github.com/psf/requests"]


def test_suggestion_engine_grava_utf16_sem_misturar_codificacao(tmp_path, monkeypatch, banco_sugestoes):
    proj = _projeto(tmp_path, monkeypatch)
    (proj / "README.md").write_bytes(_utf16("Projeto de busca semântica em atas.\r\n"))
    roadmap = proj / "Roadmap_de_Necessidades_Proj.md"
    original = _utf16("# Roadmap — Proj\r\n\r\nConteúdo do usuário.\r\n")
    roadmap.write_bytes(original)
    prompts = _llm_sugestoes(monkeypatch, [{"nome": "RepoA", "justificativa": "Melhora a busca"}])
    tarefas = {}

    suggestion_engine.generate_proactive_suggestions("t", tarefas)

    assert tarefas["t"]["status"] == "completed" and tarefas["t"]["result"]["sugestoes_geradas"] == 1
    assert "Projeto de busca semântica em atas." in prompts[0]  # DNA UTF-16 decodificado
    depois = roadmap.read_bytes()
    assert depois.startswith(original)
    texto = _de_utf16(depois)
    assert "- **RepoA**: Melhora a busca" in texto
    assert texto.count("\n") == texto.count("\r\n")


# ---------------------------------------------------------------------
# brokers#22 + brokers#23 — translate_broker: codificação e fins de linha
# ---------------------------------------------------------------------
def test_translate_broker_preserva_codificacao_e_fins_de_linha(tmp_path, monkeypatch):
    proj = _projeto(tmp_path, monkeypatch)
    arquivos = {
        proj / "Radar_de_Reaproveitamento_Proj.md": ("utf-16", "\r\n"),
        proj / "Roadmap_de_Necessidades_Proj.md": ("utf-8", "\n"),
        proj / "Radar_de_Reaproveitamento_Outro.md": ("utf-8", "\r\n"),
    }
    # Etapa 4 (brokers#11): só campos dentro de 'Repositório "N"' são traduzidos.
    base = '# Arquivo do usuário\n\nRepositório "1"\nNome: Old Name\nDescrição: An old description\nLinha livre\n'
    for caminho, (cod, nl) in arquivos.items():
        texto = base.replace("\n", nl)
        caminho.write_bytes(_utf16(texto) if cod == "utf-16" else texto.encode("utf-8"))
    monkeypatch.setattr(translate_broker, "_translate_text_to_ptbr",
                        lambda v: v if v.startswith("PT-") else "PT-" + v)

    res = translate_broker.translate_existing_responses()

    assert res["erros"] == [] and len(res["processados"]) == 3
    for caminho, (cod, nl) in arquivos.items():
        dados = caminho.read_bytes()
        texto = _de_utf16(dados) if cod == "utf-16" else dados.decode("utf-8")
        esperado = base.replace("Old Name", "PT-Old Name").replace(
            "An old description", "PT-An old description").replace("\n", nl)
        assert texto == esperado, caminho.name

    antes = {c: c.read_bytes() for c in arquivos}
    res2 = translate_broker.translate_existing_responses()
    assert res2["processados"] == [] and {c: c.read_bytes() for c in arquivos} == antes


# ---------------------------------------------------------------------
# brokers#5 — escritores concorrentes durante uma tradução longa
# ---------------------------------------------------------------------
def test_traducao_longa_nao_apaga_injecao_no_radar_nem_sugestao_no_roadmap(tmp_path, monkeypatch, banco_sugestoes):
    proj = _projeto(tmp_path, monkeypatch)
    radar = proj / "Radar_de_Reaproveitamento_Proj.md"
    # Etapa 4 (brokers#11): campos no formato do Verificador ('Repositório "N"').
    radar.write_bytes('# Radar\n\nRepositório "1"\nNome: Old Name\n'.encode("utf-8"))
    roadmap = proj / "Roadmap_de_Necessidades_Proj.md"
    roadmap.write_bytes('# Roadmap\n\nRepositório "1"\nNome: Outro\n'.encode("utf-8"))
    _llm_sugestoes(monkeypatch, [{"nome": "RepoA", "justificativa": "Boa"}])

    em = {"Old Name": threading.Event(), "Outro": threading.Event()}
    libera = {"Old Name": threading.Event(), "Outro": threading.Event()}

    def _traducao_lenta(valor):
        if valor in em:
            em[valor].set()
            libera[valor].wait(5)
        return "PT-" + valor

    monkeypatch.setattr(translate_broker, "_translate_text_to_ptbr", _traducao_lenta)
    resultado = {}
    tradutor = threading.Thread(
        target=lambda: resultado.update(translate_broker.translate_existing_responses()))
    tradutor.start()
    try:
        assert em["Old Name"].wait(5)
        # Enquanto o LLM "traduz" o Radar, uma análise injeta nele...
        assert ri.update_project_radar("Proj", "novo", "https://github.com/org/novo", {
            "descricao_simplificada": "d", "aplicabilidade": "a", "cuidados_implementacao": "c",
            "nivel_risco": "Baixo", "seguro": "Sim", "atualizado_em": "2026-09-26"}) is True
        libera["Old Name"].set()
        # ...e, enquanto traduz o Roadmap, o motor de sugestões grava nele.
        assert em["Outro"].wait(5)
        tarefas = {}
        suggestion_engine.generate_proactive_suggestions("t", tarefas)
        assert tarefas["t"]["result"]["sugestoes_geradas"] == 1
    finally:
        libera["Old Name"].set()
        libera["Outro"].set()
        tradutor.join(15)

    assert resultado.get("erros") == []
    texto_radar = radar.read_text(encoding="utf-8")
    assert "Nome: PT-Old Name" in texto_radar
    assert "## [novo](https://github.com/org/novo)" in texto_radar
    texto_roadmap = roadmap.read_text(encoding="utf-8")
    assert "Nome: PT-Outro" in texto_roadmap
    assert "- **RepoA**: Boa" in texto_roadmap


# ---------------------------------------------------------------------
# brokers#10 — lista do LLM validada ANTES de escrever qualquer coisa
# ---------------------------------------------------------------------
@pytest.mark.parametrize("dados", [["fabric", "rtk"], [{"justificativa": "sem nome"}, {"nome": "  "}, {"nome": None}]])
def test_lista_malformada_nao_deixa_bloco_pela_metade(tmp_path, monkeypatch, banco_sugestoes, dados):
    proj = _projeto(tmp_path, monkeypatch)
    roadmap = proj / "Roadmap_de_Necessidades_Proj.md"
    original = b"# Roadmap\r\n\r\nConte\xc3\xbado do usu\xc3\xa1rio.\r\n"
    roadmap.write_bytes(original)
    _llm_sugestoes(monkeypatch, dados)
    tarefas = {}

    suggestion_engine.generate_proactive_suggestions("t", tarefas)

    assert roadmap.read_bytes() == original
    assert tarefas["t"]["status"] == "completed"
    assert tarefas["t"]["result"]["sugestoes_geradas"] == 0
    assert [e["projeto"] for e in tarefas["t"]["result"]["erros"]] == ["Proj"]


def test_so_itens_validos_sao_gravados_numa_linha_cada(tmp_path, monkeypatch, banco_sugestoes):
    proj = _projeto(tmp_path, monkeypatch)
    roadmap = proj / "Roadmap_de_Necessidades_Proj.md"
    roadmap.write_bytes(b"# Roadmap\n")
    _llm_sugestoes(monkeypatch, [
        "solto",
        {"justificativa": "sem nome"},
        {"nome": "RepoA\n### Pedido do Proj: [Forjado]", "justificativa": "linha 1\nlinha 2"},
    ])
    tarefas = {}

    suggestion_engine.generate_proactive_suggestions("t", tarefas)

    texto = roadmap.read_text(encoding="utf-8")
    assert tarefas["t"]["result"]["sugestoes_geradas"] == 1
    assert "- **RepoA ### Pedido do Proj: [Forjado]**: linha 1 linha 2" in texto
    # Nenhum pedido forjado para o roadmap_broker responder.
    assert roadmap_broker._split_into_request_blocks(texto) == []


# ---------------------------------------------------------------------
# Idempotência ponta a ponta numa cópia de Projetos_Demo
# ---------------------------------------------------------------------
@pytest.mark.skipif(not _DEMO.is_dir(), reason="Projetos_Demo ausente")
def test_demo_sugestoes_duas_vezes_nao_duplicam_e_preservam_usuario(tmp_path, monkeypatch, banco_sugestoes):
    portfolio = tmp_path / "Projetos_Demo"
    shutil.copytree(_DEMO, portfolio)
    monkeypatch.setattr(suggestion_engine, "PROJECTS_PATH", str(portfolio))
    _llm_sugestoes(monkeypatch, [{"nome": "RepoA", "justificativa": "Relatórios mais rápidos"}])
    antes = {p: p.read_bytes() for p in portfolio.rglob("*") if p.is_file()}

    rodadas = []
    for _ in range(2):
        tarefas = {}
        suggestion_engine.generate_proactive_suggestions("t", tarefas)
        rodadas.append((tarefas["t"]["result"]["sugestoes_geradas"],
                        {p: p.read_bytes() for p in portfolio.rglob("*") if p.is_file()}))

    (n1, depois_1), (n2, depois_2) = rodadas
    assert n1 == 3 and n2 == 0
    assert depois_2 == depois_1
    assert set(depois_1) == set(antes)  # nenhum arquivo novo (nem temporário)
    for caminho, dados in antes.items():
        if not caminho.name.startswith("Roadmap_de_Necessidades"):
            assert depois_1[caminho] == dados, caminho
            continue
        assert depois_1[caminho].startswith(dados)
        inseridas = _so_insercoes(dados.decode("utf-8"), depois_1[caminho].decode("utf-8"))
        assert sum("- **RepoA**:" in ln for ln in inseridas) == 1
        novo = depois_1[caminho][len(dados):]
        if b"\r\n" in dados:
            assert novo.count(b"\n") == novo.count(b"\r\n")
