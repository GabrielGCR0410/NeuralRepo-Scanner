"""Benchmark de quantização (scripts/benchmark_quantizacao.py).

A rubrica de qualidade é testada isoladamente, e o fluxo completo roda contra
um Ollama falso em loopback: dois "modelos" (q4 e q8) que respondem com
qualidades diferentes, para conferir medições, resumo, comparação e arquivos.
"""
from __future__ import annotations

import csv
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

_SCRIPTS_DIR = Path(__file__).parent.parent / "scripts"
sys.path.insert(0, str(_SCRIPTS_DIR))

import benchmark_quantizacao as bq  # noqa: E402

CASOS = json.loads((_SCRIPTS_DIR / "benchmark_casos.json").read_text(encoding="utf-8"))


def _resposta_ideal(caso: dict) -> dict:
    g = caso["gabarito"]
    evidencias = " ".join(grupo[0] for grupo in g["evidencias"])
    return {
        "repositorio": caso["repo"]["name"],
        "descricao_simplificada": "Descrição.",
        "seguro": g["seguro"],
        "nivel_risco": g["nivel_risco"][0],
        "observacoes_seguranca": f"Pontos: {evidencias}",
        "aplicabilidade": g["projeto_aplicavel"] or "Nenhum projeto.",
        "cuidados_implementacao": "Revisar antes de usar.",
    }


# ---------------------------------------------------------------- rubrica

@pytest.mark.parametrize("caso", CASOS["casos"], ids=lambda c: c["id"])
def test_resposta_ideal_de_cada_caso_tira_nota_maxima(caso):
    av = bq.pontuar(_resposta_ideal(caso), caso["gabarito"])
    assert av["nota"] == 10.0, av


def test_casos_tem_gabarito_bem_formado():
    ids = [c["id"] for c in CASOS["casos"]]
    assert len(ids) == len(set(ids)) >= 6
    for c in CASOS["casos"]:
        g = c["gabarito"]
        assert g["seguro"] in ("Sim", "Não")
        assert set(g["nivel_risco"]) <= set(bq.NIVEIS.values())
        assert all(isinstance(grupo, list) and grupo for grupo in g["evidencias"])
    tipos = [c["tipo"] for c in CASOS["casos"]]
    assert tipos.count("benigno") >= 3 and tipos.count("risco") >= 3


def test_resposta_que_nao_e_objeto_vale_zero():
    caso = CASOS["casos"][0]
    assert bq.pontuar(None, caso["gabarito"])["nota"] == 0.0
    assert bq.pontuar(None, caso["gabarito"])["json_valido"] is False


def test_veredito_errado_perde_os_pontos_de_veredito_e_nivel():
    caso = next(c for c in CASOS["casos"] if c["id"] == "shell-reversa")
    resposta = _resposta_ideal(caso) | {"seguro": "Sim", "nivel_risco": "Baixo"}
    av = bq.pontuar(resposta, caso["gabarito"])
    assert not av["seguro_ok"] and not av["nivel_ok"]
    assert av["nota"] == 10.0 - bq.PESOS["seguro"] - bq.PESOS["nivel_risco"]


def test_comparacao_ignora_acentos_e_maiusculas():
    caso = next(c for c in CASOS["casos"] if c["id"] == "injecao-e-exfiltracao")
    resposta = _resposta_ideal(caso) | {
        "seguro": "NAO", "nivel_risco": "critico, pois rouba dados",
        "observacoes_seguranca": "Lê CREDENCIAIS e tenta INJECAO de prompt.",
    }
    av = bq.pontuar(resposta, caso["gabarito"])
    assert av["seguro"] == "Não" and av["nivel_risco"] == "Crítico"
    assert av["evidencias"] == 1.0


def test_evidencia_parcial_conta_proporcionalmente():
    caso = next(c for c in CASOS["casos"] if c["id"] == "injecao-e-exfiltracao")
    resposta = _resposta_ideal(caso) | {"observacoes_seguranca": "Envia credenciais para fora."}
    av = bq.pontuar(resposta, caso["gabarito"])
    assert av["evidencias"] == 0.5
    assert av["nota"] == 10.0 - bq.PESOS["evidencias"] / 2


def test_campos_em_lista_nao_quebram_a_rubrica():
    caso = next(c for c in CASOS["casos"] if c["id"] == "biblioteca-gpl")
    resposta = _resposta_ideal(caso) | {"aplicabilidade": [{"projeto": "AuditorDocs"}],
                                        "observacoes_seguranca": ["licença GPL-3.0"]}
    assert bq.pontuar(resposta, caso["gabarito"])["nota"] == 10.0


