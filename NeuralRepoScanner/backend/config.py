# Importa o módulo 'os' para interagir com o sistema operacional e ler variáveis de ambiente
import logging
import os
from pathlib import Path
from dotenv import load_dotenv

_logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------
# Raízes da instalação (independência de localização)
# ---------------------------------------------------------------------
# Tudo o que a aplicação grava/lê do disco é derivado DESTAS raízes — nunca de
# um caminho absoluto fixo (ex.: D:\Projetos\...). Assim a instalação é
# autocontida: pode ser copiada/movida para qualquer pasta e continua
# funcionando, sem depender de (nem gravar em) outra cópia do projeto.
#   V1_ROOT  = .../NeuralRepoScanner   (código, .env, repos.db)
#   APP_ROOT = pai da v1                             (_reversa_sdd, _workspaces,
#                                                     Ferramentas_RE, Projetos_Demo)
V1_ROOT = Path(__file__).resolve().parent.parent
APP_ROOT = V1_ROOT.parent


def _flag_env(nome: str) -> bool:
    return os.getenv(nome, "").strip().lower() in ("1", "true", "yes", "on")


# O `.env` desta instalação é a fonte de verdade (override=True): garante que a
# cópia use a SUA configuração mesmo que o ambiente do Windows tenha variáveis de
# outra instalação, e que um restart pela UI releia o `.env` editado.
# NEURALREPO_SKIP_DOTENV=1 (setado pelos conftest da suíte de testes) pula o
# `.env` por completo — a suíte fica hermética: sem chaves reais de provider,
# sem warmup/scan de startup e sem os caminhos de produção do desenvolvedor.
if not _flag_env("NEURALREPO_SKIP_DOTENV"):
    load_dotenv(V1_ROOT / ".env", override=True)

# Conexões salvas pela interface (aba Conexões): hosts Ollama remotos, chaves do
# OpenRouter, host local, nomes de dispositivo e permissão de nuvem. Ficam em
# configuracao_local.json, fora do Git; o item escolhido como "em uso" vale por
# cima do .env. Ver backend/configuracao_local.py.
from backend import configuracao_local as _configuracao_local  # noqa: E402

# Arquivo ilegível: fail-closed (sem host remoto, sem chave, sem nuvem) até ser
# corrigido, em vez de voltar ao .env sem aviso. A aba Conexões mostra o erro.
try:
    _LOCAL = _configuracao_local.selecao(_configuracao_local.ler())
    ERRO_CONFIG_LOCAL = ""
except _configuracao_local.ArquivoIlegivel as _erro_local:
    _LOCAL = _configuracao_local.selecao_bloqueada()
    ERRO_CONFIG_LOCAL = str(_erro_local)
    _logger.error(f"configuracao_local: {ERRO_CONFIG_LOCAL}")


def _do_arquivo(campo: str, chave: str, padrao: str) -> str:
    """Valor escolhido na interface para `campo`, ou `padrao` se ela não decide."""
    sel = _LOCAL[campo]
    return sel[chave] if sel is not None else padrao


def resolve_app_path(valor: str | os.PathLike) -> Path:
    """Resolve um caminho de configuração: relativo → relativo a `APP_ROOT`.

    Permite escrever no `.env` caminhos portáveis como `Projetos_Demo` ou
    `Ferramentas_RE\\cfr\\cfr.jar`, que continuam válidos se a pasta do projeto
    for movida. Caminhos absolutos são devolvidos como estão.
    """
    p = Path(os.path.expandvars(os.path.expanduser(str(valor).strip())))
    return p if p.is_absolute() else (APP_ROOT / p)


def _int_env(nome: str, padrao: int) -> int:
    """Lê um inteiro do ambiente; valor vazio/inválido cai no padrão com aviso."""
    bruto = os.getenv(nome, "").strip()
    if not bruto:
        return padrao
    try:
        return int(bruto)
    except ValueError:
        _logger.warning(f"{nome}={bruto!r} não é inteiro — usando o padrão {padrao}")
        return padrao


def _float_env(nome: str, padrao: float) -> float:
    """Lê um número decimal do ambiente (data-routers#7).

    Aceita a vírgula decimal do pt-BR (`5,40`); valor vazio/inválido cai no padrão
    com aviso que NOMEIA a variável (antes um `float()` cru derrubava o import do
    backend com um ValueError anônimo)."""
    bruto = os.getenv(nome, "").strip()
    if not bruto:
        return padrao
    try:
        valor = float(bruto.replace(",", "."))
    except ValueError:
        valor = None
    if valor is None or valor != valor or valor in (float("inf"), float("-inf")):
        _logger.warning(f"{nome}={bruto!r} não é um número — usando o padrão {padrao}")
        return padrao
    return valor


_VERDADEIROS = ("1", "true", "yes", "on", "sim")
_FALSOS = ("0", "false", "no", "off", "não", "nao")


