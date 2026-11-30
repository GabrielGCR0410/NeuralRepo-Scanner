"""Etapa 4 (validator_sistema) — regressão do script de diagnóstico
`backend/debug_traceback.py`.

- services-misc#27: `debug_push` embrulhava `generate_proactive_suggestions` num
  try/except para imprimir o traceback — mas o motor trata TODAS as exceções sozinho
  (grava só `str(e)` em `active_tasks[task_id]['error']`, sem log). O except era código
  morto e o script não imprimia nada (nem o estado final da task): com o LLM ou o banco
  explodindo, `python backend/debug_traceback.py` saía com código 0 e stdout vazio.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import backend.suggestion_engine as se
from backend import debug_traceback as dbg

_V1 = Path(__file__).resolve().parents[1]


class _SessaoQueExplode:
    def query(self, *a, **k):
        raise RuntimeError("DB exploded")

    def close(self):
        pass


def test_erro_engolido_pelo_motor_aparece_com_traceback(monkeypatch, capsys):
    """Gatilho do achado (variante da sonda: db.query levanta)."""
    monkeypatch.setattr(se, "SessionLocal", lambda: _SessaoQueExplode())

    codigo = dbg.debug_push()

    out = capsys.readouterr().out
    assert "error" in out and "DB exploded" in out            # estado final + erro
    assert "Traceback" in out and "RuntimeError" in out       # o traceback que se perdia
    assert "query" in out                                     # aponta onde explodiu
    assert codigo == 1


def test_erro_do_llm_tambem_aparece(monkeypatch, capsys, tmp_path):
    """Variante da sonda com `_call_ollama` levantando (motor chega até o LLM)."""
    class _Repo:
        nome, descricao, descricao_funcional = "lib-x", "desc", "desc funcional"

    class _Sessao:
        def query(self, *a, **k):
            return self

        def filter(self, *a, **k):
            return self

        def order_by(self, *a, **k):
            return self

        def limit(self, *a, **k):
            return self

        def all(self):
            return [_Repo()]

        def close(self):
            pass
    projeto = tmp_path / "Projeto_Alpha"
    projeto.mkdir()
    (projeto / "README.md").write_text("# Alpha\nUm projeto.\n", encoding="utf-8")
    monkeypatch.setattr(se, "SessionLocal", lambda: _Sessao())
    monkeypatch.setattr(se, "PROJECTS_PATH", str(tmp_path))

    def _llm(*a, **k):
        raise RuntimeError("LLM exploded")
    monkeypatch.setattr(se, "_call_ollama", _llm)

    codigo = dbg.debug_push()

    out = capsys.readouterr().out
    assert "LLM exploded" in out and "Traceback" in out
    assert codigo == 1


def test_execucao_sem_erro_imprime_o_estado_final(monkeypatch, capsys):
    """Sem exceção o script também não fica mudo: mostra status/mensagem/resultado."""
    class _SessaoVazia(_SessaoQueExplode):
        def query(self, *a, **k):
            return self

        def filter(self, *a, **k):
            return self

        def order_by(self, *a, **k):
            return self

        def limit(self, *a, **k):
            return self

        def all(self):
            return []
    monkeypatch.setattr(se, "SessionLocal", lambda: _SessaoVazia())

    codigo = dbg.debug_push()

    out = capsys.readouterr().out
    assert "completed" in out and "Nenhum repositório seguro" in out
    assert "Traceback" not in out
    assert codigo == 0


def test_linha_de_comando_literal_nao_fica_muda():
    """`python backend/debug_traceback.py` (o uso documentado), no ambiente hermético
    herdado do pytest (banco temporário, sem .env, LLM numa porta morta)."""
    r = subprocess.run([sys.executable, str(_V1 / "backend" / "debug_traceback.py")],
                       capture_output=True, text=True, timeout=120, cwd=str(_V1),
                       encoding="utf-8", errors="replace")

    assert "Status final" in r.stdout, (r.returncode, r.stdout, r.stderr[-600:])
    assert r.returncode in (0, 1)
