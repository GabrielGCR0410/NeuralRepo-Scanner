"""Script de verificação do modo local (scripts/verificar_modo_local.py)."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

_SCRIPTS_DIR = Path(__file__).parent.parent / "scripts"
sys.path.insert(0, str(_SCRIPTS_DIR))

import verificar_modo_local as vml  # noqa: E402


def test_trava_registra_e_bloqueia_so_o_que_sai_da_maquina():
    with vml.TravaDeRede() as trava:
        with pytest.raises(OSError):
            socket.create_connection(("203.0.113.7", 443), timeout=1)
        with pytest.raises(OSError):
            socket.getaddrinfo("openrouter.ai", 443)
        # Loopback passa pela trava (a porta 9 está fechada: recusa do sistema).
        # O timeout é folgado porque no Windows essa recusa leva cerca de 2 s.
        with pytest.raises(ConnectionRefusedError):
            socket.create_connection(("127.0.0.1", 9), timeout=5)
    assert any("203.0.113.7" in t for t in trava.tentativas)
    assert "DNS openrouter.ai" in trava.tentativas
    assert not any("127.0.0.1" in t for t in trava.tentativas)


@pytest.fixture
def so_a_analise(monkeypatch):
    """Cada teste olha só a análise: estatísticas de uso vazias, cadeia de
    modelos fixa e os itens de configuração dados como OK."""
    from backend import config, state

    monkeypatch.setattr(state, "llm_usage_stats", {})
    monkeypatch.setattr(config, "MODELO_ANALISE", "falso:q4,menor:latest")
    monkeypatch.setattr(vml, "verificar_configuracao",
                        lambda: [{"item": "x", "ok": True, "detalhe": ""}])


def _analise_dublada(pedido="falso:q4", respondeu="falso:q4", **extra):
    """analyze_repository dublado. Registra o uso como o provider real faz
    (record_llm_usage com o modelo que respondeu) e devolve o modelo PEDIDO em
    _model_used, como _call_ollama_with_escalation."""
    from backend.state import record_llm_usage

    def _analisar(repo, ctx):
        if respondeu:
            record_llm_usage("ollama", respondeu, True)
        res = {"success": True, "data": {"seguro": "Sim", "nivel_risco": "Baixo"},
               "_provider": "ollama", **extra}
        if pedido:
            res["_model_used"] = pedido
        return res

    return _analisar


def test_analise_que_tenta_sair_da_maquina_falha_a_verificacao(monkeypatch, capsys, so_a_analise):
    from backend import llm_analyzer

    analisar = _analise_dublada()

    def analise_que_vaza(repo, ctx):
        try:
            socket.create_connection(("198.51.100.20", 443), timeout=1)
        except OSError:
            pass
        return analisar(repo, ctx)

    monkeypatch.setattr(llm_analyzer, "analyze_repository", analise_que_vaza)
    assert vml.main(["--analisar"]) == 2
    assert "Conexões externas tentadas: 1" in capsys.readouterr().out


def test_analise_local_passa(monkeypatch, tmp_path, so_a_analise):
    from backend import llm_analyzer

    monkeypatch.setattr(llm_analyzer, "analyze_repository", _analise_dublada())
    saida = tmp_path / "verificacao.json"
    assert vml.main(["--analisar", "--saida", str(saida)]) == 0
    analise = json.loads(saida.read_text(encoding="utf-8"))["analise"]
    assert analise["conexoes_externas_tentadas"] == []
    assert (analise["modelo"], analise["modelo_configurado"]) == ("falso:q4", "falso:q4")
    assert analise["modelo_confere"] is True


def test_modelo_trocado_pelo_ollama_falha_a_verificacao(monkeypatch, capsys, so_a_analise):
    """O pedido não existe no host e a aplicação usa outro da mesma família:
    a linha Modelo mostra quem respondeu, e a verificação falha."""
    from backend import llm_analyzer

    monkeypatch.setattr(llm_analyzer, "analyze_repository",
                        _analise_dublada(pedido="falso:q4", respondeu="falso:q8"))
    assert vml.main(["--analisar"]) == 2
    saida = capsys.readouterr().out
    assert "Modelo: falso:q8 |" in saida
    assert ("[FALHA] Modelo que respondeu é o configurado: "
            "respondeu falso:q8, configurado falso:q4") in saida


def test_sem_modelo_que_respondeu_a_estatistica_antiga_nao_conta(monkeypatch, capsys, so_a_analise):
    """LLM fora do ar e só o veredito determinístico: o último modelo de uma
    chamada anterior não passa por modelo que respondeu."""
    from backend import llm_analyzer
    from backend.state import record_llm_usage

    record_llm_usage("ollama", "falso:q4", True)  # chamada anterior, de outro fluxo
    monkeypatch.setattr(llm_analyzer, "analyze_repository",
                        _analise_dublada(pedido=None, respondeu=None, deterministic_only=True))
    assert vml.main(["--analisar"]) == 2
    assert "respondeu nenhum, configurado falso:q4" in capsys.readouterr().out


@pytest.mark.parametrize("respondeu, configurado, confere", [
    ("llama3.1:8b-instruct-q4_K_M", "llama3.1:8b-instruct-q4_K_M", True),
    ("llama3.2:latest", "llama3.2", True),  # sem tag é ':latest' para o Ollama
    ("llama3.1:8b", "llama3.1:8b-instruct-q4_K_M", False),  # mesma família, outro modelo
    (None, "llama3.2:latest", False),
])
def test_comparacao_do_modelo_com_o_configurado(respondeu, configurado, confere):
    assert vml._mesmo_modelo(respondeu, configurado) is confere


def test_configuracao_padrao_passa_em_processo_novo():
    """Sem LLM_LOCAL_ONLY no ambiente (padrão do usuário) e hosts em loopback,
    todos os itens de configuração conferem."""
    env = os.environ.copy()
    env.pop("LLM_LOCAL_ONLY", None)
    env["OPENROUTER_API_KEY"] = "sk-or-chave-de-teste"  # pragma: allowlist secret
    proc = subprocess.run([sys.executable, str(_SCRIPTS_DIR / "verificar_modo_local.py")],
                          cwd=_SCRIPTS_DIR.parent, env=env, capture_output=True,
                          text=True, timeout=180)
    assert proc.returncode == 0, proc.stdout + proc.stderr[-2000:]
    assert "FALHA" not in proc.stdout


def _rodar_com_conexoes(tmp_path, host_remoto_ativo):
    """Roda o script num processo novo com um configuracao_local.json próprio (o
    config o lê no import): um dispositivo da Tailscale salvo e o que está em uso."""
    arquivo = tmp_path / "configuracao_local.json"
    arquivo.write_text(json.dumps({
        "versao": 2, "tailscale_este_dispositivo": "pc-do-grupo",
        "hosts_remotos": [{"id": "h_0000abcd", "nome": "PC remoto", "nome_automatico": False,
                           "url": "http://100.64.0.10:11434", "criado_em": "", "atualizado_em": "",
                           "usado_em": ""}],
        "host_remoto_ativo": host_remoto_ativo,
    }), encoding="utf-8")
    env = os.environ.copy()
    env.pop("LLM_LOCAL_ONLY", None)
    env.update({"NEURALREPO_CONFIG_LOCAL_PATH": str(arquivo), "PYTHONIOENCODING": "utf-8"})
    return subprocess.run([sys.executable, str(_SCRIPTS_DIR / "verificar_modo_local.py")],
                          cwd=_SCRIPTS_DIR.parent, env=env, capture_output=True,
                          encoding="utf-8", timeout=180)


def test_dispositivo_remoto_em_uso_falha_a_verificacao(tmp_path):
    """Com o host remoto pela Tailscale em uso, a inferência sai deste computador."""
    proc = _rodar_com_conexoes(tmp_path, "h_0000abcd")
    assert proc.returncode == 2, proc.stdout + proc.stderr[-2000:]
    assert ("[FALHA] OLLAMA_REMOTO_URL nesta máquina: http://100.64.0.10:11434 "
            "(outra máquina: não é inferência no dispositivo)") in proc.stdout
    assert proc.stdout.count("[FALHA]") == 1


def test_host_local_escolhido_passa_com_o_dispositivo_salvo(tmp_path):
    """"Host local (padrão)": o dispositivo continua salvo, mas não é usado."""
    proc = _rodar_com_conexoes(tmp_path, "nenhum")
    assert proc.returncode == 0, proc.stdout + proc.stderr[-2000:]
    assert "OLLAMA_REMOTO_URL" not in proc.stdout and "FALHA" not in proc.stdout


def test_opt_in_de_nuvem_falha_a_verificacao():
    env = os.environ.copy()
    env.update({"LLM_LOCAL_ONLY": "false", "OPENROUTER_API_KEY": "sk-or-chave-de-teste",  # pragma: allowlist secret
                "LLM_ALLOWED_PROVIDERS": "ollama,openrouter",
                "LLM_PROVIDER_ORDER": "openrouter,ollama"})
    proc = subprocess.run([sys.executable, str(_SCRIPTS_DIR / "verificar_modo_local.py")],
                          cwd=_SCRIPTS_DIR.parent, env=env, capture_output=True,
                          text=True, timeout=180)
    assert proc.returncode == 2
    assert "[FALHA] LLM_LOCAL_ONLY ligado" in proc.stdout


@pytest.mark.parametrize("url, desta_maquina", [
    ("http://127.0.0.2:11434", True),
    ("http://[::1]:11434", True),
    ("http://localhost:11434", True),
    # Aceitos pela aba Conexões no host local: o script segue a mesma regra.
    ("http://host.docker.internal:11434", True),
    ("http://app.localhost:11434", True),
    ("http://[::ffff:127.0.0.1]:11434", True),
    ("http://localhost.:11434", True),
    ("http://192.168.1.10:11434", False),
    ("http://100.64.0.10:11434", False),
    ("http://mini-pc.tail1234.ts.net:11434", False),
    ("http://localhost.exemplo.com:11434", False),
    ("http://host.docker.internal.exemplo.com:11434", False),
])
def test_host_local_segue_a_regra_da_aba_conexoes(monkeypatch, url, desta_maquina):
    """O que a aba aceita como "este computador" no host local não dá FALHA
    aqui, e o resto dá."""
    from backend import config

    monkeypatch.setattr(config, "OLLAMA_LOCAL_URL", url)
    item = next(i for i in vml.verificar_configuracao()
                if i["item"] == "OLLAMA_LOCAL_URL nesta máquina")
    assert item["ok"] is desta_maquina
    assert ("outra máquina" in item["detalhe"]) is not desta_maquina


def test_host_local_do_env_em_outra_maquina_e_ignorado_com_aviso(tmp_path):
    """O host local é sempre esta máquina: com outra no OLLAMA_LOCAL_URL do
    .env, a aplicação usa o padrão. A verificação confere (a inferência
    continua aqui) e mostra o aviso, que também vai para o JSON."""
    aviso = ('O OLLAMA_LOCAL_URL do .env não é um endereço deste computador e foi ignorado. O host local '
             'em uso é http://127.0.0.1:11434. Para usar o Ollama de outra máquina, escolha "Host remoto '
             'pela Tailscale" na aba Conexões.')
    saida = tmp_path / "verificacao.json"
    env = os.environ.copy()
    env.pop("LLM_LOCAL_ONLY", None)
    env.update({"OLLAMA_LOCAL_URL": "http://192.168.1.10:11434", "PYTHONIOENCODING": "utf-8",
                "NEURALREPO_CONFIG_LOCAL_PATH": str(tmp_path / "configuracao_local.json")})
    proc = subprocess.run([sys.executable, str(_SCRIPTS_DIR / "verificar_modo_local.py"),
                           "--saida", str(saida)],
                          cwd=_SCRIPTS_DIR.parent, env=env, capture_output=True,
                          encoding="utf-8", timeout=180)
    assert proc.returncode == 0, proc.stdout + proc.stderr[-2000:]
    assert "[OK] OLLAMA_LOCAL_URL nesta máquina: http://127.0.0.1:11434\n" in proc.stdout
    assert f"  [AVISO] {aviso}\n" in proc.stdout and "FALHA" not in proc.stdout
    assert "192.168.1.10" not in proc.stdout
    assert aviso in proc.stderr                       # a mesma frase que o servidor mostra ao iniciar
    assert json.loads(saida.read_text(encoding="utf-8"))["avisos"] == [aviso]


def test_sem_host_local_ignorado_nao_ha_aviso(monkeypatch, capsys, so_a_analise):
    assert vml._avisos_do_host_local() == []
    assert vml.main([]) == 0
    assert "[AVISO]" not in capsys.readouterr().out


@pytest.mark.parametrize("entrada", [
    "127.0.0.1:11500", "http://127.10.0.1", "localhost", "https://LOCALHOST.:8443",
    "http://app.localhost:11500", "http://[::1]:11500", "http://[::ffff:127.0.0.1]:11434",
    "http://host.docker.internal:11434", "127.0.0.1.",
])
def test_todo_host_local_aceito_pela_aba_e_desta_maquina(entrada):
    from backend import configuracao_local as cl

    assert vml._url_desta_maquina(cl.normalizar_url_host_local(entrada))


@pytest.mark.parametrize("nome, url, desta_maquina", [
    # Barra invertida antes do @: o urlparse lê 127.0.0.1, mas o cliente HTTP
    # conectaria em 100.64.0.5. O script marcava [OK].
    ("OLLAMA_REMOTO_URL", "http://100.64.0.5:11434\\@127.0.0.1", False),
    ("OLLAMA_LOCAL_URL", "http://100.64.0.5:11434\\@127.0.0.1:11434", False),
    ("LM_STUDIO_URL", "http://100.64.0.5:1234\\@127.0.0.1/v1", False),
    ("OLLAMA_REMOTO_URL", "http://127.0.0.1@100.64.0.5:11434", False),
    ("LM_STUDIO_URL", "ftp://127.0.0.1/v1", False),
    ("OLLAMA_REMOTO_URL", "http://[::1", False),          # sem o par do colchete: o script parava com erro
    ("LM_STUDIO_URL", "http://127.0.0.1:1234/v1", True),  # o caminho não muda o destino
    ("OLLAMA_REMOTO_URL", "http://host.docker.internal:11434", True),
])
def test_cada_host_e_lido_como_o_cliente_http_o_le(monkeypatch, nome, url, desta_maquina):
    """A mesma leitura para todos os hosts configurados: um endereço que o
    cliente HTTP leria de outro jeito, ou que não pode ser lido, dá FALHA."""
    from backend import config

    monkeypatch.setattr(config, nome, url)
    item = next(i for i in vml.verificar_configuracao() if i["item"] == f"{nome} nesta máquina")
    assert item["ok"] is desta_maquina
    assert ("outra máquina" in item["detalhe"]) is not desta_maquina


def test_host_remoto_igual_ao_host_local_sai_de_uso_com_aviso(tmp_path):
    """O .env com este computador como host remoto e outra máquina como host
    local: o host local cai no padrão, o host remoto (o mesmo endereço) sai de
    uso, e o relatório mostra os dois avisos, sem FALHA."""
    remoto = ('O host remoto configurado é o próprio host local (http://127.0.0.1:11434) e foi ignorado: a '
              'análise usa só o host local. Para usar o Ollama de outra máquina, escolha "Host remoto pela '
              'Tailscale" na aba Conexões.')
    env = os.environ.copy()
    env.pop("LLM_LOCAL_ONLY", None)
    env.update({"OLLAMA_LOCAL_URL": "http://192.168.1.10:11434", "OLLAMA_REMOTO_URL": "http://localhost:11434",
                "PYTHONIOENCODING": "utf-8",
                "NEURALREPO_CONFIG_LOCAL_PATH": str(tmp_path / "configuracao_local.json")})
    proc = subprocess.run([sys.executable, str(_SCRIPTS_DIR / "verificar_modo_local.py")],
                          cwd=_SCRIPTS_DIR.parent, env=env, capture_output=True,
                          encoding="utf-8", timeout=180)
    assert proc.returncode == 0, proc.stdout + proc.stderr[-2000:]
    assert "[OK] OLLAMA_LOCAL_URL nesta máquina: http://127.0.0.1:11434\n" in proc.stdout
    assert "OLLAMA_REMOTO_URL" not in proc.stdout and "FALHA" not in proc.stdout
    assert proc.stdout.count("  [AVISO] ") == 2 and f"  [AVISO] {remoto}\n" in proc.stdout


def test_trava_continua_so_com_o_loopback():
    """host.docker.internal e *.localhost passam pelo DNS do sistema, que pode
    dar um IP fora do loopback: a trava bloqueia a consulta antes de ela sair."""
    with vml.TravaDeRede() as trava:
        for nome in ("host.docker.internal", "app.localhost"):
            with pytest.raises(socket.gaierror):
                socket.getaddrinfo(nome, 11434)
    assert trava.tentativas == ["DNS host.docker.internal", "DNS app.localhost"]


def _itens_do_desminificador():
    return [i for i in vml.verificar_configuracao()
            if i["item"].startswith("JS_DEMINIFY_OLLAMA_URL")]


def test_desminificador_desligado_fica_fora_da_verificacao(monkeypatch):
    monkeypatch.delenv("ENABLE_JS_DEMINIFY", raising=False)
    monkeypatch.setenv("JS_DEMINIFY_OLLAMA_URL", "http://192.0.2.10:11434/v1")
    assert _itens_do_desminificador() == []


def test_desminificador_ligado_em_outra_maquina_falha(monkeypatch):
    monkeypatch.setenv("ENABLE_JS_DEMINIFY", "true")
    monkeypatch.setenv("JS_DEMINIFY_OLLAMA_URL", "http://192.0.2.10:11434/v1")
    [item] = _itens_do_desminificador()
    assert item["ok"] is False
    assert "192.0.2.10" in item["detalhe"]


def test_desminificador_ligado_sem_endereco_usa_o_loopback(monkeypatch):
    monkeypatch.setenv("ENABLE_JS_DEMINIFY", "true")
    monkeypatch.delenv("JS_DEMINIFY_OLLAMA_URL", raising=False)
    [item] = _itens_do_desminificador()
    assert item["ok"] is True
    assert item["detalhe"] == "http://127.0.0.1:11434/v1"
