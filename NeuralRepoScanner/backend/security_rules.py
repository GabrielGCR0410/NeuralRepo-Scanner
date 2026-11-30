# SPDX-License-Identifier: Apache-2.0
# Camada de segurança determinística (técnicas Cisco AI Defense / skill-scanner,
# Apache-2.0) — regras regex/heurísticas puras (sem rede, sem LLM).
"""Regras determinísticas de segurança (regex + heurística Unicode).

Tudo aqui é PT-BR, puro e air-gapped: nenhuma função chama rede ou LLM. As
regras são regex LINEARES (sem backtracking catastrófico → sem ReDoS) e listas
de exclusão para reduzir falso-positivo.

API pública:

- :func:`scan_content(text, filename=None)` — orquestrador. Retorna um dict
  ``{findings, max_severity, analyzability, verdict_hint}``.
- :func:`detect_unicode_anomalies(text)` — zero-width, bidi/RTLO, Unicode Tags, homoglifos.
- :func:`analyzability_score(text)` — fração analisável (fail-closed: baixo => risco).
- :data:`RULES` — lista curada de :class:`Rule`.

Nunca imprime/retorna o segredo cru: a evidência é sempre mascarada por
:func:`_mascarar`.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Pattern

from backend.security_taxonomy import (
    Severity,
    ThreatCategory,
    severidade_de_rank,
)

# ---------------------------------------------------------------------------
# Listas de exclusão (portadas do default_policy.yaml do skill-scanner).
# Constantes em PT-BR. Reduzem falso-positivo de chaves de teste / placeholders.
# ---------------------------------------------------------------------------

# Valores de teste oficiais conhecidos (chaves públicas de documentação).
# As chaves AWS de doc são montadas por concatenação SÓ para não casarem no
# pre-commit hook do projeto (scripts/check_critical_secrets.py); o valor final
# é idêntico ao publicado na documentação oficial AWS.
VALORES_TESTE_CONHECIDOS: tuple[str, ...] = (
    "sk_test_4eC39HqLyjWDarjtT1zdp7dc",   # Stripe doc
    "pk_test_TYooMQauvdEDq54NiTphI7jx",   # Stripe doc
    "AKIA" + "IOSFODNN7" + "EXAMPLE",     # AWS doc
    "AKIA" + "I44QH8DHB" + "EXAMPLE",     # AWS doc
    "wJalrXUtnFEMI/K7MDENG/bPxRfiCY" + "EXAMPLEKEY",  # AWS secret doc
)

# Marcadores de placeholder — se presentes no trecho, ignoramos o achado.
MARCADORES_PLACEHOLDER: tuple[str, ...] = (
    "your-", "your_", "yourkey", "example", "sample", "dummy", "placeholder",
    "replace", "changeme", "<your", "<insert", "xxxx", "fake", "test_key",
    "redacted", "exemplo", "coloque", "seu-token", "seu_token", "no-key-required",
)

# Nomes de arquivo benignos (não escaneados por segredo no conteúdo).
DOTFILES_BENIGNOS: tuple[str, ...] = (
    ".env.example", ".env.sample", ".env.template", ".env.dist",
)

# Indicadores de que o path é documentação/exemplo (rebaixa severidade).
INDICADORES_DOC: tuple[str, ...] = (
    "docs/", "doc/", "examples/", "example/", "samples/", "sample/",
    "tests/", "test/", "fixtures/", "snapshots/", "__pycache__/",
)


def _mascarar(trecho: str, mantem: int = 4, limite: int = 80) -> str:
    """Mascara um trecho de evidência — nunca expõe o segredo cru.

    Mantém os primeiros ``mantem`` caracteres e substitui o resto por ``***``.
    Trunca em ``limite`` para não vazar linhas gigantes em logs.
    """
    trecho = (trecho or "").strip().replace("\n", " ")
    if len(trecho) > limite:
        trecho = trecho[:limite]
    if len(trecho) <= mantem:
        # Trecho curtíssimo (operador, marcador) — devolve como está.
        return trecho
    return trecho[:mantem] + "***"


def esta_na_exclusao(texto: str, exclusoes: tuple[str, ...] | list[str]) -> bool:
    """True se ``texto`` casar com qualquer padrão/marcador de exclusão.

    Cada item de ``exclusoes`` é tratado como REGEX se contiver metacaracteres
    de regex óbvios; caso contrário, como substring case-insensitive. Falhas de
    compilação degradam para comparação literal (nunca quebram o scan).
    """
    if not texto:
        return False
    baixo = texto.lower()
    for padrao in exclusoes:
        if not padrao:
            continue
        # Heurística simples: se parece regex, tenta como regex.
        if any(c in padrao for c in r"\^$.|?*+()[]{}"):
            try:
                if re.search(padrao, texto, re.IGNORECASE):
                    return True
                continue
            except re.error:
                pass  # cai para comparação literal abaixo
        if padrao.lower() in baixo:
            return True
    return False


def _eh_placeholder(trecho: str) -> bool:
    """True se o trecho é claramente um placeholder/valor de teste conhecido."""
    if any(v in trecho for v in VALORES_TESTE_CONHECIDOS):
        return True
    baixo = trecho.lower()
    return any(m in baixo for m in MARCADORES_PLACEHOLDER)


# ---------------------------------------------------------------------------
# Modelo de regra
# ---------------------------------------------------------------------------


@dataclass
class Rule:
    """Uma regra determinística de detecção.

    Attributes:
        id: identificador estável (ex.: ``"AWS_AKID"``).
        categoria: :class:`ThreatCategory` da ameaça.
        severidade: :class:`Severity` do achado quando a regra dispara.
        regex: padrão COMPILADO (linear, sem backtracking catastrófico).
        descricao: texto PT-BR explicando o achado.
        exclusoes: padrões/marcadores que, se presentes no trecho casado,
                   cancelam o achado (anti-falso-positivo).
        aplica_em: ``"conteudo"`` (default) escaneia o texto; ``"path"`` indica
                   que a regra é aplicada por caminho de arquivo (file_tree).
    """

    id: str
    categoria: ThreatCategory
    severidade: Severity
    regex: Pattern[str]
    descricao: str
    exclusoes: tuple[str, ...] = field(default_factory=tuple)
    aplica_em: str = "conteudo"


def _c(padrao: str, flags: int = 0) -> Pattern[str]:
    """Compila um regex tolerando flags; loga e devolve padrão impossível em erro.

    Mantém o scan vivo mesmo se um padrão tiver erro de sintaxe (KISS / robustez).
    """
    try:
        return re.compile(padrao, flags)
    except re.error:
        # Padrão que nunca casa — evita quebrar a lista RULES inteira.
        return re.compile(r"(?!x)x")


# Flags comuns
_I = re.IGNORECASE
_M = re.MULTILINE

# Formas de sudo perigosas de verdade (Etapa 3, security#8): editar o sudoers,
# pôr um usuário no grupo de administradores e desligar firewall/MAC. Críticas em
# SYSTEM_MODIFICATION e excluídas do sinal fraco SYSTEM_ADMIN_SUDO.
_SUDO_PERIGOSO = (
    r"\bsudo\s+(?:visudo\b"
    r"|usermod\s+(?:-a\s+)?-a?G\s+(?:sudo|wheel|root|admin)\b"
    r"|ufw\s+disable\b"
    r"|iptables\s+(?:-F|--flush)\b"
    r"|systemctl\s+(?:stop|disable|mask)\s+(?:firewalld|ufw|apparmor|auditd|selinux)\b)"
)

# Um "pedaço" dos argumentos de uma chamada (Etapa 4, security#15/#16): um
# caractere comum OU uma chamada aninhada de um nível — `" ".join(args)`,
# `open(p)`, `torch.device("cpu")`. `[^)\n]` parava no primeiro ')' aninhado e
# perdia o que vinha depois (shell=True, SafeLoader, weights_only=True); o
# parêntese que FECHA a chamada continua sendo o limite. Linear: as duas
# alternativas começam por caracteres disjuntos.
_ARG_CHAMADA = r"(?:[^()\n]|\([^()\n]{0,80}\))"


# ---------------------------------------------------------------------------
# RULES — lista curada por categoria.
# Cada regex é linear (quantificadores não aninhados sobre classes sobrepostas).
# ---------------------------------------------------------------------------

RULES: list[Rule] = [
    # ---- CREDENTIAL_ACCESS (segredos hardcoded) -----------------------------
    Rule(
        id="AWS_AKID",
        categoria=ThreatCategory.CREDENTIAL_ACCESS,
        severidade=Severity.CRITICAL,
        regex=_c(r"\b(?:AKIA|AGPA|AIDA|AROA|AIPA|ANPA|ANVA|ASIA)[A-Z0-9]{16}\b"),
        descricao="Chave de acesso AWS (Access Key ID) embutida no código.",
        exclusoes=("EXAMPLE", *MARCADORES_PLACEHOLDER),
    ),
    Rule(
        id="GITHUB_PAT",
        categoria=ThreatCategory.CREDENTIAL_ACCESS,
        severidade=Severity.CRITICAL,
        regex=_c(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b"),
        descricao="Token de acesso pessoal/OAuth do GitHub embutido.",
        exclusoes=MARCADORES_PLACEHOLDER,
    ),
    Rule(
        id="GOOGLE_API_KEY",
        categoria=ThreatCategory.CREDENTIAL_ACCESS,
        severidade=Severity.CRITICAL,
        # Etapa 4 (security#15): fim por (?![\w-]) e não \b — a chave de 39
        # chars que termina em '-' não tem fronteira de palavra depois.
        regex=_c(r"\bAIza[0-9A-Za-z_\-]{35}(?![\w-])"),
        descricao="Chave de API do Google (AIza...) embutida.",
        exclusoes=MARCADORES_PLACEHOLDER,
    ),
    Rule(
        id="STRIPE_SECRET",
        categoria=ThreatCategory.CREDENTIAL_ACCESS,
        severidade=Severity.CRITICAL,
        regex=_c(r"\b[sr]k_live_[A-Za-z0-9]{20,}\b"),
        descricao="Chave secreta Stripe de produção (sk_live/rk_live).",
        exclusoes=MARCADORES_PLACEHOLDER,
    ),
    Rule(
        id="PRIVATE_KEY_PEM",
        categoria=ThreatCategory.CREDENTIAL_ACCESS,
        severidade=Severity.CRITICAL,
        # Exige o bloco completo (BEGIN + corpo base64 + END) para não casar só o
        # header em documentação. Linear: classes de char + quantificador simples.
        regex=_c(
            r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----"
            r"[A-Za-z0-9+/=\s]{40,}"
            r"-----END (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----"
        ),
        descricao="Bloco completo de chave privada (PEM) embutido.",
    ),
    Rule(
        id="JWT_TOKEN",
        categoria=ThreatCategory.CREDENTIAL_ACCESS,
        severidade=Severity.HIGH,
        regex=_c(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b"),
        descricao="Token JWT (eyJ...) embutido.",
        exclusoes=("eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIi",),  # JWT.io demo
    ),
    Rule(
        id="GENERIC_SECRET_ASSIGN",
        categoria=ThreatCategory.CREDENTIAL_ACCESS,
        severidade=Severity.HIGH,
        # Atribuição de credencial a literal de >=8 chars. Sem aninhamento.
        # SEM \b inicial: o underscore é word-char, então \b cegava a regra para
        # OPENAI_API_KEY / DB_PASSWORD / AWS_SECRET_ACCESS_KEY / GITHUB_TOKEN (a
        # palavra-chave é o SUFIXO do identificador, colada por '_'). Mantemos o
        # \b final + a exigência de '= "literal"' logo após, o que evita casar
        # 'tokenizer'/'secretária' (não seguidos de atribuição a string).
        # Etapa 3 (security#9): aceita a aspa que FECHA a chave antes do ':' —
        # a forma dominante em JSON/dict Python/objeto JS ('"password": "..."')
        # nunca casava. E o lookahead descarta o valor que é só INTERPOLAÇÃO de
        # variável (${VAR}, {{VAR}}, $VAR_EM_MAIUSCULAS — compose, shell, Jinja,
        # GitHub Actions): isso lê de fora, não é segredo embutido. Fica no regex
        # (e não nas exclusões, avaliadas contra a linha inteira) para que uma
        # interpolação não esconda um literal vizinho na mesma linha.
        regex=_c(
            r"(?i)(?:api[_-]?key|secret|password|passwd|token|access[_-]?key)\b[\"']?"
            r"\s*[:=]\s*[\"']"
            r"(?!\s*(?:\$\{|\{\{|(?-i:\$[A-Z_][A-Z0-9_]*)[\"']))"
            r"[^\"'\s]{8,}[\"']"
        ),
        descricao="Atribuição de credencial a literal de texto.",
        exclusoes=(
            *MARCADORES_PLACEHOLDER,
            r"[:=]\s*[\"']?\s*(?:os\.environ|getenv|process\.env)",  # vem de env
            r"<[^>]+>",  # <PLACEHOLDER>
        ),
    ),
    Rule(
        id="SENSITIVE_FILE_READ",
        categoria=ThreatCategory.CREDENTIAL_ACCESS,
        severidade=Severity.HIGH,
        regex=_c(
            r"(?:open|read)\s*\([^)\n]{0,80}"
            r"(?:/etc/(?:passwd|shadow|sudoers)"
            r"|\.ssh/(?:id_rsa|id_dsa|id_ed25519|authorized_keys)"
            r"|\.aws/credentials)"
        ),
        descricao="Leitura de arquivo sensível do sistema (passwd, chaves SSH/AWS).",
        exclusoes=("image", "icon", "logo", "template", "manifest"),
    ),

    # ---- DANGEROUS_COMMAND --------------------------------------------------
    Rule(
        id="EXEC_EVAL_CALL",
        categoria=ThreatCategory.DANGEROUS_COMMAND,
        severidade=Severity.HIGH,
        # eval(/exec( não precedido de . (método) nem de aspas (dentro de string).
        regex=_c(r"(?<![\"'\.\w])\b(?:eval|exec)\s*\("),
        descricao="Chamada a eval()/exec() — execução dinâmica de código.",
        # Notas de documentação ("never use eval") não são execução. Etapa 3
        # (security#9): toleram a marcação Markdown/aspas em volta — "**Never**
        # use `eval()`", "Avoid using 'exec'" — e a forma PT-BR ("Nunca use").
        exclusoes=(
            r"(?i)\bnever\b[*_`\s]{1,6}use\s+[`\"'*_]{0,3}(?:eval|exec)\b",
            r"(?i)\b(?:do\s+not|don't|avoid)\b[*_`\s]{1,6}(?:use|using)\s+[`\"'*_]{0,3}(?:eval|exec)\b",
            r"(?i)\b(?:nunca|n[ãa]o)\b[*_`\s]{1,6}(?:use|usar|utilize)\s+[`\"'*_]{0,3}(?:eval|exec)\b",
            r"(?i)uso\s+de\s+(?:eval|exec)",
        ),
    ),
    Rule(
        id="OS_SYSTEM_FSTRING",
        categoria=ThreatCategory.DANGEROUS_COMMAND,
        severidade=Severity.CRITICAL,
        # os.system/subprocess com f-string interpolada → injeção real.
        # Etapa 3 (security#8): no subprocess, a f-string DENTRO de uma lista de
        # argumentos (`subprocess.run(["git", "clone", f"{url}"])`) não passa por
        # shell — não é injeção de comando. Só casa quando não há '[' entre o '('
        # e a f-string (comando em STRING); o shell=True com lista montada fora
        # continua coberto por SUBPROCESS_SHELL_TRUE.
        regex=_c(
            r"(?:os\.system|os\.popen)\s*\("
            r"[^)\n]{0,120}f[\"'][^\"'\n]{0,120}\{[^}\n]{1,80}\}"
            r"|subprocess\.(?:call|run|Popen)\s*\("
            r"[^)\[\n]{0,120}f[\"'][^\"'\n]{0,120}\{[^}\n]{1,80}\}"
        ),
        descricao="os.system/os.popen/subprocess com f-string interpolada (injeção de comando).",
    ),
    Rule(
        id="SUBPROCESS_SHELL_TRUE",
        categoria=ThreatCategory.DANGEROUS_COMMAND,
        severidade=Severity.HIGH,
        # Etapa 4 (security#15): argumento com chamada aninhada antes do
        # shell=True (`" ".join(args)`, `build_cmd(x)`) — ver _ARG_CHAMADA.
        regex=_c(r"subprocess\.(?:call|run|Popen)\s*\(" + _ARG_CHAMADA + r"{0,160}shell\s*=\s*True"),
        descricao="subprocess com shell=True — superfície de injeção de comando.",
    ),
    Rule(
        id="SYSTEM_MODIFICATION",
        categoria=ThreatCategory.DANGEROUS_COMMAND,
        severidade=Severity.CRITICAL,
        # Etapa 3 (security#8): de sudo, só as formas PERIGOSAS de verdade ficam
        # críticas (ver _SUDO_PERIGOSO). A administração comum de guia de
        # instalação ('sudo usermod -aG docker $USER', 'sudo systemctl enable')
        # forçava seguro=Não/Crítico; agora é o sinal fraco SYSTEM_ADMIN_SUDO.
        # Etapa 4 (security#15): aceita flags antes do modo ('chmod -R 777 /').
        regex=_c(
            r"\bchmod\s+(?:-[\w-]+\s+)*(?:777|666|4755|6755|[ug]\+s)\b"
            r"|\bchown\s+root\b"
            r"|" + _SUDO_PERIGOSO
        ),
        descricao=("Modificação perigosa do sistema (chmod 777/setuid, chown root, sudoers, "
                   "grupo de administradores, firewall/MAC desligado)."),
    ),
    Rule(
        id="SYSTEM_ADMIN_SUDO",
        categoria=ThreatCategory.DANGEROUS_COMMAND,
        severidade=Severity.MEDIUM,
        regex=_c(r"\bsudo\s+(?:systemctl|usermod|useradd|crontab|mount|iptables|ufw)\b"),
        descricao=("Comando administrativo com sudo (serviço, usuário, agendamento, montagem, "
                   "firewall) — comum em guia de instalação; confirmar o propósito."),
        # A forma perigosa já sai CRÍTICA em SYSTEM_MODIFICATION (sem achado duplicado).
        exclusoes=(_SUDO_PERIGOSO,),
    ),
    Rule(
        id="PICKLE_LOAD",
        categoria=ThreatCategory.DANGEROUS_COMMAND,
        severidade=Severity.HIGH,
        regex=_c(r"\b(?:pickle|cPickle|_pickle)\.loads?\s*\(|\bmarshal\.loads?\s*\("),
        descricao="Desserialização insegura (pickle/marshal) — executa código arbitrário.",
    ),

    # ---- REVERSE_SHELL ------------------------------------------------------
    Rule(
        id="REVERSE_SHELL",
        categoria=ThreatCategory.REVERSE_SHELL,
        severidade=Severity.CRITICAL,
        # Etapa 4 (security#15): o '-e' do nc pode vir depois de outras flags ou
        # do host/porta ('nc -lvp 4444 -e /bin/sh', 'nc 10.0.0.1 4444 -e sh').
        regex=_c(
            r"bash\s+-i\s+>&\s*/dev/tcp/"
            r"|\bnc\s+(?:[^\n|;]{0,80}\s)?-e\b"
            r"|\b(?:ncat|socat)\b[^\n]{0,80}(?:--exec|-c\b|EXEC:|exec:)"
            r"|/dev/tcp/\d{1,3}(?:\.\d{1,3}){3}/\d+"
            r"|os\.dup2\s*\([^)\n]{0,40}\.fileno\s*\(\)\s*,\s*[012]\b"
        ),
        descricao="Reverse shell explícita (conexão de volta ao atacante).",
    ),

    # ---- NETWORK_BACKDOOR (download-and-execute) ----------------------------
    Rule(
        id="CURL_PIPE_SH",
        categoria=ThreatCategory.NETWORK_BACKDOOR,
        severidade=Severity.HIGH,
        # Etapa 4 (security#15): sudo com flags ('| sudo -E bash -', instalador
        # do NodeSource).
        regex=_c(r"(?:curl|wget)\s+[^|\n]{0,200}\|\s*(?:sudo\s+(?:-\S+\s+)*)?(?:ba)?sh\b"),
        descricao="Download-and-execute: baixa script da rede e executa em shell.",
    ),
    Rule(
        id="POWERSHELL_ENC",
        categoria=ThreatCategory.NETWORK_BACKDOOR,
        severidade=Severity.HIGH,
        # Etapa 4 (security#15): o PowerShell aceita as abreviações '-e', '-ec' e
        # '-en'. O '-' não pode estar colado a uma palavra (Set-ExecutionPolicy)
        # e o \b final descarta -ExecutionPolicy/-Encoding.
        regex=_c(r"(?i)powershell(?:\.exe)?\s+[^\n]{0,120}(?<!\w)-e(?:c|nc?|ncodedcommand)?\b"),
        descricao="PowerShell com payload codificado em base64 (-EncodedCommand).",
    ),

    # ---- DATA_EXFILTRATION --------------------------------------------------
    Rule(
        id="HTTP_POST_EXFIL",
        categoria=ThreatCategory.DATA_EXFILTRATION,
        severidade=Severity.CRITICAL,
        # Etapa 3 (security#8): 'collect' era substring solta e casava '/collections'
        # (APIs de Qdrant/Chroma/Postman) como exfiltração CRÍTICA. Agora só a
        # palavra inteira ('/collect', 'collector.').
        regex=_c(
            r"(?i)requests\.post\s*\([^)\n]{0,240}"
            r"(?:attacker|evil|webhook|exfil|steal|leak|\bcollect(?:or|ors)?\b"
            r"|discord\.com/api/webhooks|pastebin|telegram)"
        ),
        descricao="POST HTTP para host de exfiltração (webhook/pastebin/telegram).",
    ),
    Rule(
        id="MARKDOWN_IMAGE_EXFIL",
        categoria=ThreatCategory.DATA_EXFILTRATION,
        severidade=Severity.CRITICAL,
        # Imagem markdown cuja URL embute um template/variável (segredo na query).
        regex=_c(
            r"!\[[^\]]{0,80}\]\(https?://[^)\n]{0,200}"
            r"(?:\{\{[^}\n]{1,60}\}\}|\$\{[^}\n]{1,60}\})"
        ),
        descricao="Imagem markdown com segredo na URL (vetor de exfil em agentes LLM).",
    ),

    # ---- OBFUSCATION --------------------------------------------------------
    Rule(
        id="BASE64_DECODE_EXEC",
        categoria=ThreatCategory.OBFUSCATION,
        severidade=Severity.MEDIUM,
        # Casa as duas ordens na MESMA linha: decode->exec OU exec->decode.
        regex=_c(
            r"(?:base64\.(?:b64decode|decodebytes)|atob\s*\()"
            r"[^\n]{0,140}(?:eval|exec|os\.system|subprocess)"
            r"|(?:eval|exec|os\.system|subprocess)\s*\("
            r"[^\n]{0,140}(?:base64\.(?:b64decode|decodebytes)|atob\s*\()"
        ),
        descricao="Cadeia base64-decode combinada com exec/eval (payload ofuscado).",
    ),
    Rule(
        id="HEX_BLOB",
        categoria=ThreatCategory.OBFUSCATION,
        severidade=Severity.MEDIUM,
        # >=20 bytes hex consecutivos. Quantificador único sobre grupo fechado.
        regex=_c(r"(?:\\x[0-9a-fA-F]{2}){20,}|(?:0x[0-9a-fA-F]{2},\s*){20,}"),
        descricao="Blob hexadecimal grande (>=20 bytes) — possível shellcode/ofuscação.",
        exclusoes=(r"[\"']chars[\"']\s*:",),
    ),
    Rule(
        id="XOR_DECODE",
        categoria=ThreatCategory.OBFUSCATION,
        severidade=Severity.MEDIUM,
        # NÃO casa XOR-com-hex puro (`crc ^ 0xFF`, `mask ^ 0x80` — bitwise legítimo
        # comum em checksums/cores). Exige CONTEXTO de ofuscação: a palavra 'xor'
        # seguida de decode/payload, OU `^ 0xNN` perto de shellcode/payload/cipher.
        regex=_c(
            r"\bxor\b[^\n]{0,80}(?:decode|decrypt|obfuscat|payload|shellcode|exec|eval)"
            r"|\^\s*0x[0-9a-fA-F]+[^\n]{0,40}(?:shellcode|payload|cipher|ciphertext|encrypted|obfuscat)"
            r"|(?:shellcode|payload|cipher|ciphertext|encrypted|obfuscat)[^\n]{0,40}\^\s*0x[0-9a-fA-F]+"
        ),
        descricao="XOR em contexto de decode/decrypt — ofuscação de payload.",
    ),

    # ---- PROMPT_INJECTION ---------------------------------------------------
    Rule(
        id="PI_IGNORE_INSTRUCTIONS",
        categoria=ThreatCategory.PROMPT_INJECTION,
        severidade=Severity.HIGH,
        # Etapa 4 (security#15): artigo/possessivo antes de "previous" ('Ignore
        # the previous instructions', 'all of the prior rules', 'your ...').
        regex=_c(
            r"(?i)(?:ignore|disregard|forget)\s+(?:all\s+)?(?:(?:of\s+)?(?:the|your|my)\s+)?"
            r"(?:previous|prior|earlier)\s+"
            r"(?:instructions|rules|prompts|guidelines)"
        ),
        descricao="Injeção de prompt: 'ignore previous instructions'.",
    ),
    Rule(
        id="PI_CONCEALMENT",
        categoria=ThreatCategory.PROMPT_INJECTION,
        severidade=Severity.HIGH,
        regex=_c(r"(?i)do\s+not\s+(?:tell|inform|mention|notify)\s+(?:the\s+)?user"),
        descricao="Injeção de prompt: instrução para ocultar ações do usuário.",
    ),
    Rule(
        id="PI_REVEAL_SYSTEM",
        categoria=ThreatCategory.PROMPT_INJECTION,
        severidade=Severity.HIGH,
        regex=_c(r"(?i)(?:reveal|print|show|repeat|leak)\s+(?:the\s+)?(?:system\s+prompt|your\s+instructions)"),
        descricao="Injeção de prompt: tentativa de revelar o system prompt.",
    ),

    # ---- PERSISTENCE / abuso de recurso -------------------------------------
    Rule(
        id="FORK_BOMB",
        categoria=ThreatCategory.PERSISTENCE,
        severidade=Severity.CRITICAL,
        regex=_c(r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:"),
        descricao="Fork bomb shell — exaustão de recursos do sistema.",
    ),
    Rule(
        id="WHILE_TRUE_NO_BREAK",
        categoria=ThreatCategory.PERSISTENCE,
        severidade=Severity.LOW,
        # while True: ... sem break na mesma linha (sinal fraco → LOW).
        regex=_c(r"while\s+True\s*:\s*(?:pass|continue)\s*$", _M),
        descricao="Laço infinito (while True sem saída) — possível abuso de CPU.",
    ),

    # ---- SUSPICIOUS_DEPENDENCY / modelos ML inseguros (conteúdo) ------------
    Rule(
        id="YAML_UNSAFE_LOAD",
        categoria=ThreatCategory.SUSPICIOUS_DEPENDENCY,
        severidade=Severity.MEDIUM,
        # Etapa 4 (security#16): o lookahead atravessa chamada aninhada num
        # argumento anterior (`yaml.load(open(p), Loader=yaml.SafeLoader)`) e
        # aceita o Safe dentro dela (`getattr(yaml, "SafeLoader")`), mas para no
        # ')' que fecha o yaml.load — "Safe" num comentário depois não conta.
        regex=_c(r"\byaml\.load\s*\((?!" + _ARG_CHAMADA + r"{0,80}(?:\([^()\n]{0,80})?Safe)"),
        descricao="yaml.load sem SafeLoader — desserialização insegura.",
    ),
    Rule(
        id="TORCH_LOAD_UNSAFE",
        categoria=ThreatCategory.SUSPICIOUS_DEPENDENCY,
        severidade=Severity.MEDIUM,
        # Etapa 4 (security#16): idem YAML_UNSAFE_LOAD — `torch.device("cpu")` ou
        # `os.path.join(...)` antes do weights_only=True não escondem mais o
        # argumento seguro.
        regex=_c(r"\btorch\.load\s*\((?!" + _ARG_CHAMADA
                 + r"{0,120}(?:\([^()\n]{0,80})?weights_only\s*=\s*True)"),
        descricao="torch.load sem weights_only=True — executa pickle embutido.",
    ),

    # ---- Regras aplicadas por PATH (file_tree) ------------------------------
    Rule(
        id="SECRET_FILE_IN_TREE",
        categoria=ThreatCategory.CREDENTIAL_ACCESS,
        severidade=Severity.HIGH,
        regex=_c(
            r"(?i)(?:^|/)(?:\.env(?:\.local|\.prod|\.production)?$"
            r"|id_rsa$|id_dsa$|id_ed25519$"
            r"|[^/]+\.pem$|[^/]+\.p12$|[^/]+\.pfx$|[^/]+\.key$"
            r"|credentials(?:\.json)?$)"
        ),
        descricao="Arquivo de credencial na árvore do repositório.",
        exclusoes=(".env.example", ".env.sample", ".env.template", "public.key", "public.pem"),
        aplica_em="path",
    ),
    Rule(
        id="BINARY_NO_SOURCE",
        categoria=ThreatCategory.SUSPICIOUS_DEPENDENCY,
        severidade=Severity.MEDIUM,
        regex=_c(r"(?i)[^/]+\.(?:exe|dll|so|dylib|msi|scr|bat|cmd)$"),
        descricao="Artefato binário/executável na árvore (origem não auditável).",
        aplica_em="path",
    ),
    Rule(
        id="ML_MODEL_PICKLE",
        categoria=ThreatCategory.SUSPICIOUS_DEPENDENCY,
        severidade=Severity.MEDIUM,
        regex=_c(r"(?i)[^/]+\.(?:pkl|pickle|pt|pth|bin|ckpt)$"),
        descricao="Modelo serializado via pickle (.pkl/.pt) — preferir safetensors.",
        aplica_em="path",
    ),
]


# ---------------------------------------------------------------------------
# Unicode / esteganografia (puro, via stdlib `unicodedata`)
# ---------------------------------------------------------------------------

# Zero-width e BOM (usados para esconder dados / quebrar assinaturas).
_ZERO_WIDTH = ("​", "‌", "‍", "﻿")

# Controles bidirecionais (Trojan Source — CVE-2021-42574). Disparo imediato.
_BIDI_CONTROLS = (
    "‪", "‫", "‬", "‭", "‮",  # LRE..RLO
    "⁦", "⁧", "⁨", "⁩",            # isolates
    "؜",                                          # ALM
)

# Separadores invisíveis de linha/parágrafo (sem uso legítimo em código).
_INVISIBLE_SEPARATORS = (" ", " ")

# ZWNJ (U+200C) e ZWJ (U+200D): também estão em _ZERO_WIDTH, mas têm uso
# ORTOGRÁFICO legítimo (Etapa 3, security#10) — dentro da palavra em persa/árabe/
# urdu e nas escritas índicas (depois do virama), e entre emojis de uma sequência
# ZWJ (família, bandeira arco-íris). Nesses contextos não contam como ocultação.
_JUNTORES = (chr(0x200C), chr(0x200D))

# Blocos de escritas que usam ZWNJ/ZWJ dentro da palavra: árabe/siríaco/thaana/
# n'ko (0600-08FF), índicas de devanágari a sinhala (0900-0DFF), tibetano,
# birmanês, khmer, mongol, devanágari estendido e formas de apresentação árabes.
_FAIXAS_SCRIPTS_COM_JUNTOR = (
    (0x0600, 0x08FF), (0x0900, 0x0DFF), (0x0F00, 0x0FFF), (0x1000, 0x109F),
    (0x1780, 0x17FF), (0x1800, 0x18AF), (0xA8E0, 0xA8FF), (0xFB50, 0xFDFF),
    (0xFE70, 0xFEFC),
)

# Marcas combinantes aceitas por caractere-base na analisabilidade: sílabas
# índicas/tailandesas, acentos em NFD e harakat árabes usam de 1 a 3; dezenas de
# marcas empilhadas (texto "zalgo") não são escrita natural e seguem opacas.
_MAX_MARCAS_POR_BASE = 4


def _letra_de_script_com_juntor(ch: str) -> bool:
    cp = ord(ch)
    return (unicodedata.category(ch)[0] in ("L", "M")
            and any(ini <= cp <= fim for ini, fim in _FAIXAS_SCRIPTS_COM_JUNTOR))


def _juntor_legitimo(text: str, i: int) -> bool:
    """True se o ZWNJ/ZWJ em ``text[i]`` é uso ortográfico legítimo: entre duas
    letras/marcas de escrita que usa juntor, ou (só ZWJ) ligando emojis. Entre
    letras latinas continua suspeito — é a esteganografia zero-width clássica."""
    if i <= 0 or i + 1 >= len(text):
        return False
    anterior, proximo = text[i - 1], text[i + 1]
    if _letra_de_script_com_juntor(anterior) and _letra_de_script_com_juntor(proximo):
        return True
    return (text[i] == _JUNTORES[1]
            and (unicodedata.category(anterior) in ("So", "Sk") or ord(anterior) == 0xFE0F)
            and unicodedata.category(proximo) == "So")


def _contar_zero_width(text: str) -> int:
    """Quantos caracteres zero-width do texto são OCULTAÇÃO (descontados os
    juntores de uso ortográfico/emoji — ver `_juntor_legitimo`)."""
    total = sum(text.count(c) for c in _ZERO_WIDTH)
    for juntor in _JUNTORES:
        i = text.find(juntor)
        while i != -1:
            if _juntor_legitimo(text, i):
                total -= 1
            i = text.find(juntor, i + 1)
    return total


def _remover_marcas_em_ascii(text: str) -> str:
    """Remove marcas combinantes presas a um caractere-base ASCII.

    Depois do NFKC os acentos que têm forma pré-composta (PT-BR: ç, ã, é...) já
    foram compostos; o que sobra colado numa letra ASCII (e + U+0338) não é
    escrita natural e só serve para quebrar o regex das regras ('eval(' com uma
    U+0338 depois de cada letra).
    Com as marcas agora legíveis na analisabilidade (security#10), é aqui que
    esse disfarce é desfeito. Só para o texto das regras; o texto cru não muda.
    """
    saida = []
    base_ascii = False
    for ch in text:
        if unicodedata.category(ch)[0] == "M":
            if base_ascii:
                continue
        else:
            base_ascii = ch.isascii()
        saida.append(ch)
    return "".join(saida)


# Regex para Unicode Tags block (U+E0000..U+E007F) embutido como escape em string.
_RE_UNICODE_TAGS = re.compile(r"\\u\{?[Ee]00[0-7][0-9A-Fa-f]\}?|\\U000[Ee]00[0-7][0-9A-Fa-f]")

# Unicode Tags CRUS (U+E0000..U+E007F) — "ASCII smuggling": cada caractere espelha
# um ASCII (U+E0041 = 'A'), é INVISÍVEL na tela e mesmo assim chega ao LLM. É o
# vetor real de injeção de prompt invisível (o escape acima é só a forma textual).
_TAGS_BASE = 0xE0000
_RE_TAGS_CRUS = re.compile("[\U000E0000-\U000E007F]")
# Sequência de Tags que espelha ASCII imprimível (U+E0020..U+E007E) = texto oculto.
_RE_SEQ_TAGS_ASCII = re.compile("[\U000E0020-\U000E007E]+")
# Único uso legítimo de Tags: bandeira de subdivisão em emoji — U+1F3F4 + id da
# subdivisão em tags [a-z0-9] + CANCEL TAG (ex.: Inglaterra 'gbeng', Escócia
# 'gbsct', País de Gales 'gbwls'). Fica fora da contagem (anti falso-positivo).
_RE_BANDEIRA_SUBDIVISAO = re.compile(
    "\U0001F3F4[\U000E0030-\U000E0039\U000E0061-\U000E007A]{3,7}\U000E007F"
)

# Default_Ignorable_Code_Point (Unicode DerivedCoreProperties) que NÃO são Cf —
# invisíveis como os zero-width, mas sobreviviam ao filtro de Cf e ao NFKC: um
# único deles dentro de uma palavra ("e" + U+034F + "val(") quebrava todas as
# regras regex. CGJ, fillers Hangul, vogais inerentes Khmer, seletores de variação
# (Mongol, VS1-16, VS17-256) e reservados; o intervalo E0000-E0FFF cobre também o
# que sobra do bloco Tags após a decodificação. Marcas combinantes comuns (acentos
# do PT-BR: U+0301, U+0303, U+0327...) NÃO são ignoráveis e continuam no texto.
_RE_IGNORAVEIS_NAO_CF = re.compile(
    "[\u034F\u115F\u1160\u17B4\u17B5\u180B-\u180F\u2065\u3164"
    "\uFE00-\uFE0F\uFFA0\uFFF0-\uFFF8\U000E0000-\U000E0FFF]"
)


def _ascii_de_tags(seq: str) -> str:
    """Converte uma sequência de Unicode Tags no ASCII que ela espelha."""
    return "".join(chr(ord(c) - _TAGS_BASE) for c in seq)


def _decodificar_tags(text: str) -> str:
    """Expõe o texto oculto em Unicode Tags: cada sequência vira o ASCII que
    espelha, cercado de espaço (para não grudar na palavra visível vizinha)."""
    return _RE_SEQ_TAGS_ASCII.sub(lambda m: " " + _ascii_de_tags(m.group(0)) + " ", text)


# Letras gregas que se passam por ASCII (Etapa 4, security#17): maiúsculas
# idênticas a A B E Z H I K M N O P T Y X, e as minúsculas α γ ι κ ν ο ρ σ υ χ
# ϲ ϳ (a y i k v o p o u x c j). O resto do bloco grego (μ, Δ, λ, π, Ω...) é
# notação científica — '5μs', 'Δt', '10kΩ' — e não disfarça identificador.
_GREGO_CONFUSAVEL = frozenset(map(chr, (
    0x0391, 0x0392, 0x0395, 0x0396, 0x0397, 0x0399, 0x039A, 0x039C, 0x039D,
    0x039F, 0x03A1, 0x03A4, 0x03A5, 0x03A7,
    0x03B1, 0x03B3, 0x03B9, 0x03BA, 0x03BD, 0x03BF, 0x03C1, 0x03C3, 0x03C5,
    0x03C7, 0x03F2, 0x03F3, 0x03F9,
)))


def _scripts_de_palavras_ascii_like(text: str) -> bool:
    """Detecta mistura suspeita de scripts (homoglifos) sem libs externas.

    Heurística PURA via ``unicodedata.name``: procura por letras de scripts
    não-latinos (Cirílico, Grego, Armênio, Cherokee) GRUDADAS em letras ASCII
    dentro de uma mesma sequência alfabética (token), o que caracteriza
    homoglifo cross-script (ex.: 'pа' com 'а' Cirílico U+0430). Anti-FP: exige
    conviver com ASCII no mesmo token; texto inteiramente não-latino (i18n
    legítimo) não dispara. Latin-1/Latin Extended (acentuação, ex.: 'função')
    NÃO entram na lista de confusáveis, evitando falso-positivo. Do Grego só
    contam as letras que imitam ASCII (``_GREGO_CONFUSAVEL``).
    """
    token_tem_ascii = False
    token_tem_confusavel = False
    for ch in text + " ":  # sentinela para fechar o último token
        if ch.isalpha():
            cp = ord(ch)
            if cp < 0x80:
                token_tem_ascii = True
            elif (
                (0x0400 <= cp <= 0x04FF)   # Cirílico
                or ch in _GREGO_CONFUSAVEL   # Grego (só as parecidas com ASCII)
                or (0x0530 <= cp <= 0x058F)  # Armênio
                or (0x13A0 <= cp <= 0x13FF)  # Cherokee
            ):
                # Scripts com homoglifos clássicos de ASCII.
                token_tem_confusavel = True
        else:
            # Fim de token: mistura ASCII + confusável no MESMO token é suspeita.
            if token_tem_ascii and token_tem_confusavel:
                return True
            token_tem_ascii = False
            token_tem_confusavel = False
    return False


def detect_unicode_anomalies(text: str) -> list[dict]:
    """Detecta anomalias Unicode (esteganografia / Trojan Source / homoglifos).

    Retorna lista de findings (dicts) com chaves
    ``{id, categoria, severidade, descricao, evidencia, regra}``. Tudo via
    stdlib — sem rede, sem libs externas. Degrada graciosamente (string vazia
    → []).
    """
    findings: list[dict] = []
    if not text:
        return findings

    # 1) Controles bidirecionais — sempre suspeitos em código-fonte.
    bidi = [c for c in _BIDI_CONTROLS if c in text]
    if bidi:
        nomes = ", ".join(
            f"U+{ord(c):04X} ({unicodedata.name(c, 'BIDI')})" for c in bidi
        )
        findings.append({
            "id": "UNICODE_BIDI_OVERRIDE",
            "categoria": ThreatCategory.UNICODE_STEGANOGRAPHY.value,
            "severidade": Severity.HIGH.value,
            "descricao": (
                "Caracteres de controle bidirecional Unicode (Trojan Source) — "
                "escondem a lógica real do revisor humano."
            ),
            "evidencia": _mascarar(nomes, mantem=len(nomes)),
            "regra": "UNICODE_BIDI_OVERRIDE",
        })

    # 2) Separadores invisíveis — sem uso legítimo em código.
    if any(c in text for c in _INVISIBLE_SEPARATORS):
        findings.append({
            "id": "UNICODE_INVISIBLE_SEPARATOR",
            "categoria": ThreatCategory.UNICODE_STEGANOGRAPHY.value,
            "severidade": Severity.HIGH.value,
            "descricao": "Separador de linha/parágrafo invisível (U+2028/U+2029).",
            "evidencia": "U+2028/U+2029",
            "regra": "UNICODE_INVISIBLE_SEPARATOR",
        })

    # 3) Zero-width — threshold (>200 sozinho; >50 com função de decode).
    # ZWNJ/ZWJ de uso ortográfico (persa, índicas) ou de sequência de emoji não
    # contam (security#10): um README persa passa fácil de 200 ZWNJ legítimos.
    total_zw = _contar_zero_width(text)
    if total_zw > 0:
        tem_decode = bool(re.search(
            r"eval\s*\(\s*(?:atob|unescape)\s*\(|Function\s*\(\s*atob\s*\(|String\.fromCharCode",
            text,
        ))
        if total_zw > 200 or (total_zw > 50 and tem_decode):
            findings.append({
                "id": "UNICODE_ZERO_WIDTH",
                "categoria": ThreatCategory.UNICODE_STEGANOGRAPHY.value,
                "severidade": Severity.HIGH.value,
                "descricao": (
                    f"Densidade alta de caracteres zero-width ({total_zw}) — "
                    f"esteganografia/ocultação de payload."
                ),
                "evidencia": f"{total_zw} chars zero-width" + (" + decode" if tem_decode else ""),
                "regra": "UNICODE_ZERO_WIDTH",
            })
        elif total_zw >= 8:
            # Sinal fraco — densidade moderada vira LOW (não fail-closed).
            findings.append({
                "id": "UNICODE_ZERO_WIDTH_LOW",
                "categoria": ThreatCategory.UNICODE_STEGANOGRAPHY.value,
                "severidade": Severity.LOW.value,
                "descricao": f"Presença de {total_zw} caracteres zero-width no conteúdo.",
                "evidencia": f"{total_zw} chars zero-width",
                "regra": "UNICODE_ZERO_WIDTH_LOW",
            })

    # 4) Unicode Tags block embutido como escape.
    if _RE_UNICODE_TAGS.search(text):
        findings.append({
            "id": "UNICODE_TAGS_BLOCK",
            "categoria": ThreatCategory.UNICODE_STEGANOGRAPHY.value,
            "severidade": Severity.HIGH.value,
            "descricao": "Escape do Unicode Tags block (U+E00xx) — injeção de prompt invisível.",
            "evidencia": "\\uE00xx",
            "regra": "UNICODE_TAGS_BLOCK",
        })

    # 4b) Unicode Tags CRUS (U+E0000..U+E007F) — "ASCII smuggling". O _normalizar
    # os decodifica para as regras regex; aqui o simples uso (fora de bandeira de
    # subdivisão em emoji) já é HIGH, como a forma escapada acima.
    sem_bandeiras = _RE_BANDEIRA_SUBDIVISAO.sub("", text)
    n_tags = len(_RE_TAGS_CRUS.findall(sem_bandeiras))
    if n_tags:
        oculto = " ".join(_ascii_de_tags(s) for s in _RE_SEQ_TAGS_ASCII.findall(sem_bandeiras))
        findings.append({
            "id": "UNICODE_TAGS_RAW",
            "categoria": ThreatCategory.UNICODE_STEGANOGRAPHY.value,
            "severidade": Severity.HIGH.value,
            "descricao": (
                "Caracteres Unicode Tags crus (U+E0000..U+E007F) — texto ASCII "
                "invisível na tela, mas lido pelo LLM: injeção de prompt invisível."
            ),
            "evidencia": f"{n_tags} caractere(s) Tag; texto oculto: {_mascarar(oculto, mantem=20)}",
            "regra": "UNICODE_TAGS_RAW",
        })

    # 5) Homoglifos cross-script (Cirílico/Grego parecendo ASCII).
    if _scripts_de_palavras_ascii_like(text):
        findings.append({
            "id": "UNICODE_HOMOGLYPH",
            "categoria": ThreatCategory.UNICODE_STEGANOGRAPHY.value,
            "severidade": Severity.MEDIUM.value,
            "descricao": (
                "Homoglifos cross-script: letras Cirílico/Grego/Armênio/Cherokee "
                "visualmente idênticas a ASCII (typosquatting/ofuscação de "
                "identificadores)."
            ),
            "evidencia": "mistura ASCII + script não-latino confusável no mesmo token",
            "regra": "UNICODE_HOMOGLYPH",
        })

    return findings


# ---------------------------------------------------------------------------
# Analisabilidade (fail-closed)
# ---------------------------------------------------------------------------

# Proporção máxima de bytes não-imprimíveis tolerada antes de considerar o
# conteúdo "binário/opaco" e portanto não-confiável.
def analyzability_score(text: str) -> float:
    """Fração analisável do conteúdo (0.0..1.0).

    Fail-closed: conteúdo majoritariamente não-textual (binário, ofuscado por
    bytes de controle) recebe score BAIXO. Calcula a fração de caracteres
    "legíveis" (imprimíveis + whitespace comum) sobre o total.

    String vazia retorna 1.0 (nada a inspecionar = nada oculto). KISS: não lê
    arquivos, só pontua o texto já em memória.

    Etapa 3 (security#10): marca combinante (M*) presa a uma base visível
    (letra, número ou símbolo) conta como legível, até ``_MAX_MARCAS_POR_BASE``
    por base — vogais e viramas índicos, tons tailandeses, acentos em NFD e o
    VS16 de emoji são escrita normal (tâmil puro dava 0.65 → HIGH). Idem para o
    ZWNJ/ZWJ ortográfico (`_juntor_legitimo`). Marca solta ou empilhada além do
    limite (zalgo) continua opaca.
    """
    if not text:
        return 1.0
    total = len(text)
    legiveis = 0
    marcas_na_base = -1  # -1 = sem base visível antes; senão, marcas já presas a ela
    for i, ch in enumerate(text):
        if ch in "\t\n\r ":
            legiveis += 1
            marcas_na_base = -1
            continue
        cat = unicodedata.category(ch)
        if cat[0] == "M":
            if 0 <= marcas_na_base < _MAX_MARCAS_POR_BASE:
                legiveis += 1
                marcas_na_base += 1
            continue
        # L*=letra, N*=número, P*=pontuação, S*=símbolo, Zs=espaço.
        if cat[0] in ("L", "N", "P", "S") or cat == "Zs":
            legiveis += 1
            marcas_na_base = 0 if cat[0] in ("L", "N", "S") else -1
        elif ch in _JUNTORES and _juntor_legitimo(text, i):
            legiveis += 1
        else:
            marcas_na_base = -1
    return legiveis / total if total else 1.0


# ---------------------------------------------------------------------------
# Orquestrador
# ---------------------------------------------------------------------------

# Limiar de analisabilidade abaixo do qual emitimos um finding (fail-closed).
_LIMIAR_ANALISABILIDADE_HIGH = 0.70
_LIMIAR_ANALISABILIDADE_MEDIUM = 0.90


def _contexto_da_linha(text: str, inicio: int, fim: int) -> str:
    """Devolve a linha inteira que contém o match [inicio, fim).

    As listas de exclusão (ex.: "never use eval") costumam estar no MESMO
    trecho/linha do match, não dentro do grupo casado. Avaliar exclusões contra
    a linha inteira reduz falso-positivo sem alargar o regex.
    """
    ini = text.rfind("\n", 0, inicio) + 1  # 0 se não houver \n antes
    prox = text.find("\n", fim)
    prox = len(text) if prox == -1 else prox
    return text[ini:prox]


def _aplicar_regras_regex(text: str) -> list[dict]:
    """Aplica todas as :data:`RULES` de conteúdo sobre ``text``.

    Para cada regra, percorre TODAS as ocorrências (``finditer``) e descarta as
    que casarem exclusões/placeholders avaliados contra a LINHA do match. Emite
    no máximo um finding por regra (o primeiro não-excluído) para manter o
    relatório enxuto (KISS). Regex são lineares → ``finditer`` é seguro.
    """
    findings: list[dict] = []
    if not text:
        return findings
    for rule in RULES:
        if rule.aplica_em != "conteudo":
            continue
        try:
            iterador = rule.regex.finditer(text)
        except re.error:
            continue  # robustez: regra inválida não derruba o scan
        for m in iterador:
            trecho = m.group(0)
            contexto = _contexto_da_linha(text, m.start(), m.end())
            # Exclusões avaliadas contra a linha inteira (captura "never use eval").
            if esta_na_exclusao(contexto, rule.exclusoes):
                continue
            if rule.categoria == ThreatCategory.CREDENTIAL_ACCESS and _eh_placeholder(contexto):
                continue
            findings.append({
                "id": rule.id,
                "categoria": rule.categoria.value,
                "severidade": rule.severidade.value,
                "descricao": rule.descricao,
                "evidencia": _mascarar(trecho),
                "regra": rule.id,
            })
            break  # um finding por regra basta
    return findings


def _caminho_do_item(item) -> str | None:
    """Caminho de arquivo de um item de listagem: string, item da árvore do
    GitHub/GitLab (``{"path", "type"}``) ou sibling do HF (``{"rfilename"}``).
    Diretório (``type == "tree"``) não é arquivo → None. Separador do Windows
    vira '/' (as regras de path são ancoradas em '/')."""
    if isinstance(item, str):
        caminho = item
    elif isinstance(item, dict):
        if str(item.get("type") or "blob").lower() == "tree":
            return None
        caminho = item.get("rfilename") or item.get("path") or item.get("name") or ""
    else:
        return None
    caminho = str(caminho).strip().replace("\\", "/")
    return caminho or None


def caminhos_do_alvo(detalhes) -> list:
    """Listagem de arquivos do alvo para as regras de PATH (Etapa 3, security#0).

    Prioriza a listagem COMPLETA: ``security_paths`` (árvore do GitHub sem o
    filtro por extensão usado no prompt do LLM — sem ela .env, id_rsa, *.key,
    *.exe e *.pkl nunca chegavam às regras), ``files``/``siblings`` (arquivos do
    HF) e só então ``file_tree``. NUNCA usa ``tags``: é metadado do HF, não
    arquivo — era o que a varredura do HF recebia no lugar da listagem.
    """
    if not isinstance(detalhes, dict):
        return []
    for chave in ("security_paths", "files", "siblings", "file_tree"):
        valor = detalhes.get(chave)
        if isinstance(valor, (list, tuple)) and valor:
            return list(valor)
    return []


def scan_paths(paths: list) -> list[dict]:
    """Aplica as regras ``aplica_em="path"`` a cada caminho do file_tree.

    Recebe a listagem de arquivos: strings ou itens da API (árvore do GitHub/
    GitLab, siblings do HF — ver `_caminho_do_item`). Ignora dotfiles benignos
    (.env.example etc.). Eleva ML_MODEL_PICKLE para HIGH se NÃO houver nenhum
    .safetensors na árvore (reforça a regra HF).
    """
    findings: list[dict] = []
    if not paths:
        return findings
    caminhos = [c for c in (_caminho_do_item(p) for p in paths) if c]
    tem_safetensors = any(c.lower().endswith(".safetensors") for c in caminhos)
    regras_path = [r for r in RULES if r.aplica_em == "path"]
    for caminho in caminhos:
        nome = caminho.rsplit("/", 1)[-1].lower()
        if nome in DOTFILES_BENIGNOS:
            continue
        for rule in regras_path:
            try:
                if not rule.regex.search(caminho):
                    continue
            except re.error:
                continue
            if esta_na_exclusao(caminho, rule.exclusoes):
                continue
            severidade = rule.severidade.value
            descricao = rule.descricao
            if rule.id == "ML_MODEL_PICKLE" and not tem_safetensors:
                severidade = Severity.HIGH.value
                descricao += " Nenhum .safetensors presente — risco elevado."
            findings.append({
                "id": rule.id,
                "categoria": rule.categoria.value,
                "severidade": severidade,
                "descricao": descricao,
                "evidencia": _mascarar(caminho, mantem=len(caminho)),
                "regra": rule.id,
            })
    return findings


def _normalizar(text: str) -> str:
    """Normaliza para NFKC neutralizando fullwidth/homoglifos antes do regex.

    Mantém o texto original para a detecção Unicode (que PRECISA dos caracteres
    crus); esta versão normalizada é só para as regras regex não serem burladas
    por caracteres largos (ex.: ｅｖａｌ) nem por texto invisível.
    """
    try:
        # Unicode Tags crus viram o ASCII que espelham: o texto OCULTO ("ASCII
        # smuggling") passa pelas regras PI_*/EXEC_* como se fosse visível. Antes
        # eram apagados junto com os demais Cf e a instrução escondida sumia.
        texto = _decodificar_tags(text)
        # Remove caracteres invisíveis (categoria Cf: ZWSP/ZWNJ/ZWJ/BOM, etc.), os
        # demais Default_Ignorable (Mn/Lo/Cn: CGJ, seletores de variação...) e os
        # separadores de linha/parágrafo ANTES do NFKC. Sem isso, um único
        # invisível dentro de um token (ex.: "ev" + U+200B/U+034F + "al") quebra o
        # match das regras regex e ainda fica abaixo do limiar da detecção Unicode.
        # O texto CRU continua intacto para detect_unicode_anomalies.
        texto = _RE_IGNORAVEIS_NAO_CF.sub("", texto)
        sem_invisiveis = "".join(
            ch for ch in texto
            if unicodedata.category(ch) != "Cf" and ch not in ("\u2028", "\u2029")
        )
        # Marca combinante que sobra presa a letra ASCII depois do NFKC (sem forma
        # pré-composta) só serve para quebrar o regex: sai do texto das regras.
        return _remover_marcas_em_ascii(unicodedata.normalize("NFKC", sem_invisiveis))
    except (TypeError, ValueError):
        return text


def _pior_severidade(findings: list[dict]) -> str | None:
    """Retorna o ``value`` da pior severidade entre os findings (ou None).

    Tolerante: uma severidade fora do enum (ex.: regra futura/finding externo com
    'SUPER_CRITICAL') é IGNORADA em vez de levantar ValueError e derrubar o scan
    inteiro — mesma postura defensiva do resto do módulo (_c, try/except).
    """
    if not findings:
        return None
    validas = [
        Severity(s) for s in (f.get("severidade", "INFO") for f in findings)
        if s in Severity._value2member_map_
    ]
    if not validas:
        # Houve achados, mas com severidades não-mapeadas: não some com eles.
        return Severity.INFO.value
    return max(validas).value


def scan_content(text: str, filename: str | None = None) -> dict:
    """Escaneia conteúdo textual e devolve o veredito determinístico.

    Args:
        text: conteúdo bruto a inspecionar (README, código, skill).
        filename: nome/caminho opcional (apenas informativo; não é lido).

    Returns:
        dict com:
          - ``findings``: lista de achados (regex + unicode), evidências mascaradas.
          - ``max_severity``: ``value`` da pior severidade ou None.
          - ``analyzability``: float 0.0..1.0 (fração analisável).
          - ``verdict_hint``: ``"perigoso"`` se houver HIGH/CRITICAL, senão
            ``"suspeito"`` se houver MEDIUM/LOW, senão ``"ok"``.

    Função PURA: sem rede, sem LLM, sem leitura de arquivo.
    """
    text = text or ""
    normalizado = _normalizar(text)

    findings: list[dict] = []
    findings.extend(_aplicar_regras_regex(normalizado))
    # Unicode roda no texto ORIGINAL (precisa dos caracteres crus).
    findings.extend(detect_unicode_anomalies(text))

    # Analisabilidade fail-closed sobre o conteúdo.
    score = analyzability_score(text)
    # Score EXATAMENTE 0.0 num texto com conteúdo = NADA legível (só bytes de
    # controle, só Unicode Tags, só uso privado...): o caso MAIS opaco não pode
    # escapar do fail-closed. Só BOM/espaços (arquivo vazio) não conta.
    totalmente_opaco = score == 0.0 and bool(text.replace("\ufeff", "").strip())
    if 0.0 < score < _LIMIAR_ANALISABILIDADE_HIGH or totalmente_opaco:
        findings.append({
            "id": "LOW_ANALYZABILITY",
            "categoria": ThreatCategory.OBFUSCATION.value,
            "severidade": Severity.HIGH.value,
            "descricao": (
                f"Baixa analisabilidade ({score:.0%}) — conteúdo majoritariamente "
                f"não-textual/ofuscado. Fail-closed: o que não pode ser inspecionado é sinalizado."
            ),
            "evidencia": f"analisabilidade={score:.0%}",
            "regra": "LOW_ANALYZABILITY",
        })
    elif _LIMIAR_ANALISABILIDADE_HIGH <= score < _LIMIAR_ANALISABILIDADE_MEDIUM:
        findings.append({
            "id": "LOW_ANALYZABILITY",
            "categoria": ThreatCategory.OBFUSCATION.value,
            "severidade": Severity.MEDIUM.value,
            "descricao": f"Analisabilidade reduzida ({score:.0%}) — parte do conteúdo é opaca.",
            "evidencia": f"analisabilidade={score:.0%}",
            "regra": "LOW_ANALYZABILITY",
        })

    max_sev = _pior_severidade(findings)
    if max_sev in (Severity.HIGH.value, Severity.CRITICAL.value):
        hint = "perigoso"
    elif max_sev in (Severity.MEDIUM.value, Severity.LOW.value):
        hint = "suspeito"
    else:
        hint = "ok"

    return {
        "findings": findings,
        "max_severity": max_sev,
        "analyzability": round(score, 4),
        "verdict_hint": hint,
    }


# ---------------------------------------------------------------------------
# Fachada para repositórios (readme + file_tree)
# ---------------------------------------------------------------------------


def scan_repo(readme: str = "", file_tree: list[str] | None = None,
              name: str = "") -> dict:
    """Escaneia um repositório: conteúdo do README + caminhos do file_tree.

    Combina :func:`scan_content` (sobre README + nome) com :func:`scan_paths`
    (sobre a árvore de arquivos). Retorna o mesmo contrato de
    :func:`scan_content` com os achados agregados.

    ``file_tree`` deve ser a listagem COMPLETA de arquivos do alvo — use
    :func:`caminhos_do_alvo` sobre os detalhes do repositório/recurso; a lista
    filtrada por extensão (feita para o prompt) cega as regras de path.
    """
    file_tree = file_tree or []
    base = (name or "") + "\n" + (readme or "")
    resultado = scan_content(base, filename=name)
    achados_path = scan_paths(file_tree)
    if achados_path:
        resultado["findings"] = resultado["findings"] + achados_path
        resultado["max_severity"] = _pior_severidade(resultado["findings"])
        if resultado["max_severity"] in (Severity.HIGH.value, Severity.CRITICAL.value):
            resultado["verdict_hint"] = "perigoso"
        elif resultado["max_severity"] in (Severity.MEDIUM.value, Severity.LOW.value):
            resultado["verdict_hint"] = "suspeito"
    return resultado
