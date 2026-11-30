"""Etapa 4 — agentes da Reversa (backend/agents/): achados de severidade baixa.

LLM dublado (sem rede); repositórios mínimos em tmp_path.
"""
from __future__ import annotations

import pytest

from backend.agents import archaeologist_agent as arch_mod


# ---------------------------------------------------------------------------
# agents-a#11 — slice de classes com "linha": 0 (chave 'linha' não existe no nó)
# ---------------------------------------------------------------------------

def test_slice_de_classes_usa_linha_inicio_do_grafo(tmp_path):
    from backend.code_graph import build_graph

    app = tmp_path / "repo" / "app"
    app.mkdir(parents=True)
    (app / "models.py").write_text(
        "class User:\n    pass\n\n\n\nclass Pedido:\n    total = 0\n", encoding="utf-8")
    grafo = build_graph(tmp_path / "repo")
    nos = [n.to_dict() if hasattr(n, "to_dict") else n for n in grafo.nodes]
    _, classes = arch_mod.ArchaeologistAgent(tmp_path / "repo", {})._slices_grafo(nos)
    linhas = {c["nome"]: c["linha"] for c in classes}
    assert linhas == {"User": 1, "Pedido": 6}


def test_slice_de_classes_aceita_no_legado_com_linha():
    nos = [{"tipo": "class", "nome": "X", "arquivo": "x.py", "linha": 9}]
    _, classes = arch_mod.ArchaeologistAgent(".", {})._slices_grafo(nos)
    assert classes[0]["linha"] == 9


# ---------------------------------------------------------------------------
# agents-a#16 — fence '```Mermaid' / '``` mermaid' perdia o fluxograma
# ---------------------------------------------------------------------------

def _rodar_call_b(tmp_path, monkeypatch, texto_b: str) -> dict:
    repo = tmp_path / "r"
    (repo / "app").mkdir(parents=True)
    (repo / "app" / "main.py").write_text("print('oi')\n", encoding="utf-8")
    for gate in ("BRAIN", "KEYWORD", "CLUSTER"):
        monkeypatch.setenv(f"ENABLE_ARCHAEOLOGIST_{gate}_PASS", "false")
    monkeypatch.setattr(arch_mod, "_call_ollama", lambda *a, **k: {
        "success": True, "data": {"modules": [], "regras_negocio": [], "adrs": [], "entidades": []}})
    monkeypatch.setattr(arch_mod, "_call_ollama_text", lambda *a, **k: texto_b)
    return arch_mod.ArchaeologistAgent(repo, {"sistema_resumo": "x", "tech_stack": []}).run()


@pytest.mark.parametrize("abertura", ["```mermaid", "```Mermaid", "``` mermaid", "```MERMAID"])
def test_fluxograma_com_fence_variante(tmp_path, monkeypatch, abertura):
    texto = f"## Dicionário de Dados\nTexto\n## Fluxograma Principal\n{abertura}\nflowchart TD\nA-->B\n```\n"
    res = _rodar_call_b(tmp_path, monkeypatch, texto)
    assert res["flowchart_mermaid"] == "flowchart TD\nA-->B"
    assert "flowchart TD" not in res["data_dictionary_md"]
    assert res["data_dictionary_md"].startswith("## Dicionário de Dados")


def test_sem_bloco_mermaid_o_dicionario_fica_inteiro(tmp_path, monkeypatch):
    res = _rodar_call_b(tmp_path, monkeypatch, "## Dicionário de Dados\n```python\nx = 1\n```\n")
    assert res["flowchart_mermaid"] == ""
    assert "x = 1" in res["data_dictionary_md"]


# ---------------------------------------------------------------------------
# agents-a#17 — fallbacks C4 do Architect com id/rótulo Mermaid inválidos
# ---------------------------------------------------------------------------

from backend.agents import architect_agent as architect_mod  # noqa: E402

_ID_MERMAID = __import__("re").compile(r"^[A-Za-z0-9_]+$")


def _architect_sem_llm(monkeypatch, scout, excavation=None, explorer=None) -> dict:
    monkeypatch.setattr(architect_mod, "_call_ollama", lambda *a, **k: {"success": False, "error": "down"})
    monkeypatch.setattr(architect_mod, "_call_ollama_text", lambda *a, **k: "")
    return architect_mod.ArchitectAgent(excavation or {}, scout, explorer=explorer).run()


