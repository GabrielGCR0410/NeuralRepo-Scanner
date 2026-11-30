"""Painel "Custo computacional no dispositivo" (aba Nova Análise).

Cobre `backend/services/device_telemetry.py`, a instrumentação da geração do
Ollama (`OllamaProvider._ollama_generate_once`) e a rota `GET /api/device/metrics`.

Determinístico e hermético: o stream do Ollama, o /api/ps, o nvidia-smi e as
leituras de /proc são dublês; nenhum teste depende da RAM/CPU real da máquina
além de checar tipos e faixas.
"""
from __future__ import annotations

import json
import time

import pytest

from backend import config
from backend import llm_providers
from backend.services import device_telemetry as dt

REMOTO = "http://remoto.teste:11434"
LOCAL = "http://local.teste:11434"


@pytest.fixture(autouse=True)
def _limpo(monkeypatch):
    monkeypatch.setattr(config, "OLLAMA_REMOTO_URL", REMOTO)
    monkeypatch.setattr(config, "OLLAMA_LOCAL_URL", LOCAL)
    # Os rótulos do painel são os nomes que o usuário dá aos dispositivos na aba
    # Conexões; aqui os nomes dados são pc-remoto e Este computador.
    monkeypatch.setattr(config, "NOME_HOST_REMOTO", "pc-remoto")
    monkeypatch.setattr(config, "NOME_HOST_LOCAL", "Este computador")
    dt.reset_for_tests()
    yield
    dt.reset_for_tests()


def _relogio(*valores):
    """perf_counter falso: devolve `valores` em ordem e depois repete o último."""
    fila = list(valores)

    def _agora():
        return fila.pop(0) if len(fila) > 1 else fila[0]
    return _agora


def _geracao_vazia(**extra) -> dict:
    base = {"amostras": 0, "falhas": 0, "falhas_com_custo": 0, "falhas_por_tipo": {},
            "segundos_em_falhas": 0, "tokens_s_mediana": None, "ttft_s_mediana": None}
    base.update(extra)
    return base


# ---------------------------------------------------------------------------
# Registro das gerações
# ---------------------------------------------------------------------------

def test_dado_contadores_nativos_quando_conclui_entao_tokens_s_vem_do_ollama():
    m = dt.iniciar_geracao("ollama", "qwen2.5:7b", LOCAL)
    m.token(1)
    m.token(50)
    m.contadores = {"eval_count": 200, "eval_duration": 8_000_000_000,
                    "prompt_eval_count": 1200, "prompt_eval_duration": 2_000_000_000,
                    "load_duration": 3_500_000_000}

    reg = dt.concluir_geracao(m, ok=True)

    assert reg["tokens_s"] == 25.0            # 200 tokens / 8 s
    assert reg["prefill_tokens_s"] == 600.0   # 1200 tokens / 2 s
    assert reg["carga_s"] == 3.5
    assert reg["tokens"] == 200 and reg["tokens_prompt"] == 1200
    assert reg["fonte"] == "ollama"
    assert reg["host"] == "Este computador"   # rótulo, nunca a URL
    assert reg["ttft_s"] is not None and reg["ttft_s"] >= 0


def test_dado_sem_contadores_quando_conclui_ok_entao_estima_pelo_relogio(monkeypatch):
    # início, 1º token, fim
    monkeypatch.setattr(dt.time, "perf_counter", _relogio(100.0, 101.0, 105.0))
    m = dt.iniciar_geracao("ollama", "m", LOCAL)
    m.token(1)
    m.tokens = 41

    reg = dt.concluir_geracao(m, ok=True)

    assert reg["fonte"] == "estimada"
    assert reg["tokens_s"] == 10.0            # 40 tokens depois do 1º em 4 s
    assert reg["ttft_s"] == 1.0


def test_dado_falhas_quando_resume_entao_conta_tempo_perdido_so_das_que_custam(monkeypatch):
    monkeypatch.setattr(dt.time, "perf_counter", _relogio(0.0, 30.0, 100.0, 100.2))
    dt.concluir_geracao(dt.iniciar_geracao("ollama", "m", REMOTO), ok=False, tipo="timeout")
    dt.concluir_geracao(dt.iniciar_geracao("ollama", "m", REMOTO), ok=False, tipo="conn")

    r = dt.resumo_geracoes(30)

    assert r["falhas"] == 2
    assert r["falhas_com_custo"] == 1                       # 'conn' falha na hora
    assert r["falhas_por_tipo"] == {"timeout": 1, "conn": 1}
    assert r["segundos_em_falhas"] == 30.0
    assert r["amostras"] == 0 and r["tokens_s_mediana"] is None


