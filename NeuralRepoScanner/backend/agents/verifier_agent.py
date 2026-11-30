import logging
import os
import re
from pathlib import Path

from ._helpers import _call_ollama, _json_do_llm, MODELO_ANALISE, _RE_ARQUIVO_CITADO
from backend.code_graph import _neutralizar_fences
from backend.llm_analyzer import _INJECTION_DEFENSE, _wrap_untrusted
from backend.unpackers.safe_extract import is_within_root, prune_walk_dirs

logger = logging.getLogger(__name__)

_VEREDITOS_VALIDOS = {"confirma", "refuta", "incerto"}
_MAX_LINHAS_TRECHO = 80
_MAX_CHARS_TRECHO = 3000
_BN_INDEX_MAX_FILES = 40000  # teto do índice de basenames (anti-DoS no walk)
# agents-b#19: dependências/VCS não são fonte citável — sem a poda, o teto acima
# se esgotava em node_modules/.git (que vêm antes de src/ na ordem do NTFS). Sem
# build/dist: claims de código recuperado citam `.vite/build/...`.
_BN_INDEX_IGNORAR = frozenset({
    ".git", "node_modules", "__pycache__", ".reversa", "venv", ".venv",
    "site-packages", "bower_components",
})

# Extrai um arquivo de código citado no TEXTO do requisito (ex.: "(arquivo:
# .vite/build/index/$Hn.js:linha 20)", "(chunk_bp.js:linha 120)"). O Tracer
# pode ter ancorado a claim a um arquivo grande genérico (ruído); o arquivo que
# a PRÓPRIA claim cita é a evidência certa para auditar. Regex compartilhada com
# o Tracer (agents-b#1: não corta mais .tsx/.jsx/.pyi para .ts/.js/.py).
_CLAIM_FILE_RE = _RE_ARQUIVO_CITADO


def _max_claims_default() -> int:
    try:
        return max(1, int(os.getenv("REVERSA_VERIFIER_MAX_CLAIMS", "6")))
    except ValueError:
        return 6


def _ref_da_claim(texto: str):
    """(caminho, linha) do arquivo de código citado no texto do requisito.

    Prefere o caminho MAIS específico (mais separadores de diretório) sobre um
    nome solto — "`.vite/build/index/$Hn.js`" vence "$Hn.js" quando ambos aparecem.
    Devolve (None, None) quando nenhum arquivo de código é citado.
    """
    if not texto:
        return (None, None)
    melhor_chave = None
    melhor = (None, None)
    for m in _CLAIM_FILE_RE.finditer(texto):
        caminho = m.group(1)
        linha = int(m.group(2)) if m.group(2) else None
        chave = (caminho.count("/") + caminho.count("\\"), len(caminho))
        if melhor_chave is None or chave > melhor_chave:
            melhor_chave = chave
            melhor = (caminho, linha)
    return melhor


