import datetime
from backend.database import SessionLocal, RepositorioAnalisado, SkillAnalisada
from backend.github_scanner import get_latest_commit
from backend.skills_scanner import scan_all_skills
from backend.llm_analyzer import analyze_skill
from backend.local_context import read_local_context
from backend.config import PROJECTS_PATH


_UPDATE_INTERVAL_DAYS = 7
_MAX_REPOS_PER_RUN = 20


def update_repos_and_skills(task_id: str = None, progress_callback=None):
    """Atualiza repositórios no histórico verificando novos commits.
    Analisa skills ainda não presentes no banco.

    Sprint 41.H: agora reporta no início **quantos repos vão entrar** nesta
    rodada vs o total no histórico, para o usuário entender que rotação
    incremental é por design (não bug de "só 20 de 406 atualizou").
    """
    results = {"repos_atualizados": 0, "skills_novas": 0, "erros": []}

    # Sprint 41.H — calcula previa para mensagem inicial
    try:
        db = SessionLocal()
        try:
            total_github = (
                db.query(RepositorioAnalisado)
                .filter(RepositorioAnalisado.fonte == "github")
                .count()
            )
            cutoff = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=_UPDATE_INTERVAL_DAYS)
            elegiveis = (
                db.query(RepositorioAnalisado)
                .filter(
                    (RepositorioAnalisado.ultima_verificacao == None) |  # noqa: E711
                    (RepositorioAnalisado.ultima_verificacao < cutoff)
                )
                .filter(RepositorioAnalisado.fonte == "github")
                .count()
            )
        finally:
            db.close()
        nesta_rodada = min(elegiveis, _MAX_REPOS_PER_RUN)
        results["preview"] = {
            "total_github": total_github,
            "elegiveis": elegiveis,
            "nesta_rodada": nesta_rodada,
            "max_per_run": _MAX_REPOS_PER_RUN,
            "interval_days": _UPDATE_INTERVAL_DAYS,
        }
        if progress_callback:
            progress_callback(
                0,
                f"Atualização incremental: {nesta_rodada} de {elegiveis} elegíveis "
                f"(total histórico {total_github}). Rotação a cada {_UPDATE_INTERVAL_DAYS} dias."
            )
    except Exception as e:
        # Falha silenciosa no preview — não bloqueia a operação principal
        results["preview_error"] = str(e)
        if progress_callback:
            progress_callback(0, "Atualização: verificando repositórios no histórico...")

    _update_repos(results, progress_callback)

    if progress_callback:
        progress_callback(80, "Atualização: indexando skills locais...")

    _index_new_skills(results, progress_callback)

    if progress_callback:
        progress_callback(100, "Atualização concluída.")

    return results


def _update_repos(results: dict, progress_callback):
    """Verifica commits novos nos repositórios GitHub do histórico usando sessão única.

    brokers#14: só DETECTA — conta em ``repos_atualizados`` e carimba
    ``ultima_verificacao``. Quem REGISTRA a atualização (``hash_ultimo_commit``,
    resumo em ``ultimas_atualizacoes``, ``update_pendente``, CHANGELOG e análise
    de impacto) é o ``/api/check_updates``: antes este broker gravava o SHA novo
    e o check_updates seguinte dizia "sem novidades", pulando o fluxo
    aceitar/recusar da Sprint 50 para aquela atualização.
    """
    cutoff = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=_UPDATE_INTERVAL_DAYS)

    db = SessionLocal()
    try:
        repos = (
            db.query(RepositorioAnalisado)
            .filter(
                (RepositorioAnalisado.ultima_verificacao == None) |  # noqa: E711
                (RepositorioAnalisado.ultima_verificacao < cutoff)
            )
            .filter(RepositorioAnalisado.fonte == "github")
            # brokers#12: rotação justa — nunca verificados primeiro, depois os
            # verificados há mais tempo (antes: sem ORDER BY, ordem de rowid).
            .order_by(RepositorioAnalisado.ultima_verificacao.asc().nulls_first(),
                      RepositorioAnalisado.id)
            .limit(_MAX_REPOS_PER_RUN)
            .all()
        )

        total = len(repos)
        for idx, repo in enumerate(repos):
            if progress_callback:
                progress_callback(
                    int((idx / max(total, 1)) * 70),
                    f"Atualização: verificando {repo.nome}..."
                )
            try:
                novo_sha = get_latest_commit(repo.url)
                # brokers#12: a TENTATIVA é carimbada mesmo sem commit (404,
                # renomeado, privado, rate limit) — sem isso os mesmos repos
                # mortos voltavam primeiro em toda rodada e os demais nunca eram
                # verificados — e a falha vai para `erros` (antes era silenciosa).
                repo.ultima_verificacao = datetime.datetime.now(datetime.timezone.utc)
                if not novo_sha:
                    results["erros"].append({"repo": repo.url, "error": "Não foi possível obter o commit atual."})
                    continue

                if novo_sha != (repo.hash_ultimo_commit or ""):
                    # Novidade detectada: NÃO avança o SHA (ver docstring).
                    results["repos_atualizados"] += 1

            except Exception as e:
                results["erros"].append({"repo": repo.url, "error": str(e)})

        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _index_new_skills(results: dict, progress_callback):
    """Analisa e salva no banco as skills locais ainda não indexadas usando sessão única."""
    all_skills = scan_all_skills()
    if not all_skills:
        return

    db = SessionLocal()
    try:
        existing_paths = {r.caminho for r in db.query(SkillAnalisada.caminho).all()}
        new_skills = [s for s in all_skills if s["caminho"] not in existing_paths]

        local_context = read_local_context(PROJECTS_PATH)

        for idx, skill in enumerate(new_skills):
            if progress_callback:
                progress_callback(
                    80 + int((idx / max(len(new_skills), 1)) * 20),
                    f"Atualização: indexando skill {skill['nome']}..."
                )
            try:
                analysis = analyze_skill(skill, local_context)
                if not analysis.get("success"):
                    # brokers#13: sem análise NADA é gravado (antes um stub
                    # 'Indeterminado'/'Desconhecido' contava como skill nova e,
                    # já no banco, nunca mais era analisado); o erro é reportado
                    # e a próxima rodada tenta de novo.
                    results["erros"].append({"skill": skill["caminho"],
                                             "error": analysis.get("error") or "Análise da skill falhou."})
                    continue
                data = analysis.get("data", {})
                record = SkillAnalisada(
                    caminho=skill["caminho"],
                    nome=skill["nome"],
                    projeto=skill["projeto"],
                    descricao=data.get("descricao_simplificada", skill["nome"]),
                    seguro=data.get("seguro", "Indeterminado"),
                    nivel_risco=data.get("nivel_risco", "Desconhecido"),
                    observacoes_seguranca=data.get("observacoes_seguranca", ""),
                    aplicabilidade=data.get("aplicabilidade", ""),
                    cuidados=data.get("cuidados_implementacao", ""),
                )
                db.add(record)
                db.commit()
                results["skills_novas"] += 1
            except Exception as e:
                db.rollback()
                results["erros"].append({"skill": skill["caminho"], "error": str(e)})
    finally:
        db.close()