def _bool_env(nome: str, padrao: bool) -> bool:
    """Lê uma flag booleana do ambiente com UMA regra para todas (data-routers#20).

    Verdadeiro: 1/true/yes/on/sim; falso: 0/false/no/off/não (sem diferenciar caixa).
    Antes AUTO_REVERSA, USE_GITHUB, STARTUP_SCAN_ENABLED e LLM_WARMUP_ON_STARTUP só
    aceitavam o texto exato 'true' — `USE_GITHUB=1` DESLIGAVA a busca no GitHub em
    silêncio — enquanto ADMIN_ALLOW_REMOTE já aceitava 1/yes/on. Vazio → padrão;
    valor irreconhecível → padrão com aviso que nomeia a variável."""
    bruto = os.getenv(nome, "").strip()
    if not bruto:
        return padrao
    valor = bruto.lower()
    if valor in _VERDADEIROS:
        return True
    if valor in _FALSOS:
        return False
    _logger.warning(f"{nome}={bruto!r} não é um valor booleano reconhecido "
                    f"(use true/false) — usando o padrão {padrao}")
    return padrao


# Porta HTTP do servidor (padrão 9000). CORS, TrustedHost, o restart pela UI e
# os launchers (.bat/.vbs) leem daqui/do .env.
APP_PORT = _int_env("APP_PORT", 9000)

# Raízes dos artefatos da Reversa. Sobrescrevíveis por env (usado pela suíte de
# testes para nunca tocar os artefatos de produção, e por containers Docker).
SDD_BASE = resolve_app_path(os.getenv("REVERSA_SDD_BASE") or "_reversa_sdd")
WORKSPACE_BASE = resolve_app_path(os.getenv("REVERSA_WORKSPACE_BASE") or "_workspaces")

# Caminhos de ferramentas externas de engenharia reversa: aceitam valor relativo
# a APP_ROOT (ex.: `Ferramentas_RE\ilspy\ilspycmd.exe`). Normalizamos aqui, uma
# vez, para absoluto — os consumidores leem `os.environ` em tempo de chamada e
# subprocessos (DOTNET_ROOT/JAVA_HOME) exigem caminho absoluto. Um nome puro sem
# separador (ex.: `wakaru`) continua significando "procurar no PATH".
_ENV_CAMINHOS_FERRAMENTAS = (
    "ILSPYCMD_PATH", "CFR_JAR_PATH", "JAVA_PATH", "JAVA_HOME",
    "GHIDRA_HEADLESS_PATH", "DOTNET_ROOT", "WAKARU_BIN", "HUMANIFY_PATH", "WEBCRACK_CLI",
)
for _chave in _ENV_CAMINHOS_FERRAMENTAS:
    _valor = os.environ.get(_chave, "").strip()
    if _valor and not Path(_valor).is_absolute() and ("/" in _valor or "\\" in _valor):
        os.environ[_chave] = str(resolve_app_path(_valor))
    if _valor and not Path(os.environ[_chave]).exists() and ("/" in _valor or "\\" in _valor):
        _logger.warning(f"{_chave} aponta para um caminho inexistente: {os.environ[_chave]}")

# Host Ollama remoto (opcional: outra máquina da rede local ou da tailnet, tentada
# primeiro) e host local (fallback).
#
# O default do remoto é VAZIO de propósito: o endereço de um nó de rede privada
# é de cada instalação e não pertence ao código versionado (antes havia um IP de
# tailnet fixo aqui, que vazava a topologia de rede de quem escreveu). Vazio
# significa "sem host remoto", e a camada LLM filtra hosts vazios.
#
# Precedência: o que o usuário salvou na interface (configuracao_local.json),
# depois o .env, depois o padrão. VALORES_DO_ENV guarda o que veio do .env para
# um campo limpo na interface voltar a ele sem reiniciar.
#
# O host local é sempre este computador, o que roda a aplicação. Um
# OLLAMA_LOCAL_URL do .env, ou um endereço salvo no arquivo, que aponte para
# outra máquina é ignorado: vale o próximo da ordem, até o padrão
# (http://127.0.0.1:11434), e o terminal avisa ao iniciar. A regra fica num
# lugar só, configuracao_local.host_local_em_uso, que a aba Conexões também usa.
# Outra máquina entra como host remoto, pela Tailscale.
#
# O host remoto em uso nunca é o próprio host local. Se, depois dessa regra, o
# host remoto escolhido ficar igual ao host local, ele sai de uso, também com
# aviso (configuracao_local.host_remoto_em_uso).
_ENV_HOST_REMOTO = os.getenv("OLLAMA_REMOTO_URL", "").strip()
_ENV_HOST_LOCAL = os.getenv("OLLAMA_LOCAL_URL", _configuracao_local.URL_HOST_LOCAL_PADRAO).strip()
_HOST_LOCAL = _configuracao_local.host_local_em_uso(
    _do_arquivo("host_local", "url", ""), _ENV_HOST_LOCAL, _do_arquivo("host_local", "nome", ""))
OLLAMA_LOCAL_URL = _HOST_LOCAL["url"]
_HOST_REMOTO = _configuracao_local.host_remoto_em_uso(
    _do_arquivo("host_remoto", "url", _ENV_HOST_REMOTO),
    _do_arquivo("host_remoto", "nome", os.getenv("OLLAMA_REMOTO_NOME", "").strip()), OLLAMA_LOCAL_URL)
OLLAMA_REMOTO_URL = _HOST_REMOTO["url"]
# Avisos do boot: um host local ignorado por não ser deste computador e um host
# remoto fora de uso por ser o próprio host local (vazio quando não houve nenhum).
AVISOS_HOST_LOCAL = tuple(_HOST_LOCAL["avisos"] + _HOST_REMOTO["avisos"])
for _aviso in AVISOS_HOST_LOCAL:
    _logger.warning(_aviso)
