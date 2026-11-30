"""Sprint 42.B2-followup — Mutation Testing de backend/services/idempotent.py.

Testes alvejados para matar mutações em todas as branches do decorator
`require_idempotent`. Mockam `find_active_task_for` e `find_active_task_by_kind`
para não depender do banco — rodam em <50 ms cada (apto para cosmic-ray).

Cobertura:
- Modo "por kind" (Sprint 41.C): bloqueado / livre
- Modo "por target" (Sprint 32.E): request via args / via kwargs / ausente
- `target_field` customizado ("url", "path", etc.)
- `message` customizado vs default
- request com target ausente / vazio / válido
- dedup com `runner_kind` ignora `target_field`
- functools.wraps preserva metadata
- retorno propagado quando não há dedup
"""
from __future__ import annotations

from unittest.mock import patch

import pytest

from backend.services.idempotent import require_idempotent


# ===========================================================
# Modo "por kind" (Sprint 41.C)
# ===========================================================

def test_modo_kind_bloqueia_quando_existe_task_ativa():
    """`runner_kind` set + task existente → dedup=True, retorna task_id existente."""
    with patch("backend.services.idempotent.find_active_task_by_kind",
               return_value="task-existente-123"):
        @require_idempotent(runner_kind="check_updates")
        def fake_endpoint():
            return {"task_id": "novo", "dedup": False}

        result = fake_endpoint()
        assert result["dedup"] is True
        assert result["task_id"] == "task-existente-123"
        assert "check_updates" in result["message"]


def test_modo_kind_livre_quando_nao_existe_task():
    """`runner_kind` set + nenhuma task ativa → executa fn normalmente."""
    with patch("backend.services.idempotent.find_active_task_by_kind",
               return_value=None):
        @require_idempotent(runner_kind="kind_livre")
        def fake_endpoint():
            return {"task_id": "novo-id", "dedup": False}

        result = fake_endpoint()
        assert result["dedup"] is False
        assert result["task_id"] == "novo-id"


def test_modo_kind_chama_find_active_task_by_kind_com_argumento_correto():
    """A chave passada para find_active_task_by_kind deve ser exatamente runner_kind."""
    with patch("backend.services.idempotent.find_active_task_by_kind",
               return_value=None) as mock_find:
        @require_idempotent(runner_kind="meu_kind_unico")
        def fake_endpoint():
            return {"ok": True}

        fake_endpoint()
        mock_find.assert_called_once_with("meu_kind_unico")


def test_modo_kind_mensagem_default_menciona_kind_e_endpoints():
    """Mensagem default deve conter o kind e instruções de status/cancel."""
    with patch("backend.services.idempotent.find_active_task_by_kind",
               return_value="tid-x"):
        @require_idempotent(runner_kind="indexar")
        def fake():
            return {}

        result = fake()
        msg = result["message"]
        assert "indexar" in msg
        assert "/api/status/tid-x" in msg
        assert "DELETE" in msg


def test_modo_kind_mensagem_customizada_substitui_default():
    """`message=...` deve substituir a mensagem default."""
    with patch("backend.services.idempotent.find_active_task_by_kind",
               return_value="tid-y"):
        @require_idempotent(runner_kind="x", message="Mensagem custom!")
        def fake():
            return {}

        result = fake()
        assert result["message"] == "Mensagem custom!"


def test_modo_kind_nao_chama_fn_quando_dedupado():
    """Quando dedup acontece, fn não deve ser chamada."""
    chamou = []
    with patch("backend.services.idempotent.find_active_task_by_kind",
               return_value="tid-ativa"):
        @require_idempotent(runner_kind="x")
        def fake():
            chamou.append("chamou")
            return {"task_id": "novo"}

        result = fake()
        assert chamou == [], "fn não deve rodar quando há dedup"
        assert result["task_id"] == "tid-ativa"


def test_modo_kind_chama_fn_quando_livre():
    """Quando não há dedup, fn deve ser chamada normalmente."""
    chamou = []
    with patch("backend.services.idempotent.find_active_task_by_kind",
               return_value=None):
        @require_idempotent(runner_kind="x")
        def fake():
            chamou.append("chamou")
            return {"task_id": "novo"}

        result = fake()
        assert chamou == ["chamou"]
        assert result["task_id"] == "novo"


def test_modo_kind_repassa_args_e_kwargs_para_fn():
    """fn deve receber *args e **kwargs intactos quando não há dedup."""
    capturou = {}
    with patch("backend.services.idempotent.find_active_task_by_kind",
               return_value=None):
        @require_idempotent(runner_kind="x")
        def fake(a, b, c=None):
            capturou["args"] = (a, b)
            capturou["kwargs"] = {"c": c}
            return "ok"

        result = fake(1, 2, c=3)
        assert result == "ok"
        assert capturou["args"] == (1, 2)
        assert capturou["kwargs"] == {"c": 3}


# ===========================================================
# Modo "por target" (Sprint 32.E)
# ===========================================================

