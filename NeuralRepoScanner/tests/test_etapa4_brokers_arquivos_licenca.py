"""Etapa 4 (brokers_arquivos) — vcs-sources#9: classificador de licença.

Desde a etapa 3 (vcs-sources#10) o `license_detector` alimenta o badge do
histórico (github_scanner/hf_scanner), então os erros abaixo passaram a
aparecer na UI:

  (a) `_classify` testava as chaves PERMISSIVAS primeiro e por substring: 'mit'
      casava 'limited'/'permitted' e 'apache' casava 'Apache-2.0 WITH
      Commons-Clause' — tudo virava permissive com commercial_safe=True;
  (b) os ids 'GPL'/'LGPL' de `_LICENSE_PATTERNS` não estavam em nenhum conjunto
      (tier unknown);
  (c) o padrão AGPL casava o título da seção 13 do próprio GPLv3 (GPLv3 saía
      como AGPL-3.0), o GPLv2 saía LGPL (o parágrafo final cita a Lesser GPL);
  (d) o regex do MPL não casava 'Mozilla Public License Version 2.0' e o texto
      do MPL caía no padrão GPL.
"""
from __future__ import annotations

import pytest

from backend.license_detector import classify_github, detect_from_local


# ---------------------------------------------------------------------
# (a)/(b) — classificação de identificadores
# ---------------------------------------------------------------------
@pytest.mark.parametrize("ident,tier", [
    ("Proprietary - limited use", "restricted"),
    ("Apache-2.0 WITH Commons-Clause", "restricted"),
    ("Commons Clause + MIT", "restricted"),
    ("Custom: redistribution not permitted", "unknown"),
    ("GPL", "copyleft"),
    ("LGPL", "copyleft"),
    ("GPL-2.0-or-later", "copyleft"),
    ("LGPL-2.0", "copyleft"),
    ("somemodel-2.0", "unknown"),  # 'el-2.0' (Elastic) só como token inteiro
])
def test_identificadores_nao_viram_permissive_por_substring(ident, tier):
    info = classify_github(ident)
    assert info.tier == tier, info
    assert info.commercial_safe is False


@pytest.mark.parametrize("ident", [
    "mit", "MIT License", "The MIT License (MIT)", "mit-0", "apache-2.0",
    "Apache License 2.0", "MIT OR Apache-2.0", "bsd-3-clause", "bsd-3-clause-clear",
    "0bsd", "isc", "unlicense", "mpl-2.0",
])
def test_permissivas_continuam_permissivas(ident):
    info = classify_github(ident)
    assert (info.tier, info.commercial_safe) == ("permissive", True), info


# ---------------------------------------------------------------------
# (b)/(c)/(d) — arquivos LICENSE reais (cabeçalhos e trechos que confundiam)
# ---------------------------------------------------------------------
_GPL3 = """                    GNU GENERAL PUBLIC LICENSE
                       Version 3, 29 June 2007

 Copyright (C) 2007 Free Software Foundation, Inc. <https://fsf.org/>
...
  13. Use with the GNU Affero General Public License.

  Notwithstanding any other provision of this License, you have
permission to link or combine any covered work with a work licensed
under version 3 of the GNU Affero General Public License into a single
combined work...
"""
_GPL2 = """                    GNU GENERAL PUBLIC LICENSE
                       Version 2, June 1991
...
consider it more useful to permit linking proprietary applications with the
library.  If this is what you want to do, use the GNU Lesser General Public License instead of this License.
"""
_LGPL21 = """                  GNU LESSER GENERAL PUBLIC LICENSE
                       Version 2.1, February 1999
...
  When we speak of free software, we are referring to freedom of use,
not price.  Our General Public Licenses are designed to make sure...
the GNU General Public License...
"""
_LGPL3 = """                   GNU LESSER GENERAL PUBLIC LICENSE
                       Version 3, 29 June 2007
...
  This version of the GNU Lesser General Public License incorporates
the terms and conditions of version 3 of the GNU General Public
License, supplemented by the additional permissions listed below.
"""
_MPL2 = """Mozilla Public License Version 2.0
==================================
...
1.13. "Secondary License"
    means either the GNU General Public License, Version 2.0, the GNU
    Lesser General Public License, Version 2.1, the GNU Affero General
    Public License, Version 3.0, or any later versions of those licenses.
"""
_AGPL3 = """                    GNU AFFERO GENERAL PUBLIC LICENSE
                       Version 3, 19 November 2007
...
  The GNU Affero General Public License is a free, copyleft license...
"""


@pytest.mark.parametrize("texto,ident,tier", [
    (_GPL3, "GPL-3.0", "copyleft"),
    (_GPL2, "GPL-2.0", "copyleft"),
    (_LGPL21, "LGPL-2.1", "copyleft"),
    (_LGPL3, "LGPL-3.0", "copyleft"),
    (_MPL2, "MPL-2.0", "permissive"),
    (_AGPL3, "AGPL-3.0", "copyleft"),
], ids=["gpl3", "gpl2", "lgpl21", "lgpl3", "mpl2", "agpl3"])
def test_arquivo_license_real_e_identificado_pelo_titulo(tmp_path, texto, ident, tier):
    (tmp_path / "COPYING").write_text(texto, encoding="utf-8")
    info = detect_from_local(tmp_path)
    assert (info.identifier, info.tier) == (ident, tier)
    assert info.source == "local_file"


@pytest.mark.parametrize("texto,ident", [
    ("psycopg2 is free software: you can redistribute it and/or modify it\n"
     "under the terms of the GNU Lesser General Public License as published\n"
     "by the Free Software Foundation, either version 3 of the License, or\n", "LGPL-3.0"),
    ("PyInstaller is licensed under the terms of the GNU General Public License\n"
     "as published by the Free Software Foundation; either version 2 of the License,\n", "GPL-2.0"),
])
def test_aviso_padrao_da_fsf_identifica_a_versao(tmp_path, texto, ident):
    (tmp_path / "LICENSE").write_text(texto, encoding="utf-8")
    info = detect_from_local(tmp_path)
    assert (info.identifier, info.tier) == (ident, "copyleft")


def test_mencao_solta_a_gpl_nao_vira_copyleft(tmp_path):
    # Trecho da licença PSF (permissiva): cita a GPL sem ser GPL.
    (tmp_path / "LICENSE").write_text(
        "PYTHON SOFTWARE FOUNDATION LICENSE VERSION 2\n...\nnon-separable material that was\n"
        "previously distributed under the GNU General Public License (GPL), the\n"
        "law of the Commonwealth of Virginia shall govern this License Agreement\n",
        encoding="utf-8")
    info = detect_from_local(tmp_path)
    assert info.tier == "unknown"
    assert "GPL" not in info.identifier
