"""Etapa 3 — TracerAgent (matriz de rastreabilidade) e VerifierAgent.

agents-b#3: a lista de stop-words de PROSA (usuario/sistema/dados) era aplicada ao
NOME de entidade — 'Usuario' virava órfã mesmo com a classe no grafo — e 'Usuário'
não casava 'Usuario' (sem remoção de acento). O Writer (grounding) ancorava; o
Tracer acusava "possível alucinação" e custava 3 pontos no §19 e no Reviewer.
agents-b#2: a citação que o prompt do Archaeologist pede ('(arquivo: x.py, linha
3)') entrava no matching: 'arquivo'/'linha' casavam ler_arquivo/contar_linha e o
diretório citado casava por caminho — regra alucinada contava como coberta.
agents-b#14: termos RBAC truncados no 1º acento ('Sessão'→'Sess'), bullets de
TODAS as seções viravam papel ('JWT') e papel entre crases era perdido.

Grafos sintéticos no formato do code_graph; sem LLM.
"""
from __future__ import annotations

import pytest

from backend.agents.tracer_agent import TracerAgent


def _node(nome, tipo="class", arquivo="app/models.py", linha=1):
    return {"id": f"{tipo}:{arquivo}:{nome}", "tipo": tipo, "nome": nome, "arquivo": arquivo, "linha": linha}


def _rows(scout, archaeologist, detective=None) -> dict:
    return {r["requisito"]: r["evidencias"] for r in TracerAgent(scout, archaeologist, detective or {}).run()["rows"]}


# ---------------------------------------------------------------------------
# agents-b#3 — entidades Usuario/Sistema/Dados sempre órfãs
# ---------------------------------------------------------------------------

GRAFO_MODELOS = {"nodes": [
    _node("Usuario", linha=3), _node("Pedido", linha=6), _node("Sistema", linha=9), _node("Dados", linha=12),
]}


@pytest.mark.parametrize("nome, linha", [
    ("Usuario", 3), ("Usuário", 3), ("Usuarios", 3), ("Sistema", 9), ("Dados", 12), ("Pedido", 6),
])
def test_entidade_com_classe_no_grafo_nao_e_orfa(nome, linha):
    rows = _rows({"_graph": GRAFO_MODELOS}, {"entidades": [{"nome": nome}]})
    evidencias = rows[f"Entidade: {nome}"]
    assert evidencias, f"{nome} ficou órfã"
    assert evidencias[0]["arquivo"] == "app/models.py" and evidencias[0]["linha"] == linha


def test_tracer_e_grounding_concordam_sobre_as_entidades():
    from backend.agents.entity_grounding import ground_entidades
    entidades = [{"nome": n} for n in ("Usuario", "Usuário", "Sistema", "Dados", "Fornecedor")]
    grounding = ground_entidades(entidades, GRAFO_MODELOS)
    res = TracerAgent({"_graph": GRAFO_MODELOS}, {"entidades": entidades}, {}).run()
    orfas_tracer = [r["requisito"].split(": ", 1)[1] for r in res["rows"] if not r["evidencias"]]
    assert orfas_tracer == grounding["orfas"] == ["Fornecedor"]


def test_entidade_fantasma_continua_orfa():
    rows = _rows({"_graph": GRAFO_MODELOS}, {"entidades": [{"nome": "NotaFiscal"}]})
    assert rows["Entidade: NotaFiscal"] == []


def test_regra_com_acento_casa_simbolo_sem_acento():
    grafo = {"nodes": [_node("validar_configuracao", tipo="function", arquivo="app/config.py", linha=7)]}
    rows = _rows({"_graph": grafo}, {"regras_negocio": ["A configuração é validada antes de salvar"]})
    assert rows["A configuração é validada antes de salvar"]


# ---------------------------------------------------------------------------
# agents-b#2 — boilerplate de citação cobria regra alucinada
# ---------------------------------------------------------------------------

GRAFO_LOJA = {"nodes": [
    _node("utils", tipo="module", arquivo="loja/utils.py"),
    _node("ler_arquivo", tipo="function", arquivo="loja/utils.py", linha=5),
    _node("contar_linha", tipo="function", arquivo="loja/utils.py", linha=9),
    _node("pagamento", tipo="module", arquivo="loja/pagamento.py"),
    _node("processar_pagamento", tipo="function", arquivo="loja/pagamento.py", linha=12),
]}
REGRA_CUPOM = "Cupom de desconto expira em 30 dias (arquivo: loja/cupom.py, linha 3)"
REGRA_FRETE = "Frete grátis acima de 200 reais (arquivo: loja/frete.py, linha 10)"


@pytest.mark.parametrize("regra", [
    REGRA_CUPOM,
    REGRA_FRETE,
    "Cupom expira em 30 dias (loja/cupom.py:3)",
    "Frete grátis acima de 200 reais [file: loja/frete.py, line 10]",
])
def test_regra_alucinada_com_citacao_continua_orfa(regra):
    rows = _rows({"_graph": GRAFO_LOJA}, {"regras_negocio": [regra]})
    assert rows[regra] == [], rows[regra]


