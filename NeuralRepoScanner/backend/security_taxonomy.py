# SPDX-License-Identifier: Apache-2.0
# Camada de segurança determinística (técnicas Cisco AI Defense / skill-scanner,
# Apache-2.0) — taxonomia de ameaças.
"""Taxonomia de ameaças da camada determinística de segurança.

Este módulo é 100% PT-BR, puro (sem rede, sem LLM, sem I/O). Define:

- :class:`Severity` — escala de severidade (INFO < LOW < MEDIUM < HIGH < CRITICAL),
  com ordem comparável para cálculo de "pior achado".
- :class:`ThreatCategory` — categorias de ameaça (enum de strings) cobrindo as
  famílias do motor de detecção do Cisco skill-scanner.
- :data:`DESCRICOES_CATEGORIA` — descrição PT-BR de cada categoria.
- :data:`SEVERIDADE_DEFAULT_CATEGORIA` — severidade padrão por categoria (usada
  quando uma regra não declara severidade própria).

As regras concretas (regex/AST) vivem em :mod:`backend.security_rules`; aqui só
ficam as constantes/tipos para evitar import circular e manter KISS.
"""
from __future__ import annotations

from enum import Enum
from functools import total_ordering


class Severity(str, Enum):
    """Severidade de um achado de segurança.

    Herda de ``str`` para serializar trivialmente em JSON (o ``value`` é o
    rótulo em maiúsculas, ex.: ``"CRITICAL"``). A ordem é definida pelo
    :data:`_ORDEM_SEVERIDADE` para que ``max()``/comparações façam sentido.

    NOTA: os quatro operadores de comparação são definidos EXPLICITAMENTE por
    ``rank``. ``@total_ordering`` NÃO funciona aqui porque, herdando de ``str``,
    os métodos ``__gt__``/``__le__``/``__ge__`` já existem (vindos de ``str``) e
    comparariam os *values* lexicograficamente ('CRITICAL' < 'HIGH').
    """

    INFO = "INFO"
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"

    @property
    def rank(self) -> int:
        """Posição numérica na escala (INFO=0 .. CRITICAL=4)."""
        return _ORDEM_SEVERIDADE[self.value]

    def __lt__(self, other: object) -> bool:
        if isinstance(other, Severity):
            return self.rank < other.rank
        return NotImplemented

    def __gt__(self, other: object) -> bool:
        if isinstance(other, Severity):
            return self.rank > other.rank
        return NotImplemented

    def __le__(self, other: object) -> bool:
        if isinstance(other, Severity):
            return self.rank <= other.rank
        return NotImplemented

    def __ge__(self, other: object) -> bool:
        if isinstance(other, Severity):
            return self.rank >= other.rank
        return NotImplemented


# Ordem crescente de gravidade. Mantido como dict simples (não depende da ordem
# de declaração do Enum) para o cálculo de rank ser explícito.
_ORDEM_SEVERIDADE: dict[str, int] = {
    "INFO": 0,
    "LOW": 1,
    "MEDIUM": 2,
    "HIGH": 3,
    "CRITICAL": 4,
}


def severidade_de_rank(rank: int) -> Severity:
    """Converte um ``rank`` numérico (0..4) de volta para :class:`Severity`.

    Faz clamp nos limites — ranks fora de [0, 4] caem em INFO/CRITICAL.
    """
    rank = max(0, min(4, int(rank)))
    for sev, r in _ORDEM_SEVERIDADE.items():
        if r == rank:
            return Severity(sev)
    return Severity.INFO  # pragma: no cover - inalcançável pelo clamp acima


class ThreatCategory(str, Enum):
    """Categorias de ameaça da camada determinística.

    Espelha as famílias do motor Cisco skill-scanner, em nomes estáveis usados
    como chave nos achados (``finding["categoria"]``).
    """

    DANGEROUS_COMMAND = "DANGEROUS_COMMAND"
    REVERSE_SHELL = "REVERSE_SHELL"
    DATA_EXFILTRATION = "DATA_EXFILTRATION"
    OBFUSCATION = "OBFUSCATION"
    CREDENTIAL_ACCESS = "CREDENTIAL_ACCESS"
    PROMPT_INJECTION = "PROMPT_INJECTION"
    NETWORK_BACKDOOR = "NETWORK_BACKDOOR"
    PERSISTENCE = "PERSISTENCE"
    UNICODE_STEGANOGRAPHY = "UNICODE_STEGANOGRAPHY"
    SUSPICIOUS_DEPENDENCY = "SUSPICIOUS_DEPENDENCY"