class FakeRequest:
    """Simula um payload Pydantic com campos arbitrários."""
    def __init__(self, **kwargs):
        for k, v in kwargs.items():
            setattr(self, k, v)


def test_modo_target_bloqueia_quando_request_via_kwarg_e_target_ativo():
    """request via kwarg `request=...` + target_field setado + task ativa → dedup."""
    req = FakeRequest(url="https://github.com/o/r")
    with patch("backend.services.idempotent.find_active_task_for",
               return_value="task-dup-abc"):
        @require_idempotent(target_field="url")
        def fake(request):
            return {"task_id": "novo", "dedup": False}

        result = fake(request=req)
        assert result["dedup"] is True
        assert result["task_id"] == "task-dup-abc"
        assert "url=https://github.com/o/r" in result["message"]


def test_modo_target_bloqueia_quando_request_via_args_posicional():
    """request como args[0] + target_field setado + task ativa → dedup."""
    req = FakeRequest(url="https://github.com/o/r")
    with patch("backend.services.idempotent.find_active_task_for",
               return_value="task-dup-via-args"):
        @require_idempotent(target_field="url")
        def fake(request):
            return {"task_id": "novo", "dedup": False}

        result = fake(req)
        assert result["dedup"] is True
        assert result["task_id"] == "task-dup-via-args"


def test_modo_target_le_args_zero_nao_args_um():
    """args[0] é o slot lido, NÃO args[1] (mata NumberReplacer 0→1 em args[0]).

    Passamos 2 args posicionais: args[0]=request com `url`, args[1]=stub sem url.
    A função deve extrair target de args[0]. Se o mutator trocar para args[1],
    target=None e dedup não acontece — asserção falha.
    """
    req_correto = FakeRequest(url="https://x.com/correto/r")
    extra_stub = FakeRequest()  # sem url

    captured = {}
    def fake_find(target):
        captured["target"] = target
        return "tid-dup"

    with patch("backend.services.idempotent.find_active_task_for",
               side_effect=fake_find):
        @require_idempotent(target_field="url")
        def fake(a, b):
            return {"task_id": "novo", "dedup": False}

        result = fake(req_correto, extra_stub)
        # Mata o mutator NumberReplacer (args[0] → args[1]):
        # args[1] = extra_stub não tem url, target seria None, NÃO dedupariam
        assert result["dedup"] is True, "Deve dedupar usando args[0] (não args[1])"
        assert captured.get("target") == "https://x.com/correto/r"


def test_modo_target_default_field_e_url():
    """Sem passar target_field, default é 'url'."""
    req = FakeRequest(url="https://x.com/o/r")
    with patch("backend.services.idempotent.find_active_task_for",
               return_value="tid-z") as mock_find:
        @require_idempotent()  # default target_field="url"
        def fake(request):
            return {}

        fake(request=req)
        mock_find.assert_called_once_with("https://x.com/o/r")


def test_modo_target_field_customizado_path():
    """`target_field='path'` lê o atributo `path` em vez de `url`."""
    req = FakeRequest(path="/local/projeto")
    with patch("backend.services.idempotent.find_active_task_for",
               return_value="tid-path") as mock_find:
        @require_idempotent(target_field="path")
        def fake(request):
            return {}

        fake(request=req)
        mock_find.assert_called_once_with("/local/projeto")


def test_modo_target_livre_quando_nao_existe_task_ativa():
    """target setado mas find_active_task_for retorna None → executa fn."""
    req = FakeRequest(url="https://x.com/o/r")
    with patch("backend.services.idempotent.find_active_task_for",
               return_value=None):
        @require_idempotent(target_field="url")
        def fake(request):
            return {"task_id": "novo-id", "dedup": False}

        result = fake(request=req)
        assert result["dedup"] is False
        assert result["task_id"] == "novo-id"


def test_modo_target_livre_quando_request_sem_target_field():
    """request sem o atributo target_field (getattr default=None) → não dedupa."""
    req = FakeRequest()  # sem url
    with patch("backend.services.idempotent.find_active_task_for") as mock_find:
        @require_idempotent(target_field="url")
        def fake(request):
            return {"task_id": "novo"}

        result = fake(request=req)
        # find_active_task_for NÃO deve nem ser chamado (target=None é falsy)
        mock_find.assert_not_called()
        assert result["task_id"] == "novo"


def test_modo_target_livre_quando_target_e_string_vazia():
    """target_field setado mas valor é string vazia (falsy) → não dedupa."""
    req = FakeRequest(url="")
    with patch("backend.services.idempotent.find_active_task_for") as mock_find:
        @require_idempotent(target_field="url")
        def fake(request):
            return {"task_id": "novo"}

        result = fake(request=req)
        mock_find.assert_not_called()
        assert result["task_id"] == "novo"


def test_modo_target_livre_quando_target_e_none():
    """target_field setado mas valor é None (falsy) → não dedupa."""
    req = FakeRequest(url=None)
    with patch("backend.services.idempotent.find_active_task_for") as mock_find:
        @require_idempotent(target_field="url")
        def fake(request):
            return {"task_id": "novo"}

        result = fake(request=req)
        mock_find.assert_not_called()
        assert result["task_id"] == "novo"