def test_dado_geracoes_fora_da_janela_quando_resume_entao_ignora(monkeypatch):
    m = dt.iniciar_geracao("ollama", "m", LOCAL)
    m.contadores = {"eval_count": 10, "eval_duration": 1_000_000_000}
    m.ts = time.time() - 3600  # 1 h atrás
    dt.concluir_geracao(m, ok=True)

    assert dt.resumo_geracoes(30)["amostras"] == 0
    assert dt.resumo_geracoes(120)["amostras"] == 1


def test_dado_geracao_em_andamento_quando_resume_entao_aparece_ao_vivo():
    m = dt.iniciar_geracao("ollama", "llama3.1:8b", REMOTO)
    m.token(1)
    time.sleep(0.02)
    m.token(21)

    vivo = dt.resumo_geracoes()["em_andamento"]

    assert len(vivo) == 1
    assert vivo[0]["modelo"] == "llama3.1:8b" and vivo[0]["host"] == "pc-remoto"
    assert vivo[0]["tokens"] == 21 and vivo[0]["tokens_s"] > 0
    dt.concluir_geracao(m, ok=True)
    assert dt.resumo_geracoes()["em_andamento"] == []


def test_dado_medicao_quebrada_quando_conclui_entao_nao_levanta():
    m = dt.iniciar_geracao("ollama", "m", LOCAL)
    m.contadores = None
    m.inicio = "não é número"  # força exceção dentro de concluir_geracao

    assert dt.concluir_geracao(m, ok=True) is None
    assert dt.resumo_geracoes()["em_andamento"] == []


# ---------------------------------------------------------------------------
# Instrumentação do stream do Ollama
# ---------------------------------------------------------------------------

class _Stream:
    status_code = 200

    def __init__(self, linhas, espiao=None):
        self._linhas = linhas
        self._espiao = espiao

    def iter_lines(self):
        for i, linha in enumerate(self._linhas):
            if self._espiao and i == 2:
                self._espiao()
            yield json.dumps(linha).encode()

    def close(self):
        pass


def test_dado_stream_completo_quando_gera_entao_registra_contadores_nativos(monkeypatch):
    vistos = []
    linhas = [{"response": '{"a"'}, {"response": ": 1"}, {"response": "}"},
              {"response": "", "done": True, "eval_count": 3, "eval_duration": 150_000_000,
               "prompt_eval_count": 900, "prompt_eval_duration": 300_000_000,
               "load_duration": 1_000_000_000, "total_duration": 1_500_000_000}]
    stream = _Stream(linhas, espiao=lambda: vistos.append(dt.resumo_geracoes()["em_andamento"]))
    monkeypatch.setattr(llm_providers.requests, "post", lambda *a, **k: stream)

    ok, payload, kind = llm_providers.OllamaProvider()._ollama_generate_once(LOCAL, "m:7b", "p", 10, True)

    assert (ok, kind, payload) == (True, "ok", {"data": {"a": 1}})
    assert vistos and vistos[0][0]["tokens"] == 2          # ao vivo, no meio do stream
    reg = dt.resumo_geracoes()["historico"][-1]
    assert reg["ok"] is True and reg["tokens_s"] == 20.0   # 3 / 0,15 s
    assert reg["prefill_tokens_s"] == 3000.0
    assert reg["modelo"] == "m:7b" and reg["host"] == "Este computador"
    assert dt.resumo_geracoes()["em_andamento"] == []


def test_dado_stream_interrompido_quando_gera_entao_registra_falha(monkeypatch):
    stream = _Stream([{"response": "parcial"}])  # sem 'done'
    monkeypatch.setattr(llm_providers.requests, "post", lambda *a, **k: stream)

    ok, _payload, kind = llm_providers.OllamaProvider()._ollama_generate_once(REMOTO, "m", "p", 10, False)

    assert (ok, kind) == (False, "exc")
    reg = dt.resumo_geracoes()["historico"][-1]
    assert reg["ok"] is False and reg["tipo"] == "exc" and reg["host"] == "pc-remoto"


