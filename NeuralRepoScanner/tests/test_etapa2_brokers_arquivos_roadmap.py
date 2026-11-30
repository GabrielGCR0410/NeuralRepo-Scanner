"""Etapa 2 (brokers_arquivos) — brokers#0: Roadmap respondido de novo a cada execução.

Bug: `roadmap_broker.scan_and_process_roadmaps` considerava um pedido
"já respondido" quando o PRÓPRIO bloco (do heading até o próximo pedido)
continha "Resposta do [Verificador de Repositórios]", mas gravava toda resposta
no FIM do arquivo — dentro do ÚLTIMO bloco. Todo pedido pendente que não fosse
o último era respondido de novo em cada execução (mais LLM, mais GitHub/HF e
respostas duplicadas no arquivo do usuário). Efeito reverso: o último pedido
podia ser dado como "respondido" só por conter respostas de OUTROS pedidos.

Correção: a resposta é inserida no fim da SEÇÃO do próprio pedido (antes do
próximo heading de mesmo nível ou do próximo pedido, ignorando separadores
'---' finais e blocos de código); o "já respondido" passa a exigir resposta
atribuída ao próprio pedido ("Atendendo ao pedido de '<id>'"), aceitando os
formatos legados; e a gravação preserva os bytes do usuário (fins de linha
inclusive) fora do trecho inserido.

Offline: LLM, GitHub, HF, detalhes de repo, rerank, tradução e contexto local
mockados; banco SQLite em tmp; arquivos em tmp (cópia de Projetos_Demo no e2e).
"""
from __future__ import annotations

import difflib
import shutil
from pathlib import Path

import pytest

from backend import roadmap_broker as rb

_DEMO = Path(__file__).resolve().parents[2] / "Projetos_Demo"
_CABECALHO = "Resposta do [Verificador de Repositórios]: Atendendo ao pedido de '"
_PREFIXOS_RESPOSTA = (
    "Resposta do [Verificador de Repositórios]:",
    "Possíveis resoluções do problema/desafio",
    'Repositório "',
    "Nome:",
    "Descrição do Repositório (ou Skill):",
    "Link de acesso:",
)


# ---------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------
@pytest.fixture
def broker(tmp_path, monkeypatch):
    """Isola o broker: PROJECTS_PATH, banco e todas as dependências externas."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from backend.database import Base

    engine = create_engine(f"sqlite:///{tmp_path / 'roadmap.db'}",
                           connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    monkeypatch.setattr(rb, "SessionLocal", sessionmaker(bind=engine))

    portfolio = tmp_path / "portfolio"
    portfolio.mkdir()
    monkeypatch.setattr(rb, "PROJECTS_PATH", str(portfolio))

    estado = {"llm": 0, "github": [], "falhar_em": None}

    def _llm(prompt, model=None, **_kw):
        estado["llm"] += 1
        return {"success": True, "data": ["query um", "query dois"]}

    def _gh(q, limit=5, **_kw):
        estado["github"].append(q)
        if estado["falhar_em"] and estado["falhar_em"] in q:
            raise RuntimeError("falha transitória do GitHub")
        return [{"name": "repo-x", "url": "https://github.com/o/repo-x",
                 "description": "Repo de teste", "stars": 5}]

    monkeypatch.setattr(rb, "_call_ollama", _llm)
    monkeypatch.setattr(rb, "search_github", _gh)
    monkeypatch.setattr(rb, "search_huggingface", lambda q, limit=3: [])
    monkeypatch.setattr(rb, "get_repo_details", lambda url: {"error": "offline"})
    monkeypatch.setattr(rb, "_rerankar_solucoes", lambda sols, desc, *a, **k: sols)
    monkeypatch.setattr(rb, "traduzir_solucoes_para_ptbr", lambda sols: sols)
    monkeypatch.setattr(rb, "read_local_context", lambda *a, **k: "")
    yield portfolio, estado
    engine.dispose()


def _roadmap(portfolio: Path, texto: str, crlf: bool = False) -> Path:
    proj = portfolio / "Projeto_Gamma"
    proj.mkdir(exist_ok=True)
    md = proj / "Roadmap_de_Necessidades_Projeto_Gamma.md"
    dados = texto.replace("\n", "\r\n") if crlf else texto
    md.write_bytes(dados.encode("utf-8"))
    return md


def _respostas_para(texto: str, project_id: str) -> int:
    return texto.count(f"{_CABECALHO}{project_id}'")


def _bloco_de(texto: str, project_id: str) -> str:
    blocos = [b for b in rb._split_into_request_blocks(texto) if rb._extract_project_id(b) == project_id]
    assert len(blocos) == 1, project_id
    return blocos[0]


def _so_insercoes_do_broker(antes: bytes, depois: bytes) -> None:
    """O arquivo do usuário não perdeu/alterou NENHUMA linha (fins de linha inclusive).

    Toda diferença é inserção, e toda linha inserida não-vazia é linha de
    resposta do Verificador.
    """
    a = antes.decode("utf-8").splitlines(keepends=True)
    d = depois.decode("utf-8").splitlines(keepends=True)
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, d, autojunk=False).get_opcodes():
        assert op in ("equal", "insert"), (op, a[i1:i2], d[j1:j2])
        if op == "insert":
            for linha in d[j1:j2]:
                if linha.strip():
                    assert linha.startswith(_PREFIXOS_RESPOSTA), linha


_DOIS_PEDIDOS = """# Roadmap de Necessidades - Projeto_Gamma