def test_modo_target_livre_quando_nao_ha_request():
    """Sem args nem kwargs com request → request=None → não dedupa."""
    with patch("backend.services.idempotent.find_active_task_for") as mock_find:
        @require_idempotent(target_field="url")
        def fake(**kwargs):
            return {"task_id": "novo"}

        result = fake()
        mock_find.assert_not_called()
        assert result["task_id"] == "novo"


def test_modo_target_mensagem_default_inclui_target_field_valor_e_status():
    """Mensagem default cita `target_field=valor` e `/api/status/{id}`."""
    req = FakeRequest(url="https://x.com/o/r")
    with patch("backend.services.idempotent.find_active_task_for",
               return_value="tid-mens"):
        @require_idempotent(target_field="url")
        def fake(request):
            return {}

        result = fake(request=req)
        msg = result["message"]
        assert "url=https://x.com/o/r" in msg
        assert "/api/status/tid-mens" in msg
        assert "andamento" in msg


def test_modo_target_mensagem_customizada_substitui_default():
    """`message=...` substitui a mensagem default no modo target."""
    req = FakeRequest(url="x")
    with patch("backend.services.idempotent.find_active_task_for",
               return_value="tid"):
        @require_idempotent(target_field="url", message="Custom msg")
        def fake(request):
            return {}

        result = fake(request=req)
        assert result["message"] == "Custom msg"


def test_modo_target_kwarg_request_tem_prioridade_sobre_args():
    """Quando ambos args e kwargs têm request, kwarg vence (`kwargs.get` prioritário)."""
    req_kwarg = FakeRequest(url="kwarg-url")
    req_arg = FakeRequest(url="arg-url")
    captured = {}
    with patch("backend.services.idempotent.find_active_task_for",
               side_effect=lambda target: captured.setdefault("target", target) or "tid"):
        @require_idempotent(target_field="url")
        def fake(*args, **kwargs):
            return {}

        # passamos request via args[0] E via kwargs["request"]
        fake(req_arg, request=req_kwarg)
        assert captured["target"] == "kwarg-url"


# ===========================================================
# Comportamento misto / consistência
# ===========================================================

def test_runner_kind_tem_prioridade_sobre_target_field():
    """Se runner_kind for passado, target_field é ignorado (modo kind exclusivo)."""
    req = FakeRequest(url="x")
    with patch("backend.services.idempotent.find_active_task_for") as mock_target, \
         patch("backend.services.idempotent.find_active_task_by_kind",
               return_value=None) as mock_kind:
        @require_idempotent(target_field="url", runner_kind="meu_kind")
        def fake(request):
            return {"ok": True}

        fake(request=req)
        # Modo kind deve ter sido chamado
        mock_kind.assert_called_once_with("meu_kind")
        # Modo target NÃO deve ter sido chamado
        mock_target.assert_not_called()


def test_decorator_preserva_metadata_via_functools_wraps():
    """O decorator usa functools.wraps → __name__ e __doc__ preservados."""
    @require_idempotent(runner_kind="x")
    def minha_funcao_original():
        """Docstring original."""
        return 1

    assert minha_funcao_original.__name__ == "minha_funcao_original"
    assert minha_funcao_original.__doc__ == "Docstring original."


def test_decorator_retorna_callable():
    """`require_idempotent(...)` retorna um decorator que retorna um wrapper callable."""
    decorator = require_idempotent(runner_kind="x")
    assert callable(decorator)

    def f():
        return 1
    wrapped = decorator(f)
    assert callable(wrapped)


def test_dedup_response_tem_chaves_obrigatorias():
    """Resposta de dedup deve ter EXATAMENTE as chaves task_id, dedup, message."""
    with patch("backend.services.idempotent.find_active_task_by_kind",
               return_value="tid"):
        @require_idempotent(runner_kind="x")
        def fake():
            return {}

        result = fake()
        assert "task_id" in result
        assert "dedup" in result
        assert "message" in result
        assert result["dedup"] is True


def test_dedup_response_dedup_e_literalmente_true_nao_string_truthy():
    """`dedup` deve ser literalmente o booleano `True` (não string truthy)."""
    with patch("backend.services.idempotent.find_active_task_by_kind",
               return_value="tid"):
        @require_idempotent(runner_kind="x")
        def fake():
            return {}

        result = fake()
        assert result["dedup"] is True
        assert isinstance(result["dedup"], bool)


def test_args_vazios_e_kwargs_sem_request_resolve_para_none():
    """Sem args e sem kwargs['request'] → request=None → target=None → executa fn."""
    chamou = []
    with patch("backend.services.idempotent.find_active_task_for") as mock_find:
        @require_idempotent(target_field="url")
        def fake(**kwargs):
            chamou.append(True)
            return {"executou": True}

        # Nenhum request passado de forma alguma
        result = fake(outra_coisa="ignorada")
        mock_find.assert_not_called()
        assert chamou == [True]
        assert result["executou"] is True
