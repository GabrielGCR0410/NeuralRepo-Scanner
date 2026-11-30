"""Etapa 3 (brokers_arquivos) — vcs-sources#2: saída de git/hg/svn decodificada pelo codepage ANSI.

Bug: `vcs.base.run_cmd` chamava `subprocess.run(text=True)` sem `encoding`,
então a saída era decodificada com a codificação do LOCALE (cp1252 no Windows
do usuário, onde o servidor sobe por `iniciar_servidor.bat` SEM o modo UTF-8).
O `git` escreve UTF-8: um byte 0x81/0x8D/0x8F/0x90/0x9D (de 'Á', 'Í', '🐛',
'📝'...) estourava `UnicodeDecodeError` na thread leitora do subprocess e o
stdout voltava VAZIO com returncode 0 — `GitProvider.log` devolvia `[]` em
silêncio; sem esses bytes, voltava mojibake ('correÃ§Ã£o').

Os testes rodam o código num interpretador FILHO com o modo UTF-8 desligado
(e, fora do Windows, locale C sem coerção), reproduzindo o ambiente do
launcher independentemente de como o pytest foi iniciado.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

_V1 = Path(__file__).resolve().parents[1]

_MENSAGENS = ["📝 docs", "🐛 fix crash", "feat: correção de validação", "fix: ÁREA ajuste"]


def _rodar_no_filho(script: str) -> dict:
    env = dict(os.environ)
    env["PYTHONUTF8"] = "0"
    env.pop("PYTHONIOENCODING", None)
    if sys.platform != "win32":
        env.update({"LC_ALL": "C", "LANG": "C", "PYTHONCOERCECLOCALE": "0"})
    # Literais embutidos no `-c` usam ascii(), não repr(): fora do Windows, no locale
    # C sem coerção, o argv do filho só carrega ASCII (o resto vira surrogate e o
    # Python nem compila o `-c`). repr() mantém 'ç'/'📝' crus; ascii() os escapa.
    prologo = (
        "import json, sys\n"
        f"sys.path.insert(0, {ascii(str(_V1))})\n"
    )
    r = subprocess.run(
        [sys.executable, "-c", prologo + script],
        capture_output=True, env=env, cwd=str(_V1), timeout=120,
    )
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")
    # Última linha do stdout = JSON só com ASCII (ensure_ascii).
    return json.loads(r.stdout.decode("ascii").strip().splitlines()[-1])


def test_run_cmd_decodifica_saida_utf8_fora_do_modo_utf8():
    esperado = "\n".join(_MENSAGENS) + "\n"
    script = (
        "from backend.vcs.base import run_cmd\n"
        f"dados = {ascii(esperado)}.encode('utf-8')\n"
        "res = run_cmd([sys.executable, '-c', "
        "'import sys; sys.stdout.buffer.write(' + repr(dados) + ')'])\n"
        "print(json.dumps({'rc': res.returncode, 'out': res.stdout}))\n"
    )

    res = _rodar_no_filho(script)

    assert res == {"rc": 0, "out": esperado}


@pytest.mark.skipif(sys.platform != "win32", reason="saída no codepage ANSI só existe no Windows")
def test_run_cmd_ainda_decodifica_saida_no_codepage_do_windows():
    """hg/svn no Windows escrevem no codepage ANSI: continuam legíveis."""
    script = (
        "import locale\n"
        "from backend.vcs.base import run_cmd\n"
        "cp = locale.getencoding()\n"
        "dados = 'r7: correção de validação\\n'.encode(cp)\n"
        "res = run_cmd([sys.executable, '-c', "
        "'import sys; sys.stdout.buffer.write(' + repr(dados) + ')'])\n"
        "print(json.dumps({'cp': cp, 'out': res.stdout}))\n"
    )

    res = _rodar_no_filho(script)

    assert res["out"] == "r7: correção de validação\n", res


@pytest.mark.skipif(shutil.which("git") is None, reason="git ausente")
def test_git_log_com_gitmoji_e_acentos_vem_completo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        subprocess.run(["git", "-c", "user.name=Teste", "-c", "user.email=t@t.invalid",
                        "-c", "commit.gpgsign=false", *args],
                       cwd=repo, check=True, capture_output=True, timeout=60)

    git("init", "-q")
    for i, msg in enumerate(_MENSAGENS):
        (repo / f"f{i}.txt").write_text(str(i), encoding="utf-8")
        (tmp_path / "msg.txt").write_bytes(msg.encode("utf-8"))
        git("add", ".")
        git("commit", "-q", "-F", str(tmp_path / "msg.txt"))

    script = (
        "from backend.vcs.git import GitProvider\n"
        f"linhas = GitProvider().log({ascii(str(repo))}, max_entries=80)\n"
        "print(json.dumps([l.split(' ', 1)[1] for l in linhas]))\n"
    )

    assert _rodar_no_filho(script) == list(reversed(_MENSAGENS))


def test_run_cmd_mantem_contrato_com_mock_de_texto(monkeypatch):
    """Quem mocka `subprocess.run` devolvendo str (tests/test_vcs.py) segue igual."""
    import backend.vcs.base as base

    monkeypatch.setattr(base.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(
        args=a[0], returncode=0, stdout="git version 2.40.0\n", stderr=""))

    res = base.run_cmd(["git", "--version"])

    assert (res.returncode, res.stdout, res.stderr) == (0, "git version 2.40.0\n", "")


def test_run_cmd_timeout_e_binario_ausente_continuam_iguais(monkeypatch):
    import backend.vcs.base as base

    def _timeout(*a, **k):
        raise subprocess.TimeoutExpired(cmd=a[0], timeout=1, output="parcial ção".encode("utf-8"))

    monkeypatch.setattr(base.subprocess, "run", _timeout)
    res = base.run_cmd(["git", "log"], timeout=1)
    assert (res.returncode, res.stdout) == (124, "parcial ção")
    assert "Timeout" in res.stderr

    def _ausente(*a, **k):
        raise FileNotFoundError("hg")

    monkeypatch.setattr(base.subprocess, "run", _ausente)
    res = base.run_cmd(["hg", "--version"])
    assert (res.returncode, res.stdout) == (127, "")
