import os
from backend import config as _config


def scan_all_skills() -> list[dict]:
    """Varre as pastas de skills configuradas e retorna lista com path, nome, projeto e conteúdo.

    Etapa 3 (data-routers#3): cada pasta `skills` achada por `get_skills_dirs`
    (lista refeita a cada varredura — o cache de SKILLS_DIRS nunca via pastas novas)
    contribui com os `*.md` soltos E com as skills no layout `<nome>/SKILL.md`
    (`.agent/skills/<nome>/SKILL.md`, padrão do portfólio real).
    """
    skills = []

    for skills_dir in _config.get_skills_dirs():
        if not os.path.isdir(skills_dir):
            continue

        project_name = _extract_project_name(skills_dir)

        for filepath in _arquivos_de_skill(skills_dir):
            try:
                with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
                    content = f.read()
            except Exception:
                content = ""

            skills.append({
                "nome": _nome_da_skill(filepath),
                "arquivo": os.path.relpath(filepath, skills_dir),
                "projeto": project_name,
                "caminho": filepath,
                "conteudo": content,
            })

    return skills


def _arquivos_de_skill(skills_dir: str) -> list[str]:
    """Arquivos de skill de uma pasta `skills`: `*.md` soltos e `<nome>/SKILL.md`."""
    arquivos = []
    try:
        entradas = sorted(os.listdir(skills_dir))
    except OSError:
        return arquivos
    for nome in entradas:
        caminho = os.path.join(skills_dir, nome)
        if os.path.isfile(caminho) and nome.endswith(".md"):
            arquivos.append(caminho)
        elif os.path.isdir(caminho):
            skill_md = _skill_md_de(caminho)
            if skill_md:
                arquivos.append(skill_md)
    return arquivos


def _skill_md_de(pasta: str) -> str | None:
    """`<pasta>/SKILL.md` (sem diferenciar caixa), se existir."""
    try:
        for nome in os.listdir(pasta):
            if nome.lower() == "skill.md" and os.path.isfile(os.path.join(pasta, nome)):
                return os.path.join(pasta, nome)
    except OSError:
        pass
    return None


def _nome_da_skill(filepath: str) -> str:
    """Nome exibido da skill: a PASTA para `<nome>/SKILL.md`; senão o nome do arquivo."""
    filename = os.path.basename(filepath)
    if filename.lower() == "skill.md":
        return os.path.basename(os.path.dirname(filepath))
    return filename.replace(".md", "").replace("_", " ").title()


def get_skill_by_path(caminho: str) -> dict | None:
    """Retorna os dados de uma skill específica dado o seu caminho no disco."""
    if not os.path.exists(caminho) or not caminho.endswith(".md"):
        return None

    try:
        with open(caminho, "r", encoding="utf-8", errors="ignore") as f:
            content = f.read()
    except Exception:
        return None

    filename = os.path.basename(caminho)
    return {
        "nome": _nome_da_skill(caminho),
        "arquivo": filename,
        "projeto": _extract_project_name(os.path.dirname(caminho)),
        "caminho": caminho,
        "conteudo": content,
    }


# Skills importadas de um documento enviado ('Analisar arquivo'): o conteúdo não é
# guardado, então não há de onde relê-las (data-routers#13).
PREFIXO_UPLOAD = "upload://"
MOTIVO_UPLOAD = ("Importada de um documento enviado ('Analisar arquivo'): o conteúdo não fica "
                 "guardado — reenvie o documento para reavaliá-la.")
MOTIVO_SEM_ARQUIVO = "Arquivo não encontrado no disco."


