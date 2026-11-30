"""Etapa 4 — scripts de segurança (scripts/check_critical_secrets.py, scripts/second_model_review.py).

security#14: o hook de segredos críticos pulava a LINHA comentada inteira se ela
tivesse 'example'/'placeholder'/'fake'/'todo' em qualquer lugar — 'todo'/'todos'
(português comum) e 'api.example.com' escondiam chaves reais. Agora os padrões
rodam em toda linha e só o TRECHO casado que é ele mesmo placeholder é ignorado.

Segredos de teste montados por concatenação (o próprio hook bloquearia este
arquivo num commit se tivesse o padrão literal).
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def _carregar_script(nome: str):
    spec = importlib.util.spec_from_file_location(f"_e4_{nome}", SCRIPTS / f"{nome}.py")
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


ccs = _carregar_script("check_critical_secrets")

AWS = "AKIA" + "Z7Q4R2T6" + "Y8U0W3E5"
GH = "ghp_" + "a1B2c3D4e5F6g7H8i9J0" + "k1L2m3N4o5P6q7R8"
STRIPE = "sk_" + "live_" + "Q1w2E3r4T5y6U7i8O9p0A1s2"


def _scan(tmp_path: Path, linha: str) -> int:
    arquivo = tmp_path / "segredo.py"
    arquivo.write_text(linha + "\n", encoding="utf-8")
    return ccs.main([str(arquivo)])


# ---------------------------------------------------------------------------
# security#14
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("linha", [
    f"# chave usada por todos os servicos: {AWS}",
    f"# token de deploy para todo o time: {GH}",
    f"# TODO: remover antes do merge {GH}",
    f"# conta de todos: {STRIPE}",
    f"# fakeroot build creds {AWS}",
    f"# usado em api.example.com: {AWS}",
    f"# placeholder antigo trocado pela chave real: {AWS}",
])
def test_segredo_real_em_comentario_com_marcador_e_bloqueado(tmp_path, linha):
    assert _scan(tmp_path, linha) == 1


@pytest.mark.parametrize("linha", [
    f"KEY = \"{AWS}\"",
    f"# chave de producao: {AWS}",
    f"KEY = \"{AWS}\"  # usado por todos",
    # Fora de comentário nada mudou: até a chave de documentação bloqueia.
    "AWS_KEY = \"" + "AKIA" + "IOSFODNN7" + "EXAMPLE" + "\"",
    # Placeholder e segredo real na MESMA linha comentada: o real bloqueia.
    "# Example: " + "AKIA" + "IOSFODNN7" + "EXAMPLE" + f" -> producao: {AWS}",
])
def test_segredo_real_continua_bloqueado(tmp_path, linha):
    assert _scan(tmp_path, linha) == 1


@pytest.mark.parametrize("linha", [
    # Linha comentada cujo trecho casado é ele mesmo um placeholder: não bloqueia.
    "# Example: " + "AKIA" + "IOSFODNN7" + "EXAMPLE",
    "# DATABASE_URL=postgres://user:" + "placeholder" + "@localhost/db",
    "# token: " + "ghp_" + "x" * 36,
    "# STRIPE = \"sk_" + "live_" + "fake" + "0" * 20 + "\"",
])
def test_placeholder_no_proprio_trecho_nao_bloqueia(tmp_path, linha):
    assert _scan(tmp_path, linha) == 0


# ---------------------------------------------------------------------------
# security#18 / security#13 — scripts/second_model_review.py
# ---------------------------------------------------------------------------

smr = _carregar_script("second_model_review")

_DIFF_GIT = """diff --git a/backend/notes.md b/backend/notes.md
index abc..def 100644
--- a/backend/notes.md
+++ b/backend/notes.md
@@ -1,2 +1,3 @@
 linha
+++ counter increments
+--- nao e cabecalho
"""


def test_list_changed_files_diff_u_com_timestamp():
    diff = ("--- a.py\t2026-09-24 08:01:49.998306300 -0300\n"
            "+++ b.py\t2026-09-24 08:01:49.998306300 -0300\n"
            "@@ -1 +1 @@\n-x\n+y\n")
    assert smr._list_changed_files(diff) == ["b.py"]


def test_list_changed_files_linha_adicionada_com_mais_nao_vira_arquivo():
    assert smr._list_changed_files(_DIFF_GIT) == ["backend/notes.md"]


def test_list_changed_files_formas_que_ja_funcionavam():
    diff = ("--- a/backend/foo.py\n+++ b/backend/foo.py\n@@ -1 +1 @@\n+x\n"
            "--- /dev/null\n+++ b/novo.py\n+y\n"
            "--- a/velho.py\n+++ /dev/null\n-z\n")
    assert smr._list_changed_files(diff) == ["backend/foo.py", "novo.py"]


@pytest.fixture
def revisao(tmp_path, monkeypatch):
    """run_review com o reviewer dublado e o relatório num diretório temporário."""
    monkeypatch.setattr(smr, "_REVIEWS_DIR", tmp_path / "reviews")

    def rodar(resposta):
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(smr, "_call_reviewer_via_ollama", lambda *a, **k: resposta)
            return smr.run_review(_DIFF_GIT)
    return rodar


@pytest.mark.parametrize("resposta,codigo,n_achados", [
    ([{"severity": "critical", "issue": "sqli"}], 2, 1),              # array nu
    ({"findings": None}, 0, 0),
    ({"findings": ["SQL injection em x.py"]}, 0, 1),                   # itens string
    ({"findings": {"severity": "high", "issue": "rce"}}, 2, 1),       # dict solto
    ({"findings": "SQL injection em x.py"}, 0, 1),                     # string solta
    ({"findings": [{"severity": "high", "issue": "a"}, "b", None]}, 2, 2),  # None sai
])
def test_run_review_json_fora_do_formato_nao_quebra(revisao, resposta, codigo, n_achados):
    caminho, exit_code = revisao(resposta)
    assert exit_code == codigo
    assert caminho is not None and caminho.exists()
    relatorio = caminho.read_text(encoding="utf-8")
    assert f"**Total de achados:** {n_achados}" in relatorio


@pytest.mark.parametrize("resposta", ["texto solto", 42, True])
def test_run_review_json_inutilizavel_sai_com_1(revisao, resposta, capsys):
    caminho, exit_code = revisao(resposta)
    assert (caminho, exit_code) == (None, 1)
    assert "Falha ao chamar reviewer" in capsys.readouterr().err


def test_run_review_formato_certo_continua_igual(revisao):
    assert revisao({"findings": [{"severity": "critical", "issue": "x"}]})[1] == 2
    assert revisao({"findings": []})[1] == 0
    assert revisao({"error": "Conexão Ollama falhou"}) == (None, 1)
