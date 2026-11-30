"""Etapa 2 (brokers_arquivos) — brokers#4: o Radar buscava só pela PRIMEIRA PALAVRA.

Bug: `radar_broker._find_solutions` fazia `keyword = feature.split()[0]` e usava
SÓ esse termo no LIKE do banco local, no `search_github` e no
`search_huggingface`. As funcionalidades reais começam com palavras genéricas
("Preciso", "Implementar", "Interface", "Motor", "Sistema"), então os
candidatos não tinham relação com o pedido — e o rerank só reordena o que
recebe.

Correção: as consultas saem da funcionalidade INTEIRA — o LLM gera consultas
curtas em inglês (mesmo recurso do roadmap_broker) e, se ele falhar, usa os
termos significativos da frase (sem artigos/preposições/aberturas genéricas).
O banco local é filtrado por VÁRIOS termos, ranqueando pelo nº de termos
distintos presentes na descrição.

Tudo offline: LLM, GitHub, HF, rerank e tradução mockados; banco SQLite em
tmp; Radars em cópia de `Projetos_Demo/` em tmp.
"""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from backend import radar_broker

_DEMO = Path(__file__).resolve().parents[2] / "Projetos_Demo"


# ---------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------
@pytest.fixture
def banco(monkeypatch, tmp_path):
    """Banco SQLite isolado, ligado ao `SessionLocal` usado pelo radar_broker."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from backend.database import Base

    engine = create_engine(f"sqlite:///{tmp_path / 'radar.db'}",
                           connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    Sessao = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    monkeypatch.setattr(radar_broker, "SessionLocal", Sessao)
    yield Sessao
    engine.dispose()


@pytest.fixture
def buscas(monkeypatch):
    """Mocka LLM/GitHub/HF/rerank/tradução e registra as consultas enviadas."""
    registro = {"llm": [], "github": [], "hf": [], "llm_resposta": None}

    def _llm(prompt, model=None, **_kw):
        registro["llm"].append(prompt)
        if registro["llm_resposta"] is not None:
            return registro["llm_resposta"]
        return {"success": True, "data": ["pdf ocr parser", "scanned pdf text extraction", "ocr library"]}

    def _gh(q, limit=5, **_kw):
        registro["github"].append(q)
        slug = "-".join(q.split())
        return [{"name": f"gh-{slug}", "url": f"https://github.com/o/gh-{slug}",
                 "description": f"resultado para {q}", "stars": 10}]

    def _hf(q, limit=10, **_kw):
        registro["hf"].append(q)
        return []

    monkeypatch.setattr(radar_broker, "_call_ollama", _llm, raising=False)
    monkeypatch.setattr(radar_broker, "search_github", _gh)
    monkeypatch.setattr(radar_broker, "search_huggingface", _hf)
    monkeypatch.setattr(radar_broker, "_rerankar_solucoes", lambda sols, ctx, *a, **k: sols)
    monkeypatch.setattr(radar_broker, "traduzir_solucoes_para_ptbr", lambda sols: sols)
    return registro


def _popular(Sessao):
    from backend.database import RepositorioAnalisado, SkillAnalisada

    db = Sessao()
    try:
        db.add(RepositorioAnalisado(
            url="https://github.com/o/pdf-ocr-kit", nome="pdf-ocr-kit", fonte="github",
            descricao="Parser de PDF com OCR para documentos escaneados"))
        # Casa a PRIMEIRA palavra da funcionalidade ("Preciso") e nada mais.
        db.add(RepositorioAnalisado(
            url="https://github.com/o/decoy", nome="decoy", fonte="github",
            descricao="Preciso de café: utilitário de listas de compras"))
        # Casa um termo só (PDF) — é visualizador, não parser/OCR.
        db.add(RepositorioAnalisado(
            url="https://github.com/o/pdf-viewer", nome="pdf-viewer", fonte="github",
            descricao="Visualizador de PDF leve"))
        db.add(SkillAnalisada(
            caminho="D:/x/skills/ocr.md", nome="skill-ocr", projeto="x",
            descricao="Skill de OCR que extrai texto de PDF escaneado"))
        db.commit()
    finally:
        db.close()


# ---------------------------------------------------------------------
# Unidade — _find_solutions
# ---------------------------------------------------------------------
def test_consultas_saem_da_funcionalidade_inteira_e_nao_da_primeira_palavra(banco, buscas):
    _popular(banco)

    sols = radar_broker._find_solutions("Preciso de parser de PDF com OCR", None, 0, 1)

    # O LLM recebeu a frase INTEIRA para gerar as consultas.
    assert buscas["llm"] and "Preciso de parser de PDF com OCR" in buscas["llm"][0]
    # GitHub e HF recebem as consultas geradas — nunca a palavra "Preciso".
    assert buscas["github"] == ["pdf ocr parser", "scanned pdf text extraction"]
    assert buscas["hf"] == ["pdf ocr parser", "scanned pdf text extraction"]
    for q in buscas["github"] + buscas["hf"]:
        assert q.split()[0].lower() != "preciso"

    nomes = [s["nome"] for s in sols]
    # Banco local: ranqueado por VÁRIOS termos (parser/pdf/ocr).
    assert "pdf-ocr-kit" in nomes
    assert "skill-ocr" in nomes
    assert "decoy" not in nomes          # só casava a primeira palavra
    assert "pdf-viewer" not in nomes     # um único termo genérico não basta


def test_sem_llm_usa_os_termos_significativos_da_frase(banco, buscas):
    """LLM fora do ar: a consulta de fallback é a frase sem palavras vazias."""
    buscas["llm_resposta"] = {"error": "LLM indisponível"}

    radar_broker._find_solutions("Preciso de parser de PDF com OCR", None, 0, 1)

    assert buscas["github"] == ["parser pdf ocr"]
    assert buscas["hf"] == ["parser pdf ocr"]


def test_termos_descartam_aberturas_genericas():
    termos = radar_broker._termos_da_funcionalidade(
        "Motor 6: Workflows de Automação Extrajudicial")
    assert termos == ["workflows", "automação", "extrajudicial"]

    termos = radar_broker._termos_da_funcionalidade(
        "Interface Web Premium (Glassmorphism)")
    assert termos == ["web", "premium", "glassmorphism"]


# ---------------------------------------------------------------------
# Ponta a ponta — cópia de Projetos_Demo, duas execuções
# ---------------------------------------------------------------------
def _snapshot(raiz: Path) -> dict:
    return {str(p.relative_to(raiz)): p.read_bytes() for p in sorted(raiz.rglob("*")) if p.is_file()}


@pytest.mark.skipif(not _DEMO.is_dir(), reason="Projetos_Demo ausente")
def test_ponta_a_ponta_demo_idempotente_e_preserva_conteudo(tmp_path, monkeypatch, banco, buscas):
    portfolio = tmp_path / "Projetos_Demo"
    shutil.copytree(_DEMO, portfolio)
    monkeypatch.setattr(radar_broker, "PROJECTS_PATH", str(portfolio))
    antes = _snapshot(portfolio)

    r1 = radar_broker.scan_and_process_radars()
    assert r1["erros"] == []
    assert len(r1["processados"]) == 3

    depois_1 = _snapshot(portfolio)
    # Nenhum arquivo novo (nem temporário) foi criado.
    assert set(depois_1) == set(antes)

    radares = [k for k in antes if Path(k).name.startswith("Radar_de_Reaproveitamento")]
    assert len(radares) == 3
    for nome in antes:
        if nome not in radares:
            assert depois_1[nome] == antes[nome], nome   # só os Radars mudam
            continue
        # Conteúdo do usuário preservado BYTE A BYTE: o broker só acrescenta.
        assert depois_1[nome].startswith(antes[nome]), nome
        novo = depois_1[nome][len(antes[nome]):].decode("utf-8")
        pendentes = [ln[len("- [ ] "):] for ln in antes[nome].decode("utf-8").splitlines()
                     if ln.startswith("- [ ] ")]
        assert pendentes
        for feature in pendentes:
            assert novo.count(f'Para a funcionalidade "{feature}"') == 1, (nome, feature)
        # O item já concluído ([x]) não é respondido.
        assert "Exportação de relatórios em CSV" not in novo

    # Nenhuma consulta foi a primeira palavra solta da funcionalidade.
    todas = [ln[len("- [ ] "):] for k in radares for ln in antes[k].decode("utf-8").splitlines()
             if ln.startswith("- [ ] ")]
    primeiras = {f.split()[0] for f in todas}
    assert not (set(buscas["github"]) & primeiras)
    assert len(buscas["llm"]) == len(todas)

    # 2ª execução: nada muda, nada é consultado de novo.
    chamadas_gh = len(buscas["github"])
    r2 = radar_broker.scan_and_process_radars()
    assert r2["processados"] == [] and r2["erros"] == []
    assert _snapshot(portfolio) == depois_1
    assert len(buscas["github"]) == chamadas_gh
