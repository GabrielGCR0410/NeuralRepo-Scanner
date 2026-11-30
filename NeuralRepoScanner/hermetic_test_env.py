"""Ambiente HERMÉTICO para as suítes de teste (pytest da v1, registro TDD da raiz, behave).

Precisa ser ativado ANTES de qualquer `import backend...`: `backend/config.py`,
`backend/database.py` e o orquestrador leem estas variáveis no import. Por isso
os conftests e o `features/environment.py` chamam `ativar()` na primeira linha.

O que garante:
  * o `.env` do desenvolvedor NÃO é carregado (NEURALREPO_SKIP_DOTENV=1): sem
    chaves reais de OpenRouter/GitHub/HF, sem warmup do Ollama e sem startup scan;
  * banco, `_reversa_sdd`, `_workspaces` (checkpoints, índices de busca), portfólio
    (PROJECTS_PATH) e o log de custo de LLM apontam para um diretório temporário.
    Nem uma thread de pipeline que sobreviva ao teardown de um teste consegue
    gravar nos dados de produção.

Antes disto, rodar `pytest` na árvore real inseria tasks falsas no `repos.db`,
Blueprints falsos em `_reversa_sdd`/índice de busca e milhões de linhas falsas no
`.agent/llm_calls.log`.
"""
from __future__ import annotations

import atexit
import os
import shutil
import tempfile
from pathlib import Path

_CHAVES_SECRETAS = (
    "OPENROUTER_API_KEY", "NVIDIA_API_KEY", "XAI_API_KEY", "OPENAI_API_KEY",
    "GOOGLE_GENERATIVE_AI_API_KEY", "GITHUB_TOKEN", "HF_TOKEN", "ADMIN_TOKEN",
)


def ativar() -> Path:
    """Configura o ambiente hermético (idempotente) e devolve o diretório temporário."""
    existente = os.environ.get("NEURALREPO_HERMETIC_DIR")
    if existente and Path(existente).is_dir():
        return Path(existente)

    base = Path(tempfile.mkdtemp(prefix="neuralrepo_testes_"))
    for sub in ("sdd", "workspaces", "projetos", "logs"):
        (base / sub).mkdir()

    env = {
        "NEURALREPO_SKIP_DOTENV": "1",
        "NEURALREPO_HERMETIC_DIR": str(base),
        "NEURALREPO_DB_PATH": str(base / "repos.db"),
        "REVERSA_SDD_BASE": str(base / "sdd"),
        "REVERSA_WORKSPACE_BASE": str(base / "workspaces"),
        "PROJECTS_PATH": str(base / "projetos"),
        "LLM_CALLS_LOG_PATH": str(base / "logs" / "llm_calls.log"),
        "LLM_WARMUP_ON_STARTUP": "false",
        "STARTUP_SCAN_ENABLED": "false",
        "AUTO_REVERSA": "false",
        # Hosts de LLM numa porta morta de loopback (conexão recusada na hora).
        # Sem isto, testes que disparam o pipeline em background geravam de
        # verdade no Ollama LOCAL (127.0.0.1:11434) e o processo do pytest ficava
        # ~5 min preso no encerramento esperando a geração terminar.
        # Portas DISTINTAS: testes indexam mocks por URL de host. O LM Studio
        # fica no padrão (127.0.0.1:1234, só local) — há teste do valor padrão.
        "OLLAMA_REMOTO_URL": "http://127.0.0.1:9",
        "OLLAMA_LOCAL_URL": "http://127.0.0.1:19",
        # Os nomes de dispositivo do ambiente do desenvolvedor também não podem
        # mudar o que os testes veem.
        "OLLAMA_REMOTO_NOME": "",
        "OLLAMA_LOCAL_NOME": "",
        "OPENROUTER_NOME": "",
        "JS_DEMINIFY_OLLAMA_URL": "http://127.0.0.1:39",
        # Modo somente local DESLIGADO na suíte: boa parte dos testes exercita
        # a cadeia de fallback para a nuvem (OpenRouter, circuit-breaker, PIN)
        # com chaves falsas e a rede externa bloqueada. O modo em si tem testes
        # próprios (test_modo_somente_local.py), que montam a allowlist com ele
        # ligado e desligado.
        "LLM_LOCAL_ONLY": "false",
        # A configuração feita pela interface do desenvolvedor (host remoto,
        # chave do OpenRouter) não pode vazar para a suíte: o arquivo aponta
        # para o diretório temporário, onde não existe até um teste gravá-lo.
        "NEURALREPO_CONFIG_LOCAL_PATH": str(base / "configuracao_local.json"),
        # Caches do validador e do benchmark de skills (clones de terceiros e o
        # histórico de avaliações): um teste que esqueça de isolá-los não grava
        # em NeuralRepoScanner/.
        "VALIDATOR_CACHE_DIR": str(base / "validator_cache"),
        "BENCHMARK_CACHE_DIR": str(base / "benchmark_cache"),
    }
    env.update({chave: "" for chave in _CHAVES_SECRETAS})
    os.environ.update(env)

    if os.environ.get("NEURALREPO_TEST_ALLOW_NETWORK", "").strip().lower() not in ("1", "true", "yes", "on"):
        _bloquear_rede_externa()

    atexit.register(shutil.rmtree, base, True)
    return base


_HOSTS_LOCAIS = {"localhost", "127.0.0.1", "::1", "", None}


def _bloquear_rede_externa() -> None:
    """Recusa DNS e conexões para fora da máquina durante os testes.

    Medido antes desta trava: a suíte fazia dezenas de chamadas reais — API do
    GitHub (testes de /api/analyze), catálogo do OpenRouter (advisor de tamanho) e
    o Ollama do host remoto via Tailscale (testes de LLM e threads remanescentes).
    Com a trava, código que depende de rede recebe o mesmo erro de "sem conexão"
    que já sabe tratar, instantaneamente. Loopback continua liberado (servidores
    de teste locais). Desligue com NEURALREPO_TEST_ALLOW_NETWORK=1.
    """
    import socket

    if getattr(socket, "_neuralrepo_rede_bloqueada", False):
        return

    getaddrinfo_original = socket.getaddrinfo
    connect_original = socket.socket.connect

    def _getaddrinfo(host, *args, **kwargs):
        if host not in _HOSTS_LOCAIS and not str(host).startswith("127."):
            raise socket.gaierror(f"rede externa bloqueada nos testes: {host}")
        return getaddrinfo_original(host, *args, **kwargs)

    def _connect(self, endereco):
        host = endereco[0] if isinstance(endereco, tuple) else endereco
        if host not in _HOSTS_LOCAIS and not str(host).startswith("127."):
            raise ConnectionRefusedError(f"rede externa bloqueada nos testes: {endereco}")
        return connect_original(self, endereco)

    gethostbyaddr_original = socket.gethostbyaddr

    def _gethostbyaddr(ip, *args, **kwargs):
        # DNS reverso (nome automático de dispositivo) também é rede.
        if ip not in _HOSTS_LOCAIS and not str(ip).startswith("127."):
            raise socket.herror(f"DNS reverso bloqueado nos testes: {ip}")
        return gethostbyaddr_original(ip, *args, **kwargs)

    socket.getaddrinfo = _getaddrinfo
    socket.socket.connect = _connect
    socket.gethostbyaddr = _gethostbyaddr
    socket._neuralrepo_rede_bloqueada = True
