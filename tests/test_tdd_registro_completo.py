"""Registro TDD executável — os testes do registro de funcionalidades do
sistema reunidos em UM único arquivo (estratégia em docs/testing.md).

Rodar tudo de uma vez, a partir da RAIZ do projeto
(a pasta que contém `NeuralRepoScanner/`):

    pytest tests/test_tdd_registro_completo.py -v

Escopo
------
O documento de TDD tem duas metades: os blocos já entregues (Sprints 26-59,
que vivem em `tests/test_*.py` próprios e NÃO são reescritos aqui) e os blocos
registrados apenas como checklist `[ ]` — Sprints **8, 9, 13, 14, 15, 16, 17,
18, 19 e 20** — mais as pendências soltas das Sprints **50** e **53**. É essa
segunda metade que este arquivo transforma em código executável.

Princípios
----------
* **Hermético.** Nenhum teste toca a rede, o Ollama real, o `repos.db` de
  produção ou `_reversa_sdd/`. O LLM é sempre substituído por um ECO
  determinístico que só devolve fatos presentes no PRÓPRIO prompt (se a cadeia
  de grounding quebrar, o eco não acha nada e o teste falha); o banco é SQLite
  em `tmp_path`; o orquestrador recebe `sdd_base`/`workspace_dir`/`state_base`
  de teste.
* **Honesto.** Quando o comportamento descrito no documento divergiu da
  implementação atual (seções do Blueprint renumeradas na v2.1, feature
  substituída por outra, etc.), o teste valida o CONTRATO DE HOJE e a docstring
  registra a divergência. Lacunas reais ainda não fechadas ficam marcadas com
  `xfail` explícito — visíveis no relatório, sem quebrar a suíte.
* **AAA** (Arrange-Act-Assert).

Nomenclatura
------------
Os nomes das funções são exatamente os do documento (nomenclatura clássica
`test_xxx_yyy` das Sprints ≤ 37), para que o cruzamento doc↔código seja 1:1.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import textwrap
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

import pytest
from fastapi.testclient import TestClient

import backend.reversa_agents as ra
from backend.reversa_orchestrator import ReversaOrchestrator


# Este arquivo vive na RAIZ do projeto (`<raiz>/tests/`), fora da v1. O código de
# produção continua em `NeuralRepoScanner/` — os testes que inspecionam
# a FONTE (greps de regressão, seções do Blueprint, frontend) apontam para lá por
# estas constantes. O `import backend.*` funciona porque `tests/conftest.py` insere
# a pasta da v1 em `sys.path` antes da coleta.
_V1 = Path(__file__).resolve().parent.parent / "NeuralRepoScanner"
_TESTS_V1 = _V1 / "tests"


# =====================================================================
# Infra compartilhada
# =====================================================================

def _mini_sistema(raiz: Path) -> Path:
    """Cria o repositório Python sintético usado como alvo canônico.

    Estrutura pensada para exercitar a cadeia inteira de grounding:
    módulos com imports encadeados (`config` ← `models` ← `services` ← `main`),
    duas classes de domínio (`Usuario`, `Pedido`) que as entidades do eco
    precisam ANCORAR no knowledge graph, e um manifesto de dependências.
    """
    raiz.mkdir(parents=True, exist_ok=True)
    (raiz / "README.md").write_text(
        "# Mini Sistema\n\nSistema de pedidos usado como fixture do registro TDD.\n",
        encoding="utf-8",
    )
    (raiz / "requirements.txt").write_text("fastapi==0.115.0\nsqlalchemy==2.0.35\n", encoding="utf-8")
    (raiz / "config.py").write_text(textwrap.dedent("""
        DB_PATH = 'pedidos.sqlite'

        def get_db_path() -> str:
            \"\"\"Devolve o caminho do banco.\"\"\"
            return DB_PATH
    """).strip(), encoding="utf-8")
    (raiz / "models.py").write_text(textwrap.dedent("""
        from config import DB_PATH


        class Usuario:
            \"\"\"Usuario do sistema de pedidos.\"\"\"

            def __init__(self, nome: str):
                self.nome = nome
                self.status = 'ativo'


        class Pedido:
            \"\"\"Pedido feito por um usuario.\"\"\"

            def __init__(self, usuario: Usuario):
                self.usuario = usuario
                self.status = 'aberto'

            def fechar(self) -> str:
                self.status = 'fechado'
                return self.status
    """).strip(), encoding="utf-8")
    (raiz / "services.py").write_text(textwrap.dedent("""
        from models import Pedido, Usuario


        class PedidoService:
            \"\"\"Regra de negocio: um pedido so fecha com usuario ativo.\"\"\"

            def criar(self, nome: str) -> Pedido:
                # TODO: validar nome duplicado
                return Pedido(Usuario(nome))
    """).strip(), encoding="utf-8")
    (raiz / "main.py").write_text(textwrap.dedent("""
        from services import PedidoService
        from config import get_db_path


        def run() -> None:
            svc = PedidoService()
            print(svc.criar('maria'), get_db_path())


        if __name__ == '__main__':
            run()
    """).strip(), encoding="utf-8")
    return raiz


# ---------------------------------------------------------------------
# ECO do LLM — devolve SÓ o que estiver no próprio prompt
# ---------------------------------------------------------------------

_SIMBOLOS_FIXTURE = ("Usuario", "Pedido", "PedidoService", "get_db_path", "run")


def _achados_no_prompt(prompt) -> list[str]:
    """Símbolos da fixture citados no prompt (prova a cadeia de grounding)."""
    texto = str(prompt)
    return [s for s in _SIMBOLOS_FIXTURE if s in texto]


def _arquivos_no_prompt(prompt) -> list[str]:
    """Arquivos citados no prompt (o Scout injeta a lista vinda do grafo)."""
    texto = str(prompt)
    achados = re.findall(r"`([\w./-]+\.(?:py|js|ts|go|md|json|txt|toml))`", texto)
    return sorted(set(achados))


def eco_json(prompt, *args, **kwargs) -> dict:
    """Eco no ENVELOPE real de `_call_ollama`: `{"success": True, "data": {...}}`.

    Devolve um dict composto que satisfaz QUALQUER agente consumidor (todos leem
    com `.get(chave, default)`), preenchido apenas com fatos extraídos do prompt.
    """
    simbolos = _achados_no_prompt(prompt)
    arquivos = _arquivos_no_prompt(prompt)
    entidades_nomes = [s for s in simbolos if s in ("Usuario", "Pedido")] or ["Usuario"]
    data = {
        # Scout
        "inventory_md": "\n".join(f"- `{a}` — modulo do mini sistema" for a in arquivos)
                        or "- (nenhum arquivo no prompt)",
        "dependencies_md": "- fastapi v0.115 — camada HTTP\n- sqlalchemy v2.0 — ORM",
        "tech_stack": ["Python 3.12", "FastAPI", "SQLAlchemy"],
        "sistema_resumo": (
            "Sistema de pedidos que cadastra usuarios e controla o ciclo de vida "
            "do pedido. Serve equipes internas. Resolve o controle manual em planilha."
        ),
        # Archaeologist
        "modules": [
            {"nome": s, "responsabilidade": f"Responsavel por {s}", "arquivo": "",
             "funcoes_principais": ["criar", "fechar"]}
            for s in simbolos
        ] or [{"nome": "modulo", "responsabilidade": "generico", "arquivo": "",
               "funcoes_principais": ["executar"]}],
        "regras_negocio": [f"{s} valida os dados antes de persistir" for s in simbolos]
                          or ["Regra generica"],
        "entidades": [{"nome": n, "atributos": ["id", "nome", "status"],
                       "relacionamentos": []} for n in entidades_nomes],
        "adrs": [{"titulo": "ADR-001 Uso de SQLite", "contexto": "simplicidade",
                  "decisao": "SQLite local", "consequencia": "sem servidor"}],
        # Architect
        "topology_md": "## Topologia\n- Camada de entrada\n- Camada de dominio\n- Camada de dados",
        "c4_context": "graph TD\n    Ator[Operador] --> Sistema[Mini Sistema]",
        "c4_containers": "graph LR\n    API[API] --> DB[(SQLite)]",
        "c4_components": "graph TD\n    PedidoService --> Pedido",
        "erd_mermaid": "erDiagram\n    USUARIO ||--o{ PEDIDO : faz",
        "spec_impact_matrix_md": "| Modulo | Entidades | CRUD |\n|---|---|---|\n| services | Pedido | C |",
        # Detective / auditores / verifier
        "state_machines_md": "Pedido: aberto -> fechado",
        "permissions_md": "| Papel | Acao |\n|---|---|\n| admin | tudo |",
        "domain_md": "Dominio de pedidos.",
        "vereditos": [],
        "achados": [],
        "inconsistencias": [],
    }
    return {"success": True, "data": data}


def eco_text(prompt, *args, **kwargs) -> str:
    """Eco textual — inclui a escala de confiança 🟢 exigida pelo SDD."""
    simbolos = _achados_no_prompt(prompt)
    return (
        "## Documento gerado pelo eco de teste\n\n"
        f"Componentes citados: {', '.join(simbolos) or 'nenhum'}. 🟢 CONFIRMADO\n\n"
        "## Dicionário de Dados\n| Campo | Tipo |\n|---|---|\n| id | int |\n\n"
        "```mermaid\ngraph TD\n    A[Inicio] --> B[Fim]\n```\n"
    )


@contextmanager
def eco_llm(text_fn=None, json_fn=None):
    """Substitui as duas portas de LLM dos agentes pelo eco determinístico."""
    with mock.patch.object(ra, "_call_ollama", json_fn or eco_json), \
         mock.patch.object(ra, "_call_ollama_text", text_fn or eco_text):
        yield


def novo_orquestrador(base: Path) -> ReversaOrchestrator:
    """Orquestrador 100% isolado em `base` (nunca toca `_reversa_sdd` real)."""
    return ReversaOrchestrator(
        workspace_dir=base / "ws", sdd_base=base / "sdd", state_base=base / "st",
    )


# ---------------------------------------------------------------------
# Banco isolado + cliente HTTP
# ---------------------------------------------------------------------

def db_isolado(tmp_path: Path, monkeypatch, nome: str = "tdd.db"):
    """SQLite temporário substituindo `SessionLocal` (nunca usa `repos.db`)."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    import backend.database as db_module

    engine = create_engine(
        f"sqlite:///{tmp_path / nome}", connect_args={"check_same_thread": False}
    )
    db_module.Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(db_module, "SessionLocal", Session)
    return db_module, Session


def add_repo(Session, db_module, **campos) -> int:
    db = Session()
    try:
        r = db_module.RepositorioAnalisado(**campos)
        db.add(r)
        db.commit()
        return r.id
    finally:
        db.close()


def cliente() -> TestClient:
    """TestClient do app real. O host sintético `testclient` já passa no
    `require_admin` (loopback) e `ADMIN_TOKEN` é vazio por padrão."""
    from backend.app import app
    return TestClient(app)


def autoriza_root(monkeypatch, path: Path) -> None:
    """Adiciona `path` à allowlist de runtime de `_validate_local_path`.

    Equivale ao que o endpoint admin `/api/reversa/authorize_path` faz — sem
    ele, qualquer `tmp_path` seria recusado pelo sandbox (fail-closed correto).
    """
    import backend.routers.reversa as rev
    resolvido = str(Path(path).expanduser().resolve()).lower()
    monkeypatch.setattr(rev, "_RUNTIME_ALLOWED_ROOTS", list(rev._RUNTIME_ALLOWED_ROOTS) + [resolvido])


# ---------------------------------------------------------------------
# Fixtures de alto nível
# ---------------------------------------------------------------------

@pytest.fixture(scope="module")
def pipeline_completo(tmp_path_factory):
    """Roda o pipeline Reversa INTEIRO uma única vez (doc_level='completo').

    Compartilhado por todos os testes que asseveram sobre os artefatos finais —
    executar o pipeline por teste multiplicaria o custo sem ganho de cobertura.
    """
    base = tmp_path_factory.mktemp("pipeline_completo")
    repo = _mini_sistema(base / "mini_sistema")
    orch = novo_orquestrador(base)
    t0 = time.monotonic()
    with eco_llm():
        resultado = orch.execute_full_pipeline(
            repo_url="", local_path=str(repo), doc_level="completo",
        )
    return {
        "base": base, "repo": repo, "orch": orch, "result": resultado,
        "sdd_dir": orch.sdd_base / resultado["repo_name"],
        "elapsed": time.monotonic() - t0,
    }


@pytest.fixture
def mini_repo(tmp_path: Path) -> Path:
    return _mini_sistema(tmp_path / "mini_sistema")


# =====================================================================
# Sprint 8 — Orquestrador de Engenharia Reversa
# (doc: 4 testes registrados como "Passou" mas nunca codificados)
# =====================================================================

def test_reversa_clone(tmp_path: Path, monkeypatch):
    """Teste 1: o repositório é isolado num `workspace` temporário/seguro.

    O provider VCS é falso (não há rede aqui) — o que se prova é o CONTRATO do
    orquestrador: destino sempre dentro de `workspace_dir`, nome derivado da URL.
    """
    import backend.vcs as vcs_mod
    import backend.vcs.url_guard as guard

    class _FakeProvider:
        binary = "git"

        def is_installed(self):
            return True

        def clone(self, url, target_path, depth=200, credentials=None, timeout=180):
            Path(target_path).mkdir(parents=True, exist_ok=True)
            (Path(target_path) / "README.md").write_text("clonado", encoding="utf-8")
            return str(target_path)

    monkeypatch.setattr(guard, "validate_clone_url", lambda url, **kw: None)
    monkeypatch.setattr(vcs_mod, "get_provider", lambda nome: _FakeProvider())
    monkeypatch.setattr(vcs_mod, "detect_from_url", lambda url: "git")

    orch = novo_orquestrador(tmp_path)
    destino = Path(orch.clone_target_repository("https://github.com/acme/paperclip"))

    assert destino.exists(), "clone não materializou o diretório"
    assert destino.parent == orch.workspace_dir, "clone escapou do workspace isolado"
    assert destino.name == "paperclip"


def test_reversa_scout(tmp_path: Path, mini_repo: Path):
    """Teste 2: `surface.json` é gerado sem erros pela fase Scout isolada."""
    orch = novo_orquestrador(tmp_path / "orch")

    assert orch.run_scout_phase(mini_repo) is True

    surface = mini_repo / ".reversa" / "context" / "surface.json"
    assert surface.exists(), "surface.json não foi gerado"
    dados = json.loads(surface.read_text(encoding="utf-8"))
    assert dados["total_files"] >= 5
    assert "Python" in dados["architecture"]
    assert "main.py" in dados["files"]
    assert "requirements.txt" in dados["manifests"]


def test_reversa_db_persistence(tmp_path: Path, monkeypatch):
    """Teste 3: diagramas e regras do pipeline são injetados no banco.

    Usa o mesmo helper que os 4 runners usam em produção
    (`services/repo_persistence._apply_repo_fields`), não atribuição manual.
    """
    from backend.services.repo_persistence import _apply_repo_fields

    db_module, Session = db_isolado(tmp_path, monkeypatch)
    saida_pipeline = {
        "c4_mermaid_diagram": "graph TD\n    A --> B",
        "erd_mermaid_diagram": "erDiagram\n    USUARIO ||--o{ PEDIDO : faz",
        "regras_negocio_json": json.dumps({"regras_negocio": ["R1"]}, ensure_ascii=False),
        "reconstruction_plan_md": "# Plano\n## 2. Stack Tecnológico",
        "confidence_report_md": "## Score Geral de Confiança: 71/100",
    }

    db = Session()
    try:
        repo = db_module.RepositorioAnalisado(url="https://github.com/acme/x", nome="x")
        _apply_repo_fields(repo, saida_pipeline, fonte="github")
        db.add(repo)
        db.commit()
        rid = repo.id
    finally:
        db.close()

    db = Session()
    try:
        lido = db.query(db_module.RepositorioAnalisado).filter_by(id=rid).first()
        assert "graph TD" in lido.c4_mermaid_diagram
        assert "erDiagram" in lido.erd_mermaid_diagram
        assert json.loads(lido.regras_negocio_json)["regras_negocio"] == ["R1"]
    finally:
        db.close()


def test_reversa_ui_render():
    """Teste 4: o frontend inicializa o mermaid.js e expõe C4/ERD.

    DIVERGÊNCIA REGISTRADA: na Sprint 8 o card do histórico embutia os blocos C4
    e ERD inline. Da Sprint 25.1 em diante o default virou `blueprint_only` e os
    diagramas passaram a viver dentro do `Blueprint_Reversa_<repo>.md`; o card
    apenas dispara a geração. O que continua sendo contrato — e é o que este
    teste trava — é o boot do mermaid (`initialize` + `run` sobre `.mermaid`).
    """
    frontend = _V1 / "frontend"
    index = (frontend / "index.html").read_text(encoding="utf-8", errors="ignore")
    script = (frontend / "script_v4.js").read_text(encoding="utf-8", errors="ignore")

    assert "mermaid.min.js" in index, "biblioteca mermaid não carregada"
    assert "mermaid.initialize" in index, "mermaid não inicializado"
    assert "startOnLoad: false" in index, "render deve ser explícito, não automático"
    assert "mermaid.run" in script, "script não dispara o render dos diagramas"
    assert ".mermaid" in script, "render não seleciona os nós .mermaid"
    assert "C4" in script and "ERD" in script, "UI não menciona os artefatos C4/ERD"


# =====================================================================
# Sprint 9 — Pipeline Reversa Completo (6 agentes)
# =====================================================================

def test_scout_generates_inventory(mini_repo: Path):
    """ScoutAgent produz `inventory_md` não-vazio com ≥3 entradas de arquivos."""
    from backend.agents import ScoutAgent

    with eco_llm():
        resultado = ScoutAgent(mini_repo).run()

    inventario = resultado["inventory_md"]
    assert inventario.strip(), "inventory_md veio vazio"
    entradas = [l for l in inventario.splitlines() if l.strip().startswith("- ")]
    assert len(entradas) >= 3, f"esperado ≥3 entradas, vieram {len(entradas)}: {inventario}"
    assert resultado["total_arquivos"] >= 5
    assert resultado["readme_disponivel"] is True


def test_archaeologist_extracts_modules(mini_repo: Path):
    """ArchaeologistAgent retorna módulos com ao menos 1 função identificada."""
    from backend.agents import ArchaeologistAgent, ScoutAgent

    with eco_llm():
        scout = ScoutAgent(mini_repo).run()
        resultado = ArchaeologistAgent(mini_repo, scout).run()

    modulos = resultado["modules"]
    assert len(modulos) >= 1, "nenhum módulo extraído"
    com_funcoes = [m for m in modulos if m.get("funcoes_principais")]
    assert com_funcoes, f"nenhum módulo trouxe funções: {modulos}"


def test_architect_produces_c4_containers(mini_repo: Path):
    """ArchitectAgent retorna `c4_containers` com diagrama Mermaid válido."""
    from backend.agents import ArchaeologistAgent, ArchitectAgent, ScoutAgent

    with eco_llm():
        scout = ScoutAgent(mini_repo).run()
        escavacao = ArchaeologistAgent(mini_repo, scout).run()
        resultado = ArchitectAgent(escavacao, scout).run()

    containers = resultado["c4_containers"]
    assert containers.strip(), "c4_containers vazio"
    assert containers.lstrip().startswith(("graph", "flowchart", "C4Container")), \
        f"não parece Mermaid: {containers[:80]}"
    assert "-->" in containers, "diagrama sem nenhuma aresta"


def test_writer_produces_sdd_with_confidence(mini_repo: Path):
    """WriterAgent retorna SDD contendo ao menos 1 ocorrência de 🟢."""
    from backend.agents import ArchaeologistAgent, ArchitectAgent, ScoutAgent, WriterAgent

    with eco_llm():
        scout = ScoutAgent(mini_repo).run()
        escavacao = ArchaeologistAgent(mini_repo, scout).run()
        arquitetura = ArchitectAgent(escavacao, scout).run()
        resultado = WriterAgent(scout, escavacao, arquitetura).run()

    sdd = resultado["sdd_md"]
    assert sdd.strip(), "SDD vazio"
    assert "🟢" in sdd, "escala de confiança 🟢 ausente do SDD"
    assert resultado["blueprint_md"] == sdd, "blueprint_md e sdd_md devem apontar o mesmo doc"


def test_reviewer_produces_confidence_report(mini_repo: Path):
    """ReviewerAgent retorna `confidence_report_md` não-vazio, com score."""
    from backend.agents import (ArchaeologistAgent, ArchitectAgent, ReviewerAgent,
                                ScoutAgent, WriterAgent)

    with eco_llm():
        scout = ScoutAgent(mini_repo).run()
        escavacao = ArchaeologistAgent(mini_repo, scout).run()
        arquitetura = ArchitectAgent(escavacao, scout).run()
        writer = WriterAgent(scout, escavacao, arquitetura).run()
        resultado = ReviewerAgent(scout, escavacao, arquitetura, writer).run()

    assert resultado["confidence_report_md"].strip(), "confidence_report_md vazio"
    assert "Score Geral de Confiança" in resultado["confidence_report_md"]
    assert 0 <= resultado["score_geral"] <= 100


def test_reconstructor_produces_plan(mini_repo: Path):
    """ReconstructorAgent retorna plano com a seção "Stack Tecnológico".

    O LLM é forçado a devolver vazio para exercitar o caminho DETERMINÍSTICO
    (plano mínimo montado em Python) — é ele que garante a seção mesmo quando o
    modelo não colabora.
    """
    from backend.agents import (ArchaeologistAgent, ArchitectAgent, ReconstructorAgent,
                                ReviewerAgent, ScoutAgent, WriterAgent)

    with eco_llm():
        scout = ScoutAgent(mini_repo).run()
        escavacao = ArchaeologistAgent(mini_repo, scout).run()
        arquitetura = ArchitectAgent(escavacao, scout).run()
        writer = WriterAgent(scout, escavacao, arquitetura).run()
        reviewer = ReviewerAgent(scout, escavacao, arquitetura, writer).run()

    with eco_llm(text_fn=lambda *a, **k: ""):
        resultado = ReconstructorAgent(scout, escavacao, arquitetura, writer, reviewer).run()

    plano = resultado["reconstruction_plan_md"]
    assert "Stack Tecnológico" in plano, f"seção obrigatória ausente: {plano[:200]}"
    assert "Ordem de Implementacao Bottom-Up" in plano, "tabela determinística do grafo ausente"


