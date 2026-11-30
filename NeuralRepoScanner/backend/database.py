import os
import datetime
import sqlite3
from sqlalchemy import create_engine, Column, Integer, String, Text, DateTime, Boolean, text
from sqlalchemy.orm import sessionmaker, declarative_base


# Python 3.12+ deprecated o adapter default de datetime para SQLite.
# Registramos explicitamente serialização ISO 8601 (com fallback para o que vier do banco).
def _adapt_datetime_iso(dt: datetime.datetime) -> str:
    return dt.isoformat()


def _convert_datetime_iso(value: bytes) -> datetime.datetime:
    try:
        return datetime.datetime.fromisoformat(value.decode("utf-8"))
    except (ValueError, AttributeError):
        # Fallback para timestamps antigos sem ISO format
        return datetime.datetime.fromtimestamp(0, datetime.timezone.utc)


sqlite3.register_adapter(datetime.datetime, _adapt_datetime_iso)
sqlite3.register_converter("DATETIME", _convert_datetime_iso)


# Default: <v1>/repos.db. NEURALREPO_DB_PATH (absoluto, ou relativo à v1) permite
# apontar para outro arquivo — a suíte de testes usa isso para NUNCA gravar no
# banco de produção (antes, rodar `pytest` inseria tasks falsas no repos.db real).
_DB_DEFAULT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "repos.db")
_db_env = os.environ.get("NEURALREPO_DB_PATH", "").strip()
DB_PATH = (
    _db_env if os.path.isabs(_db_env)
    else os.path.join(os.path.dirname(_DB_DEFAULT), _db_env)
) if _db_env else _DB_DEFAULT
engine =create_engine(f"sqlite:///{DB_PATH}", connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


class RepositorioAnalisado(Base):
    """Representa um repositorio analisado e salvo no historico local."""
    __tablename__ = "repositorios"

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    url = Column(String(500), unique=True, nullable=False)
    nome = Column(String(200), nullable=False)
    descricao = Column(Text, default="")
    seguro = Column(String(20), default="Indeterminado")
    nivel_risco = Column(String(50), default="Desconhecido")
    observacoes_seguranca = Column(Text, default="")
    aplicabilidade = Column(Text, default="")
    cuidados = Column(Text, default="")
    analisado_em = Column(DateTime, default=lambda: datetime.datetime.now(datetime.timezone.utc))
    atualizado_em = Column(DateTime, default=lambda: datetime.datetime.now(datetime.timezone.utc), onupdate=lambda: datetime.datetime.now(datetime.timezone.utc))
    hash_ultimo_commit = Column(String(64), default="")
    ultima_verificacao = Column(DateTime, nullable=True)
    ultimas_atualizacoes = Column(Text, default="")
    fonte = Column(String(50), default="github")
    licenca_comercial = Column(String(100), default="")
    vram_estimada = Column(String(100), default="")
    c4_mermaid_diagram = Column(Text, default="")
    erd_mermaid_diagram = Column(Text, default="")
    regras_negocio_json = Column(Text, default="")
    reconstruction_plan_md = Column(Text, default="")
    confidence_report_md = Column(Text, default="")
    sdd_spec_md = Column(Text, default="")
    reversa_state_json = Column(Text, default="")
    domain_md = Column(Text, default="")
    state_machines_md = Column(Text, default="")
    permissions_md = Column(Text, default="")
    data_master_md = Column(Text, default="")
    design_system_md = Column(Text, default="")
    visor_md = Column(Text, default="")
    openapi_md = Column(Text, default="")
    user_stories_md = Column(Text, default="")
    reversa_doc_level = Column(String(20), default="completo")
    reversa_status = Column(String(50), default="")
    reversa_artifacts_dir = Column(Text, default="")
    # Sprint 18: link clicável arquivo:linha
    url_pattern = Column(Text, default="")  # vazio = detecta por domínio
    default_branch = Column(String(50), default="main")
    focus_path = Column(Text, default="")  # quando analisado em modo focus de subpasta
    # Sprint 26 (Bloco 1): DNA estratégico do projeto sintetizado pelo ExtractSoulAgent
    soul_md = Column(Text, default="")
    # Sprint 29: telemetria do LLM usado na análise (qual provider/modelo respondeu)
    modelo_usado = Column(String(120), default="")   # ex: "deepseek-r1:32b" ou "google/gemini-2.5-pro"
    provider_usado = Column(String(50), default="")  # ex: "ollama", "openrouter", "openai"
    # Sprint 33.B: tags manuais do usuário (CSV simples — ex: "favorito,produção,backend")
    tags = Column(Text, default="")
    # Sprint 33.C: análise de licença (JSON com identifier/tier/commercial_safe/alert)
    licenca_info_json = Column(Text, default="")
    # Sprint 50 (Bloco B): há atualização detectada aguardando decisão do usuário
    # (aceitar/recusar a Engenharia Reversa completa). Persiste para sobreviver a
    # reload do card. False = sem pendência.
    update_pendente = Column(Boolean, default=False)


class SkillAnalisada(Base):
    """Representa uma skill local de IA analisada e salva no historico."""
    __tablename__ = "skills"

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    caminho = Column(String(500), unique=True, nullable=False)
    nome = Column(String(200), nullable=False)
    projeto = Column(String(200), default="")
    descricao = Column(Text, default="")
    seguro = Column(String(20), default="Indeterminado")
    nivel_risco = Column(String(50), default="Desconhecido")
    observacoes_seguranca = Column(Text, default="")
    aplicabilidade = Column(Text, default="")
    cuidados = Column(Text, default="")
    analisado_em = Column(DateTime, default=lambda: datetime.datetime.now(datetime.timezone.utc))
    atualizado_em = Column(DateTime, default=lambda: datetime.datetime.now(datetime.timezone.utc), onupdate=lambda: datetime.datetime.now(datetime.timezone.utc))


class BackgroundTask(Base):
    """Persiste o estado de tarefas em background para sobreviver a reinicio do servidor.

    O front-end faz polling em GET /api/status/{task_id}. Se o servidor reinicia
    enquanto uma task esta rodando, esse registro permite responder "interrupted"
    em vez de 404. Apos recovery no startup, tasks que estavam "running" sao
    marcadas como "interrupted" automaticamente.
    """
    __tablename__ = "background_tasks"

    task_id = Column(String(64), primary_key=True, index=True)
    status = Column(String(20), default="pending", nullable=False)  # pending|running|completed|error|interrupted
    progress = Column(Integer, default=0)
    message = Column(Text, default="")
    result_json = Column(Text, default="")  # JSON-serializado para result
    error = Column(Text, default="")
    created_at = Column(DateTime, default=lambda: datetime.datetime.now(datetime.timezone.utc), nullable=False)
    updated_at = Column(DateTime, default=lambda: datetime.datetime.now(datetime.timezone.utc), onupdate=lambda: datetime.datetime.now(datetime.timezone.utc))


def _migrate_add_monitoring_columns():
    """Adiciona as colunas de monitoramento e Reversa ao banco existente se ainda nao existirem."""
    new_columns = [
        ("hash_ultimo_commit", "TEXT DEFAULT ''"),
        ("ultima_verificacao", "DATETIME"),
        ("ultimas_atualizacoes", "TEXT DEFAULT ''"),
        ("fonte", "TEXT DEFAULT 'github'"),
        ("licenca_comercial", "TEXT DEFAULT ''"),
        ("vram_estimada", "TEXT DEFAULT ''"),
        ("c4_mermaid_diagram", "TEXT DEFAULT ''"),
        ("erd_mermaid_diagram", "TEXT DEFAULT ''"),
        ("regras_negocio_json", "TEXT DEFAULT ''"),
        ("reconstruction_plan_md", "TEXT DEFAULT ''"),
        ("confidence_report_md", "TEXT DEFAULT ''"),
        ("sdd_spec_md", "TEXT DEFAULT ''"),
        ("reversa_state_json", "TEXT DEFAULT ''"),
        ("domain_md", "TEXT DEFAULT ''"),
        ("state_machines_md", "TEXT DEFAULT ''"),
        ("permissions_md", "TEXT DEFAULT ''"),
        ("data_master_md", "TEXT DEFAULT ''"),
        ("design_system_md", "TEXT DEFAULT ''"),
        ("visor_md", "TEXT DEFAULT ''"),
        ("openapi_md", "TEXT DEFAULT ''"),
        ("user_stories_md", "TEXT DEFAULT ''"),
        ("reversa_doc_level", "TEXT DEFAULT 'completo'"),
        ("reversa_status", "TEXT DEFAULT ''"),
        ("reversa_artifacts_dir", "TEXT DEFAULT ''"),
        # Sprint 18
        ("url_pattern", "TEXT DEFAULT ''"),
        ("default_branch", "TEXT DEFAULT 'main'"),
        ("focus_path", "TEXT DEFAULT ''"),
        # Sprint 26 (Bloco 1)
        ("soul_md", "TEXT DEFAULT ''"),
        # Sprint 29: telemetria do LLM
        ("modelo_usado", "TEXT DEFAULT ''"),
        ("provider_usado", "TEXT DEFAULT ''"),
        # Sprint 33.B: tags manuais do usuário
        ("tags", "TEXT DEFAULT ''"),
        # Sprint 33.C: análise de licença (JSON)
        ("licenca_info_json", "TEXT DEFAULT ''"),
        # Sprint 50 (Bloco B): pendência de atualização aguardando decisão
        ("update_pendente", "INTEGER DEFAULT 0"),
    ]

    with engine.connect() as conn:
        existing = {row[1] for row in conn.execute(text("PRAGMA table_info(repositorios)"))}
        for col_name, col_def in new_columns:
            if col_name not in existing:
                conn.execute(text(f"ALTER TABLE repositorios ADD COLUMN {col_name} {col_def}"))
        conn.commit()


def _migrate_add_indexes():
    """Cria indices de performance no banco existente se ainda nao existirem."""
    with engine.connect() as conn:
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_repo_fonte ON repositorios (fonte)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_repo_ultima_verif ON repositorios (ultima_verificacao)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_skills_projeto ON skills (projeto)"))
        conn.commit()


def _texto_utc_do_orm(momento: datetime.datetime) -> str:
    """Instante UTC no MESMO texto que o ORM grava nas colunas DateTime do SQLite
    ('YYYY-MM-DD HH:MM:SS.ffffff', sem fuso). SQL cru (`text()`) passava o datetime
    pelo adapter ISO ('...T...+00:00'): a coluna ficava com formatos misturados e a
    comparação textual errava (data-routers#14)."""
    if momento.tzinfo is not None:
        momento = momento.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    return momento.strftime("%Y-%m-%d %H:%M:%S.%f")


def recover_interrupted_tasks() -> int:
    """No startup, marca como 'interrupted' qualquer task que ficou 'running' ou 'pending'
    de uma execucao anterior. Retorna a quantidade de tasks atualizadas.
    """
    with engine.connect() as conn:
        result = conn.execute(text(
            "UPDATE background_tasks SET status='interrupted', "
            "error='Servidor reiniciou enquanto a tarefa estava em execucao.', "
            "updated_at=:now WHERE status IN ('running', 'pending')"
        ), {"now": _texto_utc_do_orm(datetime.datetime.now(datetime.timezone.utc))})
        conn.commit()
        return result.rowcount or 0


def cleanup_old_background_tasks(days: int = 7) -> int:
    """Sprint 32.B: remove tasks finalizadas mais antigas que `days` dias.

    Tabela `background_tasks` cresce indefinidamente porque cada análise
    persiste seu estado. Sem cleanup, após meses de uso temos milhares de
    entries órfãs ocupando espaço. Chamado no startup pelo `init_db()`.

    Apaga apenas tasks em estado terminal (`constants.TASK_TERMINAL_STATES`:
    completed/error/interrupted/cancelled — antes 'cancelled' ficava de fora e se
    acumulava para sempre). Tasks `running`/`pending` antigas são preservadas —
    `recover_interrupted_tasks` cuida delas separadamente.

    A idade é comparada por `julianday()` (data-routers#14): a coluna tem linhas no
    texto do ORM ('YYYY-MM-DD HH:MM:SS') e, de bancos antigos, no ISO com 'T' e fuso;
    a comparação TEXTUAL com o limite em ISO ('T' > ' ') contava toda linha do dia do
    corte como mais velha e apagava tasks com ~6 dias.

    Args:
        days: idade mínima em dias para ser considerada para purga (default 7)

    Returns:
        Número de tasks removidas.
    """
    import logging
    from sqlalchemy import bindparam
    from backend.constants import TASK_TERMINAL_STATES
    logger = logging.getLogger(__name__)
    limite = _texto_utc_do_orm(datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days))
    try:
        with engine.connect() as conn:
            result = conn.execute(text(
                "DELETE FROM background_tasks WHERE julianday(updated_at) < julianday(:limite) "
                "AND status IN :estados"
            ).bindparams(bindparam("estados", expanding=True)),
                {"limite": limite, "estados": list(TASK_TERMINAL_STATES)})
            conn.commit()
            removed = result.rowcount or 0
            if removed > 0:
                logger.info(f"cleanup_old_background_tasks: removidas {removed} tasks com mais de {days} dias")
            return removed
    except Exception as e:
        logger.warning(f"cleanup_old_background_tasks falhou: {e}")
        return 0


def init_db():
    """Cria as tabelas no banco SQLite se nao existirem e migra colunas novas em bancos existentes."""
    Base.metadata.create_all(bind=engine)
    _migrate_add_monitoring_columns()
    _migrate_add_indexes()
    recover_interrupted_tasks()
    # Sprint 32.B: limpa tasks finalizadas com mais de 7 dias no startup
    cleanup_old_background_tasks(days=7)


def get_db():
    """Generator de sessao para injecao de dependencia nos endpoints FastAPI."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