def test_citacao_de_arquivo_que_existe_vira_evidencia_na_linha_citada():
    regra = "Pagamento recusado quando o saldo é insuficiente (arquivo: loja/pagamento.py, linha 12)"
    ev = _rows({"_graph": GRAFO_LOJA}, {"regras_negocio": [regra]})[regra]
    assert ev and ev[0]["arquivo"] == "loja/pagamento.py" and ev[0]["linha"] == 12
    assert ev[0]["via"] == "citacao"


def test_regra_sem_citacao_que_casa_simbolo_continua_coberta():
    regra = "O pagamento é processado de forma assíncrona"
    ev = _rows({"_graph": GRAFO_LOJA}, {"regras_negocio": [regra]})[regra]
    assert "processar_pagamento" in {e["nome"] for e in ev}


# ---------------------------------------------------------------------------
# agents-b#14 — termos RBAC truncados no acento e bullets de toda seção
# ---------------------------------------------------------------------------

PERMISSIONS_MD = (
    "## Papéis de Usuário\n"
    "- **Admin**: acesso total\n"
    "- Editor — edita conteúdo\n"
    "- `viewer`: só leitura\n"
    "- Moderador\n"
    "- Usuário comum\n\n"
    "## Matriz de Permissões\n"
    "| Funcionalidade | Admin | Editor |\n|---|---|---|\n| Publicar | ✅ | ❌ |\n\n"
    "## Mecanismo de Autenticação\n"
    "- JWT via header Authorization\n"
    "- Sessão expira em 30min\n"
)


def test_termos_rbac_vem_so_da_secao_de_papeis_e_sem_truncar():
    termos = TracerAgent({}, {}, {})._extrair_termos_rbac(PERMISSIONS_MD)
    assert termos == ["Admin", "Editor", "viewer", "Moderador", "Usuário"]


def test_markdown_sem_titulos_continua_sendo_lido_como_lista_de_papeis():
    assert TracerAgent({}, {}, {})._extrair_termos_rbac("- Admin\n- Gerente\n") == ["Admin", "Gerente"]


def test_papel_acentuado_ancora_na_classe_sem_acento():
    grafo = {"nodes": [_node("UsuarioComum", linha=20), _node("Admin", linha=30)]}
    rows = _rows({"_graph": grafo}, {}, {"permissions_md": PERMISSIONS_MD})
    assert rows["RBAC: Usuário"] and rows["RBAC: Admin"]
    assert not [r for r in rows if r in ("RBAC: JWT", "RBAC: Sess", "RBAC: Sessão")]


# ---------------------------------------------------------------------------
# agents-b#1 — regex da claim cortava .tsx/.jsx/.pyi para .ts/.js/.py
# ---------------------------------------------------------------------------

from backend.agents import verifier_agent as verifier_mod  # noqa: E402


@pytest.mark.parametrize("texto, esperado", [
    ("Login exige senha forte (arquivo: src/pages/Login.tsx:linha 42)", ("src/pages/Login.tsx", 42)),
    ("Botão desabilita no envio (components/Button.jsx:12)", ("components/Button.jsx", 12)),
    ("Tipos da API (api.pyi:3)", ("api.pyi", 3)),
    ("Limite de itens (arquivo: loja/carrinho.py, linha 7)", ("loja/carrinho.py", 7)),
    ("Carrega config.json na partida", (None, None)),          # .json não é código auditável
    ("Handler do worker (worker.mjs)", ("worker.mjs", None)),             # já funcionava
    ("Utilitário de índice (index.ts:5)", ("index.ts", 5)),              # já funcionava
    ("Sem citação nenhuma", (None, None)),
])
def test_ref_da_claim_preserva_extensao_e_linha(texto, esperado):
    assert verifier_mod._ref_da_claim(texto) == esperado


def test_verifier_audita_o_tsx_citado_e_nao_o_ts_homonimo(tmp_path, monkeypatch):
    (tmp_path / "src" / "pages").mkdir(parents=True)
    (tmp_path / "src" / "services").mkdir(parents=True)
    (tmp_path / "src" / "pages" / "Login.tsx").write_text(
        "\n".join(f"// linha {i}" for i in range(1, 60)) + "\n", encoding="utf-8")
    (tmp_path / "src" / "services" / "login.ts").write_text("// SERVICE ts line 1\n", encoding="utf-8")
    prompts = []

    def _json(prompt, *a, **k):
        prompts.append(prompt)
        return {"success": True, "data": {"vereditos": [{"id": 1, "veredito": "refuta", "motivo": "x"}]}}

    monkeypatch.setattr(verifier_mod, "_call_ollama", _json)
    tracer = {"rows": [{"requisito": "Login exige senha forte (arquivo: src/pages/Login.tsx:linha 42)",
                        "tipo": "Regra", "evidencias": [{"arquivo": "src/services/login.ts", "linha": 1}]}]}
    out = verifier_mod.VerifierAgent(tmp_path, tracer).run()
    assert "Evidência apontada: src/pages/Login.tsx:42" in prompts[0]
    assert "// linha 42" in prompts[0] and "SERVICE ts" not in prompts[0]
    assert out["inconsistencias"][0]["arquivo"] == "src/pages/Login.tsx"
