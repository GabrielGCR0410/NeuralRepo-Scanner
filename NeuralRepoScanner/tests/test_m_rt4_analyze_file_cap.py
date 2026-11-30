"""M-RT-4 — /api/analyze_file não bufferiza o upload inteiro em RAM.

Origem: auditoria de segurança. O handler `analyze_file` (backend/routers/analyze.py)
acumulava `chunks: list[bytes]` e fazia `b"".join(chunks)` antes de `extract_text`,
com teto efetivo de 600 MB (MAX_UPLOAD_BYTES). Um upload grande era materializado
quase inteiro em RAM antes de qualquer validação.

Correção: constante de módulo `_MAX_ANALYZE_FILE_BYTES` (default 25 MiB, via env
MAX_ANALYZE_FILE_BYTES). O loop de leitura aborta cedo com HTTPException 413 assim
que o total ultrapassa o teto, ANTES de guardar o chunk excedente — então a RAM
fica limitada a ~teto + 1 chunk, nunca ao tamanho total do arquivo.

Os testes cobrem:
  1. Integração via TestClient — upload acima do teto → 413; abaixo do teto → não-413.
  2. Unidade — chamada direta ao handler com um stream instrumentado, provando que
     a leitura PARA cedo (não drena o arquivo inteiro) quando o teto é excedido.

O endpoint tem `require_admin` (loopback-only). O TestClient do Starlette usa
host sintético "testclient", que está na allowlist de loopback — então a auth passa
por padrão (sem token), sem precisar de override.
"""
from __future__ import annotations

import io
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from backend.routers import analyze as analyze_router


# ===========================================================================
# Integração via TestClient
# ===========================================================================
@pytest.fixture
def client():
    from backend.app import app
    return TestClient(app)


@pytest.fixture(autouse=True)
def _no_op_runner():
    """Neutraliza o runner em background (sem rede/DB reais no teste).

    O handler faz `from backend.app import analyze_file_runner` (late import),
    então o patch precisa ser no símbolo do módulo `backend.app`.
    """
    with patch("backend.app.analyze_file_runner", lambda *a, **k: None):
        yield


def test_acima_do_teto_retorna_413(client, monkeypatch):
    """Upload acima de `_MAX_ANALYZE_FILE_BYTES` é rejeitado com 413."""
    # Teto pequeno e determinístico para não precisar de payload de 25 MB.
    monkeypatch.setattr(analyze_router, "_MAX_ANALYZE_FILE_BYTES", 2048)

    # 8 KB de conteúdo — bem acima do teto de 2 KB.
    payload = b"https://github.com/owner/repo\n" + (b"A" * 8192)
    r = client.post(
        "/api/analyze_file",
        files={"file": ("grande.txt", payload, "text/plain")},
    )
    assert r.status_code == 413
    assert r.json()["detail"] == "Arquivo excede o limite para análise."


def test_abaixo_do_teto_nao_retorna_413(client, monkeypatch):
    """Upload abaixo do teto passa pela validação de tamanho (não-413).

    Conteúdo contém uma URL de repositório válida, então o handler chega ao
    contrato de resposta (200 com task_id) em vez de 404/413.
    """
    monkeypatch.setattr(analyze_router, "_MAX_ANALYZE_FILE_BYTES", 25 * 1024 * 1024)

    payload = b"Veja este repositorio: https://github.com/owner/repo para detalhes."
    r = client.post(
        "/api/analyze_file",
        files={"file": ("pequeno.txt", payload, "text/plain")},
    )
    assert r.status_code != 413
    assert r.status_code == 200
    body = r.json()
    assert "task_id" in body
    assert "https://github.com/owner/repo" in body["urls"]


# ===========================================================================
# Unidade — prova de early-abort (não materializa o arquivo inteiro)
# ===========================================================================
class _CountingStream(io.RawIOBase):
    """Stream que conta bytes lidos e ESTOURA se for lido além do esperado.

    Simula um upload enorme sem alocá-lo de fato: gera bytes sob demanda. Se o
    handler tentar drenar mais do que o limite tolerado (teto + folga de 1 chunk),
    levantamos AssertionError — provando que o early-abort impede a bufferização
    do arquivo inteiro.
    """

    def __init__(self, total_size: int, max_allowed_reads: int):
        self._total = total_size
        self._pos = 0
        self.bytes_read = 0
        self._max_allowed = max_allowed_reads

    def readable(self) -> bool:
        return True

    def readinto(self, b) -> int:
        if self._pos >= self._total:
            return 0
        n = min(len(b), self._total - self._pos)
        b[:n] = b"X" * n
        self._pos += n
        self.bytes_read += n
        # Guarda anti-DoS do próprio teste: se o handler NÃO abortasse cedo, ele
        # leria o arquivo inteiro (self._total). Falhamos antes disso.
        assert self.bytes_read <= self._max_allowed, (
            f"handler leu {self.bytes_read} bytes — não abortou cedo "
            f"(máximo tolerado {self._max_allowed})"
        )
        return n

    def read(self, size=-1):
        if size is None or size < 0:
            # Leitura total — exatamente o que NÃO queremos que o handler faça.
            assert False, "handler tentou read() sem tamanho (drenaria tudo)"
        buf = bytearray(size)
        n = self.readinto(buf)
        return bytes(buf[:n])


def test_early_abort_nao_le_arquivo_inteiro(monkeypatch):
    """Chama o handler direto e prova que a leitura PARA logo após o teto.

    Com teto de 3 MB e chunk de 1 MB, o handler deve ler ~4 leituras (4 MB) e
    abortar — nunca os 100 MB "enviados". O `_CountingStream` estoura se for
    lido além de teto + 1 chunk de folga.
    """
    from fastapi import UploadFile

    teto = 3 * 1024 * 1024          # 3 MB
    chunk = 1024 * 1024            # alinhado ao _CHUNK interno do handler
    total = 100 * 1024 * 1024     # 100 MB "no fio" (gerados sob demanda)
    # Tolerância: o handler lê chunks de 1 MB; aborta no primeiro total > teto.
    # Logo lê no máximo teto + 1 chunk antes de levantar 413.
    max_allowed = teto + chunk

    monkeypatch.setattr(analyze_router, "_MAX_ANALYZE_FILE_BYTES", teto)

    stream = _CountingStream(total, max_allowed)
    upload = UploadFile(filename="enorme.txt", file=stream)

    with patch("backend.app.analyze_file_runner", lambda *a, **k: None):
        with pytest.raises(HTTPException) as ei:
            analyze_router.analyze_file(
                background_tasks=_FakeBackgroundTasks(),
                file=upload,
                _admin=None,
            )

    assert ei.value.status_code == 413
    assert ei.value.detail == "Arquivo excede o limite para análise."
    # Confirma o bound de memória: leu só ~teto+1chunk, não os 100 MB.
    assert stream.bytes_read <= max_allowed
    assert stream.bytes_read < total


class _FakeBackgroundTasks:
    """BackgroundTasks de mentira — o early-abort acontece antes de usá-lo."""

    def add_task(self, *args, **kwargs):  # pragma: no cover - não é alcançado
        raise AssertionError("add_task não deveria ser chamado no caminho 413")


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
