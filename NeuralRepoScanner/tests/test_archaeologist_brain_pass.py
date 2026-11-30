"""Testes TDD — Sprint 57 (b.1): 2ª passada do Archaeologist no "cérebro".

Bug (E2E Claude_e2e): com 2721 arquivos, o Archaeologist amostrava os chunks
periféricos (`.vite/build/aboutWindow/`) e perdia o núcleo (`.vite/build/index/`,
o main process esbuild desempacotado). Fix: identificar o maior cluster de módulos
(o cérebro) e rodar uma 2ª extração de domínio focada nele, fundindo (dedup) com a
passada global. Sem cluster dominante (repo de fonte normal) → 1 passada só
(regressão zero).
"""
from __future__ import annotations

import backend.agents.archaeologist_agent as arch_mod
from backend.agents.archaeologist_agent import ArchaeologistAgent


def _mk_repo(tmp_path, brain_files: int):
    # periferia pequena
    peri = tmp_path / "aboutWindow"
    peri.mkdir()
    (peri / "chunk_dr.js").write_text("const formatDate = 1;\n", encoding="utf-8")
    # cérebro grande (cluster dominante)
    brain = tmp_path / "index"
    brain.mkdir()
    for i in range(brain_files):
        (brain / f"mod{i}.js").write_text(f"export const conversation{i} = 1;\n", encoding="utf-8")
    return tmp_path, brain


def test_identifica_cerebro_maior_cluster(tmp_path):
    repo, brain = _mk_repo(tmp_path, brain_files=50)
    ag = ArchaeologistAgent(repo, {"_graph": {"nodes": []}})
    achado = ag._identificar_cerebro()
    assert achado is not None
    assert achado.name == "index"


def test_sem_cluster_dominante_nao_ha_cerebro(tmp_path):
    """Repo de fonte normal (poucos arquivos espalhados) → sem 2ª passada."""
    (tmp_path / "a.js").write_text("const a=1;\n", encoding="utf-8")
    (tmp_path / "b.js").write_text("const b=1;\n", encoding="utf-8")
    ag = ArchaeologistAgent(tmp_path, {"_graph": {"nodes": []}})
    assert ag._identificar_cerebro() is None


def test_run_funde_dominio_do_cerebro(tmp_path, monkeypatch):
    """A 2ª passada (cérebro) injeta regras/entidades do núcleo, fundidas com a global."""
    repo, brain = _mk_repo(tmp_path, brain_files=50)

    chamadas = {"n": 0}

    def _fake_call(prompt, *a, **k):
        chamadas["n"] += 1
        # distingue as passadas pelo conteúdo do contexto: o cérebro tem 'conversation'
        if "conversation" in prompt:
            return {"success": True, "data": {
                "modules": [{"nome": "CoreChat"}],
                "regras_negocio": ["regra do nucleo - index/mod0.js:1"],
                "adrs": ["ADR do nucleo"],
                "entidades": [{"nome": "Conversation"}],
            }}
        return {"success": True, "data": {
            "modules": [{"nome": "AboutWindow"}],
            "regras_negocio": ["regra periferica - aboutWindow"],
            "adrs": ["ADR periferico"],
            "entidades": [{"nome": "FormattedMessage"}],
        }}

    monkeypatch.setattr(arch_mod, "_call_ollama", _fake_call)
    monkeypatch.setattr(arch_mod, "_call_ollama_text", lambda *a, **k: "## Dicionário de Dados\n")

    ag = ArchaeologistAgent(repo, {"_graph": {"nodes": []}, "sistema_resumo": "X"})
    out = ag.run()

    assert chamadas["n"] >= 2  # passada global + cérebro
    regras = " ".join(out["regras_negocio"])
    assert "nucleo" in regras  # domínio do cérebro entrou
    nomes_ent = {(e.get("nome") if isinstance(e, dict) else e) for e in out["entidades"]}
    assert "Conversation" in nomes_ent  # entidade do núcleo presente


def test_passes_extras_desligaveis(tmp_path, monkeypatch):
    """Gates off (brain + keyword + cluster) → 1 passada só (regressão zero)."""
    repo, brain = _mk_repo(tmp_path, brain_files=50)
    monkeypatch.setenv("ENABLE_ARCHAEOLOGIST_BRAIN_PASS", "false")
    monkeypatch.setenv("ENABLE_ARCHAEOLOGIST_KEYWORD_PASS", "false")
    monkeypatch.setenv("ENABLE_ARCHAEOLOGIST_CLUSTER_PASS", "false")
    chamadas = {"n": 0}

    def _fake_call(prompt, *a, **k):
        chamadas["n"] += 1
        return {"success": True, "data": {"modules": [], "regras_negocio": [], "adrs": [], "entidades": []}}

    monkeypatch.setattr(arch_mod, "_call_ollama", _fake_call)
    monkeypatch.setattr(arch_mod, "_call_ollama_text", lambda *a, **k: "x")
    ArchaeologistAgent(repo, {"_graph": {"nodes": []}}).run()
    assert chamadas["n"] == 1  # só a passada global (Call A); sem passadas extras