# Nome de cada dispositivo, como aparece na interface. Vazio = o sistema escolhe
# (configuracao_local.nome_exibido): nome da máquina na rede ou deste computador.
# O nome salvo junto com um endereço de host local ignorado também é ignorado.
NOME_HOST_REMOTO = _HOST_REMOTO["nome"]
NOME_HOST_LOCAL = _HOST_LOCAL["nome_salvo"] or os.getenv("OLLAMA_LOCAL_NOME", "").strip()

# Sprint 28 (perf 2/3): mantém o modelo em VRAM entre requests para eliminar
# o cold start. Aceita: "1h", "30m", "-1" (manter sempre), "0" (descarregar
# imediatamente). Default "1h" cobre uma sessão típica de uso/auditoria.
OLLAMA_KEEP_ALIVE = os.getenv("OLLAMA_KEEP_ALIVE", "1h")

# Janela de contexto (num_ctx) que o Ollama deve ALOCAR por request.
# CRÍTICO: o default do Ollama é apenas 2048/4096 tokens — ele TRUNCA o prompt
# silenciosamente nesse tamanho mesmo que o modelo suporte 128K. Sem passar
# num_ctx explícito, prompts grandes (READMEs longos, código) perdem o final
# sem aviso, gerando análises pobres.
#
# Sprint 56 (it6): default elevado 16384 -> 32768. O prompt da Call A do
# Archaeologist da Reversa mede ~18.9k tokens (60k chars de código + grafo +
# schema); a 16384 o Ollama truncava a ENTRADA e enchia a janela inteira, sem
# espaço para gerar (1 token de saída → JSON vazio → "todos os providers
# falharam"). Provado empiricamente: a 32768 o prompt entra inteiro e o domínio
# (módulos/regras/ADRs/entidades) é extraído. Custo: KV-cache maior por modelo;
# os MoE A3B (qwen3-coder:30b ~17 GB) comportam folgado no host. Os modelos de
# raciocínio gastam parte da janela com <think>, então 32K dá folga real.
# Reduza no .env (ex: 16384) só se faltar VRAM e os repos forem pequenos.
OLLAMA_NUM_CTX = _int_env("OLLAMA_NUM_CTX", 32768)

# Timeout (segundos) do read do stream Ollama = teto para o PRÓXIMO chunk/token.
# Com stream=True, o read-timeout do requests mede o intervalo ENTRE chunks: um
# host SAUDÁVEL emite tokens continuamente (gap sub-segundo), então este teto NÃO
# corta uma geração longa porém saudável — ele só dispara quando o host fica todo
# este tempo SEM emitir nada (stall). Causa raiz confirmada ao vivo: o Ollama do
# host remoto carregou o modelo com size_vram=0 (100% CPU) e travou — 30 tokens não
# saíram em 150s. Com este teto o host travado falha rápido e o OllamaProvider faz
# FAILOVER para o outro host (o local) em vez de prender e estourar o teto do batch.
#
# Sprint 56 (it7): default 90 -> 240. O read-timeout cobre TAMBÉM o tempo até o
# 1º token, e durante o prompt-eval o Ollama fica EM SILÊNCIO. Com num_ctx=32768
# o prompt da Reversa (~18.9k tokens) leva ~156s de prompt-eval silencioso
# (medido); a 90s o stream "estolava" antes do 1º token e fazia FAILOVER FALSO
# para um modelo fraco (7b/llama3.1:8b) → domínio fraco. 240s cobre o prompt-eval
# com folga; o teto wall-clock (OLLAMA_GEN_DEADLINE_S) continua sendo o backstop
# do host genuinamente travado. Aumente se rodar prompts ainda maiores.
OLLAMA_READ_TIMEOUT_S = _int_env("OLLAMA_READ_TIMEOUT_S", 240)

# Teto de tempo TOTAL (wall-clock) de UMA geração Ollama, independente de chegar
# chunk ou não. O OLLAMA_READ_TIMEOUT_S acima só pega STALL (silêncio entre
# chunks); um modelo 32B em CPU que gera devagar mas CONSTANTE (1 token a cada
# poucos segundos) nunca o dispara e uma única fase pode levar HORAS. Este
# deadline aborta a geração lenta-mas-constante e devolve sinal 'timeout', de
# modo que o failover (build_ollama_attempt_plan) tente o próximo host/modelo
# (host local/modelo menor). Fail-secure: o sistema desiste rápido em vez de prender
# horas. Default 10 min/chamada; aumente se gerar Blueprints grandes em GPU.
OLLAMA_GEN_DEADLINE_S = _int_env("OLLAMA_GEN_DEADLINE_S", 600)

# Modelo de EMBEDDING para a busca semântica (Sprint 45). Roda via /api/embeddings
# do Ollama em qualquer host que o tenha. Default `bge-m3`: MULTILÍNGUE, ótimo
# para pt-BR (o conteúdo deste sistema é em português). Medido aqui: o
# `nomic-embed-text` (centrado em inglês) não discriminava o pt-BR — cossenos
# todos ~0.6 e ranking quase aleatório. O `bge-m3` separa bem os significados.
# Baixe uma vez:  ollama pull bge-m3   (~1.2GB; rode num host com o modelo).
# Alternativa leve (inglês, ~270MB): EMBED_MODEL=nomic-embed-text no .env.
# Os prefixos search_query/search_document são aplicados SÓ para modelos nomic
# (bge-m3 não os usa). Trocar o EMBED_MODEL exige reconstruir o índice.
EMBED_MODEL = os.getenv("EMBED_MODEL", "bge-m3")

