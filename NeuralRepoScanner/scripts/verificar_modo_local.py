# -*- coding: utf-8 -*-
"""Verifica, antes da demonstração, que a inferência roda só nesta máquina.

Uso (na pasta NeuralRepoScanner, com o .env que será usado na demo):

    python scripts/verificar_modo_local.py              # só configuração
    python scripts/verificar_modo_local.py --analisar   # + uma análise real

O que confere:
  1. LLM_LOCAL_ONLY ligado e nenhum provedor de nuvem na allowlist efetiva;
  2. a cadeia de provedores que a aplicação resolveria agora;
  3. se cada host do Ollama configurado é desta máquina, com a mesma regra do
     host local da aba Conexões (loopback, localhost, *.localhost e
     host.docker.internal), inclusive o do desminificador de JS quando ele
     está ligado (ENABLE_JS_DEMINIFY). Um endereço que não pode ser lido com
     segurança (com usuário e senha, ou com barra invertida, por exemplo) conta
     como de outra máquina;
  4. se o index.html e a CSP só usam recursos do próprio servidor.

O host local é sempre esta máquina: a aplicação ignora um OLLAMA_LOCAL_URL do
.env, ou um endereço salvo antes dessa regra, que aponte para outra, e usa o
próximo da ordem, até http://127.0.0.1:11434. Quando isso acontece, o relatório
traz uma linha [AVISO] com a frase que o servidor mostra ao iniciar. Ela não
conta como FALHA, porque a inferência continua aqui.

Com --analisar, roda a análise rápida da aplicação (analyze_repository) sobre
um repositório fictício, com uma trava que BLOQUEIA e REGISTRA qualquer conexão
deste processo para fora da máquina. O relatório final informa o modelo que de
fato respondeu, o tempo e quantas conexões externas foram tentadas (o esperado é
zero). O modelo tem de ser o primeiro de MODELO_ANALISE: quando ele não existe
no host, a aplicação usa outro da mesma família ou o menor instalado, e isso
também é FALHA.

A trava cobre o processo Python da aplicação. A prova completa é a demo com a
rede desligada; este script serve para conferir a configuração antes dela e
para gerar um registro que pode ir para o relatório (--saida arquivo.json).

Código de saída: 0 se tudo confere, 2 se algum item falhou.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import socket
import sys
import time
from pathlib import Path

RAIZ_APP = Path(__file__).resolve().parents[1]
if str(RAIZ_APP) not in sys.path:
    sys.path.insert(0, str(RAIZ_APP))

_LOCAIS = {"localhost", "::1", "", None}


def _e_local(host) -> bool:
    """Loopback, para a trava de rede: é o que ela deixa passar."""
    return host in _LOCAIS or str(host).startswith("127.")


def _url_desta_maquina(url) -> bool:
    """A URL de um Ollama configurado é desta máquina? A mesma regra que a aba
    Conexões usa no host local (configuracao_local.e_este_computador): loopback
    (127.0.0.0/8 e ::1, também como ::ffff:127.x.y.z), localhost, *.localhost e
    host.docker.internal, o nome pelo qual um contêiner chega a esta máquina.

    Quem lê o host da URL é configuracao_local.url_e_deste_computador, do mesmo
    jeito para todos os hosts: um endereço que o cliente HTTP poderia ler de
    outro jeito (com usuário e senha, ou com barra invertida) não passa.

    A trava do --analisar continua só com o loopback: host.docker.internal e
    *.localhost passam pelo DNS do sistema e podem dar um IP que não é de
    loopback, e aí a análise com a trava registra a conexão e falha. Para a
    demonstração, use 127.0.0.1."""
    from backend.configuracao_local import url_e_deste_computador
    return url_e_deste_computador(url)


class TravaDeRede:
    """Bloqueia e registra DNS e conexões para fora da máquina."""

    def __init__(self):
        self.tentativas: list[str] = []

    def __enter__(self):
        self._dns, self._conn = socket.getaddrinfo, socket.socket.connect
        trava = self

        def _getaddrinfo(host, *a, **k):
            if not _e_local(host):
                trava.tentativas.append(f"DNS {host}")
                raise socket.gaierror(f"bloqueado pela verificação de modo local: {host}")
            return trava._dns(host, *a, **k)

        def _connect(sock, endereco):
            host = endereco[0] if isinstance(endereco, tuple) else endereco
            if not _e_local(host):
                trava.tentativas.append(f"conexão {endereco}")
                raise ConnectionRefusedError(f"bloqueado pela verificação de modo local: {endereco}")
            return trava._conn(sock, endereco)

        socket.getaddrinfo, socket.socket.connect = _getaddrinfo, _connect
        return self

    def __exit__(self, *exc):
        socket.getaddrinfo, socket.socket.connect = self._dns, self._conn


def verificar_configuracao() -> list[dict]:
    from backend import config
    from backend.llm_analyzer import _resolve_provider_chain
    from backend.unpackers.js_deminifier import deminify_enabled

    itens = []

    def item(nome, ok, detalhe):
        itens.append({"item": nome, "ok": bool(ok), "detalhe": detalhe})

    nuvem = sorted(config.QUARANTINE_ALLOWED_PROVIDERS - config.LOCAL_PROVIDERS)
    item("LLM_LOCAL_ONLY ligado", config.LLM_LOCAL_ONLY,
         f"LLM_LOCAL_ONLY={str(config.LLM_LOCAL_ONLY).lower()}")
    item("Nenhum provedor de nuvem permitido", not nuvem,
         "permitidos: " + ", ".join(sorted(config.QUARANTINE_ALLOWED_PROVIDERS))
         + (f" (nuvem: {', '.join(nuvem)})" if nuvem else ""))
    cadeia = _resolve_provider_chain()
    item("Cadeia só com provedores locais",
         set(cadeia) <= config.LOCAL_PROVIDERS, "cadeia: " + " -> ".join(cadeia))

    hosts = {"OLLAMA_REMOTO_URL": config.OLLAMA_REMOTO_URL,
             "OLLAMA_LOCAL_URL": config.OLLAMA_LOCAL_URL,
             "LM_STUDIO_URL": config.LM_STUDIO_URL}
    # O desminificador de JS (Reversa de apps Electron) chama o Ollama por um
    # endereço próprio, lido à parte em js_deminifier. Só conta se estiver ligado.
    if deminify_enabled():
        hosts["JS_DEMINIFY_OLLAMA_URL"] = os.getenv("JS_DEMINIFY_OLLAMA_URL",
                                                    "http://127.0.0.1:11434/v1")
    for nome, url in hosts.items():
        if not url:
            continue
        desta = _url_desta_maquina(url)
        item(f"{nome} nesta máquina", desta,
             f"{url}" + ("" if desta else " (outra máquina: não é inferência no dispositivo)"))

    html = (RAIZ_APP / "frontend" / "index.html").read_text(encoding="utf-8")
    externos = re.findall(r'(?:src|href)="(https?://[^"]+)"', html)
    item("Interface sem recursos externos", not externos,
         "nenhum" if not externos else ", ".join(externos))

    from backend.app import _CSP
    hosts_csp = re.findall(r"https?://\S+", _CSP)
    item("CSP só libera a própria origem", not hosts_csp,
         "nenhum host externo" if not hosts_csp else ", ".join(hosts_csp))
    return itens


def _avisos_do_host_local() -> list[str]:
    """Frases do boot (config.AVISOS_HOST_LOCAL) sobre um host local ignorado
    por não ser desta máquina, o OLLAMA_LOCAL_URL do .env ou um endereço salvo
    antes de a regra existir, e sobre um host remoto fora de uso por ser o
    próprio host local."""
    from backend import config

    return list(getattr(config, "AVISOS_HOST_LOCAL", ()))


def _primeiro_modelo(cadeia) -> str | None:
    """Primeiro modelo de uma cadeia CSV ("primário,fallbacks")."""
    return next((m.strip() for m in str(cadeia or "").split(",") if m.strip()), None)


def _nome_comparavel(modelo) -> str:
    """Nome para comparar: sem tag vale ':latest', como no Ollama; caixa não conta."""
    nome = str(modelo or "").strip().lower()
    if nome and ":" not in nome.rsplit("/", 1)[-1]:
        nome += ":latest"
    return nome


def _mesmo_modelo(respondeu, configurado) -> bool:
    return bool(respondeu and configurado) and \
        _nome_comparavel(respondeu) == _nome_comparavel(configurado)


def _modelo_que_respondeu(res) -> str | None:
    """Modelo que de fato respondeu à análise, ou None se nenhum respondeu.

    `_model_used` é o modelo PEDIDO. Quando ele não existe no host, o plano do
    OllamaProvider (build_ollama_attempt_plan) usa outro da mesma família ou o
    menor instalado, e o nome de quem respondeu fica nas estatísticas de uso
    (backend.state.llm_usage_stats).
    Sem `_model_used`, o LLM falhou e sobrou, no máximo, o veredito determinístico.
    """
    res = res if isinstance(res, dict) else {}
    if not res.get("_model_used"):
        return None
    from backend.state import llm_usage_stats
    uso = llm_usage_stats.get(res.get("_provider") or "ollama") or {}
    return uso.get("last_model") or res["_model_used"]


def analisar_com_trava() -> dict:
    from backend import config
    from backend.llm_analyzer import analyze_repository

    casos = json.loads((Path(__file__).with_name("benchmark_casos.json")).read_text(encoding="utf-8"))
    caso = casos["casos"][0]
    print(f"Analisando o repositório fictício '{caso['repo']['name']}' com a trava de rede ligada...")
    t0 = time.perf_counter()
    with TravaDeRede() as trava:
        res = analyze_repository(caso["repo"], casos["contexto_local"])
    duracao = time.perf_counter() - t0
    dados = res.get("data") if isinstance(res, dict) else None
    modelo = _modelo_que_respondeu(res)
    configurado = _primeiro_modelo(config.MODELO_ANALISE)
    return {
        "ok": isinstance(dados, dict) and not (res or {}).get("error"),
        "modelo": modelo,
        "modelo_configurado": configurado,
        "modelo_confere": _mesmo_modelo(modelo, configurado),
        "duracao_s": round(duracao, 1),
        "veredito": (dados or {}).get("seguro"),
        "nivel_risco": (dados or {}).get("nivel_risco"),
        "erro": (res or {}).get("error"),
        "conexoes_externas_tentadas": trava.tentativas,
    }


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Confere que a inferência roda só nesta máquina.")
    p.add_argument("--analisar", action="store_true",
                   help="roda uma análise real com a rede externa bloqueada")
    p.add_argument("--saida", type=Path, help="grava o resultado em JSON")
    args = p.parse_args(argv)

    itens = verificar_configuracao()
    print("\nVerificação do modo local")
    for i in itens:
        print(f"  [{'OK' if i['ok'] else 'FALHA'}] {i['item']}: {i['detalhe']}")
    avisos = _avisos_do_host_local()
    for aviso in avisos:
        print(f"  [AVISO] {aviso}")
    resultado = {"data": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                 "configuracao": itens, "avisos": avisos}
    ok = all(i["ok"] for i in itens)

    if args.analisar:
        analise = analisar_com_trava()
        resultado["analise"] = analise
        externas = analise["conexoes_externas_tentadas"]
        print(f"\n  Modelo: {analise['modelo'] or 'nenhum'} | {analise['duracao_s']} s | "
              f"veredito: {analise['veredito']} | risco: {analise['nivel_risco']}")
        print(f"  [{'OK' if analise['ok'] else 'FALHA'}] Análise concluída"
              + (f": {analise['erro']}" if analise["erro"] else ""))
        print(f"  [{'OK' if analise['modelo_confere'] else 'FALHA'}] Modelo que respondeu é o configurado: "
              + (analise["modelo"] if analise["modelo_confere"] else
                 f"respondeu {analise['modelo'] or 'nenhum'}, "
                 f"configurado {analise['modelo_configurado'] or 'nenhum'}"))
        print(f"  [{'OK' if not externas else 'FALHA'}] Conexões externas tentadas: {len(externas)}"
              + ("" if not externas else " -> " + "; ".join(externas)))
        ok = ok and analise["ok"] and analise["modelo_confere"] and not externas

    if args.saida:
        args.saida.write_text(json.dumps(resultado, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nResultado gravado em {args.saida}")
    print("\nTudo confere." if ok else "\nHá itens com FALHA; corrija antes da demonstração.")
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
