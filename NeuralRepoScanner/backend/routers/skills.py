"""Router: skills locais (Sprint 23, Onda 6).

Endpoints:
- POST /api/skills/scan — varre e analisa skills via LLM
- GET /api/skills/history — listagem
- POST /api/skills/update_all — reavalia todas
- DELETE /api/skills/{skill_id}
"""
from __future__ import annotations

import datetime
import logging

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from backend.config import PROJECTS_PATH
from backend.database import SkillAnalisada, get_db
from backend.services.auth import require_admin  # gate de escrita (loopback + anti-CSRF)
from backend.llm_analyzer import analyze_skill
from backend.local_context import read_local_context
from backend.services.repo_persistence import _coerce_para_texto, normalizar_resultado_analise
from backend.skills_scanner import PREFIXO_UPLOAD, get_skill_by_path, reler_skill_importada, scan_all_skills

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/skills", tags=["skills"])


def _texto(campo: str, valor, padrao: str) -> str:
    """Valor do LLM como TEXTO para a coluna: lista/dict viram texto legível e
    null/vazio cai no padrão (antes quebravam o bind ou o NOT NULL no commit)."""
    v = _coerce_para_texto(campo, valor)
    return v if isinstance(v, str) and v.strip() else padrao


def _campos_da_skill(data: dict, nome_padrao: str, projeto_padrao: str) -> dict:
    """Colunas de SkillAnalisada a partir da resposta do LLM, validadas e coagidas.

    Etapa 3 (data-routers#11): `"skill": null`, `seguro` em lista ou `nivel_risco`
    em dict iam direto para o banco — o commit ÚNICO do lote falhava (500) e TODAS
    as skills analisadas eram perdidas."""
    return {
        "nome": _texto("nome", data.get("skill"), nome_padrao or "Skill"),
        "projeto": _texto("projeto", data.get("projeto_origem"), projeto_padrao or ""),
        "descricao": _texto("descricao", data.get("descricao_simplificada"), ""),
        "seguro": _texto("seguro", data.get("seguro"), "Indeterminado"),
        "nivel_risco": _texto("nivel_risco", data.get("nivel_risco"), "Desconhecido"),
        "observacoes_seguranca": _texto("observacoes_seguranca", data.get("observacoes_seguranca"), ""),
        "aplicabilidade": _texto("aplicabilidade", data.get("aplicabilidade"), ""),
        "cuidados": _texto("cuidados", data.get("cuidados_implementacao"), ""),
    }


@router.post("/scan")
def scan_skills(db: Session = Depends(get_db),
                _admin: None = Depends(require_admin)):
    """Varre as pastas de skills configuradas e analisa cada uma via LLM.

    Cada skill é gravada no seu próprio commit (com rollback na falha): uma skill
    que não pode ser gravada vira erro SÓ dela — as demais continuam salvas."""
    skills = scan_all_skills()
    if not skills:
        return {"message": "Nenhuma skill encontrada nas pastas de projetos.", "scanned": 0}

    local_context = read_local_context(base_path=PROJECTS_PATH)
    scanned_count = 0
    errors = []

    for skill_data in skills:
        try:
            result = normalizar_resultado_analise(analyze_skill(skill_data, local_context))
            if "error" in result:
                errors.append({"skill": skill_data["nome"], "error": result["error"]})
                continue

            data = result["data"]
            existing = db.query(SkillAnalisada).filter(SkillAnalisada.caminho == skill_data["caminho"]).first()
            if existing:
                campos = _campos_da_skill(data, existing.nome, skill_data["projeto"])
                for coluna, valor in campos.items():
                    setattr(existing, coluna, valor)
                existing.atualizado_em = datetime.datetime.now(datetime.timezone.utc)
            else:
                campos = _campos_da_skill(data, skill_data["nome"], skill_data["projeto"])
                db.add(SkillAnalisada(caminho=skill_data["caminho"], **campos))
            db.commit()
            scanned_count += 1
        except Exception as e:
            db.rollback()  # sessão limpa: a falha desta skill não derruba as seguintes
            errors.append({"skill": skill_data["nome"], "error": str(e)})

    return {"message": f"{scanned_count} skill(s) analisada(s).", "scanned": scanned_count, "errors": errors}


