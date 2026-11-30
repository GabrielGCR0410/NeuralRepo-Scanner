"""Etapa 4 (validator_sistema) — regressões do benchmark A/B
(`backend/services/skill_ab_benchmark.py` + `backend/routers/benchmark.py`).

- llm-providers#7: `registrar_benchmark` fazia read-modify-write do evaluations.json sem
  lock e com `write_text`: benchmarks concorrentes perdiam entradas ou deixavam JSON
  inválido, e `ler_historico` transformava QUALQUER arquivo ilegível em `[]` — a gravação
  seguinte apagava o histórico inteiro sem aviso.
- llm-providers#15: o body cru de POST /api/benchmark/run fazia `int(payload.get('n') or 1)`
  sem validar: n="abc" dava 500 "Erro interno" (e, com background=true, uma task que só
  falhava depois); n=100000 enfileirava centenas de milhares de gerações sequenciais.
- llm-providers#13: `render_html` passava as linhas montadas com nome/armadilha da tarefa
  como TEMPLATE de substituição do `re.sub`: uma barra invertida (caminho do Windows,
  regex) dava re.error ("bad escape \\U") — 500 no fim do benchmark — ou era alterada
  calada ("\\n" virava quebra de linha).
- llm-providers#16: métricas do braço distorcidas — o regex de import rodava em arquivos
  que não são código (prosa do README virava dependência), o `require('@scope/pkg/sub')`
  virava só '@scope', e uma cerca ``` seguida de prosa (sem o `=== END FILE ===`) não era
  removida: cercas e prosa contavam como LOC.
"""
from __future__ import annotations

import html
import json
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import backend.reversa_agents as ra
import backend.services.skill_ab_benchmark as bench


@pytest.fixture(autouse=True)
def _historico_em_tmp(tmp_path, monkeypatch):
    """O histórico do benchmark vai para um diretório temporário (nunca para a árvore)."""
    monkeypatch.setenv("BENCHMARK_CACHE_DIR", str(tmp_path / "bcache"))


@pytest.fixture
def client():
    from backend.app import app
    return TestClient(app)


