"""Pacote de agentes Reversa (Sprint 40.3.A).

Histórico: até a Sprint 40.2 todos os 15 agentes viviam em `backend/reversa_agents.py`
(2798 linhas). O Red Teaming (RedTeaming_v1.md, item 8c) cobrou separação por
single-responsibility. Aqui exportamos cada um para que `from backend.agents import ScoutAgent`
funcione, e mantemos `backend.reversa_agents` como shim retrocompat.
"""
from .scout_agent import ScoutAgent
from .archaeologist_agent import ArchaeologistAgent
from .detective_agent import DetectiveAgent
from .explorer_agent import ExplorerAgent
from .extract_soul_agent import ExtractSoulAgent
from .clarify_agent import ClarifyAgent
from .tracer_agent import TracerAgent
from .chronicler_agent import ChroniclerAgent
from .architect_agent import ArchitectAgent
from .writer_agent import WriterAgent
from .reviewer_agent import ReviewerAgent
from .reconstructor_agent import ReconstructorAgent
from .data_master_agent import DataMasterAgent
from .design_system_agent import DesignSystemAgent
from .visor_agent import VisorAgent
from .security_auditor_agent import SecurityAuditorAgent
from .privacy_auditor_agent import PrivacyAuditorAgent
from .skill_manifest_agent import SkillManifestAgent  # Sprint 60 (lacuna #5)
from .verifier_agent import VerifierAgent  # Sprint 49 Bloco 3
from ._helpers import (
    _ler_arquivo_seguro, _coletar_arquivos, _montar_contexto,
    _get_readme, _fmt_json,
    _EXTS_CODIGO, _MAX_FILE_SIZE, _MAX_CHARS_POR_ARQUIVO, _MAX_CHARS_CONTEXTO,
)

__all__ = [
    "ScoutAgent", "ArchaeologistAgent", "DetectiveAgent", "ExplorerAgent",
    "ExtractSoulAgent", "ClarifyAgent", "TracerAgent", "ChroniclerAgent",
    "ArchitectAgent", "WriterAgent", "ReviewerAgent", "ReconstructorAgent",
    "DataMasterAgent", "DesignSystemAgent", "VisorAgent",
    "SecurityAuditorAgent", "PrivacyAuditorAgent", "SkillManifestAgent",
    "VerifierAgent",
]