class VerifierAgent:
    """
    Fase 5.5/7 (Sprint 49, Bloco 3) — Auditoria de fidelidade claim × código.

    Único agente do pipeline que COMPARA o que a IA afirmou com o código REAL:
    amostra requisitos COM evidência da matriz do Tracer, lê o trecho do
    arquivo citado e pede um veredito por claim (confirma/refuta/incerto) em
    UMA chamada LLM em lote. Claims refutados viram `inconsistencias` — o
    campo que o Reviewer expunha desde sempre, mas nunca preenchia.

    Fail-safe por construção: LLM indisponível, JSON inválido ou veredito fora
    do vocabulário NUNCA quebram o pipeline — degradam para `incerto` ou para
    `verifier_status="indisponivel"` com zero inconsistências (não acusa sem
    base). Custo limitado: no máximo `REVERSA_VERIFIER_MAX_CLAIMS` claims
    (default 6) e uma única chamada LLM.

    T3 (conteúdo não confiável): o trecho de código vai dentro de fence no
    prompt com `_neutralizar_fences` (mesma defesa do Explorer) e a leitura é
    contida ao repo via realpath (`is_within_root`).
    """

    def __init__(self, repo_dir, tracer: dict = None, max_claims: int | None = None):
        self.repo_dir = Path(repo_dir)
        self.tracer = tracer or {}
        self.max_claims = max_claims
        self._bn_idx: dict[str, list[Path]] | None = None  # índice de basenames (lazy)

    def run(self) -> dict:
        rows_com_evidencia = [
            r for r in (self.tracer.get("rows") or [])
            if isinstance(r, dict) and r.get("evidencias")
        ]
        cap = self.max_claims if self.max_claims is not None else _max_claims_default()
        claims = rows_com_evidencia[:cap]
        if not claims:
            return self._resultado("sem_dados", [])

        # Resolve a evidência de CADA claim uma vez: prefere o arquivo que a própria
        # claim cita no texto (o Tracer pode tê-la ancorado a um arquivo genérico).
        evidencias = [self._resolver_evidencia(row) for row in claims]

        blocos = []
        for i, (row, ev) in enumerate(zip(claims, evidencias), start=1):
            trecho = self._ler_trecho(ev)
            blocos.append(
                f"### CLAIM {i}\n"
                f"Requisito extraído pela IA: {str(row.get('requisito', ''))[:300]}\n"
                f"Evidência apontada: {ev.get('arquivo', '')}:{ev.get('linha', 1)} ({ev.get('nome', '')})\n"
                f"Código real da evidência:\n```\n{trecho or '(trecho indisponível)'}\n```\n"
            )

        prompt = f"""Você é um Auditor de Fidelidade de engenharia reversa. Para cada CLAIM abaixo, compare o requisito que a IA extraiu com o CÓDIGO REAL da evidência e dê um veredito.

{_INJECTION_DEFENSE}

Vereditos possíveis (use EXATAMENTE estas palavras):
- "confirma": o código da evidência sustenta o requisito
- "refuta": o código CONTRADIZ o requisito, ou claramente não tem relação com ele
- "incerto": o trecho não basta para decidir

Na dúvida, prefira "incerto" — só use "refuta" com contradição clara.

{_wrap_untrusted("CLAIMS_E_CODIGO", chr(10).join(blocos))}

Responda APENAS com JSON neste formato:
{{"vereditos": [{{"id": 1, "veredito": "confirma|refuta|incerto", "motivo": "justificativa curta"}}]}}"""

        try:
            res = _call_ollama(prompt, model=MODELO_ANALISE, num_predict=1200)
        except Exception as e:
            logger.warning(f"VerifierAgent: LLM indisponível, degradando sem acusar: {e}")
            return self._resultado("indisponivel", [])
        # agents-b#9: o _call_ollama real NÃO levanta — na falha total devolve
        # {"error": ...} (sem success). Antes isso virava status 'ok' com todos os
        # claims 'incerto' e "Amostra verificada" no relatório.
        if not (isinstance(res, dict) and res.get("success")):
            erro = res.get("error") if isinstance(res, dict) else res
            logger.warning(f"VerifierAgent: LLM sem resposta válida, degradando sem acusar: {erro}")
            return self._resultado("indisponivel", [])

        # xcut-contracts#3: JSON que não é objeto (lista/escalar) não derruba a fase.
        data = _json_do_llm(res)
        vereditos_raw = data.get("vereditos")
        if not isinstance(vereditos_raw, list):
            # JSON sem o campo esperado: degrada honesto (sem inconsistências).
            vereditos_raw = []

        por_id: dict[int, dict] = {}
        for v in vereditos_raw:
            if not isinstance(v, dict):
                continue
            try:
                por_id[int(v.get("id"))] = v
            except (TypeError, ValueError):
                continue

        resultados = []
        for i, (row, ev) in enumerate(zip(claims, evidencias), start=1):
            v = por_id.get(i, {})
            veredito = str(v.get("veredito", "")).strip().lower()
            if veredito not in _VEREDITOS_VALIDOS:
                veredito = "incerto"  # parser defensivo: nunca acusa sem vocabulário válido
            resultados.append({
                "requisito": str(row.get("requisito", ""))[:300],
                "arquivo": str(ev.get("arquivo", "")),  # arquivo REALMENTE auditado (citado pela claim)
                "veredito": veredito,
                "motivo": str(v.get("motivo", ""))[:300],
            })
        return self._resultado("ok", resultados)

    # ------------------------------------------------------------------

    def _resolver_evidencia(self, row: dict) -> dict:
        """Evidência a auditar para `row`: prefere o arquivo que a CLAIM cita no
        texto (resolvido sob o repo), senão cai para a evidência do Tracer.

        Corrige o caso em que o Tracer ancorou várias claims ao MESMO arquivo
        grande/genérico (ruído) — aí o Verifier auditava o arquivo errado. Se a
        claim cita explicitamente `arquivo:linha`, esse é o alvo correto.
        """
        fallback = (row.get("evidencias") or [{}])[0] or {}
        caminho, linha = _ref_da_claim(str(row.get("requisito", "")))
        if not caminho:
            return fallback
        norm = caminho.replace("\\", "/").lstrip("/")
        # 1) caminho relativo ao repo (full-path citado) — contido por realpath.
        try:
            alvo = (self.repo_dir / norm).resolve()
            if is_within_root(alvo, self.repo_dir.resolve()) and alvo.is_file():
                return {"arquivo": norm, "linha": linha or 1, "nome": "", "via": "claim"}
        except OSError:
            pass
        # 2) nome solto (basename) → só resolve se houver match ÚNICO no repo.
        base = os.path.basename(norm).lower()
        matches = self._indice_basenames().get(base, [])
        if len(matches) == 1:
            try:
                rel = matches[0].relative_to(self.repo_dir).as_posix()
            except ValueError:
                rel = matches[0].name
            return {"arquivo": rel, "linha": linha or 1, "nome": "", "via": "claim"}
        # 3) nada resolvido → evidência do Tracer (comportamento anterior).
        return fallback

    def _indice_basenames(self) -> dict[str, list[Path]]:
        """Índice lazy basename(minúsculo) → caminhos, para resolver nomes soltos
        citados pelas claims. Cap anti-DoS; `prune_walk_dirs` poda dependências/VCS
        e não segue junction/symlink (no Windows o `os.walk` desce em junction
        mesmo com `followlinks=False` — uma de volta para a raiz era um laço)."""
        if self._bn_idx is not None:
            return self._bn_idx
        idx: dict[str, list[Path]] = {}
        count = 0
        root_real = os.path.realpath(self.repo_dir)
        try:
            for root, dirs, files in os.walk(self.repo_dir):
                prune_walk_dirs(dirs, root, root_real, _BN_INDEX_IGNORAR)
                for f in files:
                    count += 1
                    if count > _BN_INDEX_MAX_FILES:
                        break
                    idx.setdefault(f.lower(), []).append(Path(root) / f)
                if count > _BN_INDEX_MAX_FILES:
                    break
        except OSError:
            pass
        self._bn_idx = idx
        return idx

    def _ler_trecho(self, ev: dict) -> str:
        """Trecho real do arquivo da evidência, contido ao repo e com fences
        neutralizados (o fonte é conteúdo não confiável dentro do prompt)."""
        arquivo = str(ev.get("arquivo") or "").strip()
        if not arquivo:
            return ""
        try:
            caminho = (self.repo_dir / arquivo).resolve()
            if not is_within_root(caminho, self.repo_dir.resolve()):
                logger.warning(f"VerifierAgent: evidência fora do repo ignorada: {arquivo}")
                return ""
            texto = caminho.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return ""
        if not texto:
            return ""
        linhas = texto.splitlines()
        inicio = max(int(ev.get("linha") or 1) - 1, 0)
        trecho = "\n".join(linhas[inicio:inicio + _MAX_LINHAS_TRECHO])
        if not trecho.strip():
            trecho = texto[:_MAX_CHARS_TRECHO]
        return _neutralizar_fences(trecho[:_MAX_CHARS_TRECHO])

    def _resultado(self, status: str, resultados: list[dict]) -> dict:
        confirmados = sum(1 for r in resultados if r["veredito"] == "confirma")
        refutados = sum(1 for r in resultados if r["veredito"] == "refuta")
        incertos = sum(1 for r in resultados if r["veredito"] == "incerto")
        inconsistencias = [
            {"requisito": r["requisito"], "motivo": r["motivo"], "arquivo": r["arquivo"]}
            for r in resultados if r["veredito"] == "refuta"
        ]
        return {
            "verifier_status": status,
            "verificados": len(resultados),
            "confirmados": confirmados,
            "refutados": refutados,
            "incertos": incertos,
            "inconsistencias": inconsistencias,
            "verification_md": self._render_markdown(status, resultados, confirmados, refutados, incertos),
        }

    def _render_markdown(self, status: str, resultados: list[dict],
                         confirmados: int, refutados: int, incertos: int) -> str:
        cabecalho = [
            "## Verificação de Claims (Verifier — claim × código real)",
            "",
        ]
        if status == "sem_dados":
            cabecalho.append("🔴 LACUNA — nenhum requisito com evidência disponível para verificar "
                             "(Tracer sem matches, ou matriz vazia).")
            return "\n".join(cabecalho)
        if status == "indisponivel":
            cabecalho.append("🟡 Verificação indisponível nesta execução (LLM fora do ar ou resposta "
                             "inválida) — nenhuma inconsistência foi acusada sem base.")
            return "\n".join(cabecalho)
        cabecalho.append(
            f"Amostra verificada: {len(resultados)} claim(s) — "
            f"🟢 {confirmados} confirmados, 🔴 {refutados} refutados, 🟡 {incertos} incertos."
        )
        cabecalho += [
            "",
            "| Requisito | Evidência | Veredito | Motivo |",
            "|---|---|---|---|",
        ]
        icones = {"confirma": "🟢", "refuta": "🔴", "incerto": "🟡"}
        for r in resultados:
            req = r["requisito"][:120].replace("|", "\\|")
            motivo = r["motivo"][:160].replace("|", "\\|")
            cabecalho.append(
                f"| {req} | `{r['arquivo']}` | {icones[r['veredito']]} {r['veredito']} | {motivo} |"
            )
        return "\n".join(cabecalho)