def test_identifica_arquivos_keyword_por_densidade(tmp_path):
    (tmp_path / "infra.js").write_text("const httpClient = 1; const retry = 2;\n", encoding="utf-8")
    (tmp_path / "core.js").write_text(
        "const conversation = 1; const agent = 2; const message = 3; const mcp = 4;\n", encoding="utf-8")
    ag = ArchaeologistAgent(tmp_path, {"_graph": {"nodes": []}})
    arquivos = ag._identificar_arquivos_keyword(["conversation", "agent", "message", "mcp"], top=1)
    assert len(arquivos) == 1
    assert arquivos[0].name == "core.js"  # o mais denso em domínio


def test_keyword_pass_funde_dominio_do_app(tmp_path, monkeypatch):
    """A 3ª passada (keyword) injeta o domínio da cola fina do app (mcp/tool).
    (b.2) Usa termos ESPECÍFICOS do default (mcpServer/toolUse) — que casam o
    arquivo de domínio e NÃO os módulos genéricos do cérebro."""
    repo, brain = _mk_repo(tmp_path, brain_files=50)
    (brain / "agentcore.js").write_text(
        "const mcpServer=1; const toolUse=1; const assistantMessage=1; const contentBlock=1;\n",
        encoding="utf-8")
    monkeypatch.setenv("ENABLE_ARCHAEOLOGIST_BRAIN_PASS", "false")  # isola o keyword pass

    chamadas = {"n": 0}

    def _fake(prompt, *a, **k):
        chamadas["n"] += 1
        if "mcpServer" in prompt and "toolUse" in prompt:
            return {"success": True, "data": {
                "modules": [], "regras_negocio": ["regra de agente/mcp"],
                "adrs": [], "entidades": [{"nome": "Agent"}]}}
        return {"success": True, "data": {
            "modules": [], "regras_negocio": ["regra generica"], "adrs": [], "entidades": []}}

    monkeypatch.setattr(arch_mod, "_call_ollama", _fake)
    monkeypatch.setattr(arch_mod, "_call_ollama_text", lambda *a, **k: "x")
    out = ArchaeologistAgent(repo, {"_graph": {"nodes": []}}).run()

    assert chamadas["n"] == 2  # global + keyword (brain off)
    nomes = {(e.get("nome") if isinstance(e, dict) else e) for e in out["entidades"]}
    assert "Agent" in nomes  # domínio do app (keyword pass) presente


def test_keyword_pass_ativa_em_modo_recuperado(tmp_path, monkeypatch):
    """(b.2) Em bundle minificado (modo recuperado), a passada keyword PERMANECE ativa —
    com termos ESPECÍFICOS (mcpServer/toolUse/...) não há colisão de vocabulário, então
    ela é exatamente onde recupera o domínio do app. Deve disparar a 2ª chamada."""
    from backend.unpackers.safe_extract import set_recovered_code_mode, reset_recovered_code_mode

    repo, brain = _mk_repo(tmp_path, brain_files=50)
    (brain / "agentcore.js").write_text(
        "const mcpServer=1; const toolUse=1; const contentBlock=1; const stopReason=1;\n",
        encoding="utf-8")
    monkeypatch.setenv("ENABLE_ARCHAEOLOGIST_BRAIN_PASS", "false")  # isola
    monkeypatch.setenv("ENABLE_ARCHAEOLOGIST_KEYWORD_PASS", "true")

    chamadas = {"n": 0}

    def _fake(prompt, *a, **k):
        chamadas["n"] += 1
        return {"success": True, "data": {"modules": [], "regras_negocio": [], "adrs": [], "entidades": []}}

    monkeypatch.setattr(arch_mod, "_call_ollama", _fake)
    monkeypatch.setattr(arch_mod, "_call_ollama_text", lambda *a, **k: "x")

    tok = set_recovered_code_mode(True)
    try:
        ArchaeologistAgent(repo, {"_graph": {"nodes": []}}).run()
    finally:
        reset_recovered_code_mode(tok)

    assert chamadas["n"] == 2  # global + keyword: a passada roda em modo recuperado


def test_identifica_clusters_feature_ignora_genericos(tmp_path):
    """(b.2 push) Diretórios NOMEADOS (domínio) entram; genéricos (index/assets) e
    sempre-ruído (node_modules) ficam de fora. Ranqueia por tamanho de código."""
    for nome, conteudo in [("mcp-runtime", "const toolUse=1;\n" * 6), ("coworkArtifact", "const x=1;\n")]:
        d = tmp_path / nome
        d.mkdir()
        (d / "a.js").write_text(conteudo, encoding="utf-8")
    for nome in ["index", "assets", "node_modules"]:
        d = tmp_path / nome
        d.mkdir()
        (d / "b.js").write_text("const y=1;\n", encoding="utf-8")
    ag = ArchaeologistAgent(tmp_path, {"_graph": {"nodes": []}})
    clusters = ag._identificar_clusters_feature()
    nomes = [c.name for c in clusters]
    assert "mcp-runtime" in nomes and "coworkArtifact" in nomes
    assert "index" not in nomes and "assets" not in nomes and "node_modules" not in nomes
    assert nomes[0] == "mcp-runtime"  # maior cluster de código primeiro