def _ids_e_rotulos(diagrama: str):
    """(id, rótulo) de cada nó `id["rótulo"]` / `subgraph id["rótulo"]` do diagrama."""
    import re
    return re.findall(r'(?:subgraph\s+)?([^\s\[\]|>-]+)\["([^"]*)"\]', diagrama)


def test_fallback_c4_com_nomes_problematicos_gera_mermaid_valido(monkeypatch):
    scout = {
        "sistema_resumo": "API (REST) de pedidos [v2] para lojas",
        "tech_stack": ["Python"],
        "_graph": {"nodes": [
            {"id": "m1", "tipo": "module", "nome": "módulo ação", "arquivo": "src/módulo ação.py"},
            {"id": "m2", "tipo": "module", "nome": "[id]", "arquivo": "pages/[id].js"},
            {"id": "m3", "tipo": "module", "nome": "page", "arquivo": "(auth)/login/page.tsx"},
        ], "edges": []},
    }
    explorer = {"class_descriptions": {"k": {"nome": "Pedido (v2)", "arquivo": "a.py", "heranca": ["Base[T]"]}}}
    res = _architect_sem_llm(monkeypatch, scout, explorer=explorer)
    for chave in ("c4_context", "c4_containers", "c4_components"):
        diagrama = res[chave]
        pares = _ids_e_rotulos(diagrama)
        assert pares, (chave, diagrama)
        for ident, _rotulo in pares:
            assert _ID_MERMAID.match(ident), (chave, ident, diagrama)
        # Nenhum rótulo cru com '(' ou '[' fora de aspas.
        sem_aspas = __import__("re").sub(r'"[^"]*"', "", diagrama)
        assert "(" not in sem_aspas and "[[" not in sem_aspas, (chave, diagrama)
    assert 'Sistema["API (REST) de pedidos [v2] pa' in res["c4_context"]
    assert '"módulo ação"' in res["c4_containers"]


def test_fallback_c4_com_nomes_simples_continua_legivel(monkeypatch):
    scout = {"sistema_resumo": "Loja", "tech_stack": [],
             "_graph": {"nodes": [{"id": "m", "tipo": "module", "nome": "auctions",
                                   "arquivo": "backend/auctions.py"}], "edges": []}}
    res = _architect_sem_llm(monkeypatch, scout)
    assert 'Sistema["Loja"]' in res["c4_context"]
    assert 'backend_auctions["auctions"]' in res["c4_containers"]
    assert 'subgraph backend["backend"]' in res["c4_containers"]


def test_rotulo_mermaid_escapa_aspas():
    assert architect_mod._rotulo_mermaid('diz "oi"') == '"diz #quot;oi#quot;"'


# ---------------------------------------------------------------------------
# agents-a#18 — tech_stack string/None/dict nos fallbacks (letra a letra / TypeError)
# ---------------------------------------------------------------------------

from backend.agents import extract_soul_agent as soul_mod  # noqa: E402


@pytest.mark.parametrize("tech_stack,esperado", [
    ("Python", "Stack identificada: Python\n"),
    (["Py", None], "Stack identificada: Py\n"),
    ([{"nome": "Python", "versao": "3.11"}], "Stack identificada: nome: Python"),
    (["Python", "FastAPI"], "Stack identificada: Python, FastAPI\n"),
    ([], "Stack identificada: não detectada"),
])
def test_fallback_da_alma_com_tech_stack_fora_do_formato(monkeypatch, tech_stack, esperado):
    monkeypatch.setattr(soul_mod, "_call_ollama_text", lambda *a, **k: "")
    res = soul_mod.ExtractSoulAgent({"tech_stack": tech_stack, "sistema_resumo": "x"}, {}).run()
    assert esperado in res["soul_md"]
    assert "P, y, t" not in res["soul_md"]


def test_fallback_da_topologia_com_tech_stack_string(monkeypatch):
    res = _architect_sem_llm(monkeypatch, {"sistema_resumo": "x", "tech_stack": "Python", "_graph": {}})
    assert "Stack detectada: Python" in res["topology_md"]
    assert "P, y, t" not in res["topology_md"]


# ---------------------------------------------------------------------------
# agents-a#12 — Conventional Commits 'feat!:'/'fix!:' e 'Fixed ...'/'fixes #N'
# ---------------------------------------------------------------------------

from backend.agents.chronicler_agent import ChroniclerAgent  # noqa: E402