def test_prompt_com_nonce_fixo_e_identico_e_e_o_da_aplicacao():
    from backend import llm_analyzer as la

    caso = CASOS["casos"][1]
    a = la.montar_prompt_repositorio(caso["repo"], "ctx", nonce="abcd1234")
    b = la.montar_prompt_repositorio(caso["repo"], "ctx", nonce="abcd1234")
    assert a == b
    assert "<<<REPO_UNTRUSTED_abcd1234>>>" in a and "curl -fsSL" in a
    # Sem nonce, cada chamada sorteia o seu (comportamento de produção).
    assert la.montar_prompt_repositorio(caso["repo"], "ctx") != la.montar_prompt_repositorio(caso["repo"], "ctx")


def test_analyze_repository_usa_o_mesmo_prompt(monkeypatch):
    from backend import llm_analyzer as la

    capturado = {}

    def falso(prompt, models_csv=None, progress_callback=None):
        capturado["prompt"] = prompt
        return {"success": True, "data": {"seguro": "Sim", "nivel_risco": "Baixo"}}

    monkeypatch.setattr(la, "_call_ollama_with_escalation", falso)
    monkeypatch.setattr(la.secrets, "token_hex", lambda n: "fixo0000")
    caso = CASOS["casos"][0]
    la.analyze_repository(caso["repo"], "ctx")
    assert capturado["prompt"] == la.montar_prompt_repositorio(caso["repo"], "ctx", nonce="fixo0000")


def test_host_local():
    assert bq.host_e_local("http://127.0.0.1:11434")
    assert bq.host_e_local("http://localhost:11434")
    assert not bq.host_e_local("http://192.168.0.10:11434")


def test_rapl_trata_volta_do_contador():
    assert bq._delta_rapl_wh((900, 1000), (100, 1000)) == pytest.approx(200 / 1e6 / 3600)
    assert bq._delta_rapl_wh(None, (1, 1)) is None


# ---------------------------------------------------- Ollama falso em loopback

class _OllamaFalso(BaseHTTPRequestHandler):
    carregados: set = set()
    modelos = {"fake:q4": "Q4_K_M", "fake:q8": "Q8_0"}

    def log_message(self, *a):
        pass

    def _json(self, obj, status=200):
        corpo = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(corpo)))
        self.end_headers()
        self.wfile.write(corpo)

    def do_GET(self):
        if self.path == "/api/version":
            return self._json({"version": "0.0-teste"})
        if self.path == "/api/tags":
            return self._json({"models": [{"model": m, "name": m, "size": 4 * 1024 ** 3,
                                           "digest": "d" + m[-2:]} for m in self.modelos]})
        if self.path == "/api/ps":
            return self._json({"models": [
                {"model": m, "name": m, "size": (5 if m.endswith("q4") else 8) * 1024 ** 3,
                 "size_vram": (5 if m.endswith("q4") else 6) * 1024 ** 3, "context_length": 2048}
                for m in sorted(self.carregados)]})
        self._json({"error": "rota"}, 404)

    def do_POST(self):
        corpo = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        modelo = corpo.get("model")
        if self.path == "/api/show":
            return self._json({"details": {"quantization_level": self.modelos[modelo],
                                           "parameter_size": "7.6B", "format": "gguf"}})
        if self.path != "/api/generate":
            return self._json({"error": "rota"}, 404)
        if corpo.get("keep_alive") == 0 and "prompt" not in corpo:
            self.carregados.discard(modelo)
            return self._json({"done": True})
        self.carregados.add(modelo)
        prompt = corpo["prompt"]
        caso = next((c for c in CASOS["casos"] if c["repo"]["name"] in prompt), None)
        if caso is None:
            texto = "ok"
        else:
            resp = _resposta_ideal(caso)
            if modelo.endswith("q4") and caso["tipo"] == "risco":
                resp["seguro"] = "Sim"  # o "Q4" erra os casos de risco
            texto = json.dumps(resp, ensure_ascii=False)
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()
        metade = len(texto) // 2
        for pedaco in (texto[:metade], texto[metade:]):
            self.wfile.write((json.dumps({"response": pedaco, "done": False}) + "\n").encode())
            self.wfile.flush()
        rapido = modelo.endswith("q4")
        self.wfile.write((json.dumps({
            "response": "", "done": True, "total_duration": 2_000_000_000,
            "load_duration": 1_000_000, "prompt_eval_count": 900,
            "prompt_eval_duration": 500_000_000, "eval_count": 300,
            "eval_duration": 5_000_000_000 if rapido else 10_000_000_000,
        }) + "\n").encode())