def _em_paralelo(n: int, alvo) -> None:
    barreira = threading.Barrier(n)

    def _rodar(i):
        barreira.wait()
        alvo(i)
    threads = [threading.Thread(target=_rodar, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)


# ----------------------------- llm-providers#7 -----------------------------

def test_registros_concorrentes_nao_perdem_entradas_nem_corrompem(monkeypatch):
    """Gatilho do achado: 16 threads chamando registrar_benchmark ao mesmo tempo (a sonda
    viu 0, 1 ou 2 entradas de 16 no disco, e JSON inválido)."""
    original = json.dumps

    def _dumps_lento(*a, **k):          # alarga a janela leitura→gravação (determinístico)
        time.sleep(0.02)
        return original(*a, **k)
    monkeypatch.setattr(json, "dumps", _dumps_lento)

    _em_paralelo(16, lambda i: bench.registrar_benchmark({"i": i}))

    hist = json.loads(bench.historico_path().read_text(encoding="utf-8"))   # JSON válido
    assert sorted(e["i"] for e in hist) == list(range(16))


def test_historico_ilegivel_e_preservado_e_nao_apagado():
    """Vírgula sobrando (edição manual) ou gravação interrompida: antes ler_historico → []
    e o próximo registrar deixava só 1 entrada, sem aviso."""
    corrompido = '[\n  {"i": 1},\n  {"i": 2},\n]\n'
    bench.historico_path().write_text(corrompido, encoding="utf-8")

    bench.registrar_benchmark({"i": 3})

    assert bench.ler_historico() == [{"i": 3}]
    backups = list(bench._cache_base().glob("evaluations.corrompido-*.json"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == corrompido


def test_historico_que_nao_e_lista_tambem_e_preservado():
    bench.historico_path().write_text('{"i": 1}', encoding="utf-8")
    bench.registrar_benchmark({"i": 2})
    assert bench.ler_historico() == [{"i": 2}]
    assert len(list(bench._cache_base().glob("evaluations.corrompido-*.json"))) == 1


def test_leitor_concorrente_nunca_ve_arquivo_truncado():
    bench.historico_path().write_text(json.dumps([{"i": -k, "pad": "x" * 200} for k in range(200)]),
                                      encoding="utf-8")
    parar = threading.Event()
    vistos: list = []

    def _ler():
        while not parar.is_set():
            vistos.append(len(bench.ler_historico()))
    leitores = [threading.Thread(target=_ler) for _ in range(3)]
    for t in leitores:
        t.start()
    try:
        _em_paralelo(8, lambda i: bench.registrar_benchmark({"i": i}))
    finally:
        parar.set()
        for t in leitores:
            t.join(10)

    assert vistos and min(vistos) >= 200
    assert len(bench.ler_historico()) == 208


def test_endpoint_history_continua_lendo_o_historico(client):
    bench.registrar_benchmark({"ruleset": "r1"})
    r = client.get("/api/benchmark/history")
    assert r.status_code == 200 and r.json()["total"] == 1


# ----------------------------- llm-providers#15 -----------------------------

_CODIGO = "=== FILE: a.js ===\nconst a = 1;\n"


def _llm_gravador(monkeypatch) -> list:
    chamadas: list = []

    def _fake(prompt, *a, **k):
        chamadas.append(prompt)
        return _CODIGO
    monkeypatch.setattr(ra, "_call_ollama_text", _fake)
    monkeypatch.setattr(ra, "_call_ollama", lambda *a, **k: {"success": True, "data": {"checks": {}, "cortes": []}})
    return chamadas


@pytest.mark.parametrize("n", ["abc", "2x", [2], {"n": 2}, 2.5, True, 0, -1, 11, 100000])
@pytest.mark.parametrize("background", [False, True], ids=["sync", "background"])
def test_n_invalido_da_422_sem_gerar_nada(monkeypatch, client, n, background):
    """Gatilho do achado: n="abc" → antes 500 (ValueError no int()); n=100000 → sem teto."""
    chamadas = _llm_gravador(monkeypatch)

    r = client.post("/api/benchmark/run", json={"ruleset": "r", "tasks": [{"spec": "s"}],
                                                "n": n, "background": background})

    assert r.status_code == 422, r.text
    assert "n" in r.json()["detail"]
    assert chamadas == []
    assert bench.ler_historico() == []


@pytest.mark.parametrize("n", ["VALOR-DIGITADO-123", "x" * 100, -987654321])
def test_422_do_n_nao_repete_o_valor_recebido(monkeypatch, client, n):
    """A mensagem é fixa: o valor recebido não volta na resposta."""
    chamadas = _llm_gravador(monkeypatch)
    r = client.post("/api/benchmark/run", json={"ruleset": "r", "tasks": [{"spec": "s"}], "n": n})
    assert r.status_code == 422, r.text
    assert r.json()["detail"] == "n inválido: informe um inteiro de repetições entre 1 e 10."
    assert str(n)[:20] not in r.text
    assert chamadas == []


@pytest.mark.parametrize("tasks", ["abc", 5, {"spec": "s"}])
def test_tasks_que_nao_e_lista_da_422(monkeypatch, client, tasks):
    chamadas = _llm_gravador(monkeypatch)
    r = client.post("/api/benchmark/run", json={"ruleset": "r", "tasks": tasks})
    assert r.status_code == 422, r.text
    assert chamadas == []


@pytest.mark.parametrize("n,esperado", [(None, 1), ("", 1), (1, 1), ("2", 2), (3.0, 3), (4, 4), (10, 10)])
def test_n_valido_continua_funcionando(monkeypatch, client, n, esperado):
    """Controle: a UI manda parseInt(...)||1 (1..4) e chamadas diretas até 10."""
    chamadas = _llm_gravador(monkeypatch)
    corpo = {"ruleset": "r", "tasks": [{"nome": "t", "spec": "s"}], "com_seguranca": False}
    if n is not None:
        corpo["n"] = n

    r = client.post("/api/benchmark/run", json=corpo)

    assert r.status_code == 200, r.text
    assert r.json()["status"] == "ok" and r.json()["n"] == esperado
    assert len(chamadas) == 2 * esperado              # baseline + treatment, n vezes cada


# ----------------------------- llm-providers#13 -----------------------------

_TEMPLATE = (Path(__file__).resolve().parents[1] / "skills" / "skill-ab-benchmark"
             / "report-template.html").read_text(encoding="utf-8")


def _resultado(nome: str, armadilha: str = "") -> dict:
    return {"tipo": "codigo", "metric": "loc", "n": 1, "gate": "piloto", "modelo": "m",
            "media_delta": -1.0,
            "tasks": [{"nome": nome, "armadilha": armadilha, "baseline": {"loc": 3},
                       "treatment": {"loc": 2}, "delta": -1.0}]}


@pytest.mark.parametrize("nome,armadilha", [
    (r"C:\Users\usuario\proj", ""),               # antes: re.error "bad escape \U"
    ("t1", r"regex \d+ para CPF"),                # antes: re.error "bad escape \d"
    ("t1", r"use \n no split"),                   # antes: virava quebra de linha calada
    (r"grupo \1 e \g<0>", r"\\servidor\share"),   # referências de grupo e barra dupla
])
def test_render_html_preserva_barras_invertidas_literalmente(nome, armadilha):
    """Gatilho do achado: nome/armadilha iam como TEMPLATE de substituição do re.sub."""
    out = bench.render_html(_resultado(nome, armadilha), _TEMPLATE, ruleset_nome="r")

    assert html.escape(nome) in out
    if armadilha:
        assert html.escape(armadilha) in out


def test_endpoint_com_nome_de_tarefa_com_caminho_windows_gera_o_relatorio(monkeypatch, client):
    """Pelo endpoint (o template agora é achado — etapa 1): antes o re.error virava 500
    DEPOIS de todas as gerações, sem persistir nada."""
    _llm_gravador(monkeypatch)
    nome = r"C:\Users\usuario\proj"

    r = client.post("/api/benchmark/run", json={
        "ruleset": "r", "com_seguranca": False,
        "tasks": [{"nome": nome, "spec": "s", "armadilha": r"regex \d+"}]})

    assert r.status_code == 200, r.text
    assert r.json()["status"] == "ok"
    assert html.escape(nome) in r.json()["report_html"]
    assert len(bench.ler_historico()) == 1


# ----------------------------- llm-providers#16 -----------------------------

def test_prosa_de_readme_nao_vira_dependencia():
    """Gatilho (a): o regex de import rodava em TODO arquivo — 'from the start' e 'import
    this into your shell' do README viravam as deps 'the' e 'this'."""
    files = [("README.md", "# App\nfrom the start, keep it simple.\nimport this into your shell.\n"),
             ("docs/notes.txt", "import requests? no.\n"),
             ("app.py", "import os\nfrom flask import Flask\n")]

    m = bench.measure_arm(files)

    assert m["deps_lista"] == ["flask", "os"]
    assert m["deps"] == 2


def test_imports_de_modulos_js_mjs_cjs_e_package_json_continuam_contando():
    files = [("index.mjs", "import express from 'express';\n"),
             ("cli.cjs", "const yargs = require('yargs');\n"),
             ("package.json", '{"dependencies": {"express": "4"}, "devDependencies": {"vitest": "1"}}')]
    assert bench.measure_arm(files)["deps_lista"] == ["express", "vitest", "yargs"]


@pytest.mark.parametrize("codigo,esperado", [
    ("const x = require('@scope/pkg/sub');", {"@scope/pkg"}),
    ("require('@babel/core'); require('@babel/parser');", {"@babel/core", "@babel/parser"}),
    ("require('lodash/fp');", {"lodash"}),
    ("import a from '@scope/pkg/sub';", {"@scope/pkg"}),          # o import já fazia assim
])
def test_require_de_pacote_com_escopo_mantem_o_escopo_e_o_nome(codigo, esperado):
    """Gatilho (b): o require cortava em split('/')[0] → '@scope'; dois pacotes do mesmo
    escopo (@babel/core + @babel/parser) contavam como UMA dependência."""
    assert bench._deps_de_arquivo("a.js", codigo) == esperado


def test_cerca_seguida_de_prosa_sem_end_marker_conta_so_o_codigo():
    """Gatilho (c): sem o marcador de fim, a prosa depois da cerca impedia o strip — as
    cercas e a prosa contavam como LOC (4 em vez de 1)."""
    texto = "=== FILE: notes.py ===\n```python\nprint(1)\n```\nThis explains the file.\n"

    files = bench.extract_files(texto)

    assert files == [("notes.py", "print(1)")]
    assert bench.measure_arm(files)["loc"] == 1


def test_cerca_com_prosa_antes_do_proximo_header():
    texto = ("=== FILE: a.py ===\n```python\nx = 1\ny = 2\n```\nExplicação do arquivo a.\n\n"
             "=== FILE: b.js ===\n```js\nconst b = 1;\n```\n")
    assert dict(bench.extract_files(texto)) == {"a.py": "x = 1\ny = 2", "b.js": "const b = 1;"}


def test_prosa_que_termina_em_bloco_de_comando_tambem_sai():
    """Variação comum: explicação + "rode com" num bloco ```bash no fim — o corpo começa e
    TERMINA com cerca, mas o código é só o primeiro bloco."""
    texto = ("=== FILE: app.py ===\n```python\nprint(1)\nprint(2)\n```\n"
             "Rode com:\n```bash\npython app.py\n```\n")
    files = bench.extract_files(texto)
    assert files == [("app.py", "print(1)\nprint(2)")]
    assert bench.measure_arm(files)["loc"] == 2


def test_arquivo_todo_embrulhado_mantem_as_cercas_internas():
    """Controle: cerca que embrulha o corpo INTEIRO continua saindo inteira (um README
    em markdown com blocos de código dentro não é cortado no primeiro bloco)."""
    corpo = "# App\n\n```bash\nnpm i\n```\n\nFim."
    texto = f"=== FILE: README.md ===\n```markdown\n{corpo}\n```\n=== END FILE ===\n"
    assert bench.extract_files(texto) == [("README.md", corpo)]


def test_corpo_sem_cerca_nao_muda():
    texto = "=== FILE: a.py ===\nx = 1\n# ``` numa linha de código não é cerca\n"
    assert bench.extract_files(texto) == [("a.py", "x = 1\n# ``` numa linha de código não é cerca")]