def test_dado_excecao_inesperada_quando_gera_entao_fecha_a_medicao(monkeypatch):
    def _explode(*a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr(llm_providers.OllamaProvider, "_gerar_uma_vez", _explode)

    with pytest.raises(KeyboardInterrupt):
        llm_providers.OllamaProvider()._ollama_generate_once(LOCAL, "m", "p", 10, True)

    assert dt.resumo_geracoes()["em_andamento"] == []
    assert dt.resumo_geracoes()["historico"][-1]["ok"] is False


# ---------------------------------------------------------------------------
# Leituras do sistema (Linux via /proc; nvidia-smi)
# ---------------------------------------------------------------------------

def test_meminfo_linux(tmp_path):
    f = tmp_path / "meminfo"
    f.write_text("MemTotal:       16000000 kB\nMemFree: 1000 kB\nMemAvailable:    4000000 kB\n")
    assert dt._meminfo_linux(str(f)) == (16_000_000 * 1024, 4_000_000 * 1024)


def test_meminfo_linux_sem_memavailable_soma_livre_buffers_cache(tmp_path):
    f = tmp_path / "meminfo"
    f.write_text("MemTotal: 1000 kB\nMemFree: 100 kB\nBuffers: 50 kB\nCached: 250 kB\n")
    assert dt._meminfo_linux(str(f)) == (1000 * 1024, 400 * 1024)


def test_rss_linux(tmp_path):
    f = tmp_path / "status"
    f.write_text("Name:\tpython\nVmRSS:\t  123456 kB\n")
    assert dt._rss_linux(str(f)) == 123456 * 1024


def test_tempos_cpu_linux(tmp_path):
    f = tmp_path / "stat"
    f.write_text("cpu  100 0 50 800 50 0 0 0 0 0\ncpu0 1 2 3\n")
    assert dt._tempos_cpu_linux(str(f)) == (150.0, 1000.0)


def test_uso_cpu_primeira_leitura_mede_e_a_seguinte_calcula(monkeypatch):
    monkeypatch.setattr(dt.time, "perf_counter", _relogio(10.0, 12.0))
    amostras = iter([(100.0, 1000.0), (400.0, 1500.0)])
    monkeypatch.setattr(dt, "_tempos_cpu_sistema", lambda: next(amostras))
    tempos = iter([(1.0, 1.0), (2.0, 2.0)])

    class _T:
        def __init__(self, u, s):
            self.user, self.system = u, s

    monkeypatch.setattr(dt.os, "times", lambda: _T(*next(tempos)))
    monkeypatch.setattr(dt.os, "cpu_count", lambda: 4)

    assert dt.uso_cpu() == {"sistema_pct": None, "processo_pct": None}
    valor = dt.uso_cpu()

    assert valor["sistema_pct"] == 60.0     # 300 ocupados de 500
    assert valor["processo_pct"] == 25.0    # 2 s de CPU em 2 s x 4 núcleos


def test_memoria_do_sistema_real_tem_tipos_coerentes():
    mem = dt.memoria()
    if mem["total_bytes"] is None:
        pytest.skip("leitura de memória não suportada nesta plataforma")
    assert 0 <= mem["disponivel_bytes"] <= mem["total_bytes"]
    assert 0 <= mem["uso_pct"] <= 100


def test_parse_nvidia_smi():
    saida = "NVIDIA GeForce RTX 4060, 8188, 6100, 87\nGPU, com vírgula, 1024, 512, [N/A]\nlixo\n"
    gpus = dt._parse_nvidia_smi(saida)
    assert gpus[0]["nome"] == "NVIDIA GeForce RTX 4060"
    assert gpus[0]["vram_total_bytes"] == 8188 * 1024 * 1024
    assert gpus[0]["vram_pct"] == round(100 * 6100 / 8188, 1)
    assert gpus[0]["uso_pct"] == 87.0
    assert gpus[1]["nome"] == "GPU, com vírgula" and gpus[1]["uso_pct"] is None
    assert len(gpus) == 2


def test_sem_nvidia_smi_nao_executa_nada(monkeypatch):
    monkeypatch.setattr(dt.shutil, "which", lambda _n: None)
    monkeypatch.setattr(dt.subprocess, "run", lambda *a, **k: pytest.fail("não devia rodar"))
    assert dt.gpus_nvidia() == []


def test_nvidia_smi_no_windows_nao_abre_janela_e_usa_cache(monkeypatch):
    chamadas = []

    class _Proc:
        returncode = 0
        stdout = "RTX, 8000, 4000, 10\n"

    def _run(cmd, **kwargs):
        chamadas.append(kwargs)
        return _Proc()

    monkeypatch.setattr(dt.shutil, "which", lambda _n: "nvidia-smi")
    monkeypatch.setattr(dt.subprocess, "run", _run)
    monkeypatch.setattr(dt.sys, "platform", "win32")

    assert dt.gpus_nvidia()[0]["vram_pct"] == 50.0
    assert dt.gpus_nvidia()[0]["vram_pct"] == 50.0   # 2ª leitura sai do cache
    assert len(chamadas) == 1
    assert "creationflags" in chamadas[0] and chamadas[0]["shell"] is False


# ---------------------------------------------------------------------------
# /api/ps do Ollama
# ---------------------------------------------------------------------------

class _Resp:
    def __init__(self, status, corpo):
        self.status_code = status
        self._corpo = corpo

    def json(self):
        return self._corpo


def test_ps_normaliza_modelos_e_rotula_hosts(monkeypatch):
    def _get(url, timeout):
        if url.startswith(REMOTO):
            raise ConnectionError("offline")
        return _Resp(200, {"models": [{"name": "qwen2.5:14b", "size": 10_000, "size_vram": 7_500,
                                       "details": {"parameter_size": "14.8B",
                                                   "quantization_level": "Q4_K_M"}}]})

    monkeypatch.setattr(dt.requests, "get", _get)

    modelos, hosts = dt.modelos_carregados()

    assert hosts == [{"host": "pc-remoto", "online": False},
                     {"host": "Este computador", "online": True}]
    assert modelos == [{
        "host": "Este computador", "nome": "qwen2.5:14b", "tamanho_bytes": 10_000,
        "vram_bytes": 7_500, "ram_bytes": 2_500, "gpu_pct": 75.0, "parametros": "14.8B",
        "quantizacao": "Q4_K_M", "contexto": None, "expira_em": None,
    }]


def test_ps_host_offline_fica_em_backoff(monkeypatch):
    chamadas = []

    def _get(url, timeout):
        chamadas.append(url)
        raise ConnectionError("offline")

    monkeypatch.setattr(dt.requests, "get", _get)

    dt.modelos_carregados()
    dt.modelos_carregados()

    assert len(chamadas) == 2  # um por host; a 2ª coleta não bate de novo nos offline


# ---------------------------------------------------------------------------
# Classificação de impacto
# ---------------------------------------------------------------------------

def _impacto(mem=None, cpu=None, modelos=None, gpus=None, geracao=None):
    return dt.avaliar_impacto(mem or {}, cpu or {}, modelos or [], gpus or [],
                              geracao or _geracao_vazia())


def test_sem_sinais_o_impacto_e_baixo():
    r = _impacto(mem={"total_bytes": 100, "disponivel_bytes": 60}, cpu={"sistema_pct": 30.0})
    assert r["nivel"] == "baixo" and r["motivos"] == []
    assert r["com_dados_de_geracao"] is False


@pytest.mark.parametrize("disponivel,nivel", [(25, "baixo"), (15, "moderado"), (5, "alto")])
def test_ram_livre_define_o_nivel(disponivel, nivel):
    assert _impacto(mem={"total_bytes": 100, "disponivel_bytes": disponivel})["nivel"] == nivel


def test_modelo_todo_na_cpu_e_alto_e_offload_parcial_e_moderado():
    cpu = {"host": "Este computador", "nome": "a", "tamanho_bytes": 10, "vram_bytes": 0,
           "ram_bytes": 10, "gpu_pct": 0.0}
    parcial = {"host": "pc-remoto", "nome": "b", "tamanho_bytes": 10, "vram_bytes": 7,
               "ram_bytes": 3, "gpu_pct": 70.0}
    inteiro = {"host": "pc-remoto", "nome": "c", "tamanho_bytes": 10, "vram_bytes": 10,
               "ram_bytes": 0, "gpu_pct": 100.0}

    assert _impacto(modelos=[inteiro])["nivel"] == "baixo"
    r = _impacto(modelos=[parcial])
    assert r["nivel"] == "moderado" and "30% do modelo fora da GPU" in r["motivos"][0]["texto"]
    r = _impacto(modelos=[parcial, cpu])
    assert r["nivel"] == "alto" and "100% na CPU" in r["motivos"][0]["texto"]  # pior primeiro


@pytest.mark.parametrize("tps,nivel", [(40.0, "baixo"), (12.0, "moderado"), (3.0, "alto")])
def test_tokens_por_segundo_define_o_nivel(tps, nivel):
    r = _impacto(geracao=_geracao_vazia(amostras=3, tokens_s_mediana=tps))
    assert r["nivel"] == nivel
    assert r["segundos_por_1000_tokens"] == round(1000 / tps, 1)
    assert r["com_dados_de_geracao"] is True


@pytest.mark.parametrize("ttft,nivel", [(2.0, "baixo"), (12.0, "moderado"), (45.0, "alto")])
def test_tempo_ate_o_primeiro_token_define_o_nivel(ttft, nivel):
    assert _impacto(geracao=_geracao_vazia(amostras=1, ttft_s_mediana=ttft))["nivel"] == nivel


def test_falhas_so_pesam_quando_desperdicam_tempo_ou_sao_timeout():
    rapida = _geracao_vazia(falhas=1, falhas_com_custo=1, falhas_por_tipo={"badjson": 1},
                            segundos_em_falhas=0.2)
    lenta = _geracao_vazia(falhas=1, falhas_com_custo=1, falhas_por_tipo={"badjson": 1},
                           segundos_em_falhas=120.0)
    timeout = _geracao_vazia(falhas=2, falhas_com_custo=2, falhas_por_tipo={"timeout": 2},
                             segundos_em_falhas=2.0)

    assert _impacto(geracao=rapida)["nivel"] == "baixo"
    r = _impacto(geracao=lenta)
    assert r["nivel"] == "moderado" and "1 tentativa de geração falhou" in r["motivos"][0]["texto"]
    assert "2 tentativas de geração falharam (timeout: 2)" in _impacto(geracao=timeout)["motivos"][0]["texto"]


def test_cpu_saturada_e_vram_cheia_sao_moderados():
    assert _impacto(cpu={"sistema_pct": 97.0})["nivel"] == "moderado"
    gpu = {"nome": "RTX", "vram_pct": 98.0}
    assert _impacto(gpus=[gpu])["nivel"] == "moderado"


# ---------------------------------------------------------------------------
# Rota
# ---------------------------------------------------------------------------

@pytest.fixture
def cliente(monkeypatch):
    from fastapi.testclient import TestClient
    from backend.app import app

    monkeypatch.setattr(dt.requests, "get", lambda url, timeout: _Resp(200, {"models": []}))
    monkeypatch.setattr(dt.shutil, "which", lambda _n: None)
    with TestClient(app) as c:
        yield c


def test_rota_devolve_o_snapshot_completo_sem_urls(cliente):
    m = dt.iniciar_geracao("ollama", "m", LOCAL)
    m.contadores = {"eval_count": 30, "eval_duration": 1_000_000_000}
    dt.concluir_geracao(m, ok=True)

    r = cliente.get("/api/device/metrics?janela_min=15")

    assert r.status_code == 200
    d = r.json()
    for chave in ("memoria", "cpu", "gpus", "modelos", "hosts", "geracao", "impacto", "coleta_ms"):
        assert chave in d
    assert d["geracao"]["janela_min"] == 15
    assert d["geracao"]["tokens_s_mediana"] == 30.0
    assert d["impacto"]["nivel"] in ("baixo", "moderado", "alto")
    assert "teste:11434" not in r.text  # hosts só pelo rótulo


@pytest.mark.parametrize("janela", [0, 1441, -5])
def test_rota_valida_a_janela(cliente, janela):
    assert cliente.get(f"/api/device/metrics?janela_min={janela}").status_code == 422