# MODELO_ANALISE = análise rápida do card/Histórico (o-que-faz, segurança,
# aplicabilidade). Prioriza VELOCIDADE: um modelo instruct de 8B descreve o repo
# com qualidade equivalente ao 32B de raciocínio em ~1/5 do tempo (medido:
# 60s vs 288s no mesmo repo). Cadeia primário→fallbacks; o escalonamento por
# repo (analyze_repository) sobe/desce nela conforme contexto/RAM/timeout.
# Padrão = quantização escolhida no benchmark do grupo (docs/benchmark-quantizacao):
# o Llama 3.1 8B Instruct em Q4_K_M e, de reserva, o llama3.2:latest. São nomes
# do registro do Ollama (ollama pull), os mesmos do .env.example. Se o .env
# definir MODELO_ANALISE, ele vale por cima deste padrão.
MODELO_ANALISE = os.getenv("MODELO_ANALISE", "llama3.1:8b-instruct-q4_K_M,llama3.2:latest")
MODELO_BUSCA = os.getenv("MODELO_BUSCA", "qwen2.5-coder:32b,qwen2.5-coder:3b")

# MODELO_REVERSA = Engenharia Reversa (Blueprint, C4, ERD, SDD...). Variável
# separada da análise rápida, para quem quiser um modelo maior só na Reversa. Os
# 12 agentes da Reversa usam este modelo (via backend/agents/_helpers.py).
# O padrão é a mesma cadeia da análise: com ela, a Reversa termina num computador
# com GPU de 8 GB (medido numa pasta pequena: as 7 fases em cerca de 12 minutos).
# O padrão antigo pedia modelos de 30B ou mais, que só cabem num host com muita
# memória; sem eles, a Reversa caía num modelo de raciocínio de 8B que devolvia
# JSON inválido e não terminava. Quem tem um host maior pode pôr aqui um modelo
# de 30B (por exemplo, qwen3-coder:30b) e aceitar mais tempo e memória por agente.
MODELO_REVERSA = os.getenv("MODELO_REVERSA", "llama3.1:8b-instruct-q4_K_M,llama3.2:latest")


# Sprint 58 — capacidades portadas (repo-validator, skill-ab-benchmark). AGNÓSTICAS
# ao modelo: usam a cadeia do sistema (Ollama + fallback), nunca um provedor de
# nuvem. Env não setado → cai para uma cadeia existente (regressão zero, padrão
# dos tiers do model_router). Resolvido em tempo de CHAMADA (lazy) para o
# monkeypatch pegar.
def modelo_validator() -> str:
    """Cadeia de modelo do repo-validator (resumo de stack, plano, veredito).
    `MODELO_VALIDATOR` se setado; senão cai para `MODELO_ANALISE`."""
    return os.getenv("MODELO_VALIDATOR", "").strip() or MODELO_ANALISE


def modelo_benchmark() -> str:
    """Cadeia de modelo do skill-ab-benchmark (geração de código nos braços A/B).
    `MODELO_BENCHMARK` se setado; senão cai para `MODELO_REVERSA`."""
    return os.getenv("MODELO_BENCHMARK", "").strip() or MODELO_REVERSA


# Cotacao USD->BRL para a PREVISAO de custo do advisor (quando sugere OpenRouter).
# Reserva: com a nuvem permitida, o câmbio vem da AwesomeAPI
# (openrouter_catalog.fetch_usd_brl); este valor vale quando a rede falha.
COTACAO_USD_BRL = _float_env("COTACAO_USD_BRL", 5.40)  # aceita "5,40" (data-routers#7)

# Camada 1 do ranking de qualidade (LMArena/Arena — ranking por uso/Elo).
# OPCIONAL: por padrao vazio, o que faz o catalogo usar o SNAPSHOT embutido em
# openrouter_catalog._ARENA_SCORES (sem rede, 100% air-gapped). Se setado para a
# URL de um espelho JSON do leaderboard (ex.: o espelho nao-oficial
# api.wulong.dev/arena-ai-leaderboards/v1/leaderboard?name=text), o sistema busca
# os scores AO VIVO e os MESCLA por cima do snapshot. Em falha de rede, cai no
# snapshot automaticamente. NAO e garantido estavel (espelho nao-oficial), por
# isso o default deliberadamente vazio prioriza o snapshot.
ARENA_RANKING_URL = os.getenv("ARENA_RANKING_URL", "")

def _default_projects_path() -> str:
    """Caminho padrão da raiz de projetos (portfólio) — autocontido na instalação.

    Default: `<APP_ROOT>/Projetos_Demo`, um portfólio de demonstração que vem
    junto do projeto. Sobrescrevível via `PROJECTS_PATH` (absoluto, ou relativo
    a APP_ROOT). Nunca aponta por conta própria para fora da instalação — os
    brokers GRAVAM sugestões nos Radars/Roadmaps dos projetos desta pasta.
    """
    return str(APP_ROOT / "Projetos_Demo")


PROJECTS_PATH = str(resolve_app_path(os.getenv("PROJECTS_PATH") or _default_projects_path()))
HF_TOKEN = os.getenv("HF_TOKEN", "")
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")
USE_GITHUB = _bool_env("USE_GITHUB", True)

