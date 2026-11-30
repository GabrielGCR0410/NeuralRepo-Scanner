"""Detector de licença e classificação de compatibilidade comercial (Sprint 33.C).

Para repos GitHub, lê o campo `license` da API REST (já obtido em `github_scanner`).
Para análises locais, procura arquivos LICENSE/LICENCE/COPYING e infere por
padrões de texto comuns.

Classifica em 3 tiers:
  - permissive: MIT, BSD, Apache-2.0, ISC, Unlicense, 0BSD, MPL-2.0 (compatível
    com uso comercial e proprietário)
  - copyleft: GPL-2.0, GPL-3.0, LGPL-2.1, LGPL-3.0, AGPL-3.0 (exige
    distribuição do código derivado — atenção em uso comercial)
  - restricted: SSPL, CommonsClause, BUSL, custom não-OSI (uso comercial
    limitado ou pago)
  - unknown: licença não identificável (recomenda revisão manual)

Alerta gerado se o repositório é classificado como `copyleft` ou `restricted`.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------
# Tabela de licenças conhecidas (SPDX IDs e variantes textuais)
# ---------------------------------------------------------------------
_PERMISSIVE = {
    "mit", "mit license",
    "bsd-2-clause", "bsd-3-clause", "bsd 2-clause", "bsd 3-clause", "bsd",
    "apache-2.0", "apache 2.0", "apache license 2.0", "apache",
    "isc", "isc license",
    "unlicense", "the unlicense",
    "0bsd",
    "mpl-2.0", "mpl 2.0", "mozilla public license 2.0",
    "wtfpl", "zlib", "boost software license",
}
_COPYLEFT = {
    "gpl", "lgpl", "agpl",  # famílias sem versão (ids 'GPL'/'LGPL' de _LICENSE_PATTERNS)
    "gpl-2.0", "gpl-3.0", "gpl 2.0", "gpl 3.0",
    "gnu general public license v2.0", "gnu general public license v3.0",
    "lgpl-2.1", "lgpl-3.0", "lgpl 2.1", "lgpl 3.0",
    "gnu lesser general public license",
    "agpl-3.0", "agpl 3.0", "gnu affero general public license",
    "eupl-1.2", "eupl 1.2", "european union public license",
    "osl-3.0",
}
_RESTRICTED = {
    "sspl", "sspl-1.0", "server side public license",
    "busl", "busl-1.1", "business source license",
    "commons clause", "commons-clause",
    "elastic license", "el-2.0", "elv2",
    "fair source", "fcl",
    "proprietary",
}

# vcs-sources#9: uma licença GNU só conta pelo TÍTULO ('GNU GENERAL PUBLIC
# LICENSE\n  Version 3, 29 June 2007') ou pelo aviso padrão ('... License as
# published by the Free Software Foundation; either version 2 ...'), e a versão
# vira o id (GPL-3.0, LGPL-2.1, AGPL-3.0). Menção solta no corpo não conta: o
# GPLv3 cita a Affero GPL na seção 13 (saía AGPL-3.0) e o GPLv2 cita a Lesser
# GPL no fim (saía 'LGPL', tier unknown).
_VERSAO_GNU = (r"[\s,]*(?:as\s+published\s+by\s+the\s+Free\s+Software\s+Foundation[;,]?\s*"
               r"(?:either\s+)?)?Version\s+(\d)(?:\.(\d))?")

# Padrões para inferir licença em arquivos LICENSE locais (vale o primeiro da
# lista que casar). O MPL vem antes da família GNU: o texto do MPL-2.0 cita a
# GNU GPL no corpo.
_LICENSE_PATTERNS = [
    (re.compile(r"\bMIT License\b", re.I), "MIT"),
    (re.compile(r"\bApache License,?\s*Version\s*2\.0", re.I), "Apache-2.0"),
    (re.compile(r"\bBSD\s*(2|3)[\-\s]Clause", re.I), "BSD"),
    (re.compile(r"\bMozilla Public License,?\s*(?:Version|v\.?)?\s*2\.0", re.I), "MPL-2.0"),
    (re.compile(r"\bGNU AFFERO GENERAL PUBLIC LICENSE" + _VERSAO_GNU, re.I), "AGPL"),
    (re.compile(r"\bGNU (?:LESSER|LIBRARY) GENERAL PUBLIC LICENSE" + _VERSAO_GNU, re.I), "LGPL"),
    (re.compile(r"\bGNU GENERAL PUBLIC LICENSE" + _VERSAO_GNU, re.I), "GPL"),
    (re.compile(r"\bSSPL\b|Server Side Public License", re.I), "SSPL"),
    (re.compile(r"\bBusiness Source License\b", re.I), "BUSL"),
    (re.compile(r"\bISC License\b", re.I), "ISC"),
    (re.compile(r"\bThis is free and unencumbered software", re.I), "Unlicense"),
]


def _casa_como_token(marcador: str, chave: str) -> bool:
    """`marcador` aparece em `chave` como token inteiro (vcs-sources#9).

    Substring solta fazia 'mit' casar 'limited'/'permitted' e 'el-2.0' casar
    qualquer 'xxxel-2.0'.
    """
    return re.search(r"(?<![a-z0-9])" + re.escape(marcador) + r"(?![a-z0-9])", chave) is not None


@dataclass
class LicenseInfo:
    """Resultado da classificação de licença."""
    identifier: str       # SPDX ID detectado (ou "" quando desconhecido)
    tier: str             # 'permissive' | 'copyleft' | 'restricted' | 'unknown'
    commercial_safe: bool # True quando uso comercial é tranquilo
    alert: str            # mensagem curta para UI (vazia quando tudo OK)
    source: str           # 'github_api' | 'local_file' | 'metadata'

    def to_dict(self) -> dict:
        return asdict(self)


def _classify(identifier: str, source: str = "github_api") -> LicenseInfo:
    """Classifica um identificador SPDX/textual em tier de compatibilidade."""
    ident = (identifier or "").strip()
    key = ident.lower()

    if not key or key in ("noassertion", "other", "none"):
        return LicenseInfo(
            identifier=ident or "",
            tier="unknown",
            commercial_safe=False,
            alert="⚠️ Licença não identificada — exige revisão manual antes de uso comercial.",
            source=source,
        )

    # vcs-sources#9: as marcas RESTRITIVAS vêm primeiro ('Apache-2.0 WITH
    # Commons-Clause' é restrita, não Apache) e toda comparação é por token
    # inteiro — por substring, 'mit' casava 'limited'/'permitted' e
    # 'Proprietary - limited use' saía permissive com commercial_safe=True.
    if key in _RESTRICTED or any(_casa_como_token(p, key) for p in _RESTRICTED):
        return LicenseInfo(
            identifier=ident, tier="restricted", commercial_safe=False,
            alert=f"🔴 {ident.upper()} restringe uso comercial — leia a licença antes de incorporar.",
            source=source,
        )
    if key in _PERMISSIVE or any(_casa_como_token(p, key) for p in _PERMISSIVE):
        return LicenseInfo(
            identifier=ident, tier="permissive", commercial_safe=True,
            alert="", source=source,
        )
    if key in _COPYLEFT or any(_casa_como_token(p, key) for p in _COPYLEFT):
        return LicenseInfo(
            identifier=ident, tier="copyleft", commercial_safe=False,
            alert=f"⚠️ {ident.upper()} é copyleft — derivados devem ser distribuídos com a mesma licença.",
            source=source,
        )

    return LicenseInfo(
        identifier=ident, tier="unknown", commercial_safe=False,
        alert=f"⚠️ Licença '{ident}' não reconhecida — revise manualmente.",
        source=source,
    )


def classify_github(license_id: Optional[str], license_name: Optional[str] = None) -> LicenseInfo:
    """Classifica usando o objeto `license` da API GitHub.

    Args:
        license_id: ex. "mit", "gpl-3.0", "apache-2.0"
        license_name: ex. "MIT License" (fallback quando id é vazio)
    """
    candidate = license_id or license_name or ""
    return _classify(candidate, source="github_api")


def classify_metadata(license_id: Optional[str]) -> LicenseInfo:
    """Classifica a licença declarada nos metadados do recurso (card/tags do Hugging Face)."""
    return _classify(license_id or "", source="metadata")


def licenca_info_json(info: LicenseInfo) -> str:
    """Serializa para `RepositorioAnalisado.licenca_info_json` (lido por GET /api/history).

    vcs-sources#10: os coletores (github_scanner/hf_scanner) devolvem este JSON
    nos detalhes do repositório; o runner o copia para a análise gravada.
    """
    return json.dumps(info.to_dict(), ensure_ascii=False)


def detect_from_local(path: str | Path) -> LicenseInfo:
    """Procura LICENSE/LICENCE/COPYING na raiz e infere por padrões."""
    root = Path(path)
    if not root.exists():
        return LicenseInfo("", "unknown", False, "Caminho local inválido", source="local_file")

    candidates = ["LICENSE", "LICENSE.md", "LICENSE.txt", "LICENCE",
                   "LICENCE.md", "LICENCE.txt", "COPYING", "COPYING.md"]
    for name in candidates:
        f = root / name
        if not f.exists():
            continue
        try:
            txt = f.read_text(encoding="utf-8", errors="ignore")
        except Exception as e:
            logger.debug(f"detect_from_local: leitura falhou em {f}: {e}")
            continue
        for pattern, ident in _LICENSE_PATTERNS:
            m = pattern.search(txt)
            if m:
                if ident in ("AGPL", "LGPL", "GPL"):
                    ident = f"{ident}-{m.group(1)}.{m.group(2) or 0}"  # vcs-sources#9
                return _classify(ident, source="local_file")
        # Nenhum padrão bateu — devolve unknown com snippet
        return LicenseInfo(
            identifier="(arquivo presente, mas formato desconhecido)",
            tier="unknown",
            commercial_safe=False,
            alert="⚠️ Arquivo LICENSE presente mas formato não reconhecido — revise manualmente.",
            source="local_file",
        )

    # Sem arquivo LICENSE
    return LicenseInfo(
        identifier="",
        tier="unknown",
        commercial_safe=False,
        alert="⚠️ Nenhum arquivo LICENSE encontrado no repositório.",
        source="local_file",
    )