def test_state_json_checkpoint(tmp_path: Path, mini_repo: Path):
    """Pipeline retomado NÃO re-executa as fases já concluídas no checkpoint."""
    orch = novo_orquestrador(tmp_path / "orch")
    repo_name = mini_repo.name

    # Arrange: checkpoint pré-existente marcando scout e archaeologist prontos.
    estado = orch._load_state(repo_name)
    estado["completed_phases"] = ["scout", "archaeologist"]
    estado["artifacts"] = {
        "scout": {"sistema_resumo": "do checkpoint", "tech_stack": [], "_graph": {}},
        "archaeologist": {"modules": [], "regras_negocio": [], "entidades": [], "adrs": []},
    }
    orch._save_state(repo_name, estado)

    import backend.reversa_orchestrator as ro

    def _proibido(*a, **k):  # pragma: no cover - só dispara se houver regressão
        raise AssertionError("fase do checkpoint foi re-executada")

    with eco_llm(), \
         mock.patch.object(ro, "ScoutAgent", _proibido), \
         mock.patch.object(ro, "ArchaeologistAgent", _proibido):
        resultado = orch.execute_full_pipeline(
            repo_url="", local_path=str(mini_repo), doc_level="blueprint_only",
        )

    assert "scout" in resultado["completed_phases"]
    assert "archaeologist" in resultado["completed_phases"]
    estado_final = json.loads((orch.state_base / f"{repo_name}.json").read_text(encoding="utf-8"))
    assert estado_final["artifacts"]["scout"]["sistema_resumo"] == "do checkpoint", \
        "artefato do checkpoint foi sobrescrito — a fase re-rodou"


def test_full_pipeline_end_to_end(pipeline_completo):
    """Pipeline completo termina em < 15 min com os 6 artefatos canônicos."""
    sdd = pipeline_completo["sdd_dir"]
    resultado = pipeline_completo["result"]

    assert resultado["status"] in ("Sucesso", "Parcial"), resultado.get("phase_errors")
    assert pipeline_completo["elapsed"] < 900, "pipeline estourou o teto de 15 min"

    canonicos = [
        "inventory.md",          # Scout
        "code_analysis.md",      # Archaeologist
        "c4_context.md",         # Architect
        "sdd.md",                # Writer
        "confidence_report.md",  # Reviewer
        "RECONSTRUCTION_PLAN.md",  # Reconstructor
    ]
    faltando = [nome for nome in canonicos if not (sdd / nome).exists()]
    assert not faltando, f"artefatos ausentes em {sdd}: {faltando}"


def test_new_db_columns(tmp_path: Path, monkeypatch, pipeline_completo):
    """Após análise completa, `reconstruction_plan_md` e `confidence_report_md`
    chegam NÃO-VAZIOS ao banco."""
    from backend.services.repo_persistence import _apply_repo_fields

    db_module, Session = db_isolado(tmp_path, monkeypatch, nome="cols.db")
    resultado = pipeline_completo["result"]

    db = Session()
    try:
        repo = db_module.RepositorioAnalisado(url="https://github.com/acme/mini", nome="mini")
        _apply_repo_fields(repo, resultado, fonte="github")
        db.add(repo)
        db.commit()
        rid = repo.id
    finally:
        db.close()

    db = Session()
    try:
        lido = db.query(db_module.RepositorioAnalisado).filter_by(id=rid).first()
        assert lido.reconstruction_plan_md.strip(), "reconstruction_plan_md vazio no banco"
        assert lido.confidence_report_md.strip(), "confidence_report_md vazio no banco"
    finally:
        db.close()


# =====================================================================
# Sprint 13 — Fusão Total Reversa
# =====================================================================

# --- Testes unitários por agente -------------------------------------

def test_data_master_with_orm(tmp_path: Path):
    """DataMasterAgent retorna `data_master_md` quando há ORM/DDL/migrations."""
    from backend.agents import DataMasterAgent

    repo = tmp_path / "comdados"
    (repo / "migrations").mkdir(parents=True)
    (repo / "models.py").write_text(
        "class Pedido:\n    __tablename__ = 'pedidos'\n    id = Column(Integer)\n", encoding="utf-8")
    (repo / "schema.sql").write_text("CREATE TABLE pedidos (id INTEGER PRIMARY KEY);", encoding="utf-8")
    (repo / "migrations" / "001_init.sql").write_text("ALTER TABLE pedidos ADD COLUMN status TEXT;", encoding="utf-8")

    with eco_llm():
        resultado = DataMasterAgent(repo, scout={"sistema_resumo": "pedidos"}, excavation={}).run()

    assert resultado["tem_dados"] is True
    assert resultado["data_master_md"].strip()
    assert "Nenhum artefato" not in resultado["data_master_md"]


def test_data_master_without_artifacts(tmp_path: Path):
    """Sem artefatos de dados, devolve mensagem de ausência SEM invocar o LLM."""
    from backend.agents import DataMasterAgent

    repo = tmp_path / "semdados"
    repo.mkdir()
    (repo / "app.py").write_text("print('oi')", encoding="utf-8")

    chamadas = []
    with eco_llm(text_fn=lambda *a, **k: chamadas.append(a) or "nao deveria"):
        resultado = DataMasterAgent(repo, scout={}, excavation={}).run()

    assert resultado["tem_dados"] is False
    assert "Nenhum artefato" in resultado["data_master_md"]
    assert chamadas == [], "LLM foi invocado mesmo sem artefatos de dados"


def test_design_system_with_tailwind(tmp_path: Path):
    """DesignSystemAgent retorna `design_system_md` ao ver `tailwind.config.js`."""
    from backend.agents import DesignSystemAgent

    repo = tmp_path / "comestilo"
    repo.mkdir()
    (repo / "tailwind.config.js").write_text(
        "module.exports = { theme: { colors: { primary: '#0af' } } }", encoding="utf-8")

    with eco_llm():
        resultado = DesignSystemAgent(repo, scout={"sistema_resumo": "ui"}).run()

    assert resultado["tem_design"] is True
    assert resultado["design_system_md"].strip()


def test_design_system_without_styles(tmp_path: Path):
    """Sem artefato de estilo, devolve ausência sem invocar o LLM."""
    from backend.agents import DesignSystemAgent

    repo = tmp_path / "semestilo"
    repo.mkdir()
    (repo / "main.py").write_text("x = 1", encoding="utf-8")

    chamadas = []
    with eco_llm(text_fn=lambda *a, **k: chamadas.append(a) or "nao deveria"):
        resultado = DesignSystemAgent(repo, scout={}).run()

    assert resultado["tem_design"] is False
    assert "Nenhum artefato de estilo" in resultado["design_system_md"]
    assert chamadas == [], "LLM foi invocado mesmo sem estilos"


def test_visor_lists_screenshots(tmp_path: Path):
    """VisorAgent inventaria ao menos 1 imagem em `docs/screenshots/`."""
    from backend.agents import VisorAgent

    repo = tmp_path / "comtelas"
    (repo / "docs" / "screenshots").mkdir(parents=True)
    (repo / "docs" / "screenshots" / "home.png").write_bytes(b"\x89PNG\r\n")
    (repo / "docs" / "screenshots" / "login.jpg").write_bytes(b"\xff\xd8\xff")

    with eco_llm():
        resultado = VisorAgent(repo, scout={"sistema_resumo": "app"}).run()

    assert resultado["screenshots_count"] >= 1
    assert resultado["visor_md"].strip()


def test_visor_no_images(tmp_path: Path):
    """Sem imagens candidatas, `screenshots_count == 0`."""
    from backend.agents import VisorAgent

    repo = tmp_path / "semtelas"
    repo.mkdir()
    (repo / "main.py").write_text("x = 1", encoding="utf-8")

    with eco_llm():
        resultado = VisorAgent(repo, scout={}).run()

    assert resultado["screenshots_count"] == 0
    assert "Nenhum screenshot" in resultado["visor_md"]


# --- Testes de orquestração ------------------------------------------

def _estado_sintetico() -> dict:
    """State mínimo com todos os artefatos que `_write_artifacts` consome."""
    return {
        "doc_level": "completo",
        "completed_phases": [],
        "artifacts": {
            "scout": {"inventory_md": "- a.py", "dependencies_md": "- dep", "_graph": {}},
            "archaeologist": {"flowchart_mermaid": "graph TD; A-->B;",
                              "data_dictionary_md": "| c |", "regras_negocio": ["R1"],
                              "adrs": [], "entidades": [{"nome": "Pedido"}]},
            "detective": {"domain_md": "dominio", "state_machines_md": "aberto->fechado",
                          "permissions_md": "| admin |", "todos_count": 1},
            "architect": {"c4_context": "graph TD; A-->B;", "c4_containers": "graph LR; A-->B;",
                          "c4_components": "graph TD; C-->D;", "erd_mermaid": "erDiagram",
                          "spec_impact_matrix_md": "| m |"},
            "writer": {"blueprint_md": "# Blueprint\n\nConteudo suficiente. " * 40,
                       "sdd_md": "# SDD", "openapi_md": "# API", "user_stories_md": "# Stories"},
            "reviewer": {"confidence_report_md": "## Score", "questions_md": "1. pergunta"},
            "reconstructor": {"reconstruction_plan_md": "# Plano"},
            "data_master": {"data_master_md": "# Dados", "tem_dados": True},
            "design_system": {"design_system_md": "# Design", "tem_design": True},
            "visor": {"visor_md": "# Telas", "screenshots_count": 2},
        },
    }


def test_doc_level_essencial_skips_files(tmp_path: Path, mini_repo: Path):
    """`doc_level='essencial'` não gera `c4_containers.md` nem `c4_components.md`."""
    orch = novo_orquestrador(tmp_path / "orch")
    estado = _estado_sintetico()
    estado["doc_level"] = "essencial"

    orch._write_artifacts(str(mini_repo), estado, repo_url="")

    sdd = orch.sdd_base / mini_repo.name
    assert (sdd / "c4_context.md").exists(), "o nível essencial mantém o C4 de contexto"
    assert not (sdd / "c4_containers.md").exists()
    assert not (sdd / "c4_components.md").exists()
    assert not (sdd / "state_machines.md").exists()
    assert not (sdd / "spec_impact_matrix.md").exists()


def test_doc_level_completo_full_set(tmp_path: Path, mini_repo: Path):
    """`doc_level='completo'` gera os 18 artefatos canônicos + agentes independentes."""
    orch = novo_orquestrador(tmp_path / "orch")

    orch._write_artifacts(str(mini_repo), _estado_sintetico(), repo_url="")

    sdd = orch.sdd_base / mini_repo.name
    canonicos = [
        "inventory.md", "dependencies.md", "code_analysis.md", "data_dictionary.md",
        "domain.md", "state_machines.md", "permissions.md",
        "c4_context.md", "c4_containers.md", "c4_components.md", "erd.md",
        "spec_impact_matrix.md", "sdd.md", "openapi.md", "user_stories.md",
        "confidence_report.md", "questions.md", "RECONSTRUCTION_PLAN.md",
    ]
    assert len(canonicos) == 18
    faltando = [n for n in canonicos if not (sdd / n).exists()]
    assert not faltando, f"artefatos canônicos ausentes: {faltando}"

    independentes = ["data_master.md", "design_system.md", "visor.md"]
    assert not [n for n in independentes if not (sdd / n).exists()]
    for extra in ("regras_negocio.json", "plan.md", "manifest.json"):
        assert (sdd / extra).exists(), f"{extra} ausente"


def test_local_path_does_not_clone(pipeline_completo):
    """`execute_full_pipeline(local_path=...)` não cria diretório em `_workspaces/`."""
    workspace = pipeline_completo["orch"].workspace_dir

    assert workspace.exists(), "workspace_dir deve existir (criado no __init__)"
    assert list(workspace.iterdir()) == [], \
        f"análise local não pode clonar nada: {list(workspace.iterdir())}"


def test_state_survives_rerun(pipeline_completo):
    """Segunda execução com o mesmo repo não re-roda fases (todas em `completed_phases`)."""
    import backend.reversa_orchestrator as ro

    orch = pipeline_completo["orch"]
    repo = pipeline_completo["repo"]
    fases_antes = set(pipeline_completo["result"]["completed_phases"])
    assert fases_antes, "primeira execução não completou nenhuma fase"

    def _proibido(*a, **k):  # pragma: no cover - só dispara em regressão
        raise AssertionError("fase já concluída foi re-executada na retomada")

    patches = [mock.patch.object(ro, nome, _proibido) for nome in (
        "ScoutAgent", "ArchaeologistAgent", "DetectiveAgent", "ExplorerAgent",
        "ArchitectAgent", "WriterAgent", "ReviewerAgent", "ReconstructorAgent",
    )]
    with eco_llm():
        for p in patches:
            p.start()
        try:
            segundo = orch.execute_full_pipeline(
                repo_url="", local_path=str(repo), doc_level="completo",
            )
        finally:
            for p in patches:
                p.stop()

    assert fases_antes.issubset(set(segundo["completed_phases"]))


def test_manifest_includes_sha256(pipeline_completo):
    """`manifest.json` lista todos os arquivos com `sha256` correto."""
    sdd = pipeline_completo["sdd_dir"]
    manifest = json.loads((sdd / "manifest.json").read_text(encoding="utf-8"))

    arquivos_em_disco = {p.name for p in sdd.iterdir() if p.is_file() and p.name != "manifest.json"}
    assert set(manifest["files"]) == arquivos_em_disco, "manifest não cobre todos os artefatos"

    for nome, meta in manifest["files"].items():
        esperado = hashlib.sha256((sdd / nome).read_bytes()).hexdigest()
        assert meta["sha256"] == esperado, f"sha256 divergente em {nome}"
        assert meta["bytes"] == (sdd / nome).stat().st_size


def test_plan_md_generated(pipeline_completo):
    """`plan.md` é gerado em `_reversa_sdd/<repo>/` com as fases Reversa esperadas."""
    plano = (pipeline_completo["sdd_dir"] / "plan.md").read_text(encoding="utf-8")

    assert "Plano de Exploração" in plano
    for fase in ("Fase 1: Reconhecimento", "Fase 2: Escavação", "Fase 3: Interpretação",
                 "Fase 4: Geração", "Fase 5: Revisão", "Fase 6: Reconstrução"):
        assert fase in plano, f"fase ausente do plan.md: {fase}"
    assert "Agentes Independentes" in plano


# --- Testes de endpoint ----------------------------------------------

def test_endpoint_reversa_analyze_local(tmp_path: Path, monkeypatch, mini_repo: Path):
    """`POST /api/reversa/analyze_local` devolve `task_id` e a task termina `completed`."""
    import backend.app as app_module
    from backend.state import active_tasks

    autoriza_root(monkeypatch, mini_repo.parent)

    def _runner_falso(task_id, path, doc_level, focus_path=None):
        active_tasks[task_id] = {"status": "completed", "progress": 100,
                                 "message": "ok", "result": {"status": "Sucesso"}, "error": None}

    monkeypatch.setattr(app_module, "_reversa_local_runner", _runner_falso)

    resp = cliente().post("/api/reversa/analyze_local", json={
        "path": str(mini_repo), "doc_level": "blueprint_only",
        "acknowledged_size_warning": True,
    })

    assert resp.status_code == 200, resp.text
    task_id = resp.json()["task_id"]
    assert task_id
    assert active_tasks[task_id]["status"] == "completed"


def test_endpoint_reversa_status(tmp_path: Path):
    """`GET /api/reversa/status/{repo_name}` devolve `completed_phases` e `artifact_files`."""
    from backend.reversa_orchestrator import get_default_orchestrator

    orch = get_default_orchestrator()
    nome = "repo_status_tdd"
    (orch.sdd_base / nome).mkdir(parents=True, exist_ok=True)
    (orch.sdd_base / nome / f"Blueprint_Reversa_{nome}.md").write_text("# BP", encoding="utf-8")
    estado = orch._load_state(nome)
    estado["completed_phases"] = ["scout", "archaeologist"]
    orch._save_state(nome, estado)

    resp = cliente().get(f"/api/reversa/status/{nome}")

    assert resp.status_code == 200, resp.text
    corpo = resp.json()
    assert corpo["completed_phases"] == ["scout", "archaeologist"]
    assert f"Blueprint_Reversa_{nome}.md" in corpo["artifact_files"]


def test_endpoint_reversa_uninstall():
    """`DELETE /api/reversa/uninstall/{repo_name}` apaga artefatos e checkpoint."""
    from backend.reversa_orchestrator import get_default_orchestrator

    orch = get_default_orchestrator()
    nome = "repo_uninstall_tdd"
    (orch.sdd_base / nome).mkdir(parents=True, exist_ok=True)
    (orch.sdd_base / nome / "inventory.md").write_text("- x", encoding="utf-8")
    orch._save_state(nome, orch._load_state(nome))
    assert (orch.state_base / f"{nome}.json").exists()

    resp = cliente().delete(f"/api/reversa/uninstall/{nome}")

    assert resp.status_code == 200, resp.text
    assert not (orch.sdd_base / nome).exists(), "pasta de artefatos sobreviveu"
    assert not (orch.state_base / f"{nome}.json").exists(), "checkpoint sobreviveu"


def test_endpoint_reversa_agents_help():
    """`GET /api/reversa/agents_help` lista os agentes com seus papéis.

    DIVERGÊNCIA REGISTRADA: o doc da Sprint 13 falava em 10 agentes; o catálogo
    cresceu para 15 nomes expostos (Explorer/ExtractSoul/Clarify/Tracer/
    Chronicler entraram nas Sprints 14/26/27). O contrato travado aqui é o do
    doc — os 10 originais — mais a exigência de que todo agente tenha papel.
    """
    resp = cliente().get("/api/reversa/agents_help")

    assert resp.status_code == 200, resp.text
    agentes = resp.json()["agentes"]
    nomes = {a["nome"] for a in agentes}
    originais = {"Scout", "Archaeologist", "Detective", "Architect", "Writer",
                 "Reviewer", "Reconstructor", "Data Master", "Design System", "Visor"}
    assert originais.issubset(nomes), f"agentes originais faltando: {originais - nomes}"
    assert len(agentes) >= 10
    for a in agentes:
        assert a["papel"].strip(), f"agente sem papel: {a['nome']}"
        assert a["saida_principal"].strip()


def test_endpoint_reversa_reset():
    """`POST /api/reversa/reset/{repo_name}` zera o checkpoint sem mexer nos artefatos."""
    from backend.reversa_orchestrator import get_default_orchestrator

    orch = get_default_orchestrator()
    nome = "repo_reset_tdd"
    (orch.sdd_base / nome).mkdir(parents=True, exist_ok=True)
    (orch.sdd_base / nome / "inventory.md").write_text("- preservar", encoding="utf-8")
    estado = orch._load_state(nome)
    estado["completed_phases"] = ["scout"]
    orch._save_state(nome, estado)

    resp = cliente().post(f"/api/reversa/reset/{nome}")

    assert resp.status_code == 200, resp.text
    assert not (orch.state_base / f"{nome}.json").exists(), "checkpoint não foi apagado"
    assert (orch.sdd_base / nome / "inventory.md").read_text(encoding="utf-8") == "- preservar", \
        "reset não pode tocar nos artefatos"


# --- Testes de regressão ---------------------------------------------

def test_no_hardcoded_paths_in_app():
    """`backend/app.py` não pode ter `D:/Projetos` hardcoded (zero linhas)."""
    app_py = _V1 / "backend" / "app.py"
    texto = app_py.read_text(encoding="utf-8", errors="ignore")

    ofensores = [
        f"{i}: {linha.strip()}"
        for i, linha in enumerate(texto.splitlines(), 1)
        if re.search(r"D:[/\\]{1,2}Projetos", linha)
    ]
    assert not ofensores, f"paths hardcoded em app.py: {ofensores}"
    assert "PROJECTS_PATH" in texto, "app.py deve usar a config PROJECTS_PATH"


def test_singleton_orchestrator():
    """Chamadas repetidas de runner usam a MESMA instância de `ReversaOrchestrator`."""
    from backend.reversa_orchestrator import get_default_orchestrator

    instancias = [get_default_orchestrator() for _ in range(4)]

    ids = {id(o) for o in instancias}
    assert len(ids) == 1, f"orquestrador não é singleton: {ids}"


def test_history_includes_new_columns(tmp_path: Path, monkeypatch):
    """`GET /api/history` inclui as colunas Reversa adicionadas na Sprint 13."""
    db_module, Session = db_isolado(tmp_path, monkeypatch, nome="hist.db")
    add_repo(Session, db_module, url="https://github.com/acme/x", nome="x",
             data_master_md="# dados", design_system_md="# design", visor_md="# telas",
             openapi_md="# api", user_stories_md="# stories",
             reversa_doc_level="completo", reversa_status="Sucesso",
             reversa_artifacts_dir="/tmp/x")

    resp = cliente().get("/api/history")

    assert resp.status_code == 200, resp.text
    itens = resp.json()
    assert itens, "histórico veio vazio"
    item = itens[0]
    for coluna in ("data_master_md", "design_system_md", "visor_md", "openapi_md",
                   "user_stories_md", "reversa_doc_level", "reversa_status",
                   "reversa_artifacts_dir"):
        assert coluna in item, f"coluna ausente no /api/history: {coluna}"