# ---------------------------------------------------------------------
# Provedores LLM remotos (Sprint 15) — todos opcionais.
# Sem nenhuma chave preenchida, o sistema opera 100% air-gapped via Ollama.
# ---------------------------------------------------------------------
_ENV_OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "").strip()
OPENROUTER_API_KEY = _do_arquivo("openrouter", "api_key", _ENV_OPENROUTER_API_KEY)
NOME_OPENROUTER = _do_arquivo("openrouter", "nome", os.getenv("OPENROUTER_NOME", "").strip())
# Modelo de ULTIMA INSTANCIA do OpenRouter: usado SO quando alguem chama o
# provider sem especificar modelo (caminho degradado/fallback). O caminho normal
# escolhe o modelo dinamicamente (advisor top-5). Configuravel para nao travar
# num modelo fixo. Default economico (flash) — chamada sem-modelo costuma ser
# fallback, onde barato+rapido faz mais sentido que o topo de linha.
OPENROUTER_DEFAULT_MODEL = os.getenv("OPENROUTER_DEFAULT_MODEL", "google/gemini-2.5-flash")
XAI_API_KEY = os.getenv("XAI_API_KEY", "")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
GOOGLE_GENERATIVE_AI_API_KEY = os.getenv("GOOGLE_GENERATIVE_AI_API_KEY", "")

# Sprint 36: NVIDIA NIM (build.nvidia.com) — endpoint OpenAI-compatible.
# Tier free dá acesso a um catálogo de ~125 modelos; o exato depende da conta.
#
# Bug histórico (20/05/2026): `meta/llama-3.1-405b-instruct`
# foi assumido como default sem validar — não existe no tier free e a API
# responde `404 page not found`. Modelo escolhido por validação ao vivo:
# `meta/llama-3.3-70b-instruct` (0.8s ping, presente em qualquer conta free).
NVIDIA_API_KEY = os.getenv("NVIDIA_API_KEY", "")
# Sprint 42.A (Quarentena de PI): default vazio. NVIDIA está fora da allowlist
# (QUARANTINE_ALLOWED_PROVIDERS) e não deve ter modelo ativo no código versionado.
NVIDIA_MODEL = os.getenv("NVIDIA_MODEL", "")

# Sprint 36: LM Studio — servidor LLM local com interface OpenAI-compatible
# (alternativa visual ao Ollama puro). Roda em http://localhost:1234 por
# default. O usuário escolhe qual modelo carregar na própria UI do LM Studio;
# aqui só precisamos saber a URL base e (opcional) o nome do modelo ativo.
LM_STUDIO_URL = os.getenv("LM_STUDIO_URL", "http://127.0.0.1:1234/v1")
LM_STUDIO_API_KEY = os.getenv("LM_STUDIO_API_KEY", "lm-studio")  # placeholder padrão do LM Studio
LM_STUDIO_MODEL = os.getenv("LM_STUDIO_MODEL", "")  # vazio = usa o modelo atualmente carregado

# Ordem de tentativa dos provedores. Apenas providers configurados são usados.
# Sprint 29: default começa por OpenRouter — quando o usuário tiver créditos,
# OpenRouter responde quase instantaneamente.
# Sprint 36: NVIDIA + LM Studio incluídos. Ordem otimizada para uso comum:
# OpenRouter (pago, mais rápido) → NVIDIA (gratuito remoto, bom no tier free) →
# Ollama (local, sem custo nenhum) → LM Studio (local alt) → demais opcionais.
# Sprint 42.A (Quarentena de PI): default reduzido aos 3 providers permitidos.
# NVIDIA/xAI/OpenAI/Google removidos do default versionado.
LLM_PROVIDER_ORDER = os.getenv(
    "LLM_PROVIDER_ORDER", "openrouter,ollama,lmstudio"
)
# Pin: força um provider específico, ignorando ordem e fallback.
LLM_PROVIDER_PIN = os.getenv("LLM_PROVIDER_PIN", "").strip()

# ---------------------------------------------------------------------
# Quarentena de Propriedade Intelectual (Sprint 42.A)
# ---------------------------------------------------------------------
# Allowlist ÚNICA de providers que podem entrar na chain de execução LLM.
# Mesmo que NVIDIA_API_KEY/XAI_API_KEY/OPENAI_API_KEY/GOOGLE_GENERATIVE_AI_API_KEY
# estejam presentes no ambiente, providers fora desta lista são IGNORADOS:
#   - no registry (llm_providers._PROVIDERS é filtrado por esta allowlist)
#   - em is_configured() (gate redundante de defesa em profundidade)
#   - em _resolve_provider_chain() (filtra a chain final + PIN + force_provider)
# Para reativar um provider, adicione seu nome em LLM_ALLOWED_PROVIDERS no .env
# (ex: LLM_ALLOWED_PROVIDERS=ollama,lmstudio,openrouter,nvidia).
_ALLOWED_DECLARADOS = {
    p.strip().lower()
    for p in os.getenv("LLM_ALLOWED_PROVIDERS", "ollama,lmstudio,openrouter").split(",")
    if p.strip()
}

