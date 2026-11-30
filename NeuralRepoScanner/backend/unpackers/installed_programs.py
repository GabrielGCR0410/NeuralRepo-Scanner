"""Enumeracao dos programas INSTALADOS (registro do Windows) para o seletor de RE.

O usuario pediu: em vez de digitar o caminho, listar os programas instalados para
escolher de uma lista qual fazer Engenharia Reversa. Esta camada le as chaves de
DESINSTALACAO do registro (o mesmo que "Adicionar/Remover Programas" mostra),
extrai nome/publisher/versao/pasta-de-instalacao e PRE-CLASSIFICA o tipo provavel
(electron/.NET/Java/native/python_frozen) com uma checagem barata de marcadores.

Contrato (espelha os demais unpackers — fail-safe, sem surpresas):
  - SOMENTE LEITURA: le o registro e lista diretorios (top-level). Sem rede, sem
    subprocess, sem escrita, NUNCA executa nada.
  - Windows-gated: `import winreg` e LAZY; em SO sem winreg -> `is_supported()`
    False e `list_installed_programs()` devolve `[]` (degradacao graciosa).
  - NUNCA levanta: qualquer erro de I/O/registro numa entrada e absorvido e a
    entrada e PULADA; a lista inteira nunca derruba o servidor.

A classificacao aqui (`_quick_kind`) e um ROTULO PROVAVEL barato (top-level only),
que ESPELHA os marcadores do `classifier.py`. A classificacao AUTORITATIVA roda
depois, no `scan_local` (via `classify_program_kind` completo, depth-3), quando o
usuario de fato dispara a Reversa.

Seam de teste (B2): `_read_registry_entries()` isola o acesso ao registro e e
patchavel por `monkeypatch.setattr`, para os testes exercitarem filtro/dedup/
classificacao SEM registro real.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)

# Valores de cada subchave de desinstalacao que nos interessam.
_WANTED_VALUES = (
    "DisplayName",
    "DisplayVersion",
    "Publisher",
    "InstallLocation",
    "DisplayIcon",
    "SystemComponent",
    "ReleaseType",
    "ParentKeyName",
)

# ReleaseType que indica atualizacao/patch (nao e "programa" para a lista).
_RELEASE_TYPES_UPDATE = ("update", "hotfix", "security update", "securityupdate")

# Prefixos de nome tipicos de atualizacao (defesa extra alem do ReleaseType).
_UPDATE_NAME_PREFIXES = ("update for", "security update", "hotfix for")

# Tetos do probe depth-1 do `_quick_kind` (anti-lentidao em pastas gigantes).
_PROBE_MAX_SUBDIRS = 40
_PROBE_MAX_FILES_PER_SUBDIR = 400

# Timeout (s) do subprocess Get-AppxPackage (enumeracao de apps MSIX/Store).
_APPX_TIMEOUT_S = 30


def is_supported() -> bool:
    """True se o registro do Windows e acessivel (degradacao graciosa fora dele).

    LAZY de proposito: `winreg` so existe no Windows; importar no topo do modulo
    quebraria o import em outros SOs. Aqui o import vive na funcao -> o modulo
    importa em qualquer lugar e simplesmente devolve `[]` onde nao ha registro.
    """
    try:
        import winreg  # noqa: F401
    except Exception:
        return False
    return True


def _rv(key, name):
    """Le UM valor da subchave aberta `key`; ausente/erro -> None (fail-safe)."""
    import winreg
    try:
        valor, _tipo = winreg.QueryValueEx(key, name)
        return valor
    except OSError:
        return None


def _read_registry_entries() -> list[dict]:
    """Le as 3 hives de desinstalacao e devolve as entradas CRUAS (seam B2).

    Cada item: dict com os `_WANTED_VALUES` (ou None) + `source_hive`. Esta funcao
    e o unico ponto que toca o registro real; os testes a substituem por dados
    sinteticos. Robusta: hive/subchave inacessivel e pulada, nunca levanta.
    """
    import winreg

    hives = [
        (winreg.HKEY_LOCAL_MACHINE,
         r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall", "HKLM"),
        (winreg.HKEY_LOCAL_MACHINE,
         r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall", "HKLM-WOW64"),
        (winreg.HKEY_CURRENT_USER,
         r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall", "HKCU"),
    ]

    entradas: list[dict] = []
    for hive, path, label in hives:
        try:
            raiz = winreg.OpenKey(hive, path)
        except OSError:
            continue  # hive ausente (ex.: WOW6432Node em SO 32-bit) -> proxima
        try:
            n_sub = winreg.QueryInfoKey(raiz)[0]
            for i in range(n_sub):
                try:
                    nome_sub = winreg.EnumKey(raiz, i)
                    sub = winreg.OpenKey(raiz, nome_sub)
                except OSError:
                    continue
                try:
                    raw = {"source_hive": label}
                    for v in _WANTED_VALUES:
                        raw[v] = _rv(sub, v)
                    entradas.append(raw)
                finally:
                    try:
                        winreg.CloseKey(sub)
                    except OSError:
                        pass
        finally:
            try:
                winreg.CloseKey(raiz)
            except OSError:
                pass
    return entradas


def _read_appx_packages() -> list[dict]:
    """Le os apps MSIX/Store (Get-AppxPackage) via PowerShell. Seam patchavel (B2).

    Apps da Microsoft Store NAO ficam nas chaves de desinstalacao do registro (nem
    no Painel de Controle classico) — esta e a forma pratica de enumera-los. O
    subprocess e LOCAL e READ-ONLY (sem rede), com timeout e fail-secure: qualquer
    erro/timeout/saida invalida -> []. Devolve entradas CRUAS no MESMO formato de
    `_read_registry_entries` (+ `source_hive="AppX"`), para o merge ser uniforme.
    Filtra frameworks e apps de assinatura de SISTEMA (ruido).
    """
    import json
    import subprocess

    # unpackers-core#10: o PowerShell 5.1 escreve a saida REDIRECIONADA na code
    # page OEM (cp850 no PT-BR) e o `text=True` decodificava com a do locale
    # (cp1252/UTF-8): um unico pacote com 'ü'/'É' matava a thread leitora e TODOS
    # os apps da Store sumiam. Forcamos UTF-8 na saida e decodificamos os BYTES
    # nos mesmos (tolerante a BOM e a byte invalido — nunca derruba a lista).
    ps_cmd = (
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        "Get-AppxPackage | Where-Object { -not $_.IsFramework -and "
        "$_.SignatureKind -ne 'System' } | Select-Object "
        "Name,Version,InstallLocation,PublisherDisplayName | ConvertTo-Json -Compress"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
            capture_output=True, timeout=_APPX_TIMEOUT_S, shell=False,
        )
    except Exception:  # FileNotFoundError (sem powershell), TimeoutExpired, etc.
        return []
    saida = _decodificar_saida_ps(proc.stdout)
    if proc.returncode != 0 or not saida.strip():
        return []
    try:
        data = json.loads(saida)
    except Exception as exc:
        logger.debug("_read_appx_packages: saida do Get-AppxPackage nao e JSON: %s", exc)
        return []
    if isinstance(data, dict):  # ConvertTo-Json devolve objeto unico se 1 resultado
        data = [data]
    if not isinstance(data, list):
        return []

    entradas: list[dict] = []
    for pkg in data:
        if not isinstance(pkg, dict):
            continue
        entradas.append({
            "DisplayName": pkg.get("Name") or "",
            "DisplayVersion": str(pkg.get("Version") or ""),
            "Publisher": pkg.get("PublisherDisplayName") or "",
            "InstallLocation": pkg.get("InstallLocation") or "",
            "DisplayIcon": None,
            "SystemComponent": None,
            "ReleaseType": "",
            "ParentKeyName": "",
            "source_hive": "AppX",
        })
    return entradas


def _decodificar_saida_ps(bruto) -> str:
    """Bytes do stdout do PowerShell -> str (UTF-8, com ou sem BOM).

    Byte invalido (ex.: o `[Console]::OutputEncoding` nao pegou e veio cp850) vira
    U+FFFD em vez de levantar: melhor um nome com um caractere trocado do que a
    lista inteira de apps da Store sumir (unpackers-core#10).
    """
    if not bruto:
        return ""
    if isinstance(bruto, str):
        return bruto
    try:
        return bruto.decode("utf-8-sig")
    except UnicodeDecodeError:
        logger.debug("_read_appx_packages: saida nao-UTF-8; decodificando com substituicao")
        return bruto.decode("utf-8-sig", errors="replace")


def _truthy(valor) -> bool:
    """True para 1/'1'/True (DWORD SystemComponent etc.); senao False."""
    return valor in (1, "1", True)


def _texto_registro(valor) -> str:
    """Valor de registro -> texto sem espacos nas pontas (NUNCA levanta).

    Valores de registro PODEM nao ser string (unpackers-core#14): REG_DWORD/
    REG_QWORD (int) vira `str(valor)`, REG_MULTI_SZ (lista) vira os itens unidos
    por espaco e REG_BINARY/None/outros viram "". Mesmo principio do guard de
    `InstallLocation` (review 2026-06-11): um tipo inesperado nao pode levantar
    AttributeError e fazer o programa sumir da lista sem log.
    """
    if isinstance(valor, str):
        return valor.strip()
    if isinstance(valor, int):
        return str(valor)
    if isinstance(valor, (list, tuple)):
        return " ".join(s.strip() for s in valor if isinstance(s, str) and s.strip())
    return ""


def _should_skip(raw: dict) -> bool:
    """Filtra ruido: sem DisplayName, SystemComponent, ou atualizacao/patch."""
    nome = _texto_registro(raw.get("DisplayName"))
    if not nome:
        return True
    if _truthy(raw.get("SystemComponent")):
        return True
    rel = _texto_registro(raw.get("ReleaseType")).lower()
    if rel in _RELEASE_TYPES_UPDATE:
        return True
    low = nome.lower()
    if any(low.startswith(pref) for pref in _UPDATE_NAME_PREFIXES):
        return True
    return False


def _derive_install_location(raw: dict) -> str:
    """Resolve a pasta de instalacao: `InstallLocation` ou o dir do `DisplayIcon`.

    Muitas entradas nao tem `InstallLocation`, mas tem `DisplayIcon`
    (`C:\\...\\app.exe,0`); o diretorio do executavel do icone e um bom proxy.
    Vazio quando nenhum dos dois resolve — sem pasta, o frontend desabilita o
    botao de Eng. Reversa (gate por install_location, nao por kind).

    unpackers-core#11: `InstallLocation` que e o proprio EXECUTAVEL (ex.: Google
    Drive, `...\\131.0.2.0\\GoogleDriveFS.exe`) vira a pasta dele; e a pasta de um
    icone SOLTO (`.ico`) so vale se tiver um `.exe` — a Steam registra todo jogo
    com `...\\Steam\\steam\\games\\<sha>.ico`, um cache COMPARTILHADO so de icones.
    """
    # Valores de registro PODEM nao ser string (REG_DWORD/REG_BINARY em entradas
    # corrompidas) — isinstance evita AttributeError/TypeError que faria a entrada
    # sumir silenciosamente do inventario (review 2026-06-11).
    raw_loc = raw.get("InstallLocation")
    loc = raw_loc.strip().strip('"') if isinstance(raw_loc, str) else ""
    if loc:
        loc = os.path.normpath(loc)
        if os.path.isfile(loc):
            return os.path.dirname(loc)
        return loc
    raw_icon = raw.get("DisplayIcon")
    icon = raw_icon.strip() if isinstance(raw_icon, str) else ""
    if icon:
        caminho = _icon_path(icon)
        if caminho:
            d = os.path.dirname(caminho)
            if d and _pasta_do_icone_e_do_programa(caminho, d):
                return os.path.normpath(d)
    return ""


def _pasta_do_icone_e_do_programa(icone: str, pasta: str) -> bool:
    """True se a pasta do `DisplayIcon` pode ser tomada como a pasta do programa.

    Icone EMBUTIDO num binario (`app.exe,0`/`.dll`) -> a pasta e a do programa.
    Icone SOLTO (`.ico` etc.) so vale se a pasta tiver ao menos um `.exe` (varredura
    top-level limitada); senao e um cache de icones (Steam `steam\\games`) e a
    entrada fica sem pasta — botao desabilitado, honesto (unpackers-core#11).
    """
    if os.path.splitext(icone)[1].lower() in (".exe", ".dll"):
        return True
    try:
        with os.scandir(pasta) as it:  # `with` fecha o handle no Windows
            for i, entrada in enumerate(it):
                if i >= _PROBE_MAX_FILES_PER_SUBDIR:
                    break
                if entrada.name.lower().endswith(".exe"):
                    return True
    except OSError:
        return False
    return False


def _icon_path(icon: str) -> str:
    """Extrai o caminho do executavel de um `DisplayIcon` (`path[,index]`).

    Trata o caminho ENTRE ASPAS que contem virgula (ex.:
    `"C:\\Program Files\\App, Inc\\app.exe",0`) — um `split(',')` ingenuo cortaria
    dentro de "App, Inc". Com aspas, pega o trecho entre a 1a e a 2a aspa; sem
    aspas, o trecho antes da 1a virgula (o indice do icone vem depois).
    """
    icon = icon.strip()
    if icon.startswith('"'):
        fim = icon.find('"', 1)
        if fim > 1:
            return icon[1:fim].strip()
        return icon.strip('"').strip()
    return icon.split(",")[0].strip().strip('"')


def _kind_em_subpasta(root: Path) -> str:
    """UMA varredura depth-1 (limitada) detectando dotnet/java/native por sufixo.

    Layout comum de programa instalado: os marcadores ficam numa subpasta
    (ex.: `Adobe\\...\\Acrobat\\Acrobat.exe`, `.NET` com `bin\\App.runtimeconfig.json`),
    entao um scan SO do top-level erraria o rotulo. Aplica a MESMA precedencia do
    `_quick_kind` (dotnet > java > native) numa unica passada barata e limitada
    (`_PROBE_MAX_*`). `desconhecido` se nada alcançavel. Fail-safe: OSError -> idem.
    `with os.scandir` garante o fechamento do handle mesmo em return/break (Windows).
    """
    tem_java = False
    tem_native = False
    try:
        subdirs = 0
        with os.scandir(root) as it_root:
            for entry in it_root:
                if not entry.is_dir():
                    continue
                subdirs += 1
                if subdirs > _PROBE_MAX_SUBDIRS:
                    break
                try:
                    vistos = 0
                    with os.scandir(entry.path) as it_sub:
                        for f in it_sub:
                            vistos += 1
                            if vistos > _PROBE_MAX_FILES_PER_SUBDIR:
                                break
                            ln = f.name.lower()
                            if ln.endswith(".runtimeconfig.json") or ln.endswith(".deps.json"):
                                return "dotnet"  # maior precedencia detectavel aqui
                            if ln.endswith(".jar"):
                                tem_java = True
                            elif ln.endswith(".exe") or ln.endswith(".dll"):
                                tem_native = True
                except OSError:
                    continue
    except OSError:
        return "desconhecido"
    if tem_java:
        return "java"
    if tem_native:
        return "native"
    return "desconhecido"


def _quick_kind(install_dir: str) -> str:
    """Classificacao RAPIDA (top-level only) — rotulo provavel para a lista.

    Espelha os marcadores do `classifier.py`, mas SEM o glob depth-3: 1 `os.scandir`
    + checagens de `resources/`. A classificacao AUTORITATIVA roda no `scan_local`.
    Precedencia (igual ao classifier): electron > python_frozen > dotnet > java >
    native > source. Pasta ausente/erro -> "desconhecido" (fail-safe).
    """
    try:
        if not install_dir:
            return "desconhecido"
        p = Path(install_dir)
        if not p.is_dir():
            return "desconhecido"

        # ELECTRON: markers canonicos em resources/ (vence em colisao com .dll).
        # Tambem o layout Store/MSIX, onde o app real fica em `app/` (ex.: Claude:
        # `app/resources/app.asar`).
        res = p / "resources"
        if (res / "app.asar").exists() or (res / "electron.asar").exists() \
                or (res / "app" / "package.json").exists() \
                or (p / "app" / "resources" / "app.asar").exists() \
                or (p / "app" / "resources" / "electron.asar").exists():
            return "electron"

        try:
            with os.scandir(p) as it:  # `with` fecha o handle no Windows
                nomes = [e.name.lower() for e in it]
        except OSError:
            return "desconhecido"

        def _suf(suf: str) -> bool:
            return any(n.endswith(suf) for n in nomes)

        # PYTHON_FROZEN: base_library.zip | lib/library.zip (cx_Freeze) | _MEI* |
        # python3*.dll + *.pyd. Espelha os markers do classifier.
        if "base_library.zip" in nomes or (p / "lib" / "library.zip").exists() \
                or any(n.startswith("_mei") for n in nomes) or (
                    any(n.startswith("python3") and n.endswith(".dll") for n in nomes) and _suf(".pyd")
                ):
            return "python_frozen"
        # DOTNET: *.runtimeconfig.json | *.deps.json (top-level).
        if _suf(".runtimeconfig.json") or _suf(".deps.json"):
            return "dotnet"
        # JAVA: *.jar (top-level).
        if _suf(".jar"):
            return "java"
        # NATIVE: .exe/.dll no top-level.
        if _suf(".exe") or _suf(".dll"):
            return "native"
        # Nada no top-level: UMA varredura depth-1 (dotnet > java > native).
        # Programa instalado raramente e "source"; sem binario alcançavel ->
        # "desconhecido" (honesto). A classificacao autoritativa roda no scan_local.
        return _kind_em_subpasta(p)
    except Exception:  # noqa: BLE001 - fail-safe deliberado
        return "desconhecido"


def list_installed_programs() -> list[dict]:
    """Lista os programas instalados (registro + Store/MSIX), deduplicados e
    pre-classificados.

    Cada item: `{name, publisher, version, install_location, kind, source,
    source_hive}` — `source` e `"registry"` (chaves de desinstalacao) ou `"store"`
    (apps MSIX/Get-AppxPackage, que NAO ficam no registro de desinstalacao nem no
    Painel de Controle classico). Fora do Windows -> `[]`. Cada FONTE e cada
    ENTRADA sao isoladas: erro numa fonte/entrada nunca derruba a lista.
    """
    if not is_supported():
        return []

    cruas: list[dict] = []
    try:
        cruas.extend(_read_registry_entries())
    except Exception as exc:  # noqa: BLE001 - leitura do registro jamais derruba
        logger.debug("list_installed_programs: leitura do registro falhou: %s", exc)
    try:
        cruas.extend(_read_appx_packages())
    except Exception as exc:  # noqa: BLE001 - Get-AppxPackage jamais derruba
        logger.debug("list_installed_programs: leitura de AppX falhou: %s", exc)

    vistos: set[tuple[str, str]] = set()
    programas: list[dict] = []
    for raw in cruas:
        try:
            if _should_skip(raw):
                continue
            nome = _texto_registro(raw.get("DisplayName"))
            versao = _texto_registro(raw.get("DisplayVersion"))
            chave = (nome.lower(), versao)
            if chave in vistos:
                continue
            vistos.add(chave)

            install = _derive_install_location(raw)
            hive = raw.get("source_hive") or ""
            programas.append({
                "name": nome,
                "publisher": _texto_registro(raw.get("Publisher")),
                "version": versao,
                "install_location": install,
                "kind": _quick_kind(install) if install else "desconhecido",
                "source": "store" if hive == "AppX" else "registry",
                "source_hive": hive,
            })
        except Exception:  # noqa: BLE001 - fail-safe por entrada
            continue

    programas.sort(key=lambda p: p["name"].lower())
    return programas