def reler_skill_importada(caminho: str, nome: str = "") -> tuple[dict | None, str]:
    """Relê do disco uma skill do histórico que NÃO veio das pastas `skills`.

    data-routers#13: o 'Escanear projeto' (scan_projects_runner) grava a skill com o
    caminho RELATIVO a PROJECTS_PATH mais o nome do bloco — `<proj>/<arquivo>#<skill>`
    (linhas antigas: só `<proj>/<arquivo>`) — e um arquivo pode ter vários blocos
    '# Skill:'. `get_skill_by_path` só entende caminho absoluto de `.md`, então
    /api/skills/update_all dava 'Arquivo não encontrado' para TODAS elas. Aqui o
    arquivo é resolvido dentro de PROJECTS_PATH (nunca fora dele) e o bloco da skill
    é extraído de novo com o mesmo parser do scan (`find_skill_blocks`).

    Returns:
        (skill_data, "") quando relida; (None, motivo legível) quando não dá.
    """
    from backend.file_parser import find_skill_blocks, ler_texto_do_usuario

    if not caminho:
        return None, MOTIVO_SEM_ARQUIVO
    if caminho.startswith(PREFIXO_UPLOAD):
        return None, MOTIVO_UPLOAD
    if os.path.isabs(caminho):
        return None, MOTIVO_SEM_ARQUIVO

    base = os.path.abspath(_config.PROJECTS_PATH)
    # O nome do bloco vem depois de um '#'; como o nome do arquivo também pode ter
    # '#', tenta cada divisão (e o caminho inteiro, formato legado sem '#').
    candidatos = [(caminho, "")]
    pos = caminho.find("#")
    while pos != -1:
        candidatos.append((caminho[:pos], caminho[pos + 1:]))
        pos = caminho.find("#", pos + 1)

    for rel, nome_bloco in candidatos:
        if not rel:
            continue
        arquivo = os.path.abspath(os.path.join(base, rel))
        try:
            dentro = os.path.commonpath([arquivo, base]) == base
        except ValueError:
            dentro = False  # outro drive (Windows)
        if not dentro or not os.path.isfile(arquivo):
            continue
        try:
            texto = ler_texto_do_usuario(arquivo, errors="ignore")
        except OSError:
            return None, MOTIVO_SEM_ARQUIVO
        projeto = os.path.relpath(arquivo, base).replace("\\", "/").split("/")[0]
        procurado = (nome_bloco or nome or "").strip()
        for bloco in find_skill_blocks(texto):
            if bloco["nome"].strip().lower() == procurado.lower():
                return {"nome": bloco["nome"], "arquivo": os.path.basename(arquivo), "projeto": projeto,
                        "caminho": caminho, "conteudo": bloco["conteudo"]}, ""
        if not nome_bloco and arquivo.lower().endswith(".md") and texto.strip():
            # Linha legada (um arquivo por skill, nome do LLM): o arquivo inteiro.
            return {"nome": nome or _nome_da_skill(arquivo), "arquivo": os.path.basename(arquivo),
                    "projeto": projeto, "caminho": caminho, "conteudo": texto}, ""
        return None, (f"A skill '{procurado}' não foi encontrada em {rel} (o arquivo mudou?) — "
                      f"rode 'Escanear projeto' de novo para reindexá-la.")
    return None, MOTIVO_SEM_ARQUIVO


def _extract_project_name(skills_dir: str) -> str:
    """
    Extrai o nome do projeto a partir do caminho da pasta de skills.

    Pasta dentro de PROJECTS_PATH: o projeto é o PRIMEIRO segmento relativo a
    PROJECTS_PATH (Etapa 3 — antes era o segmento anterior a 'skills', que dava
    '.agent' para `<proj>/.agent/skills` e o subprojeto para `<proj>/<sub>/skills`).
    Fora dele: o segmento anterior ao ÚLTIMO 'skills' do caminho (a pasta de skills
    é sempre o fim do caminho recebido — data-routers#22: com o primeiro, um ancestral
    chamado 'skills', como em `D:\\skills\\Proj\\skills`, dava 'D:'), pulando uma pasta
    oculta intermediária (`<proj>/.agent/skills` → `<proj>`).
    Se não encontrar 'skills' no caminho, retorna o nome do diretório pai direto.
    """
    try:
        rel = os.path.relpath(os.path.abspath(skills_dir), os.path.abspath(_config.PROJECTS_PATH))
        primeiro = rel.replace("\\", "/").split("/")[0]
        if primeiro and primeiro not in (".", ".."):
            return primeiro
    except ValueError:
        pass  # outro drive (Windows): cai na heurística abaixo

    parts = skills_dir.replace("\\", "/").rstrip("/").split("/")
    if "skills" in parts:
        idx = len(parts) - 1 - parts[::-1].index("skills")
        if idx > 1 and parts[idx - 1].startswith("."):
            return parts[idx - 2]
        if idx > 0:
            return parts[idx - 1]
    return parts[-1] if parts else "Desconhecido"