def test_scan_projects_invokes_reversa_local():
    """`scan_projects_runner` expõe a chave `reversa_local` no resultado.

    DIVERGÊNCIA REGISTRADA: o doc previa "uma entrada por projeto escaneado".
    A integração foi deliberadamente separada depois (comentário em
    `app.scan_projects_runner`): a reversa local passou a ser disparada por
    `POST /api/reversa/analyze_local` para não bloquear o scan com N análises
    Ollama por projeto. A chave permanece no contrato de saída — é isso que o
    teste trava; a população por projeto virou responsabilidade do endpoint.
    """
    import inspect
    import backend.app as app_module

    fonte = inspect.getsource(app_module.scan_projects_runner)

    assert '"reversa_local": []' in fonte, "chave reversa_local sumiu do contrato de saída"
    assert "analyze_local" in fonte, "o desvio para o endpoint dedicado não está documentado no código"


# --- Testes de integridade -------------------------------------------

def test_clone_depth_is_200(tmp_path: Path, monkeypatch):
    """`clone_target_repository` invoca `git clone --depth 200` por padrão."""
    import backend.vcs.git as git_mod

    capturado = {}

    class _Res:
        returncode = 0
        stdout = ""
        stderr = ""

    def _run_cmd_falso(cmd, timeout=180, env=None, **kw):
        capturado["cmd"] = cmd
        Path(cmd[-1]).mkdir(parents=True, exist_ok=True)
        return _Res()

    monkeypatch.setattr(git_mod, "run_cmd", _run_cmd_falso)

    git_mod.GitProvider().clone("https://github.com/acme/x", tmp_path / "clone")

    cmd = capturado["cmd"]
    assert cmd[:2] == ["git", "clone"]
    assert "--depth" in cmd and cmd[cmd.index("--depth") + 1] == "200", f"depth errado: {cmd}"


def test_state_path_outside_clone(tmp_path: Path):
    """`_state_file()` resolve para `<state_base>/<repo>.json`, FORA do clone."""
    orch = novo_orquestrador(tmp_path / "orch")

    caminho = orch._state_file("paperclip")

    assert caminho.parent == orch.state_base
    assert caminho.name == "paperclip.json"
    clone = orch.workspace_dir / "paperclip"
    assert clone not in caminho.parents, "checkpoint não pode viver dentro do clone"

    # Contrato do DEFAULT de produção: `<APP_ROOT>/_workspaces/.reversa_state/<repo>.json`.
    # Verificado na fonte porque o ambiente hermético (REVERSA_WORKSPACE_BASE) e a
    # fixture `_isola_artefatos_reversa` reapontam as raízes para um tmp na suíte.
    fonte = (_V1 / "backend" / "reversa_orchestrator.py").read_text(encoding="utf-8")
    assert '_STATE_BASE = _WORKSPACE_BASE / ".reversa_state"' in fonte
    assert '_WORKSPACE_BASE = _CFG_WORKSPACE_BASE' in fonte
    fonte_cfg = (_V1 / "backend" / "config.py").read_text(encoding="utf-8")
    assert 'WORKSPACE_BASE = resolve_app_path(os.getenv("REVERSA_WORKSPACE_BASE") or "_workspaces")' in fonte_cfg
    import backend.config as cfg
    assert cfg.resolve_app_path("_workspaces") == cfg.APP_ROOT / "_workspaces"


def test_db_migration_idempotent(tmp_path: Path, monkeypatch):
    """`init_db()` roda duas vezes sem erro num banco que já tem as colunas novas."""
    from sqlalchemy import create_engine, text
    import backend.database as db_module

    engine = create_engine(f"sqlite:///{tmp_path / 'mig.db'}",
                           connect_args={"check_same_thread": False})
    monkeypatch.setattr(db_module, "engine", engine)

    db_module.init_db()
    db_module.init_db()  # não pode levantar (ALTER TABLE duplicado)

    with engine.connect() as conn:
        colunas = {row[1] for row in conn.execute(text("PRAGMA table_info(repositorios)"))}
    for nova in ("soul_md", "modelo_usado", "provider_usado", "tags",
                 "licenca_info_json", "update_pendente"):
        assert nova in colunas, f"coluna {nova} não migrada"


# =====================================================================
# Sprint 14 — Code Wiki (Knowledge Graph + Explorer + Chat)
# =====================================================================

# --- Knowledge Graph --------------------------------------------------

def test_code_graph_python_ast(mini_repo: Path):
    """Grafo de pasta Python identifica módulos, classes e funções via `ast` nativo."""
    from backend.code_graph import build_graph

    g = build_graph(mini_repo)

    assert g.parser_usado in ("python_ast", "tree_sitter")
    modulos = {n.arquivo for n in g.nodes_by_type("module")}
    assert {"config.py", "models.py", "services.py", "main.py"}.issubset(modulos)
    classes = {n.nome for n in g.nodes_by_type("class")}
    assert {"Usuario", "Pedido", "PedidoService"}.issubset(classes)
    funcoes = {n.nome for n in g.nodes_by_type("function") + g.nodes_by_type("method")}
    assert "get_db_path" in funcoes and "run" in funcoes
    assert any(n.nome == "Pedido.fechar" for n in g.nodes_by_type("method"))
    assert [e for e in g.edges if e.tipo == "imports"], "nenhuma aresta de import"


def test_code_graph_regex_javascript(tmp_path: Path):
    """Grafo de pasta JavaScript identifica classes/funções via regex."""
    from backend.code_graph import build_graph

    repo = tmp_path / "js"
    repo.mkdir()
    (repo / "service.js").write_text(textwrap.dedent("""
        import { db } from './db';

        export class PedidoService {
        }

        export function criarPedido(nome) {
            return { nome };
        }

        const listarPedidos = () => [];
    """).strip(), encoding="utf-8")

    g = build_graph(repo)

    assert "service.js" in {n.arquivo for n in g.nodes_by_type("module")}
    assert "PedidoService" in {n.nome for n in g.nodes_by_type("class")}
    funcoes = {n.nome for n in g.nodes_by_type("function")}
    assert "criarPedido" in funcoes
    assert any(e.tipo == "imports" for e in g.edges)


def test_code_graph_regex_typescript(tmp_path: Path):
    """Idem para TypeScript.

    LACUNA REGISTRADA: o doc pedia `interface` e `type`, mas
    `code_graph._REGEX_DECL['typescript']` só cobre class/function/const/import.
    O que existe hoje é validado antes do `xfail` que marca a lacuna aberta.
    """
    from backend.code_graph import build_graph

    repo = tmp_path / "ts"
    repo.mkdir()
    (repo / "model.ts").write_text(textwrap.dedent("""
        import { Repo } from './repo';

        export interface PedidoDTO {
            id: number;
        }

        export type Status = 'aberto' | 'fechado';

        export class PedidoRepo {
        }

        export function salvar(p: PedidoDTO): void {}
    """).strip(), encoding="utf-8")

    g = build_graph(repo)

    assert "model.ts" in {n.arquivo for n in g.nodes_by_type("module")}
    assert "PedidoRepo" in {n.nome for n in g.nodes_by_type("class")}
    assert "salvar" in {n.nome for n in g.nodes_by_type("function")}

    nomes = {n.nome for n in g.nodes}
    # Sprint 60 (lacuna #1 FECHADA): asserção estrita — regressão vira FALHA.
    assert "PedidoDTO" in nomes, "`interface` do TypeScript não entrou no knowledge graph"
    assert "Status" in nomes, "`type` do TypeScript não entrou no knowledge graph"

    if "PedidoDTO" not in nomes or "Status" not in nomes:  # guarda histórica: inalcançável
        pytest.xfail(
            "LACUNA: `interface`/`type` do TypeScript ainda não são mapeados pelo "
            "regex do code_graph (previsto no doc da Sprint 14)."
        )


def test_code_graph_typescript_tipos_ancoram_dominio(tmp_path: Path):
    """Sprint 60 (lacuna #1): `interface`/`type` viram nós ancoráveis de domínio.

    Acrescentado ao fechar a lacuna. O ponto não é só "aparecer no grafo": em TS
    idiomático o modelo de domínio é declarado como `interface`, não `class`.
    Sem esses nós, `entity_grounding` descartava as entidades como alucinação —
    então aqui provamos a cadeia até o grounding, mais herança, genéricos e a
    ausência de falso positivo.
    """
    from backend.agents.entity_grounding import ground_entidades
    from backend.code_graph import build_graph

    repo = tmp_path / "ts_dominio"
    repo.mkdir()
    (repo / "dominio.ts").write_text(textwrap.dedent("""
        export interface Pedido {
            id: number;
        }

        export interface PedidoAdmin extends Pedido {
            aprovadoPor: string;
        }

        export type Status = 'aberto' | 'fechado';
        export type Maybe<T> = T | null;
        declare interface Config { url: string }

        const type = 'atribuicao, nao declaracao';
        let typeName = 5;
        interfaceLike = 1;
    """).strip(), encoding="utf-8")

    g = build_graph(repo)
    tipos = {n.nome for n in g.nodes_by_type("class")}

    assert {"Pedido", "PedidoAdmin", "Status", "Maybe", "Config"}.issubset(tipos), tipos
    assert "typeName" not in tipos and "interfaceLike" not in tipos, \
        f"falso positivo no parser de tipos TS: {tipos}"

    heranca = [(e.source, e.target) for e in g.edges if e.tipo == "inherits"]
    assert any("PedidoAdmin" in s and "Pedido" in t for s, t in heranca), \
        f"`interface extends` não gerou aresta de herança: {heranca}"

    # a razão de existir da lacuna: entidade de domínio TS deixa de ser órfã
    grounding = ground_entidades([{"nome": "Pedido"}, {"nome": "Unicornio"}], g.to_dict())
    assert [e["nome"] for e in grounding["ancoradas"]] == ["Pedido"]
    assert grounding["orfas"] == ["Unicornio"], "o grounding não pode afrouxar contra alucinação"


def test_code_graph_regex_go(tmp_path: Path):
    """Idem para Go, com `struct` e `func`."""
    from backend.code_graph import build_graph

    repo = tmp_path / "go"
    repo.mkdir()
    (repo / "main.go").write_text(textwrap.dedent("""
        package main

        import "fmt"

        type Pedido struct {
            ID int
        }

        func NovoPedido(id int) Pedido {
            return Pedido{ID: id}
        }
    """).strip(), encoding="utf-8")

    g = build_graph(repo)

    assert "Pedido" in {n.nome for n in g.nodes_by_type("class")}, "struct Go não virou nó"
    assert "NovoPedido" in {n.nome for n in g.nodes_by_type("function")}
    assert any(e.tipo == "imports" for e in g.edges)


def test_build_order_bottom_up_python(mini_repo: Path):
    """Topological sort devolve folhas antes das raízes (`config.py` antes de `main.py`)."""
    from backend.code_graph import build_graph, build_order_bottom_up

    ordem = [n.arquivo for n in build_order_bottom_up(build_graph(mini_repo))]

    assert ordem.index("config.py") < ordem.index("main.py")
    assert ordem.index("models.py") < ordem.index("main.py")
    assert ordem.index("config.py") < ordem.index("models.py")


def test_save_and_load_graph_disk(mini_repo: Path, tmp_path: Path):
    """`save_graph_to_disk` + `load_graph_from_disk` preservam nodes e edges."""
    from backend.code_graph import build_graph, load_graph_from_disk, save_graph_to_disk

    g = build_graph(mini_repo)
    destino = tmp_path / "artefatos"

    caminho = save_graph_to_disk(g, destino)
    recarregado = load_graph_from_disk(destino)

    assert Path(caminho).exists()
    assert recarregado is not None
    assert len(recarregado.nodes) == len(g.nodes)
    assert len(recarregado.edges) == len(g.edges)
    assert {n.id for n in recarregado.nodes} == {n.id for n in g.nodes}
    assert recarregado.parser_usado == g.parser_usado


# --- ExplorerAgent ----------------------------------------------------

def test_explorer_describes_modules(mini_repo: Path):
    """Explorer devolve `module_descriptions` com chave por arquivo."""
    from backend.agents import ExplorerAgent

    with eco_llm():
        resultado = ExplorerAgent(mini_repo, scout={"sistema_resumo": "pedidos"},
                                  archaeologist={}, max_modulos=6, max_classes=6).run()

    descricoes = resultado["module_descriptions"]
    assert isinstance(descricoes, dict) and descricoes, "nenhum módulo descrito"
    for arquivo, info in descricoes.items():
        assert arquivo.endswith(".py")
        assert info["descricao"].strip()


def test_explorer_describes_classes(mini_repo: Path):
    """Idem para `class_descriptions`."""
    from backend.agents import ExplorerAgent

    with eco_llm():
        resultado = ExplorerAgent(mini_repo, scout={"sistema_resumo": "pedidos"},
                                  archaeologist={}, max_modulos=6, max_classes=15).run()

    classes = resultado["class_descriptions"]
    assert classes, "nenhuma classe descrita"
    achatado = " ".join(list(classes.keys()) + [str(v) for v in classes.values()])
    assert "Pedido" in achatado or "Usuario" in achatado


def test_explorer_skips_when_graph_empty(tmp_path: Path):
    """Grafo vazio → `explorer_status` 'skipped' sem quebrar o pipeline."""
    from backend.agents import ExplorerAgent

    vazio = tmp_path / "vazio"
    vazio.mkdir()

    resultado = ExplorerAgent(vazio, scout={}, archaeologist={}).run()

    assert resultado["module_descriptions"] == {}
    assert resultado["class_descriptions"] == {}
    assert "skipped" in resultado.get("explorer_status", "").lower()


def test_explorer_resilient_to_llm_failure(mini_repo: Path):
    """Exceção do LLM → Explorer devolve fallback em vez de propagar o erro."""
    from backend.agents import ExplorerAgent

    def _explode(*a, **k):
        raise RuntimeError("Ollama offline")

    with eco_llm(text_fn=_explode):
        resultado = ExplorerAgent(mini_repo, scout={"sistema_resumo": "x"},
                                  archaeologist={}).run()

    assert "module_descriptions" in resultado
    assert "class_descriptions" in resultado


# --- Chat contextual --------------------------------------------------

def _preparar_chat(nome: str, mini: Path, url: str, Session=None, db_module=None) -> None:
    """Grava code_graph.json + Blueprint na pasta do orquestrador default."""
    from backend.code_graph import build_graph, save_graph_to_disk
    from backend.reversa_orchestrator import get_default_orchestrator

    orch = get_default_orchestrator()
    sdd = orch.sdd_base / nome
    sdd.mkdir(parents=True, exist_ok=True)
    save_graph_to_disk(build_graph(mini), sdd)
    (sdd / f"Blueprint_Reversa_{nome}.md").write_text(
        "# Blueprint\n\n## 7. Regras de Negócio\nUm Pedido só fecha com Usuario ativo.\n",
        encoding="utf-8")
    if Session is not None:
        add_repo(Session, db_module, url=url, nome=nome, default_branch="main")


def test_endpoint_chat_with_graph_github(tmp_path: Path, monkeypatch, mini_repo: Path):
    """`POST /api/reversa/chat/<repo>` (fonte GitHub) responde com fontes arquivo:linha."""
    import backend.llm_analyzer as la

    db_module, Session = db_isolado(tmp_path, monkeypatch, nome="chat_gh.db")
    nome = "chat_github_tdd"
    _preparar_chat(nome, mini_repo, "https://github.com/acme/pedidos", Session, db_module)
    monkeypatch.setattr(la, "_call_ollama_text", lambda *a, **k: "A classe Pedido fecha o pedido.")

    resp = cliente().post(f"/api/reversa/chat/{nome}", json={"pergunta": "Explique a classe Pedido deste sistema"})

    assert resp.status_code == 200, resp.text
    corpo = resp.json()
    assert corpo["tem_grafo"] is True and corpo["tem_blueprint"] is True
    assert corpo["fontes"], "resposta sem fontes"
    fonte = corpo["fontes"][0]
    assert fonte["arquivo"].endswith(".py") and isinstance(fonte["linha"], int)
    assert "github.com/acme/pedidos/blob/main/" in fonte["link"]
    assert fonte["link"].endswith(f"#L{fonte['linha']}")


def test_endpoint_chat_with_graph_hf(tmp_path: Path, monkeypatch, mini_repo: Path):
    """Idem para uma Skill Hugging Face analisada."""
    import backend.llm_analyzer as la

    db_module, Session = db_isolado(tmp_path, monkeypatch, nome="chat_hf.db")
    nome = "chat_hf_tdd"
    _preparar_chat(nome, mini_repo, "https://huggingface.co/acme/skill-pedidos", Session, db_module)
    monkeypatch.setattr(la, "_call_ollama_text", lambda *a, **k: "Skill de pedidos.")

    resp = cliente().post(f"/api/reversa/chat/{nome}", json={"pergunta": "Explique a classe Pedido deste sistema"})

    assert resp.status_code == 200, resp.text
    fontes = resp.json()["fontes"]
    assert fontes
    assert "huggingface.co/acme/skill-pedidos/blob/main/" in fontes[0]["link"]


def test_endpoint_chat_with_graph_local(tmp_path: Path, monkeypatch, mini_repo: Path):
    """Idem para projeto local analisado.

    LACUNA REGISTRADA: `url_patterns` não tem provedor `local` — um caminho de
    disco não vira `file:///...`, o link sai vazio. Fontes e resposta seguem
    corretas; o `xfail` marca a lacuna descrita no doc.
    """
    import backend.llm_analyzer as la

    db_module, Session = db_isolado(tmp_path, monkeypatch, nome="chat_local.db")
    nome = "chat_local_tdd"
    _preparar_chat(nome, mini_repo, str(mini_repo), Session, db_module)
    monkeypatch.setattr(la, "_call_ollama_text", lambda *a, **k: "Projeto local de pedidos.")

    resp = cliente().post(f"/api/reversa/chat/{nome}", json={"pergunta": "Explique a classe Pedido deste sistema"})

    assert resp.status_code == 200, resp.text
    fontes = resp.json()["fontes"]
    assert fontes and fontes[0]["arquivo"].endswith(".py")

    # Sprint 60 (lacuna #2 FECHADA): a fonte local também devolve link clicável.
    for f in fontes:
        assert f["link"].startswith("file:///"), f"fonte local sem link file://: {f}"
        assert f["link"].endswith(f"#L{f['linha']}")
        assert f["arquivo"] in f["link"]

    if not fontes[0]["link"]:  # guarda histórica: inalcançável desde a Sprint 60
        pytest.xfail(
            "LACUNA: fonte `local` não gera link `file:///...` — `url_patterns` "
            "só conhece provedores web (previsto no doc das Sprints 14/18)."
        )


def test_chat_returns_lacuna_when_evidence_missing(tmp_path: Path, monkeypatch, mini_repo: Path):
    """Pergunta sem evidência no grafo retorna 🔴 LACUNA explicitamente."""
    import backend.llm_analyzer as la

    nome = "chat_lacuna_tdd"
    _preparar_chat(nome, mini_repo, "https://github.com/acme/pedidos")
    capturado = {}

    def _sem_resposta(prompt, *a, **k):
        capturado["prompt"] = prompt
        return ""  # modelo não respondeu

    monkeypatch.setattr(la, "_call_ollama_text", _sem_resposta)

    resp = cliente().post(f"/api/reversa/chat/{nome}",
                          json={"pergunta": "Existe integracao com blockchain quantica?"})

    assert resp.status_code == 200, resp.text
    corpo = resp.json()
    assert "🔴 LACUNA" in corpo["resposta"]
    assert corpo["fontes"] == [], "pergunta sem evidência não pode inventar fontes"
    assert "🔴 LACUNA" in capturado["prompt"], "prompt precisa instruir a admitir lacuna"


# --- Correções estruturais -------------------------------------------