# Modo somente local (proposta Edge AI): com LLM_LOCAL_ONLY=true, o padrão, só
# os providers que rodam na máquina do usuário entram na allowlist, mesmo que
# haja chave de nuvem no .env ou o nome dela em LLM_ALLOWED_PROVIDERS. Usar
# nuvem passa a exigir uma decisão explícita: LLM_LOCAL_ONLY=false. Antes,
# bastava cadastrar a chave do OpenRouter para o código analisado ir à nuvem
# antes do Ollama.
# A interface também pode permitir a nuvem (nuvem_permitida no arquivo local), com
# confirmação explícita do usuário; isso vale por cima do .env.
LOCAL_PROVIDERS = frozenset({"ollama", "lmstudio"})
_ENV_LLM_LOCAL_ONLY = _bool_env("LLM_LOCAL_ONLY", True)
LLM_LOCAL_ONLY = (not _LOCAL["nuvem_permitida"]) if _LOCAL["nuvem_permitida"] is not None \
    else _ENV_LLM_LOCAL_ONLY


def provedores_permitidos(declarados: set[str], somente_local: bool) -> set[str]:
    """Allowlist efetiva: a declarada, restrita aos locais no modo somente local."""
    return set(declarados) & LOCAL_PROVIDERS if somente_local else set(declarados)


QUARANTINE_ALLOWED_PROVIDERS = provedores_permitidos(_ALLOWED_DECLARADOS, LLM_LOCAL_ONLY)

# O que veio do .env (ou do padrão), para a configuração da interface voltar a
# estes valores quando um campo é limpo, sem reiniciar o servidor.
# DEFINIDOS_NO_ENV diz quais deles vieram mesmo do .env, e quais são o padrão do
# código, para a aba Conexões mostrar a origem certa. Cada constante tem o nome
# da variável do .env que a define. O OLLAMA_LOCAL_URL fica aqui como está no
# .env: quem o usa passa por configuracao_local.host_local_em_uso, que ignora o
# endereço de outra máquina.
DEFINIDOS_NO_ENV = frozenset(
    nome for nome in ("OLLAMA_REMOTO_URL", "OLLAMA_LOCAL_URL", "LLM_LOCAL_ONLY")
    if (os.getenv(nome) or "").strip())
VALORES_DO_ENV = {
    "OLLAMA_REMOTO_URL": _ENV_HOST_REMOTO,
    "OLLAMA_LOCAL_URL": _ENV_HOST_LOCAL,
    "NOME_HOST_REMOTO": os.getenv("OLLAMA_REMOTO_NOME", "").strip(),
    "NOME_HOST_LOCAL": os.getenv("OLLAMA_LOCAL_NOME", "").strip(),
    "OPENROUTER_API_KEY": _ENV_OPENROUTER_API_KEY,
    "NOME_OPENROUTER": os.getenv("OPENROUTER_NOME", "").strip(),
    "LLM_LOCAL_ONLY": _ENV_LLM_LOCAL_ONLY,
}

# ---------------------------------------------------------------------
# Comportamento de Engenharia Reversa automática
# ---------------------------------------------------------------------
# Quando True, runners de análise rápida (POST /api/analyze, /api/analyze_file,
# /api/update_all, /api/check_updates) disparam AUTOMATICAMENTE o pipeline
# Reversa completo (7+ fases LLM, 15-30 min por repo).
# Default False: análises rápidas só fazem avaliação básica (~1-2 min).
# O usuário pode gerar Blueprint Reversa explicitamente via
# `POST /api/reversa/analyze_by_id/{id}` ou `POST /api/reversa/batch`.
AUTO_REVERSA = _bool_env("AUTO_REVERSA", False)

# ---------------------------------------------------------------------
# Timeout wall-clock por repositório no batch (robustez R2)
# ---------------------------------------------------------------------
# Teto de tempo REAL para a análise rápida de UM repo dentro de
# analyze_file_runner. O read-timeout do requests (stream=True) nunca dispara
# durante geração longa do LLM, então sem este teto um repo lento (modelo em
# CPU, repo gigante) prendia o lote inteiro em 0/N. Ao estourar, o repo é
# marcado como erro e o batch segue. Default generoso (10 min) para acomodar
# modelos 32B; reduza no .env se usar modelos menores.
REPO_ANALYSIS_TIMEOUT_S = _int_env("REPO_ANALYSIS_TIMEOUT_S", 600)

# Teto wall-clock do PIPELINE de Reversa inteiro (7+ fases). O R2 acima só cobre
# a análise rápida do batch; os runners de reversa chamavam execute_full_pipeline
# DIRETO, sem teto — daí uma reversa ficar 3h+ presa numa geração lenta. Este
# deadline (espelha o R2, dimensionado p/ o pipeline completo) marca a task como
# erro e libera o usuário. Como o pipeline tem checkpoint, a retomada re-executa
# as fases pendentes. Complementar ao OLLAMA_GEN_DEADLINE_S: o deadline de geração
# é quem REALMENTE libera o worker (ThreadPoolExecutor.result(timeout) não mata a
# thread); este é a rede de segurança que reporta ao usuário. Default 1h.
REVERSA_PIPELINE_TIMEOUT_S = _int_env("REVERSA_PIPELINE_TIMEOUT_S", 3600)

# ---------------------------------------------------------------------
# Teto de tamanho do upload de ZIP (/api/reversa/upload_archive).
# ---------------------------------------------------------------------
# Sem teto, `await file.read()` carregava o corpo INTEIRO do multipart em RAM
# antes de qualquer validação — um POST de vários GB esgotava a memória do
# processo (DoS). Lemos o corpo em chunks e abortamos (HTTP 413) ao ultrapassar
# este limite. Default 600MB acomoda o teto de extração (500MB) + overhead do
# ZIP comprimido. Ajuste no .env conforme o hardware.
MAX_UPLOAD_BYTES = _int_env("MAX_UPLOAD_BYTES", 600 * 1024 * 1024)

