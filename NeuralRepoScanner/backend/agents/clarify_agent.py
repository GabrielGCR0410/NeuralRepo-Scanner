# Categoria e pergunta de cada id que o ClarifyAgent gera — para reapresentar a
# resposta de uma execução anterior cujo id não foi regerado (agents-a#2).
_PERGUNTAS_CONHECIDAS = {
    "regras_ausentes": ("regras", "Quais são as 3-5 regras de negócio mais importantes deste sistema?"),
    "regras_poucas": ("regras", "Existem outras regras de negócio importantes que deveriam ser documentadas?"),
    "state_machines_ausentes": ("estados", "O sistema possui entidades com ciclo de vida (estados) bem "
                                           "definidos? Quais e quais transições?"),
    "rbac_ausente": ("rbac", "Quais são os papéis (roles) de usuário e o que cada um pode fazer no sistema?"),
    "dominio_raso": ("dominio", "Qual é o problema de negócio que este sistema resolve? Quem são os "
                                "usuários-alvo e qual o valor entregue?"),
    "topologia_monolitica": ("topologia", "Este sistema é intencionalmente monolítico ou existem "
                                          "camadas/módulos lógicos não refletidos na estrutura de pastas?"),
}


class ClarifyAgent:
    """
    Fase intermediária (Sprint 26, Bloco 3) — Clarificações Interativas.

    Identifica LACUNAS reais nos artefatos dos agentes anteriores
    (Scout/Archaeologist/Detective/Explorer) e gera uma lista estruturada de
    perguntas que o usuário pode responder via UI. As respostas são persistidas
    em `_reversa_sdd/<repo>/clarifications.json` e podem ser reaplicadas em
    re-runs do pipeline (via `apply_clarifications` no orchestrator) para
    enriquecer o contexto dos agentes seguintes.

    Não usa LLM — é heurístico e determinístico. Roda rápido (<200ms típico).

    Schema de cada clarification:
        {
            "id": str (slug único),
            "category": str (regras|estados|rbac|dominio|topologia),
            "question": str (PT-BR, clara e objetiva),
            "context": str (trecho que motivou a pergunta),
            "priority": "alta" | "media" | "baixa",
            "answer": str (vazio até usuário responder),
            "answered_at": str | None,
        }
    """

    def __init__(
        self,
        scout: dict,
        archaeologist: dict,
        detective: dict = None,
        explorer: dict = None,
        previous_answers: dict[str, str] | None = None,
    ):
        self.scout = scout or {}
        self.archaeologist = archaeologist or {}
        self.detective = detective or {}
        self.explorer = explorer or {}
        # previous_answers: {id: answer_str} carregadas do clarifications.json existente
        self.previous_answers = previous_answers or {}

    def run(self) -> dict:
        clarifications: list[dict] = []

        # 1) Regras de negócio: poucas ou nenhuma → alta prioridade
        regras = self.archaeologist.get("regras_negocio", []) or []
        if len(regras) == 0:
            clarifications.append(self._mk(
                cid="regras_ausentes",
                category="regras",
                question="Quais são as 3-5 regras de negócio mais importantes deste sistema? "
                         "(Ex: validações, restrições, fluxos obrigatórios)",
                context="Archaeologist não conseguiu inferir nenhuma regra de negócio automaticamente.",
                priority="alta",
            ))
        elif len(regras) < 3:
            clarifications.append(self._mk(
                cid="regras_poucas",
                category="regras",
                question=f"O Archaeologist inferiu apenas {len(regras)} regra(s). "
                         "Existem outras regras de negócio importantes que deveriam ser documentadas?",
                context=f"Regras inferidas: {regras[:3]}",
                priority="media",
            ))

        # 2) State machines: ausência → média prioridade
        sm_md = (self.detective.get("state_machines_md") or "").strip()
        if not sm_md or len(sm_md) < 50:
            clarifications.append(self._mk(
                cid="state_machines_ausentes",
                category="estados",
                question="O sistema possui entidades com ciclo de vida (estados) bem definidos? "
                         "Quais e quais transições?",
                context="Detective não detectou máquinas de estado claras no código.",
                priority="media",
            ))

        # 3) RBAC/permissões: ausência → média prioridade
        perms_md = (self.detective.get("permissions_md") or "").strip()
        if not perms_md or len(perms_md) < 50:
            clarifications.append(self._mk(
                cid="rbac_ausente",
                category="rbac",
                question="Quais são os papéis (roles) de usuário e o que cada um pode fazer no sistema?",
                context="Detective não identificou regras de RBAC/permissões no código.",
                priority="media",
            ))

        # 4) Domínio macro: descrição muito curta → baixa prioridade
        dom_md = (self.detective.get("domain_md") or "").strip()
        if len(dom_md) < 100:
            clarifications.append(self._mk(
                cid="dominio_raso",
                category="dominio",
                question="Qual é o problema de negócio que este sistema resolve? "
                         "Quem são os usuários-alvo e qual o valor entregue?",
                context="Descrição de domínio inferida é muito curta ou inexistente.",
                priority="baixa",
            ))

        # 5) Topologia: poucos clusters detectados → baixa prioridade
        graph_dict = self.scout.get("_graph") or {}
        nodes = graph_dict.get("nodes", []) if isinstance(graph_dict, dict) else []
        modules = [n for n in nodes if n.get("tipo") == "module"]
        clusters = set()
        for n in modules:
            arq = n.get("arquivo", "")
            partes = arq.split("/")
            if len(partes) > 1:
                clusters.add(partes[0])
        if len(clusters) <= 1 and len(modules) > 5:
            clarifications.append(self._mk(
                cid="topologia_monolitica",
                category="topologia",
                question="Este sistema é intencionalmente monolítico ou existem camadas/módulos "
                         "lógicos não refletidos na estrutura de pastas?",
                context=f"Apenas {len(clusters)} cluster(s) detectado(s) em {len(modules)} módulos.",
                priority="baixa",
            ))

        # Aplica respostas anteriores (mantém answer/answered_at) ao recompor a lista
        for c in clarifications:
            prev = self.previous_answers.get(c["id"])
            if prev:
                c["answer"] = prev
                c["answered_at"] = self.previous_answers.get(f"_{c['id']}_at") or "previous"
        self._preservar_respostas_orfas(clarifications)

        return {
            "clarifications": clarifications,
            "total": len(clarifications),
            "answered": sum(1 for c in clarifications if c.get("answer")),
            "pending": sum(1 for c in clarifications if not c.get("answer")),
        }

    def _preservar_respostas_orfas(self, clarifications: list[dict]) -> None:
        """agents-a#2: resposta cujo id NÃO foi regerado nesta execução (o LLM agora
        inferiu 1 regra: 'regras_ausentes' virou 'regras_poucas'; ou a heurística
        não disparou) era descartada — e o clarifications.json é regravado só com a
        lista nova. Agora ela vai para a pergunta pendente da MESMA categoria (é por
        categoria que o Writer consome) ou fica na lista como item já respondido."""
        ids = {c["id"] for c in clarifications}
        for cid, resposta in self.previous_answers.items():
            if cid.startswith("_") or cid in ids or not str(resposta or "").strip():
                continue
            quando = self.previous_answers.get(f"_{cid}_at") or "previous"
            categoria, pergunta = _PERGUNTAS_CONHECIDAS.get(
                cid, ("", "Pergunta de uma análise anterior (não gerada nesta execução)."))
            alvo = next((c for c in clarifications
                         if categoria and c["category"] == categoria and not c.get("answer")), None)
            if alvo is not None:
                alvo["answer"], alvo["answered_at"] = resposta, quando
                continue
            item = self._mk(cid=cid, category=categoria or "outros", question=pergunta,
                            context="A heurística que gerou esta pergunta não disparou nesta "
                                    "execução; a resposta anterior foi preservada.",
                            priority="baixa")
            item["answer"], item["answered_at"] = resposta, quando
            clarifications.append(item)
            ids.add(cid)

    def _mk(self, cid: str, category: str, question: str, context: str, priority: str) -> dict:
        return {
            "id": cid,
            "category": category,
            "question": question,
            "context": context[:400],
            "priority": priority,
            "answer": "",
            "answered_at": None,
        }