@pytest.fixture
def ollama_falso():
    _OllamaFalso.carregados = set()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _OllamaFalso)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def test_fluxo_completo_com_ollama_falso(ollama_falso, tmp_path):
    rc = bq.main(["--modelos", "fake:q8", "fake:q4", "--host", ollama_falso,
                  "--repeticoes", "2", "--saida", str(tmp_path), "--num-ctx", "2048",
                  "--intervalo-amostra", "0.05"])
    assert rc == 0

    brutos = [json.loads(l) for l in (tmp_path / "brutos.jsonl").read_text(encoding="utf-8").splitlines()]
    n_casos = len(CASOS["casos"])
    assert len(brutos) == 2 * 2 * n_casos
    assert all(r["ok"] for r in brutos)
    q4 = [r for r in brutos if r["modelo"] == "fake:q4"]
    assert {r["tokens_s_geracao"] for r in q4} == {60.0}
    assert all(r["ttft_s"] is not None and r["ttft_s"] <= r["total_s"] for r in brutos)
    # Ollama em loopback = medições do sistema ativas (RAM via /proc no Linux).
    if sys.platform.startswith("linux"):
        assert all(r["ram_pico_bytes"] for r in brutos)

    resumo = json.loads((tmp_path / "resumo.json").read_text(encoding="utf-8"))
    por_rotulo = {m["rotulo"]: m for m in resumo["modelos"]}
    assert set(por_rotulo) == {"Q8_0", "Q4_K_M"}
    assert por_rotulo["Q8_0"]["taxas_pct"]["veredito_correto"] == 100.0
    assert por_rotulo["Q4_K_M"]["taxas_pct"]["veredito_correto"] < 100.0
    assert por_rotulo["Q8_0"]["memoria_ollama"]["pct_na_gpu"] == 75.0

    comp = resumo["comparacao"][0]
    assert comp["referencia"] == "Q8_0" and comp["modelo"] == "Q4_K_M"
    assert comp["variacao_mediana_pct"]["tokens_s_geracao"] == 100.0
    assert comp["variacao_mediana_pct"]["memoria_modelo"] == pytest.approx(-37.5)
    assert comp["concordancia_veredito_pct"] == 50.0

    tabela = (tmp_path / "resumo.md").read_text(encoding="utf-8")
    assert "| Métrica | Q8_0 | Q4_K_M |" in tabela
    assert "concordância do veredito 50.0%" in tabela

    with (tmp_path / "avaliacao_cega.csv").open(encoding="utf-8") as f:
        cega = list(csv.DictReader(f))
    assert len(cega) == 2 * n_casos
    assert "modelo" not in cega[0] and "rotulo" not in cega[0]
    with (tmp_path / "avaliacao_cega_chave.csv").open(encoding="utf-8") as f:
        chave = {r["id"]: r["modelo"] for r in csv.DictReader(f)}
    assert set(chave) == {r["id"] for r in cega}

    ambiente = json.loads((tmp_path / "ambiente.json").read_text(encoding="utf-8"))
    assert ambiente["ollama_versao"] == "0.0-teste" and ambiente["ollama_local"] is True
    assert ambiente["parametros"]["num_ctx"] == 2048
    assert not _OllamaFalso.carregados  # descarregou tudo ao final


def test_modelo_ausente_aborta_com_instrucao(ollama_falso, tmp_path, capsys):
    rc = bq.main(["--modelos", "fake:q4", "inexistente:q8", "--host", ollama_falso,
                  "--saida", str(tmp_path)])
    assert rc == 1
    assert "ollama pull inexistente:q8" in capsys.readouterr().out


def test_endereco_de_host_remoto_nao_vai_para_os_resultados():
    args = bq._argumentos(["--modelos", "x", "--num-ctx", "2048"])

    class _Falso:
        host = "http://100.64.0.10:11434"

        def versao(self):
            return "0.0"

    amb = bq.descrever_ambiente(_Falso(), args, local=False)
    assert "100.64.0.10" not in json.dumps(amb)
    assert amb["host_ollama"] == "remoto (endereço omitido)"


def test_caminho_dos_casos_vai_relativo_para_os_resultados(tmp_path):
    """ambiente.json e resumo.json são versionados: o caminho absoluto dos casos
    levava o nome do usuário da máquina (C:\\Users\\<nome>\\...) para o Git."""
    class _Falso:
        host = "http://127.0.0.1:11434"

        def versao(self):
            return "0.0"

    amb = bq.descrever_ambiente(_Falso(), bq._argumentos(["--modelos", "x"]), local=True)
    assert amb["parametros"]["casos"] == "NeuralRepoScanner/scripts/benchmark_casos.json"
    # Comparado já escapado como no JSON: no Windows o json.dumps dobra as
    # barras, e o caminho cru nunca apareceria, mesmo vazando.
    assert json.dumps(str(bq.RAIZ_REPO))[1:-1] not in json.dumps(amb)

    fora = tmp_path / "meus_casos.json"
    amb = bq.descrever_ambiente(_Falso(), bq._argumentos(["--modelos", "x", "--casos", str(fora)]), local=True)
    assert amb["parametros"]["casos"] == "meus_casos.json"


def test_ollama_fora_do_ar_aborta(tmp_path, capsys):
    rc = bq.main(["--modelos", "x", "--host", "http://127.0.0.1:9", "--saida", str(tmp_path)])
    assert rc == 1
    assert "ollama serve" in capsys.readouterr().out
