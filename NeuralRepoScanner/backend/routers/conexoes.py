"""Rotas da aba Conexões: hosts Ollama remotos, chaves do OpenRouter, host local.

Todas exigem `require_admin` (só acesso local, mesma origem e, se houver,
X-Admin-Token): elas decidem para onde vai o código analisado, então um POST
forjado por outra página não pode trocar o host ou ligar a nuvem.

A chave do OpenRouter entra por POST/PUT e nunca sai: as respostas levam só a
máscara (sk-or-…abcd). Os erros de validação devolvem 400 com uma mensagem que
não repete o valor digitado. Com o arquivo ilegível, as alterações respondem
409 sem gravar nada.

PUT /api/conexoes/tailscale é a janela "Host remoto pela Tailscale": grava de
uma vez o ID deste dispositivo, a lista dos dispositivos remotos e qual deles
fica em uso (ou nenhum, e a análise roda só no host local). Cada ID é um IP da
Tailscale ou o nome completo terminado em .ts.net. Com `carregados` (os ids
que a janela mostrou ao abrir), um dispositivo salvo depois, em outra aba, não
é apagado.

PUT /api/conexoes/host-local só aceita este computador (IP de loopback,
localhost ou host.docker.internal). O OLLAMA_LOCAL_URL do .env segue a mesma
regra: se for de outra máquina, é ignorado, e o estado traz o aviso em
host_local.aviso.
"""
from __future__ import annotations

import logging
import re
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator

from backend import configuracao_local as cl
from backend.services import conexoes
from backend.services.auth import require_admin

logger = logging.getLogger(__name__)
router = APIRouter(tags=["conexoes"])

_ID_VALIDO = re.compile(r"^(?:[hk]_[0-9a-f]{8}|env|nenhum)$")
_ID_DE_HOST = re.compile(r"h_[0-9a-f]{8}")  # só item salvo: "env" e "nenhum" não entram na lista


class NovoHost(BaseModel):
    url: str = Field(..., max_length=300)
    nome: str | None = Field(None, max_length=200)
    usar: bool = True


class EdicaoHost(BaseModel):
    url: str | None = Field(None, max_length=300)
    nome: str | None = Field(None, max_length=200)


class NovaChave(BaseModel):
    api_key: str = Field(..., max_length=400)
    nome: str | None = Field(None, max_length=200)
    usar: bool = True


class EdicaoChave(BaseModel):
    api_key: str | None = Field(None, max_length=400)
    nome: str | None = Field(None, max_length=200)


class HostLocal(BaseModel):
    url: str | None = Field(None, max_length=300)
    nome: str | None = Field(None, max_length=200)
    restaurar: bool = False


class Nuvem(BaseModel):
    permitida: bool | None = None


class Teste(BaseModel):
    url: str = Field(..., max_length=300)


def _sem_booleano(valor):
    # O pydantic aceitaria true como 1: porta 1 ou o dispositivo da posição 1.
    if isinstance(valor, bool):
        raise ValueError("use um número")
    return valor


class DispositivoTailscale(BaseModel):
    id: str | None = Field(None, max_length=20)
    nome: str | None = Field(None, max_length=200)
    endereco: str = Field(..., max_length=300)
    porta: int | None = Field(None, ge=1, le=65535)

    _porta_numerica = field_validator("porta", mode="before")(_sem_booleano)


class Tailscale(BaseModel):
    este_dispositivo: str = Field(..., max_length=300)
    # Obrigatória: o que não vier (dos carregados, ou de todos) é apagado.
    dispositivos: list[DispositivoTailscale] = Field(..., max_length=cl.MAX_ITENS)
    ativo: int | None = Field(None, ge=0)
    # Ids que a janela mostrou ao abrir. Sem eles, a lista vale como completa.
    carregados: list[Annotated[str, Field(max_length=20)]] | None = Field(None, max_length=cl.MAX_ITENS)

    _ativo_numerico = field_validator("ativo", mode="before")(_sem_booleano)


def _id(item_id: str) -> str:
    if not _ID_VALIDO.match(item_id or ""):
        raise HTTPException(status_code=404, detail="Item não encontrado.")
    return item_id