def test_cluster_pass_funde_dominio_dos_clusters(tmp_path, monkeypatch):
    """A passada por cluster nomeado injeta e LIDERA o domínio das features do app
    (mcp-runtime/coworkArtifact/main_window) — o que a cérebro/keyword não pegam."""
    for nome in ["mcp-runtime", "coworkArtifact", "main_window"]:
        d = tmp_path / nome
        d.mkdir()
        (d / "f.js").write_text(f"const feat_{nome.replace('-', '_')}=1;\n", encoding="utf-8")
    monkeypatch.setenv("ENABLE_ARCHAEOLOGIST_BRAIN_PASS", "false")
    monkeypatch.setenv("ENABLE_ARCHAEOLOGIST_KEYWORD_PASS", "false")

    chamadas = {"n": 0}

    def _fake(prompt, *a, **k):
        chamadas["n"] += 1
        if chamadas["n"] == 1:  # passada global
            return {"success": True, "data": {
                "modules": [], "regras_negocio": ["regra global"],
                "adrs": [], "entidades": [{"nome": "Generico"}]}}
        # passada por cluster (call 2; brain+keyword off)
        return {"success": True, "data": {
            "modules": [], "regras_negocio": ["regra do host MCP"],
            "adrs": [], "entidades": [{"nome": "MCPHost"}]}}

    monkeypatch.setattr(arch_mod, "_call_ollama", _fake)
    monkeypatch.setattr(arch_mod, "_call_ollama_text", lambda *a, **k: "x")
    out = ArchaeologistAgent(tmp_path, {"_graph": {"nodes": []}}).run()

    assert chamadas["n"] == 2  # global + cluster
    nomes = [(e.get("nome") if isinstance(e, dict) else e) for e in out["entidades"]]
    assert "MCPHost" in nomes  # domínio dos clusters presente
    assert nomes[0] == "MCPHost"  # e LIDERA o merge final


def test_clusters_ignora_arvores_vendidas(tmp_path):
    """(b.2 push) Subpastas com nome semântico SOB resources/node_modules (conectores
    de terceiros vendidos) NÃO viram cluster de feature — senão o LLM alucina regras do
    app sobre código de terceiro (ex.: office365-mcp/pdf.worker = PDF.js vendido)."""
    mcp = tmp_path / ".vite" / "build" / "mcp-runtime"
    mcp.mkdir(parents=True)
    (mcp / "a.js").write_text("const toolUse=1;\n", encoding="utf-8")
    vendido = tmp_path / "resources" / "office365-mcp" / "pdf.worker"
    vendido.mkdir(parents=True)
    (vendido / "b.js").write_text("const pdf=1;\n" * 20, encoding="utf-8")  # maior, mas vendido
    ag = ArchaeologistAgent(tmp_path, {"_graph": {"nodes": []}})
    nomes = {c.name for c in ag._identificar_clusters_feature()}
    assert "mcp-runtime" in nomes
    assert "pdf.worker" not in nomes and "office365-mcp" not in nomes


def test_cluster_pass_nao_dispara_em_repo_trivial(tmp_path, monkeypatch):
    """Menos de 3 clusters nomeados (repo simples) → sem passada por cluster (regressão zero)."""
    (tmp_path / "app.js").write_text("const a=1;\n", encoding="utf-8")
    only = tmp_path / "utils"
    only.mkdir()
    (only / "u.js").write_text("const b=1;\n", encoding="utf-8")
    monkeypatch.setenv("ENABLE_ARCHAEOLOGIST_BRAIN_PASS", "false")
    monkeypatch.setenv("ENABLE_ARCHAEOLOGIST_KEYWORD_PASS", "false")

    chamadas = {"n": 0}

    def _fake(prompt, *a, **k):
        chamadas["n"] += 1
        return {"success": True, "data": {"modules": [], "regras_negocio": [], "adrs": [], "entidades": []}}

    monkeypatch.setattr(arch_mod, "_call_ollama", _fake)
    monkeypatch.setattr(arch_mod, "_call_ollama_text", lambda *a, **k: "x")
    ArchaeologistAgent(tmp_path, {"_graph": {"nodes": []}}).run()
    assert chamadas["n"] == 1  # só a global; <3 clusters → cluster pass não dispara


def test_merge_dedup_nao_duplica(tmp_path):
    ag = ArchaeologistAgent(tmp_path, {"_graph": {"nodes": []}})
    base = {"regras_negocio": ["R1", "R2"], "entidades": [{"nome": "E1"}], "adrs": ["A1"], "modules": [{"nome": "M1"}]}
    extra = {"regras_negocio": ["R2", "R3"], "entidades": [{"nome": "E1"}, {"nome": "E2"}], "adrs": ["A1"], "modules": [{"nome": "M1"}, {"nome": "M2"}]}
    m = ag._merge_dominio(base, extra)
    assert m["regras_negocio"] == ["R1", "R2", "R3"]
    assert {e["nome"] for e in m["entidades"]} == {"E1", "E2"}
    assert m["adrs"] == ["A1"]
    assert {x["nome"] for x in m["modules"]} == {"M1", "M2"}