@router.get("/history")
def get_skills_history(db: Session = Depends(get_db)):
    """Retorna todas as skills analisadas, ordenadas por projeto e nome."""
    skills = db.query(SkillAnalisada).order_by(SkillAnalisada.projeto, SkillAnalisada.nome).all()
    return [
        {
            "id": s.id,
            "caminho": s.caminho,
            "nome": s.nome,
            "projeto": s.projeto,
            "descricao": s.descricao,
            "seguro": s.seguro,
            "nivel_risco": s.nivel_risco,
            "observacoes_seguranca": s.observacoes_seguranca,
            "aplicabilidade": s.aplicabilidade,
            "cuidados": s.cuidados,
            "analisado_em": s.analisado_em.isoformat() if s.analisado_em else "",
            "atualizado_em": s.atualizado_em.isoformat() if s.atualizado_em else "",
        }
        for s in skills
    ]


@router.post("/update_all")
def update_all_skills(db: Session = Depends(get_db),
                      _admin: None = Depends(require_admin)):
    """Reavalia todas as skills do histórico relendo os arquivos do disco e chamando o LLM.

    Commit por skill (como em /scan): um valor ruim do LLM numa skill não desfaz
    as reavaliações das outras (antes o commit único perdia o lote inteiro).

    data-routers#13: skills do 'Escanear projeto' (caminho relativo `<proj>/<arquivo>
    #<skill>`) são relidas do arquivo de origem; as do 'Analisar arquivo'
    (`upload://...`, conteúdo não guardado) vão para `nao_reavaliaveis` com o motivo —
    antes TODAS caíam em 'Arquivo não encontrado no disco.'"""
    skills_db = db.query(SkillAnalisada).all()
    if not skills_db:
        return {"message": "Nenhuma skill no histórico. Use /api/skills/scan primeiro.", "updated": 0}

    # Snapshot (id, caminho, nome): o rollback de uma skill expira os objetos da
    # sessão e reler atributos de uma linha com falha iria de novo ao banco.
    alvos = [(s.id, s.caminho, s.nome) for s in skills_db]
    local_context = read_local_context(base_path=PROJECTS_PATH)
    updated_count = 0
    errors = []
    nao_reavaliaveis = []

    for skill_id, caminho, nome_atual in alvos:
        try:
            skill_data = get_skill_by_path(caminho)
            if not skill_data:
                skill_data, motivo = reler_skill_importada(caminho, nome_atual)
            if not skill_data:
                if (caminho or "").startswith(PREFIXO_UPLOAD):
                    nao_reavaliaveis.append({"skill": nome_atual, "motivo": motivo})
                else:
                    errors.append({"skill": nome_atual, "error": motivo})
                continue

            result = normalizar_resultado_analise(analyze_skill(skill_data, local_context))
            if "error" in result:
                errors.append({"skill": nome_atual, "error": result["error"]})
                continue

            skill = db.query(SkillAnalisada).filter(SkillAnalisada.id == skill_id).first()
            if skill is None:
                continue
            campos = _campos_da_skill(result["data"], skill.nome, skill.projeto)
            for coluna, valor in campos.items():
                setattr(skill, coluna, valor)
            skill.atualizado_em = datetime.datetime.now(datetime.timezone.utc)
            db.commit()
            updated_count += 1
        except Exception as e:
            db.rollback()  # sessão limpa: a falha desta skill não derruba as seguintes
            errors.append({"skill": nome_atual, "error": str(e)})

    mensagem = f"{updated_count} skill(s) reavaliada(s)."
    if nao_reavaliaveis:
        n = len(nao_reavaliaveis)
        mensagem += (f" {n} skill(s) importada(s) de documento enviado não são reavaliáveis "
                     f"(o conteúdo não fica guardado) — reenvie o documento em 'Analisar arquivo'.")
    return {"message": mensagem, "updated": updated_count, "errors": errors,
            "nao_reavaliaveis": nao_reavaliaveis}


@router.delete("/{skill_id}")
def delete_skill(skill_id: int, db: Session = Depends(get_db),
                 _admin: None = Depends(require_admin)):
    """Remove uma skill do histórico pelo ID."""
    skill = db.query(SkillAnalisada).filter(SkillAnalisada.id == skill_id).first()
    if not skill:
        raise HTTPException(status_code=404, detail="Skill não encontrada.")
    db.delete(skill)
    db.commit()
    return {"message": "Skill removida do histórico."}