def _executar(func, *args, **kwargs) -> dict:
    try:
        return func(*args, **kwargs)
    except cl.ValorInvalido as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    except conexoes.NaoEncontrado:
        raise HTTPException(status_code=404, detail="Item não encontrado.") from None
    except cl.ArquivoIlegivel as e:
        # Gravar por cima apagaria os hosts e chaves que estão no arquivo.
        raise HTTPException(status_code=409, detail=str(e)) from None


def _so_da_lista(item_id: str) -> str:
    if item_id in (conexoes.ID_DO_ENV, cl.NENHUM):
        raise HTTPException(status_code=400,
                            detail="O item do .env só pode ser alterado no próprio arquivo .env.")
    return item_id


@router.get("/api/conexoes")
def listar(_admin: None = Depends(require_admin)) -> dict:
    return conexoes.estado()


@router.post("/api/conexoes/hosts")
def adicionar_host(corpo: NovoHost, _admin: None = Depends(require_admin)) -> dict:
    return _executar(conexoes.adicionar_host, corpo.url, corpo.nome, corpo.usar)


@router.put("/api/conexoes/hosts/{item_id}")
def editar_host(item_id: str, corpo: EdicaoHost, _admin: None = Depends(require_admin)) -> dict:
    return _executar(conexoes.editar_host, _so_da_lista(_id(item_id)), corpo.url, corpo.nome)


@router.delete("/api/conexoes/hosts/{item_id}")
def apagar_host(item_id: str, _admin: None = Depends(require_admin)) -> dict:
    return _executar(conexoes.apagar_host, _so_da_lista(_id(item_id)))


@router.post("/api/conexoes/hosts/{item_id}/usar")
def usar_host(item_id: str, _admin: None = Depends(require_admin)) -> dict:
    return _executar(conexoes.usar_host, _id(item_id))


@router.post("/api/conexoes/chaves")
def adicionar_chave(corpo: NovaChave, _admin: None = Depends(require_admin)) -> dict:
    return _executar(conexoes.adicionar_chave, corpo.api_key, corpo.nome, corpo.usar)


@router.put("/api/conexoes/chaves/{item_id}")
def editar_chave(item_id: str, corpo: EdicaoChave, _admin: None = Depends(require_admin)) -> dict:
    return _executar(conexoes.editar_chave, _so_da_lista(_id(item_id)), corpo.api_key, corpo.nome)


@router.delete("/api/conexoes/chaves/{item_id}")
def apagar_chave(item_id: str, _admin: None = Depends(require_admin)) -> dict:
    return _executar(conexoes.apagar_chave, _so_da_lista(_id(item_id)))


@router.post("/api/conexoes/chaves/{item_id}/usar")
def usar_chave(item_id: str, _admin: None = Depends(require_admin)) -> dict:
    return _executar(conexoes.usar_chave, _id(item_id))


@router.put("/api/conexoes/host-local")
def host_local(corpo: HostLocal, _admin: None = Depends(require_admin)) -> dict:
    return _executar(conexoes.definir_host_local, corpo.url, corpo.nome, corpo.restaurar)


@router.put("/api/conexoes/nuvem")
def nuvem(corpo: Nuvem, _admin: None = Depends(require_admin)) -> dict:
    return _executar(conexoes.definir_nuvem, corpo.permitida)


@router.put("/api/conexoes/tailscale")
def salvar_tailscale(corpo: Tailscale, _admin: None = Depends(require_admin)) -> dict:
    for dispositivo in corpo.dispositivos:
        if dispositivo.id is not None and not _ID_DE_HOST.fullmatch(dispositivo.id):
            raise HTTPException(status_code=404, detail="Item não encontrado.")
    return _executar(conexoes.salvar_tailscale, corpo.este_dispositivo,
                     [d.model_dump() for d in corpo.dispositivos], corpo.ativo, corpo.carregados)


@router.post("/api/conexoes/testar")
def testar(corpo: Teste, _admin: None = Depends(require_admin)) -> dict:
    return _executar(conexoes.testar_host, corpo.url)