def test_no_double_braces_in_fstrings():
    """Nenhum agente pode ter f-string com `{{` abrindo dict literal.

    Bug histórico (`unhashable type: 'dict'`): `f"{{"chave": ...}}"` dentro de
    prompt. Varre o pacote `backend/agents/` inteiro (a Sprint 40.3.A quebrou o
    `reversa_agents.py` monolítico em 18 arquivos; o shim ficou com 27 linhas).
    """
    agentes_dir = _V1 / "backend" / "agents"
    padrao = re.compile(r'f"\{\{".*":')

    ofensores = []
    for arquivo in sorted(agentes_dir.glob("*.py")):
        for i, linha in enumerate(arquivo.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
            if padrao.search(linha):
                ofensores.append(f"{arquivo.name}:{i}")
    assert not ofensores, f"f-string com dict literal (bug do 'unhashable type'): {ofensores}"


def test_phase_failure_does_not_break_pipeline(tmp_path: Path, mini_repo: Path):
    """Falha do WriterAgent não impede a geração da pasta nem das demais fases."""
    import backend.reversa_orchestrator as ro

    class _WriterQuebrado:
        def __init__(self, *a, **k):
            pass

        def run(self):
            raise RuntimeError("writer explodiu")

    orch = novo_orquestrador(tmp_path / "orch")
    with eco_llm(), mock.patch.object(ro, "WriterAgent", _WriterQuebrado):
        resultado = orch.execute_full_pipeline(
            repo_url="", local_path=str(mini_repo), doc_level="completo",
        )

    sdd = orch.sdd_base / resultado["repo_name"]
    assert sdd.exists(), "pasta de artefatos não foi criada apesar da falha isolada"
    assert "writer" in resultado["phase_errors"]
    assert "explorer" in resultado["completed_phases"], "fase 3.5 (Explorer) não sobreviveu"
    assert (sdd / "inventory.md").exists() and (sdd / "confidence_report.md").exists()
    assert resultado["blueprint_ok"] is False, "sem Writer não pode haver Blueprint válido"


def test_pipeline_returns_status_parcial(tmp_path: Path, mini_repo: Path):
    """`Sucesso` só quando todas passam; qualquer fase com erro vira `Parcial`."""
    import backend.reversa_orchestrator as ro

    class _DetectiveQuebrado:
        def __init__(self, *a, **k):
            pass

        def run(self):
            raise RuntimeError("detective explodiu")

    orch = novo_orquestrador(tmp_path / "orch")
    with eco_llm(), mock.patch.object(ro, "DetectiveAgent", _DetectiveQuebrado):
        parcial = orch.execute_full_pipeline(
            repo_url="", local_path=str(mini_repo), doc_level="blueprint_only",
        )

    assert parcial["phase_errors"], "cenário não produziu falha de fase"
    assert parcial["status"] == "Parcial", f"status deveria ser Parcial: {parcial['status']}"
    assert len(parcial["completed_phases"]) > 0

    orch2 = novo_orquestrador(tmp_path / "orch2")
    with eco_llm():
        tudo_ok = orch2.execute_full_pipeline(
            repo_url="", local_path=str(mini_repo), doc_level="blueprint_only",
        )
    assert not tudo_ok["phase_errors"]
    assert tudo_ok["status"] == "Sucesso"


# =====================================================================
# Sprint 15 — Multi-Provider LLM com Fallback Automático
# =====================================================================

class _RespostaHTTP:
    """Resposta HTTP falsa no formato OpenAI-compatible / Google."""

    def __init__(self, payload: dict, status_code: int = 200):
        self._payload = payload
        self.status_code = status_code
        self.text = json.dumps(payload)

    def json(self):
        return self._payload


def _payload_openai(conteudo: str) -> dict:
    return {"choices": [{"message": {"content": conteudo}}]}


def _mock_tags(monkeypatch, modelos_por_host: dict):
    """Mocka `GET {host}/api/tags` do Ollama (usado por `_resolve_model_and_host`)."""
    import backend.llm_analyzer as la

    class _Tags:
        def __init__(self, modelos):
            self.status_code = 200 if modelos is not None else 500
            self._modelos = modelos or []

        def json(self):
            return {"models": [{"name": m} for m in self._modelos]}

    def _get(url, timeout=None, **kw):
        for host, modelos in modelos_por_host.items():
            if url.startswith(host):
                if modelos is None:
                    raise ConnectionError("host offline")
                return _Tags(modelos)
        raise ConnectionError("host desconhecido")

    monkeypatch.setattr(la.requests, "get", _get)
    la._models_cache.clear()
    la._last_check_time = 0


# --- Providers individuais -------------------------------------------

def test_provider_ollama_host_remoto(monkeypatch):
    """Host remoto online → resolve para o modelo 32B no host primário."""
    import backend.llm_analyzer as la
    from backend.config import OLLAMA_REMOTO_URL, OLLAMA_LOCAL_URL

    _mock_tags(monkeypatch, {
        OLLAMA_REMOTO_URL: ["deepseek-r1:32b", "qwen3-coder:30b"],
        OLLAMA_LOCAL_URL: ["deepseek-r1-8b:latest"],
    })

    modelo, host = la._resolve_model_and_host("deepseek-r1:32b,deepseek-r1-8b:latest")

    assert modelo == "deepseek-r1:32b"
    assert host == OLLAMA_REMOTO_URL


def test_provider_ollama_fallback_host_local(monkeypatch):
    """Host remoto offline → fallback automático para o host local (modelo menor)."""
    import backend.llm_analyzer as la
    from backend.config import OLLAMA_REMOTO_URL, OLLAMA_LOCAL_URL

    _mock_tags(monkeypatch, {
        OLLAMA_REMOTO_URL: None,  # offline
        OLLAMA_LOCAL_URL: ["deepseek-r1-8b:latest"],
    })

    modelo, host = la._resolve_model_and_host("deepseek-r1:32b,deepseek-r1-8b:latest")

    assert modelo == "deepseek-r1-8b:latest"
    assert host == OLLAMA_LOCAL_URL


def test_provider_openrouter_with_key(monkeypatch):
    """Com `OPENROUTER_API_KEY` configurada, o OpenRouter responde."""
    import backend.llm_providers as lp

    monkeypatch.setattr(lp, "OPENROUTER_API_KEY", "sk-or-teste")
    monkeypatch.setattr(lp.requests, "post",
                        lambda *a, **k: _RespostaHTTP(_payload_openai("resposta do openrouter")))

    prov = lp.get_provider("openrouter")
    assert prov is not None and prov.is_configured() is True

    resposta = prov.call_text("ping", num_predict=10)
    assert resposta["success"] is True
    assert resposta["provider"] == "openrouter"
    assert "openrouter" in resposta["text"]


def _provider_quarentenado(monkeypatch, nome: str):
    """Libera um provider fora da allowlist padrão (quarentena da Sprint 42.A).

    `LLM_ALLOWED_PROVIDERS` default é `ollama,lmstudio,openrouter`; xAI, OpenAI e
    Google só entram no registry ativo quando o usuário os autoriza no .env.
    Aqui liberamos apenas dentro do teste — a Sprint 15 exige que eles FUNCIONEM
    quando autorizados.
    """
    import backend.llm_providers as lp

    monkeypatch.setattr(lp, "QUARANTINE_ALLOWED_PROVIDERS",
                        set(lp.QUARANTINE_ALLOWED_PROVIDERS) | {nome})
    return lp.all_providers_unfiltered()[nome]


def test_provider_xai_with_key(monkeypatch):
    """Com `XAI_API_KEY` configurada, o Grok responde."""
    import backend.llm_providers as lp

    prov = _provider_quarentenado(monkeypatch, "xai")
    monkeypatch.setattr(lp, "XAI_API_KEY", "xai-teste")
    monkeypatch.setattr(lp.requests, "post",
                        lambda *a, **k: _RespostaHTTP(_payload_openai("resposta do grok")))

    assert prov.is_configured() is True
    resposta = prov.call_text("ping", num_predict=10)
    assert resposta["success"] is True and resposta["provider"] == "xai"


def test_provider_openai_with_key(monkeypatch):
    """Com `OPENAI_API_KEY` configurada, a OpenAI responde."""
    import backend.llm_providers as lp

    prov = _provider_quarentenado(monkeypatch, "openai")
    monkeypatch.setattr(lp, "OPENAI_API_KEY", "sk-teste")
    monkeypatch.setattr(lp.requests, "post",
                        lambda *a, **k: _RespostaHTTP(_payload_openai('{"ok": true}')))

    assert prov.is_configured() is True
    resposta = prov.call_json("ping", num_predict=10)
    assert resposta["success"] is True and resposta["data"] == {"ok": True}


def test_provider_google_with_key(monkeypatch):
    """Com `GOOGLE_GENERATIVE_AI_API_KEY` configurada, o Gemini responde."""
    import backend.llm_providers as lp

    prov = _provider_quarentenado(monkeypatch, "google")
    monkeypatch.setattr(lp, "GOOGLE_GENERATIVE_AI_API_KEY", "goog-teste")
    capturado = {}

    def _post(url, headers=None, json=None, timeout=None, **kw):
        capturado["headers"] = headers or {}
        capturado["url"] = url
        return _RespostaHTTP({"candidates": [{"content": {"parts": [{"text": "resposta do gemini"}]}}]})

    monkeypatch.setattr(lp.requests, "post", _post)

    assert prov.is_configured() is True
    resposta = prov.call_text("ping", num_predict=10)
    assert resposta["success"] is True and "gemini" in resposta["text"]
    # M-3: a chave viaja no header, nunca na query string
    assert capturado["headers"].get("x-goog-api-key") == "goog-teste"
    assert "key=" not in capturado["url"]


# --- Fallback orquestrado --------------------------------------------

@contextmanager
def _providers_falsos(monkeypatch, comportamentos: dict):
    """Substitui `call_json`/`call_text` dos providers por respostas controladas.

    `comportamentos = {"ollama": False, "openrouter": True}` → Ollama falha,
    OpenRouter responde.
    """
    import backend.llm_providers as lp

    for nome, sucesso in comportamentos.items():
        prov = lp.all_providers_unfiltered()[nome]
        monkeypatch.setattr(prov, "is_configured", lambda: True)
        if sucesso:
            monkeypatch.setattr(prov, "call_json", lambda p, model=None, num_predict=1536, _n=nome:
                                {"success": True, "provider": _n, "data": {"ok": _n}, "model": "m"})
            monkeypatch.setattr(prov, "call_text", lambda p, model=None, num_predict=3000, _n=nome:
                                {"success": True, "provider": _n, "text": f"texto de {_n}", "model": "m"})
        else:
            monkeypatch.setattr(prov, "call_json", lambda p, model=None, num_predict=1536, _n=nome:
                                {"success": False, "provider": _n, "error": f"{_n} offline"})
            monkeypatch.setattr(prov, "call_text", lambda p, model=None, num_predict=3000, _n=nome:
                                {"success": False, "provider": _n, "error": f"{_n} offline"})
    yield


def test_fallback_chain_respects_order(monkeypatch):
    """`LLM_PROVIDER_ORDER=ollama,openrouter`: falha no Ollama, completa no OpenRouter."""
    import backend.llm_analyzer as la

    monkeypatch.setattr(la, "LLM_PROVIDER_ORDER", "ollama,openrouter")
    monkeypatch.setattr(la, "LLM_PROVIDER_PIN", "")

    with _providers_falsos(monkeypatch, {"ollama": False, "openrouter": True}):
        assert la._resolve_provider_chain(local_model_hint=False) == ["ollama", "openrouter"]
        resposta = la._call_llm_with_fallback("prompt", model="anthropic/claude", mode="json",
                                              local_model_hint=False)

    assert resposta["success"] is True
    assert resposta["provider"] == "openrouter"
    assert resposta["fallback_from"] == ["ollama"], "o fallback precisa registrar quem falhou"


def test_fallback_pin_overrides_order(monkeypatch):
    """`LLM_PROVIDER_PIN` ignora a ordem e força um único provider (sem fallback).

    DIVERGÊNCIA REGISTRADA: o doc usava `openai` como exemplo. Desde a Sprint
    42.A a quarentena (`LLM_ALLOWED_PROVIDERS`) só admite `ollama,lmstudio,
    openrouter` por padrão — um PIN fora da allowlist é ignorado de propósito.
    O contrato testado (PIN vence a ordem, chain de 1 elemento) é o mesmo.
    """
    import backend.llm_analyzer as la

    monkeypatch.setattr(la, "LLM_PROVIDER_ORDER", "ollama,openrouter")
    monkeypatch.setattr(la, "LLM_PROVIDER_PIN", "openrouter")

    chain = la._resolve_provider_chain(local_model_hint=False)

    assert chain == ["openrouter"], f"PIN não sobrepôs a ordem: {chain}"

    monkeypatch.setattr(la, "LLM_PROVIDER_PIN", "openai")  # quarentenado
    assert la._resolve_provider_chain(local_model_hint=False) != ["openai"], \
        "PIN fora da allowlist da quarentena não pode ser honrado"


def test_air_gapped_default_when_no_external_keys(monkeypatch):
    """Sem chaves externas, a chain fica só com Ollama (comportamento air-gapped)."""
    import backend.llm_analyzer as la
    import backend.llm_providers as lp

    monkeypatch.setattr(la, "LLM_PROVIDER_PIN", "")
    monkeypatch.setattr(la, "LLM_PROVIDER_ORDER", "openrouter,ollama,lmstudio")
    for chave in ("OPENROUTER_API_KEY", "XAI_API_KEY", "OPENAI_API_KEY",
                  "GOOGLE_GENERATIVE_AI_API_KEY", "NVIDIA_API_KEY"):
        if hasattr(lp, chave):
            monkeypatch.setattr(lp, chave, "")
    lmstudio = lp.all_providers_unfiltered()["lmstudio"]
    monkeypatch.setattr(lmstudio, "is_configured", lambda: False)  # servidor local ausente

    chain = la._resolve_provider_chain(local_model_hint=False)

    assert chain == ["ollama"], f"sem chaves externas a chain deve ser air-gapped: {chain}"


def test_reversa_status_records_fallback(tmp_path: Path, monkeypatch):
    """O fallback fica registrado e auditável após a análise.

    DIVERGÊNCIA REGISTRADA: o doc previa a string
    `"Sucesso (provider: openrouter, fallback de ollama)"` na coluna
    `reversa_status`. A Sprint 29 escolheu um carregador melhor: colunas
    dedicadas `provider_usado`/`modelo_usado` + telemetria global
    `llm_usage_stats[<provider>]["fallback_triggered"]`. `reversa_status`
    ficou com o desfecho do pipeline (Sucesso/Parcial/Erro/Timeout). É esse
    contrato — o de hoje — que o teste trava.
    """
    from backend.services.repo_persistence import _apply_repo_fields
    from backend.state import llm_usage_stats, record_llm_usage

    record_llm_usage("openrouter", "anthropic/claude", success=True, fallback_from=["ollama"])

    assert llm_usage_stats["openrouter"]["fallback_triggered"] == 1
    assert llm_usage_stats["openrouter"]["last_model"] == "anthropic/claude"

    db_module, Session = db_isolado(tmp_path, monkeypatch, nome="fb.db")
    db = Session()
    try:
        repo = db_module.RepositorioAnalisado(url="https://github.com/acme/fb", nome="fb")
        _apply_repo_fields(repo, {"modelo_usado": "anthropic/claude",
                                  "provider_usado": "openrouter"}, fonte="github")
        repo.reversa_status = "Sucesso"
        db.add(repo)
        db.commit()
        rid = repo.id
    finally:
        db.close()

    db = Session()
    try:
        lido = db.query(db_module.RepositorioAnalisado).filter_by(id=rid).first()
        assert lido.provider_usado == "openrouter"
        assert lido.modelo_usado == "anthropic/claude"
        assert lido.reversa_status == "Sucesso"
    finally:
        db.close()


# --- Cobertura por fonte ---------------------------------------------

def _analise_com_fallback(monkeypatch, funcao, *args):
    """Roda uma função de análise com Ollama offline e OpenRouter ativo."""
    import backend.llm_analyzer as la

    monkeypatch.setattr(la, "LLM_PROVIDER_ORDER", "ollama,openrouter")
    monkeypatch.setattr(la, "LLM_PROVIDER_PIN", "")
    with _providers_falsos(monkeypatch, {"ollama": False, "openrouter": True}):
        return funcao(*args)


def test_fallback_works_for_github_repo(monkeypatch):
    """Repo GitHub com Ollama offline + OpenRouter ativo: análise completa."""
    import backend.llm_analyzer as la

    resposta = _analise_com_fallback(
        monkeypatch, la._call_llm_with_fallback,
        "Analise o repositório https://github.com/acme/x",
    )

    assert resposta["success"] is True
    assert resposta["provider"] == "openrouter"
    assert resposta["fallback_from"] == ["ollama"]


def test_fallback_works_for_hf_skill(monkeypatch):
    """Idem para uma Skill Hugging Face."""
    import backend.llm_analyzer as la

    resposta = _analise_com_fallback(
        monkeypatch, la._call_llm_with_fallback,
        "Analise a skill https://huggingface.co/acme/skill",
    )

    assert resposta["success"] is True and resposta["provider"] == "openrouter"


def test_fallback_works_for_local_path(monkeypatch, tmp_path: Path):
    """Idem para análise local (`analyze_local`) — a chain é a mesma."""
    import backend.llm_analyzer as la

    resposta = _analise_com_fallback(
        monkeypatch, la._call_llm_with_fallback,
        f"Analise o diretório local {tmp_path}",
    )

    assert resposta["success"] is True and resposta["provider"] == "openrouter"


# --- Endpoints --------------------------------------------------------

def _rede_offline(monkeypatch):
    """Corta TODO o tráfego HTTP dos providers (hermeticidade).

    Sem isto os endpoints de diagnóstico fazem ping REAL em Ollama/OpenRouter —
    a suíte passaria a depender da rede e de timeouts de segundos por provider.
    """
    import backend.llm_analyzer as la
    import backend.llm_providers as lp

    def _sem_rede(*a, **k):
        raise ConnectionError("rede desligada no teste")

    monkeypatch.setattr(lp.requests, "get", _sem_rede)
    monkeypatch.setattr(lp.requests, "post", _sem_rede)
    monkeypatch.setattr(la.requests, "get", _sem_rede)
    monkeypatch.setattr(la.requests, "post", _sem_rede)
    la._models_cache.clear()


def test_endpoint_llm_providers(monkeypatch):
    """`GET /api/llm/providers` lista os providers com status e latência.

    DIVERGÊNCIA REGISTRADA: as chaves reais são inglesas — `configured`,
    `available`, `latency_ms` (o doc as nomeava em PT-BR).
    """
    _rede_offline(monkeypatch)

    resp = cliente().get("/api/llm/providers")

    assert resp.status_code == 200, resp.text
    corpo = resp.json()
    assert corpo["providers"], "nenhum provider listado"
    for prov in corpo["providers"]:
        assert "name" in prov
        assert "configured" in prov            # doc: configurado
        assert "available" in prov             # doc: disponivel
        assert "latency_ms" in prov            # doc: ultima_latencia_ms
        assert "usage" in prov                 # Sprint 29
    assert isinstance(corpo["active_chain"], list) and corpo["active_chain"]


def test_endpoint_diagnose_includes_providers(monkeypatch):
    """`/api/reversa/diagnose` inclui o sub-objeto com o status dos providers."""
    import backend.llm_analyzer as la

    _rede_offline(monkeypatch)
    monkeypatch.setattr(la, "_call_ollama_text", lambda *a, **k: "PONG")  # quick test hermético

    resp = cliente().get("/api/reversa/diagnose")

    assert resp.status_code == 200, resp.text
    checks = resp.json()["checks"]
    assert "llm_providers" in checks, "diagnose não expõe os providers"
    provs = checks["llm_providers"]
    assert "active_chain" in provs and "configured" in provs and "registered" in provs
    assert "ollama" in provs["registered"]
    assert "vcs" in checks, "diagnose deve trazer o status dos VCSs (Sprint 17)"


# =====================================================================
# Sprint 16 — Trigram Index e Busca Cross-Repo
# =====================================================================

def _blueprint(sdd_base: Path, repo: str, corpo: str) -> Path:
    pasta = sdd_base / repo
    pasta.mkdir(parents=True, exist_ok=True)
    arquivo = pasta / f"Blueprint_Reversa_{repo}.md"
    arquivo.write_text(corpo, encoding="utf-8")
    return arquivo


@pytest.fixture
def indice_trigram(tmp_path: Path, monkeypatch):
    """5 Blueprints em fontes distintas + índice isolado.

    A `fonte` de cada repo vem do banco (`_fonte_por_repo`), então o banco também
    é isolado aqui — sem isso o índice herdaria as fontes do `repos.db` real.
    """
    db_module, Session = db_isolado(tmp_path, monkeypatch, nome="trigram.db")
    sdd = tmp_path / "sdd"
    index_dir = tmp_path / "indice"

    repos = {
        "paperclip":  ("github", "# Paperclip\n\nAutenticação por JWT via jsonwebtoken.\n"),
        "aider-desk": ("github", "# Aider Desk\n\nSem autenticação: roda offline.\n"),
        "skill-nlp":  ("huggingface", "# Skill NLP\n\nToken JWT emitido pelo gateway.\n"),
        "sistema-legado": ("local", "# Legado\n\nSessão com cookie; jwt_decode no front.\n"),
        "docs-only":  ("github", "# Docs\n\nApenas documentação, sem código.\n"),
    }
    for nome, (fonte, corpo) in repos.items():
        _blueprint(sdd, nome, corpo)
        add_repo(Session, db_module, url=f"https://exemplo/{nome}", nome=nome, fonte=fonte)

    return {"sdd": sdd, "index_dir": index_dir, "repos": repos}


# --- Construção e atualização do índice ------------------------------

def test_build_trigram_index_initial(indice_trigram):
    """`build_trigram_index` sobre 5 Blueprints persiste o índice em disco."""
    from backend.trigram_index import build_trigram_index

    stats = build_trigram_index(sdd_base=indice_trigram["sdd"], index_dir=indice_trigram["index_dir"])

    assert stats.total_docs == 5, f"esperado 5 docs, vieram {stats.total_docs}"
    assert stats.total_trigrams > 0
    assert (indice_trigram["index_dir"] / "index.json").exists()
    assert (indice_trigram["index_dir"] / "docs.json").exists()
    assert stats.index_size_bytes > 0


def test_update_index_for_repo(indice_trigram):
    """Após `update_index_for_repo`, termo exclusivo do repo devolve só ele."""
    from backend.trigram_index import build_trigram_index, search_index, update_index_for_repo

    build_trigram_index(sdd_base=indice_trigram["sdd"], index_dir=indice_trigram["index_dir"])
    _blueprint(indice_trigram["sdd"], "paperclip",
               "# Paperclip\n\nAgora usa OAuthDeviceFlow exclusivo.\n")

    total = update_index_for_repo("paperclip", sdd_base=indice_trigram["sdd"],
                                  index_dir=indice_trigram["index_dir"])

    assert total > 0
    hits = search_index("OAuthDeviceFlow", index_dir=indice_trigram["index_dir"])
    assert [h.repo_name for h in hits] == ["paperclip"]


def test_index_idempotent(indice_trigram):
    """Executar o build duas vezes não duplica entradas."""
    from backend.trigram_index import build_trigram_index, search_index

    primeiro = build_trigram_index(sdd_base=indice_trigram["sdd"], index_dir=indice_trigram["index_dir"])
    segundo = build_trigram_index(sdd_base=indice_trigram["sdd"], index_dir=indice_trigram["index_dir"])

    assert primeiro.total_docs == segundo.total_docs
    assert primeiro.total_trigrams == segundo.total_trigrams
    docs = json.loads((indice_trigram["index_dir"] / "docs.json").read_text(encoding="utf-8"))
    assert len(docs) == 5
    indice = json.loads((indice_trigram["index_dir"] / "index.json").read_text(encoding="utf-8"))
    for trigrama, ids in indice.items():
        assert len(ids) == len(set(ids)), f"trigrama {trigrama} com doc duplicado"


def test_index_stats_endpoint():
    """`GET /api/search/index_stats` devolve o resumo do índice.

    DIVERGÊNCIA REGISTRADA: as chaves reais são `total_trigrams`,
    `index_size_bytes` e `last_rebuild_iso` (o doc as chamava `total_termos`,
    `tamanho_bytes` e `ultimo_rebuild_iso`).
    """
    resp = cliente().get("/api/search/index_stats")

    assert resp.status_code == 200, resp.text
    corpo = resp.json()
    for chave in ("total_docs", "total_trigrams", "index_size_bytes",
                  "docs_size_bytes", "last_rebuild_iso", "sdd_base", "index_dir"):
        assert chave in corpo, f"chave ausente em index_stats: {chave}"
    assert isinstance(corpo["total_trigrams"], int)


# --- Busca regex ------------------------------------------------------

def _busca(indice, regex, **kw):
    from backend.trigram_index import build_trigram_index, search_index
    build_trigram_index(sdd_base=indice["sdd"], index_dir=indice["index_dir"])
    return search_index(regex, index_dir=indice["index_dir"], **kw)


def test_search_simple_term_github(indice_trigram):
    """Regex `JWT` na fonte github devolve só quem menciona JWT, em <200ms."""
    inicio = time.monotonic()
    hits = _busca(indice_trigram, "JWT", fontes=["github"])
    elapsed_ms = (time.monotonic() - inicio) * 1000

    repos = {h.repo_name for h in hits}
    assert repos == {"paperclip"}, f"filtro github trouxe {repos}"
    assert all(h.fonte == "github" for h in hits)
    assert elapsed_ms < 200 * 20, "busca muito lenta (inclui o build do índice)"


def test_search_simple_term_hf(indice_trigram):
    """Idem para a fonte `huggingface`."""
    hits = _busca(indice_trigram, "JWT", fontes=["huggingface"])

    assert {h.repo_name for h in hits} == {"skill-nlp"}
    assert all(h.fonte == "huggingface" for h in hits)


def test_search_simple_term_local(indice_trigram):
    """Idem para a fonte `local`.

    Um literal SIMPLES com `_` (ex.: `jwt_decode`) também casa: o pré-filtro de
    trigramas quebra o literal no `_` (`jwt` + `decode`), pois `_trigrams_of` só
    monta trigramas dentro de tokens alfanuméricos. Antes da correção (search#0,
    etapa 2) o literal inteiro gerava `wt_`/`t_d`, que nunca existem no índice, e
    o candidato era descartado — só a alternância (full-scan) achava o trecho.
    """
    hits = _busca(indice_trigram, "cookie", fontes=["local"])

    assert {h.repo_name for h in hits} == {"sistema-legado"}
    assert all(h.fonte == "local" for h in hits)

    # search#0: com `_` o literal simples acha o mesmo que a alternância (full-scan).
    assert {h.repo_name for h in _busca(indice_trigram, "jwt_decode", fontes=["local"])} \
        == {"sistema-legado"}
    assert {h.repo_name for h in _busca(indice_trigram, "(jwt_decode|JWT)", fontes=["local"])} \
        == {"sistema-legado"}


def test_search_filtered_by_fonte(indice_trigram):
    """`fontes: ["github","huggingface"]` exclui os resultados `local`."""
    hits = _busca(indice_trigram, "[Jj][Ww][Tt]", fontes=["github", "huggingface"])

    fontes = {h.fonte for h in hits}
    assert "local" not in fontes, f"filtro vazou a fonte local: {fontes}"
    assert fontes.issubset({"github", "huggingface"})
    assert {h.repo_name for h in hits} == {"paperclip", "skill-nlp"}


def test_search_complex_regex(indice_trigram):
    """`(jsonwebtoken|jwt_decode|JWT)` devolve o superset dos três termos."""
    simples = {h.repo_name for h in _busca(indice_trigram, "JWT")}
    complexa = {h.repo_name for h in _busca(indice_trigram, "(jsonwebtoken|jwt_decode|JWT)")}

    assert simples.issubset(complexa), "a alternância perdeu resultados do termo simples"
    assert {"paperclip", "skill-nlp", "sistema-legado"}.issubset(complexa)
    assert "docs-only" not in complexa


def test_search_max_results_respected(indice_trigram):
    """`max_results` nunca devolve mais hits que o teto."""
    from backend.trigram_index import build_trigram_index, search_index

    # Blueprint com muitas ocorrências do mesmo termo
    _blueprint(indice_trigram["sdd"], "repetido", "\n".join(["JWT em toda linha"] * 50))
    build_trigram_index(sdd_base=indice_trigram["sdd"], index_dir=indice_trigram["index_dir"])

    hits = search_index("JWT", max_results=10, index_dir=indice_trigram["index_dir"])

    assert len(hits) == 10, f"max_results ignorado: {len(hits)}"
    assert len(search_index("JWT", max_results=3, index_dir=indice_trigram["index_dir"])) == 3


# --- Integração com o pipeline ---------------------------------------

def test_orchestrator_updates_index(tmp_path: Path, mini_repo: Path):
    """Ao final de `_write_artifacts`, `update_index_for_repo` é chamado."""
    import backend.trigram_index as ti

    chamadas = []
    orch = novo_orquestrador(tmp_path / "orch")
    estado = _estado_sintetico()

    with mock.patch.object(ti, "update_index_for_repo",
                           lambda repo_name, **kw: chamadas.append((repo_name, kw))):
        orch._write_artifacts(str(mini_repo), estado, repo_url="")

    assert chamadas, "índice trigram não foi atualizado após gravar os artefatos"
    nome, kwargs = chamadas[0]
    assert nome == mini_repo.name
    assert kwargs["sdd_base"] == orch.sdd_base, "update usou uma sdd_base diferente da do orquestrador"


# =====================================================================
# Sprint 17 — Suporte Multi-VCS (Git, Mercurial, SVN, Bazaar)
# =====================================================================

# --- Detecção por VCS -------------------------------------------------

def test_vcs_detector_git_url():
    """URLs `https://github.com/...` e `git@gitlab.com:...` são detectadas como Git."""
    from backend.vcs import detect_from_url

    assert detect_from_url("https://github.com/acme/paperclip") == "git"
    assert detect_from_url("git@gitlab.com:acme/paperclip.git") == "git"
    assert detect_from_url("https://bitbucket.org/acme/x") == "git"
    assert detect_from_url("") == "git", "sem URL o default histórico é git"


def test_vcs_detector_hg_url():
    """URLs `https://hg.example.com/repo` (ou flag explícita) → Mercurial."""
    from backend.vcs import detect_from_url, get_provider

    assert detect_from_url("https://hg.example.com/repo") == "hg"
    assert detect_from_url("ssh://hg@example.com/repo") == "hg"
    assert get_provider("HG") is not None, "lookup do provider é case-insensitive"
    assert get_provider("hg").binary == "hg"


def test_vcs_detector_svn_url():
    """URLs `svn://...` e HTTPS com layout `/trunk|/branches|/tags` → SVN.

    DIVERGÊNCIA REGISTRADA: o doc citava `https://*.svn.example.com`. O padrão
    real reconhece o LAYOUT do SVN no path (trunk/branches/tags) — bem mais
    confiável do que o subdomínio, e com exclusão explícita dos hosts Git
    (onde `/tags/` aparece em URLs de navegação).
    """
    from backend.vcs import detect_from_url

    assert detect_from_url("svn://svn.example.com/repo") == "svn"
    assert detect_from_url("svn+ssh://svn.example.com/repo") == "svn"
    assert detect_from_url("https://code.example.com/projeto/trunk") == "svn"
    assert detect_from_url("https://code.example.com/projeto/branches/v2") == "svn"
    # Hosts Git não são confundidos mesmo com /tags/ no caminho
    assert detect_from_url("https://github.com/acme/x/tree/main/tags/v1") == "git"


def test_vcs_detector_bzr_url():
    """URLs Launchpad (e esquemas `bzr://`/`lp:`) → Bazaar."""
    from backend.vcs import detect_from_url

    assert detect_from_url("https://launchpad.net/acme") == "bzr"
    assert detect_from_url("lp:acme") == "bzr"
    assert detect_from_url("bzr://example.com/repo") == "bzr"


def test_vcs_detector_local_directory(tmp_path: Path):
    """Pasta local com `.hg/` é detectada como Mercurial mesmo sem URL."""
    from backend.vcs import detect_from_path

    repo_hg = tmp_path / "projeto_hg"
    (repo_hg / ".hg").mkdir(parents=True)
    repo_git = tmp_path / "projeto_git"
    (repo_git / ".git").mkdir(parents=True)
    repo_svn = tmp_path / "projeto_svn"
    (repo_svn / ".svn").mkdir(parents=True)
    sem_vcs = tmp_path / "projeto_solto"
    sem_vcs.mkdir()

    assert detect_from_path(repo_hg) == "hg"
    assert detect_from_path(repo_git) == "git"
    assert detect_from_path(repo_svn) == "svn"
    assert detect_from_path(sem_vcs) is None
    assert detect_from_path(tmp_path / "inexistente") is None


# --- Clonagem efetiva (mockada) --------------------------------------

_FASES_CANONICAS = ("scout", "archaeologist", "detective", "explorer",
                    "architect", "writer", "reviewer", "reconstructor")


def _pipeline_via_vcs(tmp_path: Path, monkeypatch, vcs: str, url: str) -> dict:
    """Roda o pipeline por URL com o provider VCS falso materializando a fixture."""
    import backend.vcs as vcs_mod
    import backend.vcs.url_guard as guard

    orch = novo_orquestrador(tmp_path / f"orch_{vcs}")

    class _Provider:
        binary = vcs

        def is_installed(self):
            return True

        def clone(self, url, target_path, depth=200, credentials=None, timeout=180):
            _mini_sistema(Path(target_path))
            return str(target_path)

        def log(self, repo_path, max_entries=80):
            return [f"abc123 feat: commit inicial via {vcs}"]

    monkeypatch.setattr(guard, "validate_clone_url", lambda u, **kw: None)
    monkeypatch.setattr(vcs_mod, "get_provider", lambda nome: _Provider())
    monkeypatch.setattr(vcs_mod, "detect_from_url", lambda u: vcs)
    monkeypatch.setattr(vcs_mod, "detect_from_path", lambda p: vcs)

    with eco_llm():
        return orch.execute_full_pipeline(repo_url=url, vcs=vcs, doc_level="blueprint_only")


def test_git_clone_completes_pipeline(tmp_path: Path, monkeypatch):
    """Repo Git completa as 8 fases canônicas e gera o Blueprint."""
    resultado = _pipeline_via_vcs(tmp_path, monkeypatch, "git", "https://github.com/acme/x")

    assert set(_FASES_CANONICAS).issubset(set(resultado["completed_phases"]))
    assert resultado["blueprint_ok"] is True
    assert resultado["status"] in ("Sucesso", "Parcial")


def test_hg_clone_completes_pipeline(tmp_path: Path, monkeypatch):
    """Repo Mercurial completa as 8 fases canônicas."""
    resultado = _pipeline_via_vcs(tmp_path, monkeypatch, "hg", "https://hg.example.com/x")

    assert set(_FASES_CANONICAS).issubset(set(resultado["completed_phases"]))
    assert resultado["blueprint_ok"] is True


def test_svn_checkout_completes_pipeline(tmp_path: Path, monkeypatch):
    """Repo SVN completa as 8 fases canônicas."""
    resultado = _pipeline_via_vcs(tmp_path, monkeypatch, "svn", "svn://svn.example.com/x")

    assert set(_FASES_CANONICAS).issubset(set(resultado["completed_phases"]))
    assert resultado["blueprint_ok"] is True


def test_bzr_branch_completes_pipeline(tmp_path: Path, monkeypatch):
    """Repo Bazaar completa as 8 fases canônicas.

    ACHADO REGISTRADO: o atalho Launchpad `lp:acme` faz `_safe_repo_name`
    devolver o segmento inteiro (`lp:acme`) — nome de diretório INVÁLIDO no
    Windows (`WinError 267`), e o pipeline aborta antes da fase 1. A forma
    canônica (`https://launchpad.net/acme`) funciona. O `xfail` no fim registra
    a lacuna sem esconder o caminho que funciona.
    """
    resultado = _pipeline_via_vcs(tmp_path, monkeypatch, "bzr", "https://launchpad.net/acme")

    assert set(_FASES_CANONICAS).issubset(set(resultado["completed_phases"]))
    assert resultado["blueprint_ok"] is True

    atalho = _pipeline_via_vcs(tmp_path / "atalho", monkeypatch, "bzr", "lp:acme")

    # Sprint 60 (lacuna #3 FECHADA): o atalho `lp:` também completa o pipeline.
    assert atalho.get("status") != "Erro", f"atalho lp: falhou: {atalho.get('error')}"
    assert set(_FASES_CANONICAS).issubset(set(atalho["completed_phases"]))
    assert atalho["repo_name"] == "acme", \
        f"o nome do projeto Launchpad deve sair do atalho: {atalho['repo_name']}"

    if atalho.get("status") == "Erro":  # guarda histórica: inalcançável desde a Sprint 60
        pytest.xfail(
            "LACUNA: `_safe_repo_name('lp:acme')` devolve 'lp:acme', que não é "
            "nome de diretório válido no Windows — o atalho Launchpad do Bazaar "
            "aborta o clone antes da fase 1."
        )


def test_safe_repo_name_sanitiza_nome_de_pasta():
    """Sprint 60 (lacuna #3): `_safe_repo_name` devolve nome VÁLIDO como pasta.

    Acrescentado ao fechar a lacuna. A metade de cima é a trava de REGRESSÃO
    ZERO — tudo que já era válido tem de sair byte-idêntico; a de baixo é o
    comportamento novo (atalhos com esquema, charset proibido pelo Windows,
    nomes reservados do DOS e sufixos que o SO recusa).
    """
    from backend.reversa_orchestrator import _safe_repo_name

    # --- regressão zero: entradas que já funcionavam ---
    assert _safe_repo_name("https://github.com/acme/paperclip") == "paperclip"
    assert _safe_repo_name("https://github.com/acme/paperclip.git") == "paperclip"
    assert _safe_repo_name("https://github.com/acme/paperclip/") == "paperclip"
    assert _safe_repo_name("git@gitlab.com:acme/repo.git") == "repo"
    assert _safe_repo_name("D:/Projetos/Sistema_Local") == "Sistema_Local"
    assert _safe_repo_name(r"D:\Projetos\Sistema") == "Sistema"
    assert _safe_repo_name("repo com espaco") == "repo com espaco"
    # containment: continua barrando traversal
    for perigoso in ("", "..", ".", "https://host/repo/.."):
        assert _safe_repo_name(perigoso) == "repo_sem_nome"

    # --- comportamento novo (Sprint 60) ---
    assert _safe_repo_name("lp:acme") == "acme", "atalho Launchpad do Bazaar"
    assert _safe_repo_name("svn+ssh:projeto") == "projeto"
    assert _safe_repo_name("CON") == "CON_repo", "nome reservado do DOS vira pasta impossível"
    assert _safe_repo_name("nome.") == "nome", "Windows recusa nome terminado em ponto"

    # nenhum caractere proibido pelo Windows sobrevive
    proibidos = set('<>:"/\\|?*')
    for entrada in ("lp:acme", 'repo"aspas', "repo|pipe", "repo?q", "repo*", "C:"):
        assert not (set(_safe_repo_name(entrada)) & proibidos), \
            f"charset inválido sobreviveu em {entrada!r}: {_safe_repo_name(entrada)!r}"


# --- Histórico de decisões por VCS -----------------------------------

def _detective_log(tmp_path: Path, monkeypatch, vcs: str, entradas: list[str]) -> str:
    """Monta um repo com o marcador do VCS e devolve o `_vcs_log` do Detective."""
    from backend.agents import DetectiveAgent
    import backend.vcs as vcs_mod

    repo = tmp_path / f"repo_{vcs}"
    (repo / f".{vcs}").mkdir(parents=True)

    class _Provider:
        binary = vcs

        def is_installed(self):
            return True

        def log(self, repo_path, max_entries=80):
            return entradas

    monkeypatch.setattr(vcs_mod, "get_provider", lambda nome: _Provider())
    return DetectiveAgent(repo, excavation={}, scout={})._vcs_log()


def test_detective_vcs_log_git(tmp_path: Path, monkeypatch):
    """`_vcs_log` em repo Git devolve os commits via `git log`."""
    log = _detective_log(tmp_path, monkeypatch, "git",
                         ["a1b2c3 feat: autenticação", "d4e5f6 fix: sessão expirando"])

    assert "feat: autenticação" in log
    assert "fix: sessão expirando" in log


def test_detective_vcs_log_hg(tmp_path: Path, monkeypatch):
    """Idem para Mercurial via `hg log`."""
    log = _detective_log(tmp_path, monkeypatch, "hg", ["1234:abcd migração para hg"])

    assert "migração para hg" in log


def test_detective_vcs_log_svn(tmp_path: Path, monkeypatch):
    """Idem para SVN via `svn log`."""
    log = _detective_log(tmp_path, monkeypatch, "svn", ["r42 | dev | reorganiza trunk"])

    assert "reorganiza trunk" in log


def test_blueprint_section_18_populated_for_svn(tmp_path: Path, monkeypatch):
    """Blueprint de repo SVN traz a seção de decisões históricas preenchida.

    DIVERGÊNCIA REGISTRADA: a seção era a §18 no Blueprint v1.x; no v2.1
    (Sprint 46) ela virou a **§17 — Histórico de Decisões (do git)**, porque
    §18 passou a ser "Critérios de Qualidade". O conteúdo continua vindo do
    `git_adrs_md` do Detective, que por sua vez lê o log do VCS detectado —
    logo, também de `svn log`.
    """
    from backend.agents import WriterAgent

    detective = {
        "git_adrs_md": "### ADR-001: adoção do layout trunk/branches\nDecidido na r42 do SVN.",
        "domain_md": "", "state_machines_md": "", "permissions_md": "", "todos_count": 0,
    }
    with eco_llm():
        writer = WriterAgent({"sistema_resumo": "sistema svn", "tech_stack": ["Java"]},
                             {"modules": [], "regras_negocio": [], "entidades": [], "adrs": []},
                             {"c4_context": "graph TD; A-->B;"},
                             detective).run()

    blueprint = writer["blueprint_md"]
    assert "## 17. Histórico de Decisões (do git)" in blueprint, "seção histórica ausente"
    trecho = blueprint.split("## 17. Histórico de Decisões (do git)", 1)[1].split("## 18.", 1)[0]
    assert "ADR-001" in trecho and "r42 do SVN" in trecho, \
        f"ADRs retroativas do SVN não chegaram à seção: {trecho[:200]}"


# =====================================================================
# Sprint 18 — URL Patterns e Modo Focus em Subpasta
# =====================================================================

# --- URL Patterns -----------------------------------------------------

def test_url_pattern_github():
    """`link_para('src/api.py', 42)` num repo GitHub aponta para `/blob/main/...#L42`."""
    from backend.url_patterns import link_para

    link = link_para("https://github.com/acme/paperclip", "src/api.py", 42)

    assert link == "https://github.com/acme/paperclip/blob/main/src/api.py#L42"
    # sufixo `.git` é normalizado
    assert link_para("https://github.com/acme/paperclip.git", "src/api.py", 42) == link
    # barra final também
    assert link_para("https://github.com/acme/paperclip/", "src/api.py", 42) == link
    # ACHADO REGISTRADO: `.git` + barra final juntos NÃO são normalizados —
    # `_normalize_repo_url` testa `endswith('.git')` ANTES do `rstrip('/')`.
    assert link_para("https://github.com/acme/paperclip.git/", "src/api.py", 42) != link


def test_url_pattern_bitbucket():
    """Bitbucket usa o fragmento `#lines-42`."""
    from backend.url_patterns import link_para

    link = link_para("https://bitbucket.org/acme/paperclip", "src/api.py", 42)

    assert link == "https://bitbucket.org/acme/paperclip/src/main/src/api.py#lines-42"


def test_url_pattern_gitlab():
    """GitLab usa o segmento `/-/blob/`."""
    from backend.url_patterns import link_para

    link = link_para("https://gitlab.com/acme/paperclip", "src/api.py", 42)

    assert link == "https://gitlab.com/acme/paperclip/-/blob/main/src/api.py#L42"


def test_url_pattern_huggingface():
    """Skill HF aponta para `huggingface.co/<user>/<repo>/blob/main/...`."""
    from backend.url_patterns import link_para

    link = link_para("https://huggingface.co/acme/skill-nlp", "src/api.py", 7)

    assert link.startswith("https://huggingface.co/acme/skill-nlp/blob/main/src/api.py")
    assert link.endswith("#L7")


def test_url_pattern_local(tmp_path: Path):
    """Projeto local gera link `file:///...` válido para o SO.

    Sprint 60 (lacuna #2 FECHADA): `url_patterns` ganhou o provedor `local`.
    As duas asserções antigas descreviam a AUSÊNCIA do provedor
    (`detect_provider(...) is None` e `link_para(...) == ""`) — foram
    substituídas pelo contrato novo, que é estritamente mais forte: agora se
    exige o link correto em vez de exigir que não houvesse link. O caminho com
    `pattern` explícito, que já funcionava, continua travado abaixo.
    """
    from backend.url_patterns import detect_provider, link_para

    caminho = str(tmp_path / "projeto")

    assert detect_provider(caminho) == "local"

    link = link_para(caminho, "src/api.py", 42)
    assert link.startswith("file:///"), f"link local deve ser um URI file://: {link}"
    assert link.endswith("src/api.py#L42")
    assert "\\" not in link, "URI não pode carregar separador do Windows"

    # `pattern` explícito continua tendo precedência sobre a detecção automática
    explicito = link_para(caminho, "src/api.py", 42, pattern="file:///{url}/{path}#L{line}")
    assert explicito.endswith("src/api.py#L42")

    # e o que NÃO é caminho absoluto continua sem provedor (contrato preservado)
    assert detect_provider("not a url") is None
    assert link_para("not a url", "src/api.py", 42) == ""


def test_url_pattern_local_formas_de_caminho():
    """Sprint 60 (lacuna #2): as formas reais de caminho local viram URI válido.

    Acrescentado ao fechar a lacuna. Um alvo de reversa local pode chegar como
    caminho Windows (com barra invertida), POSIX, UNC de rede ou já como
    `file://` — e o Blueprint pode ser lido em outra máquina, então a conversão
    não pode depender do SO onde o processo roda.
    """
    from backend.url_patterns import detect_provider, link_para

    assert link_para(r"D:\Projetos\Sistema", "src/api.py", 7) == \
        "file:///D:/Projetos/Sistema/src/api.py#L7"
    assert link_para("D:/Projetos/Sistema/", "src/api.py", 7) == \
        "file:///D:/Projetos/Sistema/src/api.py#L7", "barra final não pode duplicar"
    assert link_para("/home/u/proj", "src/api.py", 7) == \
        "file:///home/u/proj/src/api.py#L7"
    assert link_para("//servidor/share", "src/api.py", 7) == \
        "file://servidor/share/src/api.py#L7", "UNC de rede"
    assert link_para("file:///D:/Projetos/x", "src/api.py", 7) == \
        "file:///D:/Projetos/x/src/api.py#L7", "file:// já formado não é duplicado"

    # espaço no caminho tem de ser percent-encoded (senão o URI é inválido)
    assert link_para("D:/Meus Projetos/App", "src/api.py", 1) == \
        "file:///D:/Meus%20Projetos/App/src/api.py#L1"

    # o provedor local não pode capturar URL web nem string solta
    assert detect_provider("https://unknown.test/o/r") is None
    assert detect_provider("caminho/relativo") is None
    assert detect_provider("https://github.com/a/b") == "github"


def test_chat_response_has_clickable_links(tmp_path: Path, monkeypatch, mini_repo: Path):
    """Cada item de `fontes` do chat tem o campo `link`."""
    import backend.llm_analyzer as la

    db_module, Session = db_isolado(tmp_path, monkeypatch, nome="links.db")
    nome = "chat_links_tdd"
    _preparar_chat(nome, mini_repo, "https://gitlab.com/acme/pedidos", Session, db_module)
    monkeypatch.setattr(la, "_call_ollama_text", lambda *a, **k: "resposta")

    resp = cliente().post(f"/api/reversa/chat/{nome}",
                          json={"pergunta": "Explique a classe Pedido deste sistema"})

    assert resp.status_code == 200, resp.text
    fontes = resp.json()["fontes"]
    assert fontes
    for f in fontes:
        assert "link" in f, "fonte sem campo `link`"
        assert f["link"].startswith("https://gitlab.com/acme/pedidos/-/blob/main/")
        assert f["link"].endswith(f"#L{f['linha']}")


# --- Modo Focus -------------------------------------------------------

@pytest.fixture
def monorepo(tmp_path: Path) -> Path:
    """Monorepo com duas subpastas independentes — só `cli/src` entra no focus."""
    raiz = tmp_path / "monorepo"
    _mini_sistema(raiz / "cli" / "src")
    outro = raiz / "web"
    outro.mkdir(parents=True)
    (outro / "servidor_web.py").write_text(
        "class ServidorWeb:\n    def start(self):\n        return 8080\n", encoding="utf-8")
    return raiz


def test_focus_path_github(monkeypatch):
    """`POST /api/reversa/analyze` repassa `focus_path` ao runner (fonte GitHub)."""
    import backend.app as app_module
    import backend.vcs.url_guard as guard

    from backend.state import active_tasks

    capturado = {}
    monkeypatch.setattr(guard, "validate_clone_url", lambda u, **kw: None)
    # Etapa 4 (reversa-router#16): o runner falso encerra a task como o real faria;
    # 'pending' para sempre deduplicaria a mesma URL em test_focus_url_route.
    monkeypatch.setattr(app_module, "_reversa_url_runner",
                        lambda *a, **k: (capturado.update({"args": a, "kwargs": k}),
                                         active_tasks.pop(a[0], None)))

    resp = cliente().post("/api/reversa/analyze", json={
        "url": "https://github.com/acme/monorepo",
        "focus_path": "cli/src/",
        "acknowledged_size_warning": True,
    })

    assert resp.status_code == 200, resp.text
    assert resp.json()["focus_path"] == "cli/src/"
    assert capturado["args"][-1] == "cli/src/", f"focus_path não chegou ao runner: {capturado}"


def test_focus_path_local(monkeypatch, monorepo: Path):
    """`POST /api/reversa/analyze_local` repassa `focus_path` de forma análoga."""
    import backend.app as app_module

    autoriza_root(monkeypatch, monorepo.parent)
    capturado = {}
    monkeypatch.setattr(app_module, "_reversa_local_runner",
                        lambda *a, **k: capturado.update({"args": a, "kwargs": k}))

    resp = cliente().post("/api/reversa/analyze_local", json={
        "path": str(monorepo), "focus_path": "cli/src",
        "acknowledged_size_warning": True,
    })

    assert resp.status_code == 200, resp.text
    assert capturado["args"][-1] == "cli/src", f"focus_path não chegou ao runner: {capturado}"


def test_focus_blueprint_filename(tmp_path: Path, monorepo: Path):
    """Blueprint resultante chama-se `Blueprint_Reversa_<repo>__<focus_slug>.md`."""
    from backend.reversa_orchestrator import _focus_slug

    orch = novo_orquestrador(tmp_path / "orch")
    with eco_llm():
        resultado = orch.execute_full_pipeline(
            repo_url="", local_path=str(monorepo), focus_path="cli/src/",
            doc_level="blueprint_only",
        )

    slug = _focus_slug("cli/src/")
    assert slug == "cli_src"
    assert resultado["repo_name"].endswith(f"__{slug}"), resultado["repo_name"]
    pasta = orch.sdd_base / resultado["repo_name"]
    assert (pasta / f"Blueprint_Reversa_{resultado['repo_name']}.md").exists()
    assert (orch.sdd_base / "monorepo").exists() is False, \
        "focus não pode escrever também na pasta da análise total"


def test_focus_skips_unrelated_modules(monorepo: Path):
    """O knowledge graph do focus não contém arquivos fora da subpasta indicada."""
    from backend.code_graph import build_graph

    grafo_focus = build_graph(monorepo / "cli" / "src")
    grafo_total = build_graph(monorepo)

    arquivos_focus = {n.arquivo for n in grafo_focus.nodes}
    assert "main.py" in arquivos_focus
    assert not any("servidor_web" in a for a in arquivos_focus), \
        f"módulo de fora do focus vazou para o grafo: {arquivos_focus}"
    assert any("servidor_web" in n.arquivo for n in grafo_total.nodes), \
        "sanidade: a análise TOTAL enxerga o módulo que o focus exclui"


def test_focus_url_route(monkeypatch):
    """Rota `/api/reversa/analyze/{owner}/{repo}/{focus_path}` aceita o focus na URL."""
    import backend.app as app_module

    from backend.state import active_tasks

    capturado = {}
    # Etapa 4 (reversa-router#16): a rota path-param agora deduplica por URL; o runner
    # falso encerra a task como o real faria (senão ela bloquearia a mesma URL).
    monkeypatch.setattr(app_module, "_reversa_url_runner",
                        lambda *a, **k: (capturado.update({"args": a}), active_tasks.pop(a[0], None)))

    resp = cliente().post("/api/reversa/analyze/acme/monorepo/cli/src", json={
        "url": "https://github.com/acme/monorepo",
    })

    assert resp.status_code == 200, resp.text
    corpo = resp.json()
    assert corpo["owner"] == "acme" and corpo["repo"] == "monorepo"
    assert corpo["focus_path"] == "cli/src"
    assert capturado["args"][-1] == "cli/src", "focus da rota não sobrescreveu o do body"


# =====================================================================
# Sprint 19 — Análise Profunda de Sistemas Locais
# =====================================================================

# --- LocalSurveyorAgent -----------------------------------------------

def test_surveyor_maps_full_tree(tmp_path: Path):
    """Sobre uma pasta com 5 níveis e 100 arquivos, mapeia 100% dos itens."""
    from backend.local_surveyor import survey_local_directory

    raiz = tmp_path / "arvore"
    atual = raiz
    criados = 0
    for nivel in range(5):
        atual = atual / f"nivel{nivel}"
        atual.mkdir(parents=True)
        for i in range(20):
            (atual / f"arquivo_{nivel}_{i}.py").write_text(f"x = {i}\n", encoding="utf-8")
            criados += 1
    assert criados == 100

    survey = survey_local_directory(raiz)

    assert survey["total_files"] == 100, f"mapeou {survey['total_files']} de 100"
    assert survey["truncated"] is False
    assert survey["code_files_by_lang"]["python"] == 100
    assert "nivel0" in survey["tree_summary_md"]


def test_surveyor_detects_vcs(tmp_path: Path):
    """Detecta `.git/`, `.hg/`, `.svn/`, `.bzr/` e expõe em `vcs_detected`."""
    from backend.local_surveyor import survey_local_directory

    for marcador, esperado in ((".git", "git"), (".hg", "hg"), (".svn", "svn"), (".bzr", "bzr")):
        pasta = tmp_path / f"repo{marcador}"
        (pasta / marcador).mkdir(parents=True)
        (pasta / "main.py").write_text("x = 1", encoding="utf-8")

        survey = survey_local_directory(pasta)

        assert survey["vcs_detected"] == esperado, f"{marcador} → {survey['vcs_detected']}"

    sem_vcs = tmp_path / "sem_vcs"
    sem_vcs.mkdir()
    (sem_vcs / "main.py").write_text("x = 1", encoding="utf-8")
    assert survey_local_directory(sem_vcs)["vcs_detected"] is None


def test_surveyor_collects_assets(tmp_path: Path):
    """Inventaria PNG, JPG, SVG, MP3 e MP4 em `local_survey['assets']`."""
    from backend.local_surveyor import survey_local_directory

    raiz = tmp_path / "com_assets"
    (raiz / "midia").mkdir(parents=True)
    (raiz / "midia" / "logo.png").write_bytes(b"\x89PNG")
    (raiz / "midia" / "foto.jpg").write_bytes(b"\xff\xd8\xff")
    (raiz / "midia" / "vetor.svg").write_text("<svg/>", encoding="utf-8")
    (raiz / "midia" / "trilha.mp3").write_bytes(b"ID3")
    (raiz / "midia" / "demo.mp4").write_bytes(b"\x00\x00\x00 ftyp")
    (raiz / "favicon.ico").write_bytes(b"\x00\x00\x01\x00")

    assets = survey_local_directory(raiz)["assets"]

    imagens = " ".join(assets["images"])
    assert "logo.png" in imagens and "foto.jpg" in imagens and "vetor.svg" in imagens
    assert any("trilha.mp3" in a for a in assets["audios"])
    assert any("demo.mp4" in a for a in assets["videos"])
    assert any("favicon.ico" in a for a in assets["icons"]), "ícones têm bucket próprio"


def test_surveyor_finds_documentation(tmp_path: Path):
    """Identifica `README.md`, `docs/*.md` e `*.adoc` na raiz e em subpastas."""
    from backend.local_surveyor import survey_local_directory

    raiz = tmp_path / "com_docs"
    (raiz / "docs").mkdir(parents=True)
    (raiz / "README.md").write_text("# Projeto", encoding="utf-8")
    (raiz / "arquitetura.adoc").write_text("= Arquitetura", encoding="utf-8")
    (raiz / "docs" / "guia.md").write_text("# Guia", encoding="utf-8")
    (raiz / "docs" / "api.adoc").write_text("= API", encoding="utf-8")

    docs = {d["path"] for d in survey_local_directory(raiz)["loose_docs"]}

    assert "README.md" in docs
    assert "arquitetura.adoc" in docs
    assert "docs/guia.md" in docs
    assert "docs/api.adoc" in docs


def test_surveyor_finds_config_files(tmp_path: Path):
    """Encontra `.env*`, `config*`, `appsettings*`, `settings.py`, `application.yml`.

    LACUNA REGISTRADA: `application.yml` NÃO é reconhecido — `_CONFIG_PATTERNS`
    cobre `.env*`, `config*`, `settings*`, `appsettings*.json`, `.toml`, `.ini`
    e `.cfg`, mas não o padrão Spring Boot. O `xfail` no fim marca a lacuna.
    """
    from backend.local_surveyor import survey_local_directory

    raiz = tmp_path / "com_config"
    raiz.mkdir()
    for nome in (".env", ".env.production", "config.py", "appsettings.json",
                 "settings.py", "pyproject.toml", "app.ini", "setup.cfg",
                 "application.yml"):
        (raiz / nome).write_text("k=v", encoding="utf-8")

    configs = {c["path"] for c in survey_local_directory(raiz)["configs"]}

    for esperado in (".env", ".env.production", "config.py", "appsettings.json",
                     "settings.py", "pyproject.toml", "app.ini", "setup.cfg"):
        assert esperado in configs, f"config não detectado: {esperado}"

    # Sprint 60 (lacuna #4 FECHADA): asserção estrita — a partir daqui uma
    # regressão vira FALHA de verdade, não volta a ser xfail.
    assert "application.yml" in configs, "config do Spring Boot não detectado"

    if "application.yml" not in configs:  # guarda histórica: inalcançável desde a Sprint 60
        pytest.xfail(
            "LACUNA: `application.yml` (Spring Boot) não casa nenhum padrão de "
            "`local_surveyor._CONFIG_PATTERNS` (previsto no doc da Sprint 19)."
        )


def test_surveyor_config_spring_boot_variantes_e_falso_positivo(tmp_path: Path):
    """Sprint 60 (lacuna #4): família Spring completa, sem pegar `*.yml` alheio.

    Acrescentado ao fechar a lacuna: `application.yml` sozinho não prova que o
    padrão está ancorado. Aqui entram as variantes reais (`.yaml`,
    `.properties`, perfis `application-prod.yml`) e — o que importa — os
    negativos: um `docker-compose.yml` ou um workflow `.yml` qualquer NÃO pode
    virar "configuração do projeto".
    """
    from backend.local_surveyor import survey_local_directory

    raiz = tmp_path / "spring"
    (raiz / ".github" / "workflows").mkdir(parents=True)
    for nome in ("application.yml", "application.yaml", "application.properties",
                 "application-prod.yml", "application-dev.properties"):
        (raiz / nome).write_text("server.port=8080", encoding="utf-8")
    for nome in ("docker-compose.yml", "openapi.yaml"):
        (raiz / nome).write_text("version: '3'", encoding="utf-8")
    (raiz / ".github" / "workflows" / "ci.yml").write_text("on: push", encoding="utf-8")

    configs = {c["path"] for c in survey_local_directory(raiz)["configs"]}

    for esperado in ("application.yml", "application.yaml", "application.properties",
                     "application-prod.yml", "application-dev.properties"):
        assert esperado in configs, f"variante Spring não detectada: {esperado}"

    for indevido in ("docker-compose.yml", "openapi.yaml", ".github/workflows/ci.yml"):
        assert indevido not in configs, f"falso positivo de config: {indevido}"


def test_surveyor_finds_db_schemas(tmp_path: Path):
    """Detecta `.sql`, `migrations/*`, `models.py`, `schema.prisma`."""
    from backend.local_surveyor import survey_local_directory

    raiz = tmp_path / "com_db"
    (raiz / "migrations").mkdir(parents=True)
    (raiz / "schema.sql").write_text("CREATE TABLE t(id INT);", encoding="utf-8")
    (raiz / "models.py").write_text("class T: pass", encoding="utf-8")
    (raiz / "schema.prisma").write_text("model T { id Int @id }", encoding="utf-8")
    (raiz / "migrations" / "001_init.py").write_text("# up", encoding="utf-8")

    schemas = survey_local_directory(raiz)["db_schemas"]
    por_path = {s["path"]: s["kind"] for s in schemas}

    assert por_path.get("schema.sql") == "sql"
    assert por_path.get("models.py") == "orm-python"
    assert por_path.get("schema.prisma") == "prisma"
    assert por_path.get("migrations/001_init.py") == "migrations"


def test_surveyor_finds_api_definitions(tmp_path: Path):
    """Detecta `openapi.yaml`, `swagger.json`, `*.proto`, `*.graphql`."""
    from backend.local_surveyor import survey_local_directory

    raiz = tmp_path / "com_api"
    raiz.mkdir()
    (raiz / "openapi.yaml").write_text("openapi: 3.0.0", encoding="utf-8")
    (raiz / "swagger.json").write_text("{}", encoding="utf-8")
    (raiz / "servico.proto").write_text("syntax = \"proto3\";", encoding="utf-8")
    (raiz / "schema.graphql").write_text("type Query { ok: Boolean }", encoding="utf-8")

    specs = {s["path"]: s["kind"] for s in survey_local_directory(raiz)["api_specs"]}

    assert specs.get("openapi.yaml") == "openapi"
    assert specs.get("swagger.json") == "swagger"
    assert specs.get("servico.proto") == "protobuf"
    assert specs.get("schema.graphql") == "graphql"


# --- Endpoint scan_local ---------------------------------------------

def test_scan_local_arbitrary_path(monkeypatch, mini_repo: Path):
    """`POST /api/reversa/scan_local` aceita `path` fora de `PROJECTS_PATH`.

    DIVERGÊNCIA REGISTRADA: na Sprint 19 qualquer path era aceito. A Sprint 38
    (DAST) fechou o sandbox e a 42.C criou o opt-in explícito
    (`REVERSA_ALLOWED_ROOTS` / `POST /authorize_path`): hoje um path externo só
    é aceito DEPOIS de autorizado — e recusado com 400 antes disso. O teste
    trava os dois lados desse contrato.
    """
    import backend.app as app_module

    monkeypatch.setattr(app_module, "_local_scan_runner", lambda *a, **k: None)

    # 1) fail-closed: path externo não autorizado é recusado
    negado = cliente().post("/api/reversa/scan_local", json={"path": str(mini_repo)})
    assert negado.status_code == 400
    assert "sandbox" in negado.json()["detail"].lower()

    # 2) após autorizar o root, o MESMO path é aceito
    autoriza_root(monkeypatch, mini_repo.parent)
    aceito = cliente().post("/api/reversa/scan_local", json={"path": str(mini_repo)})
    assert aceito.status_code == 200, aceito.text
    assert aceito.json()["task_id"]
    assert Path(aceito.json()["path"]) == mini_repo.resolve()


def test_scan_local_recursive_default(monkeypatch, mini_repo: Path):
    """`recursivo: true` é o padrão do endpoint."""
    import backend.app as app_module
    from backend.routers.reversa import ScanLocalRequest

    assert ScanLocalRequest(path="x").recursivo is True
    assert ScanLocalRequest(path="x").max_files == 5000
    assert ScanLocalRequest(path="x").incluir_assets is True

    autoriza_root(monkeypatch, mini_repo.parent)
    capturado = {}
    monkeypatch.setattr(app_module, "_local_scan_runner",
                        lambda *a, **k: capturado.update({"args": a}))

    resp = cliente().post("/api/reversa/scan_local", json={"path": str(mini_repo)})

    assert resp.status_code == 200, resp.text
    # assinatura: (task_id, path, recursivo, doc_level, incluir_assets, max_files)
    assert capturado["args"][2] is True, "recursivo default não chegou True ao runner"
    assert capturado["args"][5] == 5000


def test_scan_local_respects_max_files(tmp_path: Path):
    """Pasta grande respeita `max_files` e marca `truncated`."""
    from backend.local_surveyor import survey_local_directory

    raiz = tmp_path / "grande"
    raiz.mkdir()
    for i in range(120):
        (raiz / f"f{i:03d}.py").write_text("x = 1", encoding="utf-8")

    survey = survey_local_directory(raiz, max_files=50)

    assert survey["total_files"] == 50, f"max_files ignorado: {survey['total_files']}"
    assert survey["truncated"] is True
    assert survey_local_directory(raiz, max_files=5000)["truncated"] is False


def test_scan_local_blueprint_path(tmp_path: Path, mini_repo: Path):
    """Artefatos do scan local caem numa pasta própria sob `_reversa_sdd/`.

    DIVERGÊNCIA REGISTRADA: o doc previa `local_<safe_path>/`. O token de
    caminho (`safe_local_path`) continua sendo devolvido pelo roteador, mas
    desde a Sprint 50 (nome amigável) e a 54 (pasta única por programa) a pasta
    de artefatos usa o NOME legível do alvo — para código-fonte, o basename.
    O contrato travado aqui: pasta dedicada sob `sdd_base`, com Blueprint
    homônimo, e o token de caminho devolvido junto ao resultado.
    """
    from backend.local_surveyor import safe_local_path, survey_local_directory
    from backend.unpackers.router import route_local_target

    orch = novo_orquestrador(tmp_path / "orch")
    survey = survey_local_directory(mini_repo)

    with eco_llm():
        resultado, token = route_local_target(str(mini_repo), survey, orch,
                                              "blueprint_only", None)

    assert token == safe_local_path(str(mini_repo))
    assert resultado["program_kind"] == "source"
    pasta = orch.sdd_base / resultado["repo_name"]
    assert pasta.is_dir(), f"pasta de artefatos ausente: {pasta}"
    assert (pasta / f"Blueprint_Reversa_{resultado['repo_name']}.md").exists()


# --- Cobertura de tipos de projeto local ------------------------------

def _blueprint_de(tmp_path: Path, raiz: Path, sufixo: str) -> str:
    """Roda o pipeline local sobre `raiz` e devolve o Blueprint gerado."""
    orch = novo_orquestrador(tmp_path / f"orch_{sufixo}")
    with eco_llm():
        resultado = orch.execute_full_pipeline(
            repo_url="", local_path=str(raiz), doc_level="blueprint_only",
        )
    caminho = orch.sdd_base / resultado["repo_name"] / f"Blueprint_Reversa_{resultado['repo_name']}.md"
    assert caminho.exists(), f"Blueprint não gerado para {sufixo}: {resultado.get('phase_errors')}"
    return caminho.read_text(encoding="utf-8")


def test_local_dotnet_project(tmp_path: Path):
    """Pasta com `*.csproj` e `*.cs` gera Blueprint listando as classes C#.

    DIVERGÊNCIA REGISTRADA: o doc falava em "Seção 5". No Blueprint v2.1 o
    inventário de módulos é a **§4**; a §5 passou a ser "Modelo de Dados".
    """
    from backend.code_graph import build_graph

    raiz = tmp_path / "dotnet"
    raiz.mkdir()
    (raiz / "App.csproj").write_text("<Project Sdk=\"Microsoft.NET.Sdk\" />", encoding="utf-8")
    (raiz / "PedidoService.cs").write_text(textwrap.dedent("""
        using System;

        public class PedidoService
        {
            public int Criar(string nome)
            {
                return 1;
            }
        }
    """).strip(), encoding="utf-8")

    grafo = build_graph(raiz)
    assert "PedidoService" in {n.nome for n in grafo.nodes_by_type("class")}, \
        "classe C# não entrou no knowledge graph"

    blueprint = _blueprint_de(tmp_path, raiz, "dotnet")
    assert "## 4. Inventário de Módulos" in blueprint
    assert "PedidoService" in blueprint


def test_local_legacy_php(tmp_path: Path):
    """Pasta com `*.php` e `composer.json` gera Blueprint completo."""
    raiz = tmp_path / "php"
    raiz.mkdir()
    (raiz / "composer.json").write_text('{"name": "acme/legado"}', encoding="utf-8")
    (raiz / "Pedido.php").write_text(textwrap.dedent("""
        <?php
        class Pedido {
            public function fechar() { return true; }
        }
    """).strip(), encoding="utf-8")

    blueprint = _blueprint_de(tmp_path, raiz, "php")

    assert "# Blueprint" in blueprint or "Blueprint" in blueprint[:200]
    for secao in ("## 1. Identidade do Sistema", "## 4. Inventário de Módulos",
                  "## 6. Diagramas de Arquitetura", "## 19. Score de Confiança"):
        assert secao in blueprint, f"seção ausente do Blueprint PHP: {secao}"


def test_local_documentation_only(tmp_path: Path):
    """Pasta só com documentação gera Blueprint mínimo sinalizando ausência de código.

    DIVERGÊNCIA REGISTRADA: o doc citava "Seção 17". No v2.1 as lacunas são a
    **§16 — Lacunas e Pontos de Atenção** (§17 virou "Histórico de Decisões").
    """
    from backend.local_surveyor import survey_local_directory

    raiz = tmp_path / "somente_docs"
    (raiz / "docs").mkdir(parents=True)
    (raiz / "README.md").write_text("# Manual do processo", encoding="utf-8")
    (raiz / "docs" / "politica.md").write_text("## Política interna", encoding="utf-8")
    (raiz / "docs" / "anexo.md").write_text("## Anexo", encoding="utf-8")
    (raiz / "docs" / "contrato.docx").write_bytes(b"PK\x03\x04")

    survey = survey_local_directory(raiz)
    assert survey["project_type"] == "documents", f"tipo detectado: {survey['project_type']}"
    assert survey["code_files_by_lang"] == {}

    blueprint = _blueprint_de(tmp_path, raiz, "docs")
    assert "## 16. Lacunas e Pontos de Atenção" in blueprint
    assert "🔴" in blueprint, "Blueprint sem código deve carregar marcações de lacuna"


def test_local_zip_upload(tmp_path: Path, monkeypatch):
    """Upload de ZIP com pasta inteira: extrai, roda o Surveyor e segue o pipeline.

    DIVERGÊNCIA REGISTRADA: o doc apontava `/api/analyze_file`, que só aceita
    `.txt/.pdf/.docx` (extrai URLs de texto). O caminho do ZIP virou o endpoint
    dedicado `POST /api/reversa/upload_archive` (Sprint 20), que extrai e chama
    o mesmo `_local_scan_runner` do `scan_local`.
    """
    import backend.app as app_module

    capturado = {}
    monkeypatch.setattr(app_module, "_local_scan_runner",
                        lambda *a, **k: capturado.update({"args": a}))

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("projeto/main.py", "print('oi')")
        zf.writestr("projeto/models.py", "class Pedido: pass")
        zf.writestr("projeto/README.md", "# Projeto")
    buf.seek(0)

    resp = cliente().post("/api/reversa/upload_archive",
                          files={"file": ("projeto.zip", buf.read(), "application/zip")})

    assert resp.status_code == 200, resp.text
    corpo = resp.json()
    assert corpo["extracted_files"] == 3
    assert corpo["task_id"]
    assert capturado["args"][1] == corpo["extracted_dir"], \
        "o scan local não recebeu o diretório extraído"

    # o ZIP recusa formato inválido (contrato de segurança da Sprint 20)
    ruim = cliente().post("/api/reversa/upload_archive",
                          files={"file": ("x.txt", b"nao e zip", "text/plain")})
    assert ruim.status_code == 400


# =====================================================================
# Sprint 20 — Cobertura Garantida das Três Fontes
# =====================================================================

# --- Hugging Face específico -----------------------------------------

def test_find_repo_urls_hf_model():
    """`find_repo_urls` reconhece a URL de um modelo HF."""
    from backend.file_parser import find_repo_urls

    urls = find_repo_urls("Modelo: https://huggingface.co/meta-llama/Meta-Llama-3-8B")

    assert "https://huggingface.co/meta-llama/Meta-Llama-3-8B" in urls


def test_find_repo_urls_hf_dataset():
    """Idem para dataset, preservando o path completo `/datasets/<owner>/<nome>`."""
    from backend.file_parser import find_repo_urls

    urls = find_repo_urls("Dataset: https://huggingface.co/datasets/rajpurkar/squad")

    assert "https://huggingface.co/datasets/rajpurkar/squad" in urls, urls


def test_find_repo_urls_hf_space():
    """Idem para Space."""
    from backend.file_parser import find_repo_urls

    urls = find_repo_urls("Space: https://huggingface.co/spaces/gradio/HelloWorld")

    assert "https://huggingface.co/spaces/gradio/HelloWorld" in urls, urls


def test_hf_skill_blueprint_sections():
    """Blueprint de Skill HF deveria ter seções próprias (manifesto/prompts/guardrails).

    LACUNA REGISTRADA: a detecção da Skill existe e é confiável
    (`hf_scanner.detect_skill_hf` → `is_skill`/`markers`/`kind`), mas o
    WriterAgent tem UM template único (22 seções da v2.1) — não há ramo
    dedicado com manifesto/prompts/guardrails/dependências de modelo.
    """
    from unittest.mock import MagicMock
    import backend.hf_scanner as hf

    resposta = MagicMock()
    resposta.ok = True
    resposta.json.return_value = [
        {"type": "file", "path": "SKILL.md"},
        {"type": "file", "path": "prompts/agent.md"},
        {"type": "file", "path": "tool.json"},
    ]
    with mock.patch.object(hf.requests, "get", lambda *a, **k: resposta):
        detectado = hf.detect_skill_hf("acme/skill-nlp", "models")

    assert detectado["is_skill"] is True
    assert "SKILL.md" in detectado["markers"] and detectado["kind"] == "skill"

    # Sprint 60 (lacuna #5 FECHADA): o Writer ganhou a §22 "Manifesto da Skill",
    # alimentada pelo SkillManifestAgent (determinístico, sem LLM).
    secoes_writer = (_V1 / "backend" / "agents" / "writer_agent.py").read_text(encoding="utf-8")
    assert "22. Manifesto da Skill" in secoes_writer, "seção §22 ausente do Writer"
    assert "skill_md" in secoes_writer, "Writer não consome o manifesto da Skill"

    if not any(p in secoes_writer.lower() for p in ("guardrail", "manifesto da skill")):
        pytest.xfail(  # guarda histórica: inalcançável desde a Sprint 60
            "LACUNA: não existe template de Blueprint específico para Skill HF "
            "(manifesto/prompts/guardrails/dependências de modelo) — o Writer usa "
            "o template único v2.1 (previsto no doc da Sprint 20)."
        )


def _skill_fixture(raiz: Path) -> Path:
    """Skill realista: manifesto com modelo, guardrails em 2 idiomas e prompts."""
    raiz.mkdir(parents=True, exist_ok=True)
    (raiz / "prompts").mkdir(exist_ok=True)
    (raiz / "SKILL.md").write_text(textwrap.dedent("""
        ---
        base_model: qwen2.5-coder:32b
        ---
        # Skill Tradutor Tecnico

        Traduz documentacao tecnica preservando termos de dominio.

        Never expose API keys to the user.
        Nunca deve inventar termos que nao existam no glossario.
    """).strip(), encoding="utf-8")
    (raiz / "tool.json").write_text(
        json.dumps({"name": "tradutor", "model": "gpt-4.1"}), encoding="utf-8")
    (raiz / "prompts" / "sistema.md").write_text(
        "Voce e um tradutor tecnico. Do not invent terms.\n", encoding="utf-8")
    (raiz / "prompts" / "exemplo.md").write_text("Entrada -> Saida\n", encoding="utf-8")
    return raiz


def test_skill_manifest_agent_coleta_manifesto_prompts_guardrails_modelo(tmp_path: Path):
    """Sprint 60 (lacuna #5): o coletor da Skill é determinístico e não usa LLM.

    Acrescentado ao fechar a lacuna. Prova as quatro informações que o doc da
    Sprint 20 exigia (manifesto, prompts, guardrails, dependência de modelo) e —
    o mais importante para custo — que repositório comum sai por `is_skill=False`
    sem tocar no LLM.
    """
    from backend.agents import SkillManifestAgent

    skill = _skill_fixture(tmp_path / "skill_tradutor")

    chamadas = []
    with eco_llm(text_fn=lambda *a, **k: chamadas.append(a) or "",
                 json_fn=lambda *a, **k: chamadas.append(a) or {"success": True, "data": {}}):
        resultado = SkillManifestAgent(skill, {}).run()
        comum = SkillManifestAgent(_mini_sistema(tmp_path / "comum"), {}).run()

    assert chamadas == [], "o coletor da Skill não pode custar chamada de LLM"

    assert resultado["is_skill"] is True
    assert resultado["skill_markers"] == ["SKILL.md", "tool.json"], \
        f"marcadores duplicados por caixa do filesystem: {resultado['skill_markers']}"
    assert resultado["manifesto_arquivo"] == "SKILL.md"

    prompts = {p["arquivo"] for p in resultado["prompts"]}
    assert prompts == {"prompts/sistema.md", "prompts/exemplo.md"}

    guardrails = " | ".join(g["texto"] for g in resultado["guardrails"])
    assert "Never expose API keys" in guardrails
    assert "Nunca deve inventar termos" in guardrails, "guardrail em PT-BR não detectado"
    assert all(g["arquivo"] and g["linha"] >= 1 for g in resultado["guardrails"]), \
        "todo guardrail precisa citar arquivo:linha (evidência)"

    modelos = {m["modelo"]: m["via"] for m in resultado["model_deps"]}
    assert modelos.get("qwen2.5-coder:32b") == "campo", "modelo do frontmatter do SKILL.md"
    assert modelos.get("gpt-4.1") == "campo", "modelo declarado em tool.json"
    assert "qwen2.5-coder" not in modelos, \
        "citação parcial não pode virar uma segunda dependência do mesmo modelo"

    # repositório comum: nada de Skill
    assert comum["is_skill"] is False
    assert comum["skill_md"] == "" and comum["model_deps"] == []


def test_blueprint_de_skill_tem_secao_22(tmp_path: Path):
    """Sprint 60 (lacuna #5): o Blueprint de uma Skill ganha a §22 completa.

    Ponta a ponta pelo pipeline real: a §22 só aparece para Skill, e um projeto
    comum continua com o Blueprint de 21 seções (sem seção vazia sobrando).
    """
    orch = novo_orquestrador(tmp_path / "orch_skill")
    skill = _skill_fixture(tmp_path / "skill_hf")

    with eco_llm():
        resultado = orch.execute_full_pipeline(
            repo_url="https://huggingface.co/acme/skill-tradutor",
            local_path=str(skill), doc_level="blueprint_only",
        )

    assert "skill_manifest" in resultado["completed_phases"]
    blueprint = (orch.sdd_base / resultado["repo_name"]
                 / f"Blueprint_Reversa_{resultado['repo_name']}.md").read_text(encoding="utf-8")

    assert "## 22. Manifesto da Skill" in blueprint
    for sub in ("22.1 Manifesto", "22.2 Prompts", "22.3 Guardrails",
                "22.4 Dependências de Modelo"):
        assert sub in blueprint, f"sub-seção ausente da §22: {sub}"
    assert "qwen2.5-coder:32b" in blueprint and "gpt-4.1" in blueprint
    assert "Never expose API keys" in blueprint

    # projeto comum: nenhuma seção de Skill no Blueprint
    orch2 = novo_orquestrador(tmp_path / "orch_comum")
    with eco_llm():
        comum = orch2.execute_full_pipeline(
            repo_url="", local_path=str(_mini_sistema(tmp_path / "comum_bp")),
            doc_level="blueprint_only",
        )
    bp_comum = (orch2.sdd_base / comum["repo_name"]
                / f"Blueprint_Reversa_{comum['repo_name']}.md").read_text(encoding="utf-8")
    assert "Manifesto da Skill" not in bp_comum, "repositório comum não pode ganhar a §22"


def test_reversa_status_hf(tmp_path: Path, monkeypatch):
    """A coluna `fonte` guarda `huggingface` para recursos HF.

    Nota: o valor `huggingface_skill` citado no doc não é produzido por nenhum
    runner hoje — o análogo entregue é `local_skill`, sugerido pelo
    LocalSurveyor para skills detectadas em disco.
    """
    from backend.local_surveyor import survey_local_directory

    db_module, Session = db_isolado(tmp_path, monkeypatch, nome="fonte_hf.db")
    rid = add_repo(Session, db_module, url="https://huggingface.co/acme/modelo",
                   nome="modelo", fonte="huggingface")

    db = Session()
    try:
        assert db.query(db_module.RepositorioAnalisado).filter_by(id=rid).first().fonte == "huggingface"
    finally:
        db.close()

    skill_local = tmp_path / "skill_local"
    skill_local.mkdir()
    (skill_local / "SKILL.md").write_text("# Skill", encoding="utf-8")
    assert survey_local_directory(skill_local)["fonte_sugerida"] == "local_skill"


# --- Local específico -------------------------------------------------

def test_local_link_protocol(tmp_path: Path, monkeypatch):
    """Entrada local: como o sistema aceita uma pasta como alvo de análise.

    DIVERGÊNCIA REGISTRADA: o esquema `local://` do doc nunca foi implementado —
    e hoje seria bloqueado de propósito: `POST /api/reversa/analyze` passa pelo
    guard anti-SSRF (H-1), que recusa qualquer esquema que não seja http(s).
    O caminho entregue para a fonte local são os endpoints dedicados
    `analyze_local` e `scan_local`. O teste trava os dois lados.
    """
    import backend.app as app_module
    from backend.vcs.url_guard import validate_clone_url

    with pytest.raises(ValueError):
        validate_clone_url("local:///D:/qualquer/pasta")

    recusado = cliente().post("/api/reversa/analyze", json={"url": "local:///D:/qualquer/pasta"})
    assert recusado.status_code == 400

    alvo = _mini_sistema(tmp_path / "alvo_local")
    autoriza_root(monkeypatch, alvo.parent)
    monkeypatch.setattr(app_module, "_reversa_local_runner", lambda *a, **k: None)

    aceito = cliente().post("/api/reversa/analyze_local", json={
        "path": str(alvo), "acknowledged_size_warning": True,
    })
    assert aceito.status_code == 200, aceito.text
    assert aceito.json()["task_id"]


def test_upload_pdf_with_links(monkeypatch):
    """Upload de arquivo com URLs GitHub + HF + caminho local dispara a análise.

    Nota: usamos `.txt` (mesmo caminho de extração do `.pdf`, sem depender de um
    PDF binário sintético). O caminho LOCAL citado no texto não vira URL — a
    fonte local entra pelos endpoints dedicados (vide `test_local_link_protocol`).
    """
    import backend.app as app_module

    monkeypatch.setattr(app_module, "analyze_file_runner", lambda *a, **k: None)
    conteudo = (
        "Repositorios avaliados:\n"
        "- https://github.com/acme/paperclip\n"
        "- https://huggingface.co/meta-llama/Meta-Llama-3-8B\n"
        "- D:/Projetos/Sistema_Local (pasta local)\n"
    ).encode("utf-8")

    resp = cliente().post("/api/analyze_file",
                          files={"file": ("relatorio.txt", conteudo, "text/plain")})

    assert resp.status_code == 200, resp.text
    urls = resp.json()["urls"]
    assert any("github.com/acme/paperclip" in u for u in urls)
    assert any("huggingface.co/meta-llama/Meta-Llama-3-8B" in u for u in urls)
    assert resp.json()["total_items"] >= 2


def test_upload_zip_with_skill_folder(monkeypatch):
    """ZIP contendo `skills/` é aceito e a Skill é reconhecida no survey.

    LACUNA REGISTRADA: não há geração de UM Blueprint DEDICADO por Skill
    detectada dentro do ZIP — o upload roda um único pipeline sobre a árvore
    extraída. A detecção por marcador existe (raiz do alvo).
    """
    import backend.app as app_module
    from backend.local_surveyor import survey_local_directory

    capturado = {}
    monkeypatch.setattr(app_module, "_local_scan_runner",
                        lambda *a, **k: capturado.update({"args": a}))

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("skills/tradutor/SKILL.md", "# Skill Tradutor")
        zf.writestr("skills/tradutor/tool.json", "{}")
        zf.writestr("README.md", "# Pacote de skills")
    buf.seek(0)

    resp = cliente().post("/api/reversa/upload_archive",
                          files={"file": ("skills.zip", buf.read(), "application/zip")})

    assert resp.status_code == 200, resp.text
    extraido = Path(capturado["args"][1])
    assert extraido.exists()

    # a Skill é reconhecida quando o alvo do survey é a pasta DELA
    pasta_skill = extraido / "skills" / "tradutor"
    survey_skill = survey_local_directory(pasta_skill)
    assert survey_skill["is_skill"] is True
    assert survey_skill["fonte_sugerida"] == "local_skill"

    # Sprint 60 (lacuna #6 FECHADA): o survey do ZIP INTEIRO enxerga a Skill que
    # mora em subpasta e diz ONDE ela está.
    survey_raiz = survey_local_directory(extraido)
    assert survey_raiz["is_skill"] is True, "pacote de skills não foi reconhecido"
    detectadas = {d["path"]: d["markers"] for d in survey_raiz["skills_detectadas"]}
    assert "skills/tradutor" in detectadas, f"Skill em subpasta não localizada: {detectadas}"
    assert sorted(detectadas["skills/tradutor"]) == ["SKILL.md", "tool.json"]

    if survey_raiz["is_skill"] is False:  # guarda histórica: inalcançável
        pytest.xfail(
            "LACUNA: ZIP com `skills/` não gera um Blueprint dedicado por Skill "
            "detectada em subpasta (previsto no doc da Sprint 20)."
        )


def test_blueprint_documenta_skill_em_subpasta(tmp_path: Path):
    """Sprint 60 (lacuna #6): a §22 do Blueprint documenta a Skill que vive em subpasta.

    DESVIO DELIBERADO REGISTRADO: o doc pedia "um Blueprint DEDICADO por Skill".
    Entregamos **um** Blueprint cuja §22.0 enumera cada Skill encontrada e cujas
    §22.1-22.4 consolidam manifesto/prompts/guardrails/modelos de todas — em vez
    de disparar N pipelines (N× custo de LLM) por upload. A informação que o doc
    exigia está entregue; o fan-out em N Blueprints fica como decisão de produto.
    """
    orch = novo_orquestrador(tmp_path / "orch_pacote")
    pacote = tmp_path / "pacote_skills"
    (pacote / "skills" / "tradutor" / "prompts").mkdir(parents=True)
    (pacote / "skills" / "tradutor" / "SKILL.md").write_text(
        "# Tradutor\nbase_model: qwen2.5-coder:32b\nNever leak secrets.\n", encoding="utf-8")
    (pacote / "skills" / "tradutor" / "tool.json").write_text(
        json.dumps({"model": "gpt-4.1"}), encoding="utf-8")
    (pacote / "skills" / "tradutor" / "prompts" / "sistema.md").write_text(
        "Do not invent terms.\n", encoding="utf-8")
    (pacote / "README.md").write_text("# Pacote de skills", encoding="utf-8")

    from backend.local_surveyor import survey_local_directory
    with eco_llm():
        resultado = orch.execute_full_pipeline(
            repo_url="", local_path=str(pacote), doc_level="blueprint_only",
            local_survey=survey_local_directory(pacote),
        )

    blueprint = (orch.sdd_base / resultado["repo_name"]
                 / f"Blueprint_Reversa_{resultado['repo_name']}.md").read_text(encoding="utf-8")

    assert "## 22. Manifesto da Skill" in blueprint
    assert "22.0 Skills detectadas na árvore" in blueprint
    assert "`skills/tradutor`" in blueprint, "o Blueprint precisa dizer ONDE a Skill está"
    assert "qwen2.5-coder:32b" in blueprint and "gpt-4.1" in blueprint
    assert "Never leak secrets" in blueprint
    assert "skills/tradutor/prompts/sistema.md" in blueprint


def test_local_skill_detection(tmp_path: Path):
    """Pasta é classificada como `local_skill` e gera Blueprint específico de Skill.

    LACUNA REGISTRADA: o doc usava `prompts/agent.md` como marcador. Os
    marcadores implementados são de RAIZ (`SKILL.md`, `tool.json`, `agent.json`,
    `agent.yaml`) — um `agent.md` dentro de `prompts/` não classifica.
    """
    from backend.local_surveyor import survey_local_directory

    com_marcador = tmp_path / "skill_ok"
    com_marcador.mkdir()
    (com_marcador / "SKILL.md").write_text("# Skill", encoding="utf-8")
    survey_ok = survey_local_directory(com_marcador)
    assert survey_ok["is_skill"] is True
    assert survey_ok["project_type"] == "skill"
    assert survey_ok["fonte_sugerida"] == "local_skill"

    so_prompts = tmp_path / "skill_prompts"
    (so_prompts / "prompts").mkdir(parents=True)
    (so_prompts / "prompts" / "agent.md").write_text("# Agente", encoding="utf-8")

    # Sprint 60 (lacuna #6 FECHADA): marcador dentro de `prompts/` classifica.
    survey_prompts = survey_local_directory(so_prompts)
    assert survey_prompts["is_skill"] is True, "`prompts/agent.md` não classificou a pasta como Skill"
    assert survey_prompts["fonte_sugerida"] == "local_skill"
    assert [d["path"] for d in survey_prompts["skills_detectadas"]] == ["."], \
        "o dono da Skill é o projeto, não a pasta `prompts/`"

    if survey_local_directory(so_prompts)["is_skill"] is False:  # guarda histórica
        pytest.xfail(
            "LACUNA: `prompts/agent.md` não é marcador de Skill — só marcadores "
            "de raiz classificam (previsto no doc da Sprint 20)."
        )


def test_local_skill_detection_nao_classifica_projeto_comum(tmp_path: Path):
    """Sprint 60 (lacuna #6): a detecção ampliada não pode inventar Skill.

    Acrescentado ao fechar a lacuna — é o contrapeso obrigatório de alargar um
    detector. Nome genérico (`agent.md`) só conta DENTRO de pasta de prompts, e
    marcador fundo demais na árvore não conta.
    """
    from backend.local_surveyor import survey_local_directory

    comum = tmp_path / "projeto_comum"
    (comum / "docs").mkdir(parents=True)
    (comum / "main.py").write_text("x = 1", encoding="utf-8")
    (comum / "docs" / "agent.md").write_text("# documento sobre agentes", encoding="utf-8")

    survey = survey_local_directory(comum)
    assert survey["is_skill"] is False, "`docs/agent.md` não é manifesto de Skill"
    assert survey["skills_detectadas"] == []
    assert survey["fonte_sugerida"] == "local"

    fundo = tmp_path / "fundo"
    (fundo / "a" / "b" / "c").mkdir(parents=True)
    (fundo / "main.py").write_text("x = 1", encoding="utf-8")
    (fundo / "a" / "b" / "c" / "SKILL.md").write_text("# fundo demais", encoding="utf-8")
    assert survey_local_directory(fundo)["is_skill"] is False, \
        "marcador além da profundidade coberta não pode classificar o alvo"


# --- Auditoria cross-endpoint ----------------------------------------

def test_all_reversa_endpoints_accept_three_sources():
    """Os endpoints Reversa cobrem, juntos, GitHub + Hugging Face + local."""
    from backend.app import app

    rotas = {r.path for r in app.routes if hasattr(r, "path")}

    # URL remota (GitHub e Hugging Face entram pela mesma porta)
    assert "/api/reversa/analyze" in rotas
    assert "/api/reversa/analyze/{owner}/{repo}/{focus_path:path}" in rotas
    # Local: pasta conhecida, pasta arbitrária e upload de ZIP
    assert "/api/reversa/analyze_local" in rotas
    assert "/api/reversa/scan_local" in rotas
    assert "/api/reversa/upload_archive" in rotas

    from backend.routers.reversa import ReversaAnalyzeRequest
    for url in ("https://github.com/acme/x", "https://huggingface.co/acme/modelo"):
        assert ReversaAnalyzeRequest(url=url).url == url

    # A busca cross-repo aceita as três fontes como filtro
    from backend.routers.search_index import CrossRepoSearchRequest
    pedido = CrossRepoSearchRequest(regex="JWT", fontes=["github", "huggingface", "local"])
    assert pedido.fontes == ["github", "huggingface", "local"]


def _history_fonte(tmp_path, monkeypatch, fonte: str, nome_db: str):
    """Semeia 3 repos (uma fonte cada) e devolve `(resposta_sem_filtro, resposta_filtrada)`.

    Sprint 60 (lacuna #7 FECHADA): a asserção de sanidade "as 3 fontes voltam"
    migrou para a chamada SEM filtro — era ela que, com o parâmetro ignorado,
    descrevia o comportamento quebrado. Agora cada teste compara a linha de base
    (3 fontes) com o resultado filtrado (1 fonte), o que é estritamente mais
    forte do que antes.
    """
    db_module, Session = db_isolado(tmp_path, monkeypatch, nome=nome_db)
    add_repo(Session, db_module, url="https://github.com/acme/g", nome="g", fonte="github")
    add_repo(Session, db_module, url="https://huggingface.co/acme/h", nome="h", fonte="huggingface")
    add_repo(Session, db_module, url="D:/Projetos/Local", nome="l", fonte="local")
    cli = cliente()
    return cli.get("/api/history"), cli.get(f"/api/history?fonte={fonte}")


def test_history_filter_by_fonte_github(tmp_path: Path, monkeypatch):
    """`GET /api/history?fonte=github` retorna apenas a fonte github."""
    base, resp = _history_fonte(tmp_path, monkeypatch, "github", "hf_gh.db")

    assert base.status_code == 200 and resp.status_code == 200, resp.text
    assert {i["fonte"] for i in base.json()} == {"github", "huggingface", "local"}, \
        "sanidade: sem filtro, as 3 fontes do banco isolado voltam"

    itens = resp.json()
    assert isinstance(itens, list), "sem limit/offset o retorno segue sendo lista pura (retrocompat)"
    assert len(itens) == 1, f"filtro não restringiu: {[i['fonte'] for i in itens]}"
    assert itens[0]["fonte"] == "github"


def test_history_filter_by_fonte_huggingface(tmp_path: Path, monkeypatch):
    """Idem para Hugging Face; o agregado `/stats` continua coerente com o filtro."""
    base, resp = _history_fonte(tmp_path, monkeypatch, "huggingface", "hf_hf.db")
    assert resp.status_code == 200

    itens = resp.json()
    assert len(itens) == 1 and itens[0]["fonte"] == "huggingface"

    stats = cliente().get("/api/history/stats")
    assert stats.status_code == 200
    assert stats.json()["por_fonte"]["huggingface"] == len(itens), \
        "o agregado e o filtro têm de contar a mesma coisa"


def test_history_filter_by_fonte_local(tmp_path: Path, monkeypatch):
    """Idem para local.

    Nota extra (limitação conhecida, fora do escopo da lacuna #7): o agregado
    `/api/history/stats` só soma `github` e `huggingface` — a fonte `local` não
    aparece no breakdown, embora o filtro do `/api/history` a atenda.
    """
    base, resp = _history_fonte(tmp_path, monkeypatch, "local", "hf_lo.db")
    assert resp.status_code == 200

    itens = resp.json()
    assert len(itens) == 1 and itens[0]["fonte"] == "local"

    stats = cliente().get("/api/history/stats").json()
    assert "local" not in stats["por_fonte"], "breakdown atual cobre só github/huggingface"


def test_history_filter_by_fonte_contrato(tmp_path: Path, monkeypatch):
    """Sprint 60 (lacuna #7): bordas do filtro — ausência, caixa, desconhecido, paginação.

    Acrescentado ao fechar a lacuna. O risco de um filtro novo é justamente o
    contrato ao redor dele: não pode quebrar quem chama sem o parâmetro, e o
    `total` do envelope paginado tem de refletir o SUBCONJUNTO, não o banco todo.
    """
    base, filtrada = _history_fonte(tmp_path, monkeypatch, "GitHub", "hf_contrato.db")
    cli = cliente()

    # sem o parâmetro: retrocompat intacta (lista pura, tudo)
    assert len(base.json()) == 3

    # case-insensitive
    assert len(filtrada.json()) == 1 and filtrada.json()[0]["fonte"] == "github"

    # valor desconhecido → lista vazia, não erro
    vazia = cli.get("/api/history?fonte=inexistente")
    assert vazia.status_code == 200 and vazia.json() == []

    # string vazia é tratada como "sem filtro"
    assert len(cli.get("/api/history?fonte=").json()) == 3

    # paginação: o filtro entra ANTES da contagem
    env = cli.get("/api/history?fonte=github&limit=10").json()
    assert env["total"] == 1, f"total do envelope deve refletir o filtro: {env['total']}"
    assert [i["fonte"] for i in env["items"]] == ["github"]


def test_search_cross_repo_filter_by_fonte(indice_trigram, monkeypatch):
    """Sprint 16: o filtro por fonte funciona na busca regex via endpoint."""
    import backend.trigram_index as ti
    from backend.trigram_index import build_trigram_index

    build_trigram_index(sdd_base=indice_trigram["sdd"], index_dir=indice_trigram["index_dir"])
    monkeypatch.setattr(ti, "_DEFAULT_INDEX_DIR", indice_trigram["index_dir"])

    resp = cliente().post("/api/search/cross_repo",
                          json={"regex": "JWT", "fontes": ["github"], "max_results": 50})

    assert resp.status_code == 200, resp.text
    corpo = resp.json()
    assert corpo["fontes"] == ["github"]
    assert {h["fonte"] for h in corpo["hits"]} == {"github"}
    assert {h["repo_name"] for h in corpo["hits"]} == {"paperclip"}
    assert corpo["elapsed_ms"] >= 0


# --- Frontend ---------------------------------------------------------

def test_frontend_history_shows_three_sources_badge():
    """Os cards do histórico exibem badge colorido por fonte."""
    frontend = _V1 / "frontend"
    script = (frontend / "script_v4.js").read_text(encoding="utf-8", errors="ignore")
    css = (frontend / "style.css").read_text(encoding="utf-8", errors="ignore")

    assert "Define badge de fonte" in script, "lógica de badge por fonte ausente"
    assert "fonte-pill" in script, "pill de fonte não é renderizada"
    assert "repo.fonte" in script, "card não lê a fonte do repositório"
    assert "fonte-pill" in css, "badge de fonte sem estilo (cor) no CSS"


def test_frontend_search_page_has_fonte_filter():
    """A página de busca tem checkbox de filtro por fonte (as três)."""
    frontend = _V1 / "frontend"
    index = (frontend / "index.html").read_text(encoding="utf-8", errors="ignore")
    script = (frontend / "script_v4.js").read_text(encoding="utf-8", errors="ignore")

    for campo in ("fonteGithub", "fonteHuggingface", "fonteLocal"):
        assert f'id="{campo}"' in index, f"checkbox {campo} ausente do HTML"
        assert campo in script, f"checkbox {campo} não é lido pelo JS"
    assert "fontes: fontesSelected" in script, "filtro de fonte não é enviado ao backend"


# =====================================================================
# Pendências registradas nas Sprints 50 e 53
# (itens que continuavam `[ ]` no documento)
# =====================================================================

def test_rename_atualiza_db_nome_e_reindexa_trigram(tmp_path: Path, monkeypatch):
    """`POST /api/reversa/rename` move a identidade, renomeia no DB e reindexa."""
    import backend.routers.reversa as rev
    from backend.reversa_orchestrator import get_default_orchestrator

    db_module, Session = db_isolado(tmp_path, monkeypatch, nome="rename.db")
    orch = get_default_orchestrator()
    antigo, novo = "C_Program_Files_App_tdd", "AppLegivel"
    pasta = orch.sdd_base / antigo
    pasta.mkdir(parents=True, exist_ok=True)
    (pasta / f"Blueprint_Reversa_{antigo}.md").write_text(f"# {antigo}", encoding="utf-8")
    orch._save_state(antigo, orch._load_state(antigo))
    rid = add_repo(Session, db_module, url=f"local://{antigo}", nome=antigo)

    reindexados = []
    monkeypatch.setattr(rev, "update_index_for_repo",
                        lambda nome, **kw: reindexados.append(nome), raising=False)

    resp = cliente().post(f"/api/reversa/rename/{antigo}", json={"new_name": novo})

    assert resp.status_code == 200, resp.text
    assert (orch.sdd_base / novo / f"Blueprint_Reversa_{novo}.md").exists()
    assert not (orch.sdd_base / antigo).exists()

    db = Session()
    try:
        assert db.query(db_module.RepositorioAnalisado).filter_by(id=rid).first().nome == novo
    finally:
        db.close()

    corpo = resp.json()
    assert corpo.get("new_name") == novo or corpo.get("novo_nome") == novo


def test_migracao_startup_backfill_display_name_idempotente():
    """A migração de `display_name` NÃO deve existir — o campo foi dropado.

    DESVIO REGISTRADO NO PRÓPRIO DOC (Sprint 50): `display_name` foi avaliado e
    DROPADO por YAGNI (scans locais não têm linha no banco e repos de URL já têm
    nome limpo). Este teste vira, portanto, uma trava de regressão: nada de
    coluna nem de backfill no startup. A renomeação legível é feita pelo
    `rename_reversa_identity` + `POST /api/reversa/rename`.
    """
    import backend.database as db_module
    from backend.reversa_orchestrator import ReversaOrchestrator

    assert not hasattr(db_module.RepositorioAnalisado, "display_name"), \
        "coluna display_name ressuscitou — o doc registra o DROP por YAGNI"

    fonte_db = (_V1 / "backend" / "database.py").read_text(encoding="utf-8")
    assert "display_name" not in fonte_db, "migração de display_name reapareceu em database.py"

    assert callable(getattr(ReversaOrchestrator, "rename_reversa_identity", None)), \
        "o substituto entregue (rename_reversa_identity) precisa existir"


def test_update_all_separa_reanalise_rapida_de_re_completa(monkeypatch):
    """`update_all` faz a reanálise rápida; a RE completa fica atrás de `AUTO_REVERSA`."""
    import inspect
    import backend.app as app_module

    fonte = inspect.getsource(app_module.update_all_runner)

    assert "AUTO_REVERSA" in fonte, "update_all não gateia a Engenharia Reversa"
    posicao_gate = fonte.index("if _AUTO_REVERSA_UA:")
    posicao_pipeline = fonte.index("execute_full_pipeline")
    assert posicao_gate < posicao_pipeline, \
        "o pipeline pesado precisa estar DENTRO do gate AUTO_REVERSA"

    from backend.config import AUTO_REVERSA
    assert AUTO_REVERSA is False, \
        "default do produto é reanálise rápida (RE completa é opt-in)"


def test_accept_update_auto_aceita_quando_auto_reversa_true(tmp_path: Path, monkeypatch):
    """Com `AUTO_REVERSA=true`, a atualização detectada não gera pendência."""
    import backend.app as app_module
    import backend.config as config

    db_module, Session = db_isolado(tmp_path, monkeypatch, nome="auto.db")
    rid = add_repo(Session, db_module, url="https://github.com/acme/x", nome="x",
                   hash_ultimo_commit="antigo")

    monkeypatch.setattr(config, "AUTO_REVERSA", True)
    monkeypatch.setattr(app_module, "get_latest_commit", lambda url: "novo")
    monkeypatch.setattr(app_module, "get_commits_since", lambda url, prev: ["c1: feat"])
    monkeypatch.setattr(app_module, "read_local_context", lambda base_path=None: {})
    monkeypatch.setattr(app_module, "analyze_updates", lambda nome, commits, ctx: {
        "data": {"resumo_mudancas": "x", "impacto_nos_projetos": "y", "acao_recomendada": "z"}})

    class _OrchFalso:
        sdd_base = tmp_path / "sdd"
        chamadas: list = []

        def execute_full_pipeline(self, *a, **k):
            _OrchFalso.chamadas.append((a, k))
            return {"status": "Sucesso"}

    import backend.reversa_orchestrator as ro
    _OrchFalso.sdd_base.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(ro, "get_default_orchestrator", lambda: _OrchFalso())

    app_module.check_updates_runner("task-auto-tdd")

    db = Session()
    try:
        repo = db.query(db_module.RepositorioAnalisado).filter_by(id=rid).first()
        assert bool(repo.update_pendente) is False, \
            "com AUTO_REVERSA=true a RE roda sozinha — não pode ficar pendência"
        assert repo.hash_ultimo_commit == "novo"
    finally:
        db.close()
    assert _OrchFalso.chamadas, "AUTO_REVERSA=true deveria disparar o pipeline"


# =====================================================================
# Supersessões — nomes do documento cujo teste foi RENOMEADO
# porque a implementação mudou depois de registrado
# =====================================================================
#
# Cinco nomes do documento não existem mais como função em lugar nenhum: o
# comportamento que descreviam foi substituído e o teste correspondente foi
# reescrito com outro nome. Reintroduzi-los como estavam gravaria contrato
# OBSOLETO na suíte. Em vez disso, cada teste abaixo trava os dois lados da
# supersessão: o contrato NOVO vale e o ANTIGO não voltou.

def test_warmup_llm_async_chama_call_ollama_text():
    """SUPERSEDIDO por `test_sprint28_perf.py::test_warmup_llm_async_dispara_http_direto`.

    A Sprint 40.2 tirou o warmup de dentro de `_call_ollama_text` justamente
    porque ele segurava o `_llm_lock` durante o cold-start de um modelo 32B
    (30-300s), travando todos os endpoints LLM. Hoje o warmup faz HTTP DIRETO.
    """
    import inspect
    import backend.app as app_module

    fonte = inspect.getsource(app_module._warmup_llm_async)
    # Descarta a docstring: ela CITA o caminho antigo ao explicar por que ele saiu.
    corpo = fonte.replace(app_module._warmup_llm_async.__doc__ or "", "")

    assert "_call_ollama_text" not in corpo, \
        "regressão: o warmup voltou a passar pelo caminho que segura o _llm_lock"
    assert "requests" in corpo and "keep_alive" in corpo, \
        "o warmup deve fazer HTTP direto com keep_alive"

    sucessor = (_TESTS_V1 / "test_sprint28_perf.py").read_text(encoding="utf-8")
    assert "def test_warmup_llm_async_dispara_http_direto" in sucessor, \
        "o teste sucessor sumiu — a cobertura do warmup ficou órfã"


def test_all_providers_inclui_nvidia_e_lmstudio():
    """SUPERSEDIDO por `test_sprint36_nvidia_lmstudio.py::test_all_providers_inclui_lmstudio_quarentena`.

    A Sprint 42.A criou a quarentena de prompt-injection: `all_providers()`
    passou a devolver só o que está em `LLM_ALLOWED_PROVIDERS`
    (`ollama,lmstudio,openrouter`). NVIDIA continua registrada, mas fora do
    registry ativo — o catálogo completo é `all_providers_unfiltered()`.
    """
    from backend.llm_providers import all_providers, all_providers_unfiltered

    completo = all_providers_unfiltered()
    assert {"nvidia", "lmstudio"}.issubset(set(completo)), \
        "NVIDIA/LM Studio saíram do catálogo completo"
    assert len(completo) == 7, f"catálogo deveria ter 7 providers: {sorted(completo)}"

    ativos = all_providers()
    assert "lmstudio" in ativos
    assert "nvidia" not in ativos, "NVIDIA está quarentenada por padrão (Sprint 42.A)"


def test_get_provider_resolve_nvidia_e_lmstudio():
    """SUPERSEDIDO por `test_get_provider_resolve_lmstudio_e_bloqueia_nvidia`.

    `get_provider` passou a ser a porta da quarentena: devolve `None` para
    provider fora da allowlist, como se ele não existisse.
    """
    from backend.llm_providers import all_providers_unfiltered, get_provider

    assert get_provider("lmstudio") is not None
    assert get_provider("nvidia") is None, "quarentena não pode deixar NVIDIA passar"
    assert all_providers_unfiltered()["nvidia"].name == "nvidia", \
        "a classe continua existindo — só não entra na chain"


def test_chain_default_inclui_nvidia_e_lmstudio_em_ordem(monkeypatch):
    """SUPERSEDIDO por `test_chain_default_inclui_lmstudio_em_ordem`.

    A ordem default (`LLM_PROVIDER_ORDER`) não pode conter provider
    quarentenado — a chain é filtrada pela allowlist antes de ser usada.
    """
    import backend.llm_analyzer as la
    import backend.llm_providers as lp

    monkeypatch.setattr(la, "LLM_PROVIDER_PIN", "")
    monkeypatch.setattr(la, "LLM_PROVIDER_ORDER", "nvidia,openrouter,ollama,lmstudio")
    monkeypatch.setattr(lp, "OPENROUTER_API_KEY", "sk-or-teste")

    chain = la._resolve_provider_chain(local_model_hint=False)

    assert "nvidia" not in chain, f"provider quarentenado entrou na chain: {chain}"
    assert "ollama" in chain
    assert chain.index("openrouter") < chain.index("ollama"), \
        "a ordem configurada deve ser respeitada entre os providers permitidos"


def test_endpoint_llm_providers_retorna_7_providers(monkeypatch):
    """SUPERSEDIDO por `test_endpoint_llm_providers_retorna_3_providers_quarentena`.

    O endpoint lista o registry ATIVO. Com a quarentena default são 3
    (ollama, openrouter, lmstudio) — não os 7 do catálogo.
    """
    _rede_offline(monkeypatch)

    resp = cliente().get("/api/llm/providers")

    assert resp.status_code == 200, resp.text
    nomes = {p["name"] for p in resp.json()["providers"]}
    assert nomes == {"ollama", "openrouter", "lmstudio"}, \
        f"registry ativo divergiu da allowlist da quarentena: {nomes}"
    assert "nvidia" not in nomes


def test_model_router_verifier_no_tier_review(monkeypatch):
    """SUPERSEDIDO por `test_model_router_verify.py` (4 testes).

    A Sprint 57 deu ao Verifier um tier PRÓPRIO (`MODELO_REVERSA_VERIFY`), para
    que o checador adversarial seja de outra FAMÍLIA de modelo e não herde o
    ponto cego do gerador. Sem essa env setada, ele continua caindo no tier
    REVIEW — que é exatamente o contrato registrado na Sprint 49.
    """
    from backend.model_router import modelo_para_agente, modelo_review

    monkeypatch.delenv("MODELO_REVERSA_VERIFY", raising=False)
    monkeypatch.setenv("MODELO_REVERSA_REVIEW", "deepseek-r1:32b")

    assert modelo_para_agente("verifier") == modelo_review() == "deepseek-r1:32b", \
        "sem VERIFY setado, o Verifier tem de cair no tier REVIEW (contrato Sprint 49)"

    monkeypatch.setenv("MODELO_REVERSA_VERIFY", "mistral-small:24b")
    assert modelo_para_agente("verifier") == "mistral-small:24b", \
        "com VERIFY setado, o tier próprio (Sprint 57) vence"
    assert modelo_para_agente("reviewer") == "deepseek-r1:32b", \
        "o tier VERIFY não pode vazar para os outros agentes"