# ---------------------------------------------------------------------
# Autenticacao de endpoints destrutivos de sistema (Fix 4 - auditoria).
# ---------------------------------------------------------------------
# /api/system/shutdown e /api/system/restart matam/reiniciam o processo. Sem
# protecao, 1 POST derruba o servico se a porta APP_PORT for exposta (ex.: tailnet).
# Duas camadas:
#   1) Loopback-only por padrao: so aceita requisicoes de 127.0.0.1/::1. Defina
#      ADMIN_ALLOW_REMOTE=true para liberar acesso remoto (ex.: atras de reverse
#      proxy autenticado).
#   2) Token opcional: se ADMIN_TOKEN estiver setado, exige o header
#      X-Admin-Token correspondente (comparacao constant-time). Vazio = sem token
#      (mantem compatibilidade do uso local single-user).
ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "").strip()
ADMIN_ALLOW_REMOTE = _bool_env("ADMIN_ALLOW_REMOTE", False)

# Tamanho mínimo aceito para o ADMIN_TOKEN quando o acesso remoto está ligado.
# Não é uma medida de entropia, só um piso que barra o descuido óbvio ("123",
# "admin"): um token curto cai em minutos de força bruta contra um endpoint que
# desliga o servidor ou lê o disco.
ADMIN_TOKEN_MIN_LEN = 16

# Valores que NÃO servem como token, por aparecerem em exemplos e tutoriais.
_TOKENS_PROIBIDOS = frozenset({
    "changeme", "change-me", "admin", "password", "senha", "secret", "segredo",
    "token", "admin-token", "adm1n", "teste", "test", "example", "exemplo",
    "seu-token-aqui", "coloque-seu-token", "<segredo>", "segredo-forte",
})


class ConfiguracaoInsegura(RuntimeError):
    """Configuração que exporia a aplicação — o processo não deve subir com ela."""


def _validar_exposicao_remota(allow_remote: bool, token: str) -> None:
    """Recusa a combinação que deixa a API aberta na rede sem autenticação.

    `ADMIN_ALLOW_REMOTE=true` remove a barreira de loopback de propósito, e em
    `services/auth.py` a checagem de token só roda `if ADMIN_TOKEN`. Com o token
    vazio, as duas camadas somem ao mesmo tempo: qualquer host que alcance a porta
    passa a desligar o servidor, apagar o histórico e autorizar pastas para leitura.
    Antes nada avisava, e o default público `ADMIN_TOKEN=""` virava a configuração
    de produção de quem seguiu o README para servir fora do loopback.

    Falha fechada, no import do módulo: é melhor o servidor não subir (com uma
    mensagem que diz o que fazer) do que subir aberto sem ninguém notar.
    """
    if not allow_remote:
        return  # loopback-only: o token continua opcional, como sempre foi
    problema = None
    if not token:
        problema = "ADMIN_TOKEN está vazio"
    elif len(token) < ADMIN_TOKEN_MIN_LEN:
        problema = (f"ADMIN_TOKEN tem {len(token)} caracteres "
                    f"(mínimo {ADMIN_TOKEN_MIN_LEN})")
    elif token.lower() in _TOKENS_PROIBIDOS:
        problema = "ADMIN_TOKEN é um valor de exemplo, conhecido publicamente"
    if problema is None:
        return
    raise ConfiguracaoInsegura(
        f"ADMIN_ALLOW_REMOTE=true expõe os endpoints administrativos à rede, mas "
        f"{problema}. Sem token, qualquer máquina que alcance a porta pode desligar "
        f"o servidor, apagar o histórico e liberar pastas do disco para leitura.\n"
        f"Defina um ADMIN_TOKEN forte no .env (>= {ADMIN_TOKEN_MIN_LEN} caracteres), "
        f"por exemplo:\n"
        f'    python -c "import secrets; print(secrets.token_urlsafe(32))"\n'
        f"Ou remova ADMIN_ALLOW_REMOTE para voltar ao acesso apenas local (loopback)."
    )


_validar_exposicao_remota(ADMIN_ALLOW_REMOTE, ADMIN_TOKEN)

# ---------------------------------------------------------------------
# Sandbox de Engenharia Reversa local (Sprint 42.C — opt-in controlado)
# ---------------------------------------------------------------------
# Por padrão (Sprint 38 DAST), /api/reversa/scan_local e /analyze_local só
# aceitam paths dentro de PROJECTS_PATH ou WORKSPACE_BASE (_workspaces). Isso
# impede analisar PROGRAMAS INSTALADOS (ex: C:\Program Files\App).
#
# REVERSA_ALLOWED_ROOTS é um opt-in EXPLÍCITO: lista (separada por ';') de
# diretórios-raiz adicionais que o usuário autoriza para reversa local. O
# sandbox continua bloqueando tudo o que não estiver sob PROJECTS_PATH,
# _workspaces OU um destes roots. Exemplo no .env:
#   REVERSA_ALLOWED_ROOTS=C:\Program Files;C:\Program Files (x86);D:\Apps
# Usa ';' como separador (paths Windows contêm ':' do drive letter).
# Default vazio = comportamento idêntico ao sandbox original (seguro).
REVERSA_ALLOWED_ROOTS = [
    r.strip()
    for r in os.getenv("REVERSA_ALLOWED_ROOTS", "").split(";")
    if r.strip()
]