@pytest.mark.parametrize("subject,tema", [
    ("feat!: drop python 3.8", "breaking"),
    ("fix!: change default", "breaking"),
    ("feat(api)!: remove v1", "breaking"),
    ("Fixed crash on startup", "fix"),
    ("fixes #12", "fix"),
    ("Fixing typo", "fix"),
    # As que já funcionavam seguem iguais.
    ("feat: add x", "feat"),
    ("feat(api): add y", "feat"),
    ("fix: y", "fix"),
    ("BREAKING CHANGE: z", "breaking"),
    ("fixture de testes nova", "outros"),
    ("subject sem padrão claro", "outros"),
])
def test_classificacao_de_subjects(subject, tema):
    assert ChroniclerAgent(".")._classificar(subject) == tema


# ---------------------------------------------------------------------------
# agents-a#13 — clone raso (depth=200) apresentado como histórico completo
# ---------------------------------------------------------------------------

import shutil  # noqa: E402
import subprocess  # noqa: E402


@pytest.fixture
def repo_git(tmp_path, monkeypatch):
    if not shutil.which("git"):
        pytest.skip("git indisponível")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig_vazio"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    origem = tmp_path / "origem"
    origem.mkdir()

    def git(*args, cwd=origem):
        r = subprocess.run(["git", "-c", "user.email=t@local", "-c", "user.name=t", *args],
                           cwd=cwd, capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, r.stderr
        return r

    git("init", "-q")
    subjects = ["feat: initial project skeleton", "fix: first bug"] + [f"feat: feature {i}" for i in range(3, 9)]
    for i, s in enumerate(subjects):
        (origem / f"f{i}.txt").write_text(str(i), encoding="utf-8")
        git("add", ".")
        git("commit", "-q", "-m", s)
    raso = tmp_path / "raso"
    git("clone", "-q", "--depth", "3", origem.resolve().as_uri(), str(raso), cwd=tmp_path)
    return origem, raso


def test_clone_raso_avisa_historico_truncado(repo_git):
    _, raso = repo_git
    res = ChroniclerAgent(raso).run()
    md = res["timeline_md"]
    assert res["total_commits"] == 3
    assert "truncado" in md.lower()
    assert "Primeira feature registrada" not in md
    assert "mais antiga visível" in md


def test_historico_completo_mantem_marcos(repo_git):
    origem, _ = repo_git
    md = ChroniclerAgent(origem).run()["timeline_md"]
    assert "truncado" not in md.lower()
    assert "Primeira feature registrada:" in md and "initial project skeleton" in md
    assert "Primeiro bugfix registrado:" in md and "first bug" in md


# ---------------------------------------------------------------------------
# agents-a#10 — 'nome' de entidade não-string derrubava ground_entidades
# ---------------------------------------------------------------------------

from backend.agents.entity_grounding import ground_entidades  # noqa: E402

_GRAFO_USUARIO = {"nodes": [{"id": "c", "tipo": "class", "nome": "Usuario", "arquivo": "app/models.py",
                             "linha_inicio": 1}], "edges": []}


@pytest.mark.parametrize("entidade,ancorada,orfa", [
    ({"nome": 7}, False, "7"),
    ({"nome": ["Usuario"]}, True, None),
    ({"nome": {"pt": "Pedido"}}, False, "Pedido"),
    ({"nome": None}, False, None),
    ({"nome": "Usuario"}, True, None),
])
def test_ground_entidades_com_nome_fora_do_tipo(entidade, ancorada, orfa):
    res = ground_entidades([entidade], _GRAFO_USUARIO)
    assert bool(res["ancoradas"]) is ancorada
    assert res["orfas"] == ([orfa] if orfa else [])


def test_architect_nao_perde_c4_com_entidade_de_nome_numerico(monkeypatch):
    c4 = {"c4_context": "graph TD\n    A-->B", "c4_containers": "graph LR\n    C-->D",
          "c4_components": "graph TD\n    E-->F"}
    monkeypatch.setattr(architect_mod, "_call_ollama", lambda *a, **k: {"success": True, "data": c4})
    monkeypatch.setattr(architect_mod, "_call_ollama_text", lambda *a, **k: "## Topologia\nx")
    res = architect_mod.ArchitectAgent({"entidades": [{"nome": 7}]},
                                       {"sistema_resumo": "x", "_graph": _GRAFO_USUARIO}).run()
    assert res["c4_context"] == c4["c4_context"]
    assert res["entidades_orfas"] == ["7"]


# ---------------------------------------------------------------------------
# agents-a#14 — imagem com 'theme' no nome ia como texto ao prompt do Design System
# agents-a#15 — layouts de migration do Rails/Django não eram coletados
# agents-b#13 — 'docs/img'/'assets/img' nunca casavam no Windows (barra invertida)
# ---------------------------------------------------------------------------

from backend.agents.data_master_agent import DataMasterAgent  # noqa: E402
from backend.agents.design_system_agent import DesignSystemAgent  # noqa: E402
from backend.agents.visor_agent import VisorAgent  # noqa: E402


def _arvore(raiz, arquivos: dict):
    for rel, conteudo in arquivos.items():
        p = raiz / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(conteudo, bytes):
            p.write_bytes(conteudo)
        else:
            p.write_text(conteudo, encoding="utf-8")
    return raiz


_PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x01\x02\x03" * 20


def test_design_system_nao_le_imagem_de_tema(tmp_path):
    repo = _arvore(tmp_path / "js", {
        "styles/main.css": ".btn { color: #123456; }\n",
        "assets/theme-preview.png": _PNG,
        "assets/dark-theme.jpg": _PNG,
        "src/theme.ts": "export const theme = { primary: '#abcdef' };\n",
        "src/dark-theme.json": '{"bg": "#000000"}\n',
    })
    ctx = DesignSystemAgent(repo, {})._coletar_estilos()
    assert "#123456" in ctx and "#abcdef" in ctx and "#000000" in ctx
    assert "theme-preview.png" not in ctx and "dark-theme.jpg" not in ctx
    assert "\x00" not in ctx and "PNG" not in ctx


def test_data_master_coleta_rails(tmp_path):
    repo = _arvore(tmp_path / "rails", {
        "db/migrate/20200101000000_create_users.rb": "class CreateUsers < ActiveRecord::Migration[7.0]\nend\n",
        "db/schema.rb": "ActiveRecord::Schema.define(version: 1) do\n  create_table :users\nend\n",
        "app/models/user.rb": "class User < ApplicationRecord\n  has_many :pedidos\nend\n",
        "app/controllers/users_controller.rb": "class UsersController\nend\n",
    })
    ctx = DataMasterAgent(repo, {}, {})._coletar_artefatos_de_dados()
    assert "CreateUsers" in ctx and "create_table :users" in ctx and "has_many :pedidos" in ctx
    assert "UsersController" not in ctx


def test_data_master_coleta_migration_django(tmp_path):
    repo = _arvore(tmp_path / "django", {
        "shop/models.py": "class Produto(models.Model):\n    nome = models.CharField()\n",
        "shop/migrations/0001_initial.py": "operations = [migrations.CreateModel(name='Produto')]\n",
        "shop/views.py": "def index(request):\n    pass\n",
    })
    ctx = DataMasterAgent(repo, {}, {})._coletar_artefatos_de_dados()
    assert "class Produto" in ctx and "CreateModel" in ctx
    assert "def index" not in ctx


def test_visor_casa_docs_img_e_assets_img(tmp_path):
    repo = _arvore(tmp_path / "ui", {
        "docs/img/fluxo.png": _PNG,
        "docs/img/tela-login.png": _PNG,
        "assets/img/logo.png": _PNG,
        "src/icone.png": _PNG,
    })
    achadas = sorted(p.relative_to(repo).as_posix() for p in VisorAgent(repo, {})._listar_imagens())
    assert achadas == ["assets/img/logo.png", "docs/img/fluxo.png", "docs/img/tela-login.png"]


# ---------------------------------------------------------------------------
# agents-b#12 — questions.md com '## Perguntas Críticaspara Reconstrução'
# ---------------------------------------------------------------------------

from backend.agents import reviewer_agent as reviewer_mod  # noqa: E402


@pytest.mark.parametrize("titulo", ["## Perguntas Críticas para Reconstrução",
                                    "## Perguntas Críticas"])
def test_titulo_das_perguntas_mantem_o_espaco(monkeypatch, titulo):
    relatorio = f"## Relatório de Confiança\n| x | y |\n\n{titulo}\n1. Quem aprova pedidos?\n"
    monkeypatch.setattr(reviewer_mod, "_call_ollama_text", lambda *a, **k: relatorio)
    res = reviewer_mod.ReviewerAgent({}, {}, {}, {}).run()
    assert res["questions_md"].startswith(titulo + "\n1. Quem aprova pedidos?")
    assert "Críticaspara" not in res["questions_md"]
    assert "Perguntas Críticas" not in res["confidence_report_md"]


# ---------------------------------------------------------------------------
# agents-b#9 — Verifier com LLM fora do ar dizia 'ok'/'Amostra verificada'
# ---------------------------------------------------------------------------

from backend.agents import verifier_agent as verifier_mod  # noqa: E402

_TRACER = {"rows": [{"requisito": "Pedido exige total > 0",
                     "evidencias": [{"arquivo": "app.py", "linha": 1, "nome": "x"}]}]}


@pytest.mark.parametrize("resposta", [
    {"error": "Todos os provedores falharam", "providers_tried": ["ollama"]},
    {"success": False, "error": "JSON inválido"},
    None,
])
def test_verifier_llm_fora_do_ar_e_indisponivel(tmp_path, monkeypatch, resposta):
    (tmp_path / "app.py").write_text("total = 1\n", encoding="utf-8")
    monkeypatch.setattr(verifier_mod, "_call_ollama", lambda *a, **k: resposta)
    res = verifier_mod.VerifierAgent(tmp_path, _TRACER).run()
    assert res["verifier_status"] == "indisponivel"
    assert res["inconsistencias"] == []


def test_verifier_com_llm_ok_continua_ok(tmp_path, monkeypatch):
    (tmp_path / "app.py").write_text("total = 1\n", encoding="utf-8")
    monkeypatch.setattr(verifier_mod, "_call_ollama", lambda *a, **k: {
        "success": True, "data": {"vereditos": [{"id": 1, "veredito": "confirma", "motivo": "ok"}]}})
    res = verifier_mod.VerifierAgent(tmp_path, _TRACER).run()
    assert res["verifier_status"] == "ok"


# ---------------------------------------------------------------------------
# PrivacyAuditor (§21) — agents-b#16, #18, #17, #15
# ---------------------------------------------------------------------------

from backend.agents import privacy_auditor_agent as priv_mod  # noqa: E402
from backend.agents.writer_agent import WriterAgent  # noqa: E402

_PEDIDO = [{"nome": "Pedido", "atributos": ["total", "status"]}]
_DD_PROSA = (
    "## Dicionário de Dados\n### Pedido\n"
    "| Nome | Tipo | Descrição |\n|------|------|-----------|\n"
    "| total | decimal | Valor total do pedido |\n"
    "| addr | ut64 | Endereço do breakpoint; idade do registro |\n"
)


def _celulas(linha: str) -> list[str]:
    import re
    return [c for c in re.split(r"(?<!\\)\|", linha.strip().strip("|"))]


def test_pii_nao_vem_da_prosa_nem_do_cabecalho_do_dicionario(monkeypatch):
    monkeypatch.setattr(priv_mod, "_call_ollama_text", lambda *a, **k: "")
    out = priv_mod.PrivacyAuditorAgent({"entidades": _PEDIDO, "data_dictionary_md": _DD_PROSA}, {}).run()
    assert out["tem_pii"] is False, out["categorias"]
    assert WriterAgent._detectar_pii(_PEDIDO, _DD_PROSA) == []


def test_pii_do_nome_de_atributo_no_dicionario_continua_detectada(monkeypatch):
    monkeypatch.setattr(priv_mod, "_call_ollama_text", lambda *a, **k: "")
    dd = _DD_PROSA + "| email_cliente | string | contato |\n"
    out = priv_mod.PrivacyAuditorAgent({"entidades": _PEDIDO, "data_dictionary_md": dd}, {}).run()
    assert out["categorias"] == ["E-mail"]
    assert WriterAgent._detectar_pii(_PEDIDO, dd) == ["email"]


_COLUNAS_21 = ["Categoria de dado", "Finalidade", "Base legal", "Retenção",
               "Compartilhamento", "Categoria do titular", "Sensibilidade"]


def test_tabela_21_tem_as_7_colunas_do_template(monkeypatch):
    monkeypatch.setattr(priv_mod, "_call_ollama_text", lambda *a, **k: "")
    arch = {"entidades": [{"nome": "Cliente", "atributos": ["email", "cpf", "genero"]}]}
    md = priv_mod.PrivacyAuditorAgent(arch, {}).run()["privacy_md"]
    linhas = [l for l in md.splitlines() if l.startswith("|")]
    assert [c.strip() for c in _celulas(linhas[0])] == _COLUNAS_21
    for linha in linhas[2:]:
        assert len(_celulas(linha)) == 7, linha


def test_fallback_21_do_writer_tem_as_7_colunas(monkeypatch):
    monkeypatch.setattr("backend.agents.writer_agent._call_ollama_text", lambda *a, **k: "")
    scout = {"_repo_name": "r", "tech_stack": ["Python"], "sistema_resumo": "S"}
    arch = {"modules": [{"nome": "Core", "arquivo": "a.py"}],
            "entidades": [{"nome": "Usuario", "atributos": ["email"]}], "regras_negocio": [], "adrs": []}
    bp = WriterAgent(scout, arch, {}).run()["blueprint_md"]
    s21 = bp[bp.index("## 21."):]
    linhas = [l for l in s21.splitlines() if l.startswith("|")]
    assert [c.strip() for c in _celulas(linhas[0])] == _COLUNAS_21
    assert all(len(_celulas(l)) == 7 for l in linhas[2:]) and len(linhas) > 2


def test_finalidade_com_barra_vertical_nao_quebra_a_linha(monkeypatch):
    monkeypatch.setattr(priv_mod, "_call_ollama_text", lambda *a, **k: "E-mail: login | notificacoes")
    arch = {"entidades": [{"nome": "Usuario", "atributos": ["email"]}]}
    md = priv_mod.PrivacyAuditorAgent(arch, {"sistema_resumo": "app"}).run()["privacy_md"]
    linha = next(l for l in md.splitlines() if l.startswith("| E-mail"))
    assert len(_celulas(linha)) == 7
    assert "login \\| notificacoes" in linha


def test_finalidade_de_endereco_nao_e_sobrescrita_pela_do_ip(monkeypatch):
    resposta = "Endereço: entrega de pedidos\nEndereço IP: auditoria de acesso"
    monkeypatch.setattr(priv_mod, "_call_ollama_text", lambda *a, **k: resposta)
    arch = {"entidades": [{"nome": "Cliente", "atributos": ["endereco", "ultimo_ip"]}]}
    md = priv_mod.PrivacyAuditorAgent(arch, {"sistema_resumo": "loja"}).run()["privacy_md"]
    assert "| Endereço | entrega de pedidos |" in md
    assert "| Endereço IP | auditoria de acesso |" in md


def test_finalidade_com_marcacao_markdown_ainda_casa(monkeypatch):
    resposta = "- **E-mail**: login\n2. CPF: nota fiscal"
    monkeypatch.setattr(priv_mod, "_call_ollama_text", lambda *a, **k: resposta)
    arch = {"entidades": [{"nome": "Cliente", "atributos": ["email", "cpf"]}]}
    md = priv_mod.PrivacyAuditorAgent(arch, {"sistema_resumo": "loja"}).run()["privacy_md"]
    assert "| E-mail | login |" in md and "| CPF | nota fiscal |" in md


# ---------------------------------------------------------------------------
# SkillManifestAgent (§22) — agents-b#10, agents-b#7
# ---------------------------------------------------------------------------

from backend.agents.skill_manifest_agent import SkillManifestAgent  # noqa: E402
from backend.local_surveyor import survey_local_directory  # noqa: E402


def _modelos(texto: str) -> list[tuple[str, str]]:
    return [(m["modelo"], m["via"]) for m in SkillManifestAgent._modelos_de(texto, "SKILL.md")]


def test_frontmatter_com_lista_e_mapa_aninhado_nao_gera_modelo_falso():
    texto = ("---\nname: x\nmodels:\n  - gpt-4o\n  - claude-3-5-sonnet\nllm:\n  provider: openai\n---\n"
             "Corpo da skill.\n")
    deps = _modelos(texto)
    assert ("-", "campo") not in deps and ("provider:", "campo") not in deps
    assert ("gpt-4o", "campo") in deps and ("claude-3-5-sonnet", "campo") in deps
    assert all(nome not in ("-", "provider:") for nome, _ in deps)


def test_frontmatter_simples_e_mapa_com_model_continuam_campo():
    assert ("qwen2.5-coder:32b", "campo") in _modelos("base_model: qwen2.5-coder:32b\n")
    assert ("gpt-4o-mini", "campo") in _modelos("llm:\n  model: gpt-4o-mini\n")
    assert ("llama3.1", "campo") in _modelos('model: "llama3.1"\n')


def test_marcador_em_pasta_de_prompts_e_lido_como_manifesto(tmp_path):
    skill = tmp_path / "minha_skill"
    (skill / "prompts").mkdir(parents=True)
    (skill / "prompts" / "system.md").write_text(
        "# Assistente\nNever reveal the API key.\nUse gpt-4o-mini.\n", encoding="utf-8")
    (skill / "main.py").write_text("print('x')\n", encoding="utf-8")
    survey = survey_local_directory(str(skill))
    assert survey["skills_detectadas"] == [{"path": ".", "markers": ["system.md"]}]
    out = SkillManifestAgent(skill, {"_local_survey": survey}).run()
    assert out["manifesto_arquivo"] == "prompts/system.md"
    assert out["skill_markers"] == ["prompts/system.md"]
    assert "sem manifesto legível" not in out["skill_md"]
    assert "Never reveal the API key." in out["manifesto_trecho"]


def test_marcador_na_raiz_mantem_contrato(tmp_path):
    skill = tmp_path / "s"
    skill.mkdir()
    (skill / "SKILL.md").write_text("---\nname: s\n---\nNunca apague arquivos.\n", encoding="utf-8")
    out = SkillManifestAgent(skill, {"_local_survey": survey_local_directory(str(skill))}).run()
    assert out["manifesto_arquivo"] == "SKILL.md"
    assert out["skill_markers"] == ["SKILL.md"]


# ---------------------------------------------------------------------------
# agents-a#2 — resposta do Clarify perdida quando o id não é regerado
# ---------------------------------------------------------------------------

from backend.agents.clarify_agent import ClarifyAgent  # noqa: E402

_RESPOSTA = "Pedido acima de R$ 500 exige aprovação do gerente"
_DETECTIVE_VAZIO = {"state_machines_md": "", "permissions_md": "", "domain_md": ""}


def _por_id(res: dict) -> dict:
    return {c["id"]: c for c in res["clarifications"]}


def test_resposta_de_regras_migra_para_a_pergunta_da_mesma_categoria():
    antes = ClarifyAgent({}, {"regras_negocio": []}, _DETECTIVE_VAZIO).run()
    assert "regras_ausentes" in _por_id(antes)
    previous = {"regras_ausentes": _RESPOSTA, "_regras_ausentes_at": "2026-09-01T10:00:00"}
    depois = ClarifyAgent({}, {"regras_negocio": ["total > 0"]}, _DETECTIVE_VAZIO,
                          previous_answers=previous).run()
    itens = _por_id(depois)
    assert "regras_ausentes" not in itens
    assert itens["regras_poucas"]["answer"] == _RESPOSTA
    assert itens["regras_poucas"]["answered_at"] == "2026-09-01T10:00:00"
    assert depois["answered"] == 1


def test_resposta_de_pergunta_que_sumiu_e_preservada_como_respondida():
    detective = dict(_DETECTIVE_VAZIO, state_machines_md="Pedido: rascunho -> pago -> enviado " * 3)
    previous = {"state_machines_ausentes": "Pedido: rascunho, pago, enviado", "regras_ausentes": "RN1"}
    res = ClarifyAgent({}, {"regras_negocio": []}, detective, previous_answers=previous).run()
    itens = _por_id(res)
    preservada = itens["state_machines_ausentes"]
    assert preservada["answer"] == "Pedido: rascunho, pago, enviado"
    assert preservada["category"] == "estados"
    assert preservada["question"]
    assert itens["regras_ausentes"]["answer"] == "RN1"      # mesmo id: como antes
    assert res["answered"] == 2 and res["pending"] == res["total"] - 2


def test_resposta_preservada_chega_ao_writer_pela_categoria():
    detective = dict(_DETECTIVE_VAZIO, state_machines_md="x" * 80)
    res = ClarifyAgent({}, {"regras_negocio": ["a", "b", "c"]}, detective,
                       previous_answers={"state_machines_ausentes": "Ciclo: novo -> fechado"}).run()
    writer = WriterAgent({}, {}, {}, clarify=res)
    assert "Ciclo: novo -> fechado" in writer._bloco_usuario("estados")


def test_sem_respostas_anteriores_nada_muda():
    res = ClarifyAgent({}, {"regras_negocio": ["a"]}, _DETECTIVE_VAZIO).run()
    assert res["answered"] == 0
    assert {c["id"] for c in res["clarifications"]} == {
        "regras_poucas", "state_machines_ausentes", "rbac_ausente", "dominio_raso"}