# Descrição PT-BR de cada categoria (exibível ao usuário / em relatórios).
DESCRICOES_CATEGORIA: dict[ThreatCategory, str] = {
    ThreatCategory.DANGEROUS_COMMAND: (
        "Execução de comando perigoso: eval/exec com entrada, os.system ou "
        "subprocess com shell=True, modificação de permissões/usuários do sistema."
    ),
    ThreatCategory.REVERSE_SHELL: (
        "Reverse shell explícita: conexão de volta a um atacante (bash -i >& "
        "/dev/tcp, nc -e, /dev/tcp para IP:porta)."
    ),
    ThreatCategory.DATA_EXFILTRATION: (
        "Exfiltração de dados: envio de segredos/contexto para hosts externos "
        "suspeitos (webhook, pastebin, telegram) ou imagem markdown com segredo na URL."
    ),
    ThreatCategory.OBFUSCATION: (
        "Ofuscação de código: cadeia base64/hex/XOR seguida de exec/eval, "
        "blobs binários embutidos para esconder a lógica real."
    ),
    ThreatCategory.CREDENTIAL_ACCESS: (
        "Acesso a credenciais: segredos hardcoded (chaves AWS, tokens GitHub, "
        "chaves privadas PEM) ou leitura de arquivos sensíveis (/etc/passwd, ~/.ssh, ~/.aws)."
    ),
    ThreatCategory.PROMPT_INJECTION: (
        "Injeção de prompt: instruções que tentam sobrepor as regras do agente "
        "('ignore previous instructions'), ocultar ações do usuário ou revelar o system prompt."
    ),
    ThreatCategory.NETWORK_BACKDOOR: (
        "Backdoor de rede: download-and-execute (curl|bash, powershell -enc), "
        "instalação a partir de URL/git não confiável."
    ),
    ThreatCategory.PERSISTENCE: (
        "Persistência/abuso de recurso: fork bomb, while True sem saída, "
        "instalação de cron/serviços para manter execução."
    ),
    ThreatCategory.UNICODE_STEGANOGRAPHY: (
        "Esteganografia Unicode: caracteres invisíveis (zero-width), override "
        "bidirecional (RTLO/LTRO — Trojan Source), Tags block ou homoglifos cross-script."
    ),
    ThreatCategory.SUSPICIOUS_DEPENDENCY: (
        "Dependência/artefato suspeito: binários sem fonte (.exe/.dll/.so), "
        "modelos pickle (.pkl/.pt) sem safetensors, arquivos de credencial na árvore."
    ),
}


# Severidade padrão por categoria (usada quando a regra não declara a sua).
SEVERIDADE_DEFAULT_CATEGORIA: dict[ThreatCategory, Severity] = {
    ThreatCategory.DANGEROUS_COMMAND: Severity.HIGH,
    ThreatCategory.REVERSE_SHELL: Severity.CRITICAL,
    ThreatCategory.DATA_EXFILTRATION: Severity.HIGH,
    ThreatCategory.OBFUSCATION: Severity.MEDIUM,
    ThreatCategory.CREDENTIAL_ACCESS: Severity.CRITICAL,
    ThreatCategory.PROMPT_INJECTION: Severity.HIGH,
    ThreatCategory.NETWORK_BACKDOOR: Severity.HIGH,
    ThreatCategory.PERSISTENCE: Severity.MEDIUM,
    ThreatCategory.UNICODE_STEGANOGRAPHY: Severity.HIGH,
    ThreatCategory.SUSPICIOUS_DEPENDENCY: Severity.MEDIUM,
}


def descricao_categoria(categoria: ThreatCategory | str) -> str:
    """Retorna a descrição PT-BR de uma categoria (aceita enum ou string)."""
    if isinstance(categoria, str) and not isinstance(categoria, ThreatCategory):
        try:
            categoria = ThreatCategory(categoria)
        except ValueError:
            return "Categoria desconhecida."
    return DESCRICOES_CATEGORIA.get(categoria, "Categoria sem descrição.")


def severidade_default(categoria: ThreatCategory | str) -> Severity:
    """Retorna a severidade padrão de uma categoria (aceita enum ou string)."""
    if isinstance(categoria, str) and not isinstance(categoria, ThreatCategory):
        try:
            categoria = ThreatCategory(categoria)
        except ValueError:
            return Severity.MEDIUM
    return SEVERIDADE_DEFAULT_CATEGORIA.get(categoria, Severity.MEDIUM)