# ---------------------------------------------------------------------
# Comportamento de varredura de startup (Sprint 40.2 — perf fix)
# ---------------------------------------------------------------------
# Quando True (legado pré-40.2), o servidor dispara automaticamente no boot:
#   1. scan_and_process_roadmaps  — varre PDFs/DOCX/MD em PROJECTS_PATH,
#      chama LLM para cada Pedido sem resposta (rerank + tradução pt-BR).
#   2. scan_and_process_radars    — mesma coisa para Radar_de_Reaproveitamento.md
#   3. update_repos_and_skills    — GitHub API para até 20 repos do histórico
#      + LLM por skill nova ainda não indexada.
# Cada um dispara várias chamadas LLM serializadas pelo `_llm_lock`. Com um
# modelo 32B no host remoto em cold start via Tailscale, isso podia segurar tudo
# por minutos antes de qualquer interação real do usuário.
#
# Default False (Sprint 40.2): o usuário aciona conscientemente via:
#   POST /api/process_roadmaps
#   POST /api/process_radars (futuro)
#   POST /api/update_all
# para evitar surpresa de servidor "lento sem motivo" no boot.
STARTUP_SCAN_ENABLED = _bool_env("STARTUP_SCAN_ENABLED", False)

# Quando True (default), dispara um "ping" leve no Ollama no boot para que o
# modelo entre em VRAM antes da primeira análise real. Sprint 40.2 alterou
# para fazer chamada HTTP DIRETA (sem adquirir `_llm_lock`), evitando que o
# cold start de 30-300s bloqueie outros endpoints durante o aquecimento.
LLM_WARMUP_ON_STARTUP = _bool_env("LLM_WARMUP_ON_STARTUP", True)


# Pastas que nunca guardam skills do usuário (dependências, builds, VCS, caches):
# a busca de pastas `skills` não desce nelas (desempenho e ruído).
_DIRS_IGNORADOS_SKILLS = frozenset({
    "node_modules", ".git", ".hg", ".svn", ".venv", "venv", "env", "__pycache__",
    "site-packages", "dist", "build", ".tox", ".mypy_cache", ".pytest_cache",
    ".idea", ".vscode", "_workspaces", "_reversa_sdd",
})
# Profundidade máxima (a partir da pasta do projeto) em que uma pasta `skills` é
# procurada: cobre `<proj>/skills`, `<proj>/.agent/skills` e `<proj>/<sub>/skills`.
_PROFUNDIDADE_MAX_SKILLS = 4


def get_skills_dirs() -> list[str]:
    """Retorna a lista de diretórios de skills nos projetos locais.

    Avaliada sob demanda (não no import) para evitar travamento do startup
    quando PROJECTS_PATH aponta para HDD lento, drive de rede ou caminho
    inexistente. Listagem é re-feita a cada chamada — uso típico é raro.

    Etapa 3 (data-routers#3): antes só `<proj>/skills` era considerado, mas no
    portfólio real as skills vivem em `<proj>/.agent/skills/<nome>/SKILL.md`,
    `<proj>/skills/<nome>/SKILL.md` e `<proj>/<subprojeto>/skills/*.md` — o scan
    achava 0 skills. Agora procura pastas chamadas `skills` (inclusive dentro de
    pastas ocultas como `.agent`) até `_PROFUNDIDADE_MAX_SKILLS` níveis, pulando
    dependências/builds (`_DIRS_IGNORADOS_SKILLS`). Só devolve pastas existentes.
    """
    if not os.path.exists(PROJECTS_PATH):
        return []
    try:
        projetos = sorted(d for d in os.listdir(PROJECTS_PATH) if os.path.isdir(os.path.join(PROJECTS_PATH, d)))
    except OSError:
        return []
    encontrados: list[str] = []
    for proj in projetos:
        raiz = os.path.join(PROJECTS_PATH, proj)
        for atual, subdirs, _arquivos in os.walk(raiz):
            if atual != raiz and os.path.basename(atual).lower() == "skills":
                encontrados.append(atual)
                subdirs[:] = []  # o scanner lê os .md e as <nome>/SKILL.md daqui
                continue
            rel = os.path.relpath(atual, raiz)
            nivel = 0 if rel == "." else rel.count(os.sep) + 1
            if nivel >= _PROFUNDIDADE_MAX_SKILLS:
                subdirs[:] = []
                continue
            subdirs[:] = sorted(s for s in subdirs if s.lower() not in _DIRS_IGNORADOS_SKILLS)
    return encontrados


# Compatibilidade retroativa: módulos antigos importavam SKILLS_DIRS como lista.
# Mantemos o nome, mas a lista é refeita a CADA leitura (data-routers#21): antes
# ficava guardada a da 1ª leitura e um projeto criado depois só aparecia após
# reiniciar o servidor. A listagem é barata e o uso é raro (ver get_skills_dirs).
class _LazySkillsDirs:
    """Proxy lazy para SKILLS_DIRS — lista o disco sempre que alguém itera/acessa."""

    def _resolve(self) -> list[str]:
        return get_skills_dirs()

    def __iter__(self):
        return iter(self._resolve())

    def __len__(self):
        return len(self._resolve())

    def __getitem__(self, idx):
        return self._resolve()[idx]

    def __contains__(self, item):
        return item in self._resolve()

    def __repr__(self):
        return repr(self._resolve())


SKILLS_DIRS = _LazySkillsDirs()