## Pedido do Projeto_Gamma: OCR de PDF (2026-01-01)
Preciso de um parser de PDF com OCR para documentos escaneados.

---

## Pedido do Projeto_Gamma: Fila de jobs (2026-01-02)
Preciso de uma fila de jobs distribuida com retries.
"""


# ---------------------------------------------------------------------
# Gatilho do achado
# ---------------------------------------------------------------------
def test_cada_pedido_e_respondido_uma_unica_vez(broker):
    portfolio, estado = broker
    md = _roadmap(portfolio, _DOIS_PEDIDOS)
    original = md.read_bytes()

    r1 = rb.scan_and_process_roadmaps()
    assert r1["erros"] == []
    assert [p["pedido"] for p in r1["processados"]] == [
        "Projeto_Gamma: OCR de PDF", "Projeto_Gamma: Fila de jobs"]
    depois_1 = md.read_bytes()
    llm_1 = estado["llm"]

    for _ in range(2):
        r = rb.scan_and_process_roadmaps()
        assert r["processados"] == [] and r["erros"] == []
        assert all(i["motivo"] == "Pedido já respondido pelo Verificador" for i in r["ignorados"])
    # Nada mudou nem foi consultado de novo nas execuções seguintes.
    assert md.read_bytes() == depois_1
    assert estado["llm"] == llm_1

    texto = depois_1.decode("utf-8")
    for pid in ("Projeto_Gamma: OCR de PDF", "Projeto_Gamma: Fila de jobs"):
        assert _respostas_para(texto, pid) == 1, pid
        # A resposta está DENTRO do bloco do próprio pedido.
        assert _respostas_para(_bloco_de(texto, pid), pid) == 1, pid
    # A resposta do 1º pedido fica antes do separador '---' que fecha a seção.
    assert texto.index(f"{_CABECALHO}Projeto_Gamma: OCR de PDF'") < texto.index("\n---\n")
    _so_insercoes_do_broker(original, depois_1)


def test_efeito_reverso_pedido_que_falhou_e_respondido_na_proxima(broker, monkeypatch):
    """B falha na 1ª execução; na 2ª ele precisa ser respondido (não 'já respondido')."""
    portfolio, estado = broker
    md = _roadmap(portfolio, _DOIS_PEDIDOS)
    estado["falhar_em"] = "query"   # toda busca do GitHub com "query" explode...

    def _llm(prompt, model=None, **_kw):
        estado["llm"] += 1
        # ...e só o pedido da Fila gera a consulta "query".
        return {"success": True, "data": ["query fila"] if "fila" in prompt else ["ocr pdf"]}

    monkeypatch.setattr(rb, "_call_ollama", _llm)
    r1 = rb.scan_and_process_roadmaps()
    assert len(r1["erros"]) == 1
    texto = md.read_text(encoding="utf-8")
    assert _respostas_para(texto, "Projeto_Gamma: OCR de PDF") == 1
    assert _respostas_para(texto, "Projeto_Gamma: Fila de jobs") == 0

    estado["falhar_em"] = None
    r2 = rb.scan_and_process_roadmaps()
    assert [p["pedido"] for p in r2["processados"]] == ["Projeto_Gamma: Fila de jobs"]
    texto = md.read_text(encoding="utf-8")
    assert _respostas_para(texto, "Projeto_Gamma: OCR de PDF") == 1
    assert _respostas_para(texto, "Projeto_Gamma: Fila de jobs") == 1


# ---------------------------------------------------------------------
# Arquivos legados (gerados pela versão com bug)
# ---------------------------------------------------------------------
_RESPOSTA_LEGADA = (
    "\n\nResposta do [Verificador de Repositórios]: Atendendo ao pedido de '{pid}' "
    "encontrei os repositórios (ou skills) \"velho\" que alegam resolver esses desafios. Segue os dados:\n"
    "\nPossíveis resoluções do problema/desafio \"A\":\n"
    "\nRepositório \"1\"\nNome: velho\nDescrição do Repositório (ou Skill): antigo\nLink de acesso: -\n"
)


def test_legado_respostas_no_fim_nao_geram_nova_rodada_e_ultimo_e_respondido(broker):
    """Formato real do portfólio: as respostas dos pedidos anteriores estão no
    fim do arquivo (bloco do ÚLTIMO pedido), e o último nunca foi respondido."""
    portfolio, estado = broker
    legado = (_DOIS_PEDIDOS
              + _RESPOSTA_LEGADA.format(pid="Projeto_Gamma: OCR de PDF")
              + _RESPOSTA_LEGADA.format(pid="Projeto_Gamma: OCR de PDF"))
    md = _roadmap(portfolio, legado)

    r = rb.scan_and_process_roadmaps()

    # O 1º pedido já tem resposta no arquivo: não é respondido pela 3ª vez.
    # O último só continha respostas de OUTRO pedido: agora é respondido.
    assert [p["pedido"] for p in r["processados"]] == ["Projeto_Gamma: Fila de jobs"]
    texto = md.read_text(encoding="utf-8")
    assert _respostas_para(texto, "Projeto_Gamma: OCR de PDF") == 2
    assert _respostas_para(texto, "Projeto_Gamma: Fila de jobs") == 1
    assert rb.scan_and_process_roadmaps()["processados"] == []


def test_legado_resposta_com_id_em_formato_antigo_conta_como_respondida(broker):
    """Versões antigas gravavam só o conteúdo dos colchetes como id do pedido."""
    portfolio, _ = broker
    texto = ("# Roadmap\n\n## Pedido da _v1: [Localizador_v1]\nPreciso de busca por CPF.\n"
             + _RESPOSTA_LEGADA.format(pid="Localizador_v1"))
    md = _roadmap(portfolio, texto)
    antes = md.read_bytes()

    r = rb.scan_and_process_roadmaps()

    assert r["processados"] == []
    assert md.read_bytes() == antes


def test_pedidos_com_mesmo_id_sao_respondidos_cada_um_no_seu_bloco(broker):
    """'Pedido do X (data1)' e 'Pedido do X (data2)' têm o MESMO id extraído."""
    portfolio, _ = broker
    texto = ("# Roadmap\n\n### Pedido do Projeto_Gamma (21/03/2026)\nPreciso de A.\n\n"
             "### Pedido do Projeto_Gamma (27/03/2026)\nPreciso de B.\n")
    md = _roadmap(portfolio, texto)

    r1 = rb.scan_and_process_roadmaps()
    assert [p["pedido"] for p in r1["processados"]] == ["Projeto_Gamma", "Projeto_Gamma"]
    assert rb.scan_and_process_roadmaps()["processados"] == []

    blocos = rb._split_into_request_blocks(md.read_text(encoding="utf-8"))
    assert [_respostas_para(b, "Projeto_Gamma") for b in blocos] == [1, 1]


# ---------------------------------------------------------------------
# Onde a resposta entra
# ---------------------------------------------------------------------
def test_resposta_fica_na_secao_do_pedido_e_fora_de_bloco_de_codigo(broker):
    portfolio, _ = broker
    texto = (
        "# Roadmap\n\n"
        "## Pedido do Projeto_Gamma: Cache\n"
        "Preciso de cache distribuido.\n\n"
        "```bash\n"
        "# comentario que nao e heading\n"
        "redis-cli ping\n"
        "```\n\n"
        "---\n\n"
        "## Decisão Arquitetural — 2026-01-03\n"
        "Texto da decisão.\n\n"
        "## Pedido do Projeto_Gamma: Filas\n"
        "Preciso de filas.\n"
    )
    md = _roadmap(portfolio, texto)
    original = md.read_bytes()

    rb.scan_and_process_roadmaps()
    final = md.read_text(encoding="utf-8")

    pos = final.index(f"{_CABECALHO}Projeto_Gamma: Cache'")
    # Depois do bloco de código (inteiro) e antes do separador/seção seguinte.
    assert final.index("redis-cli ping\n```\n") < pos < final.index("## Decisão Arquitetural")
    assert final.index("---\n\n## Decisão Arquitetural") > pos
    _so_insercoes_do_broker(original, md.read_bytes())


def test_heading_de_desafio_no_mesmo_nivel_fica_dentro_da_secao(broker):
    """'### Descrição do problema/desafio' (formato aceito) não encerra a seção."""
    portfolio, _ = broker
    texto = (
        "# Roadmap\n\n"
        "### Pedido do Projeto_Gamma: [Voz]\n\n"
        "### Descrição do problema/desafio \"A\"\nPreciso de TTS offline.\n\n"
        "### Descrição do problema/desafio \"B\"\nPreciso de STT em PT-BR.\n\n"
        "### Pedido do Projeto_Gamma: [Busca]\nPreciso de busca.\n"
    )
    md = _roadmap(portfolio, texto)
    original = md.read_bytes()

    rb.scan_and_process_roadmaps()
    final = md.read_text(encoding="utf-8")

    pos = final.index(f"{_CABECALHO}Projeto_Gamma: [Voz]'")
    assert final.index("Preciso de STT em PT-BR.") < pos < final.index("### Pedido do Projeto_Gamma: [Busca]")
    _so_insercoes_do_broker(original, md.read_bytes())


def test_roadmap_crlf_so_ganha_as_respostas_em_crlf(broker):
    portfolio, _ = broker
    md = _roadmap(portfolio, _DOIS_PEDIDOS, crlf=True)
    original = md.read_bytes()

    rb.scan_and_process_roadmaps()
    depois = md.read_bytes()

    _so_insercoes_do_broker(original, depois)
    # Nenhum LF solto: o trecho inserido segue o CRLF do arquivo.
    assert depois.count(b"\n") == depois.count(b"\r\n")
    assert rb.scan_and_process_roadmaps()["processados"] == []
    assert md.read_bytes() == depois


# ---------------------------------------------------------------------
# Ponta a ponta — cópia de Projetos_Demo
# ---------------------------------------------------------------------
@pytest.mark.skipif(not _DEMO.is_dir(), reason="Projetos_Demo ausente")
def test_ponta_a_ponta_demo_duas_execucoes(tmp_path, monkeypatch, broker):
    _, estado = broker
    portfolio = tmp_path / "Projetos_Demo"
    shutil.copytree(_DEMO, portfolio)
    monkeypatch.setattr(rb, "PROJECTS_PATH", str(portfolio))
    # Um dos Roadmaps ganha um 2º pedido pendente (cenário do achado).
    alvo = portfolio / "Sistema_Biblioteca" / "Roadmap_de_Necessidades_Sistema_Biblioteca.md"
    alvo.write_bytes(alvo.read_bytes() + (
        "\n---\n\n### Pedido do Sistema_Biblioteca: [Relatórios de empréstimo]\n\n"
        "- **Desafio A**: Preciso gerar relatórios PDF de empréstimos por período.\n\n"
        "**Status**: Aberto\n").encode("utf-8"))

    antes = {str(p.relative_to(portfolio)): p.read_bytes() for p in portfolio.rglob("*") if p.is_file()}

    r1 = rb.scan_and_process_roadmaps()
    assert r1["erros"] == []
    assert len(r1["processados"]) == 4
    depois_1 = {str(p.relative_to(portfolio)): p.read_bytes() for p in portfolio.rglob("*") if p.is_file()}
    assert set(depois_1) == set(antes)          # nenhum arquivo novo
    llm_1 = estado["llm"]

    r2 = rb.scan_and_process_roadmaps()
    assert r2["processados"] == [] and r2["erros"] == []
    depois_2 = {str(p.relative_to(portfolio)): p.read_bytes() for p in portfolio.rglob("*") if p.is_file()}
    assert depois_2 == depois_1
    assert estado["llm"] == llm_1

    for nome, dados in antes.items():
        if not Path(nome).name.startswith("Roadmap_de_Necessidades"):
            assert depois_1[nome] == dados, nome
            continue
        _so_insercoes_do_broker(dados, depois_1[nome])
        texto = depois_1[nome].decode("utf-8")
        for bloco in rb._split_into_request_blocks(texto):
            pid = rb._extract_project_id(bloco)
            assert _respostas_para(bloco, pid) == 1, (nome, pid)
            assert _respostas_para(texto, pid) == 1, (nome, pid)
