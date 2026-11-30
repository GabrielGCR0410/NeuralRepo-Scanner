// Aguarda o carregamento completo do DOM antes de executar o script
// Versão 4 - rotas relativas (funciona em qualquer porta; esta instalação usa 9000)

// ════════════════════════════════════════════════════════════════════
// Etapa 3 (frontend#8): feather e mermaid vinham de CDN (unpkg/jsdelivr). Sem
// internet, o primeiro `feather.replace()` sem guarda lançava ReferenceError
// DENTRO do handler de DOMContentLoaded e o resto da interface nunca era ligado.
// Hoje as bibliotecas são servidas de frontend/vendor/; os stubs no-op ficam
// como defesa caso algum arquivo local falte.
// ════════════════════════════════════════════════════════════════════

// Ícone das notificações do navegador, servido pelo próprio app.
const ICONE_NOTIFICACAO = 'icone-128.png';
if (typeof window.feather === 'undefined') {
    window.feather = { replace: function () { /* CDN indisponível: sem ícones */ }, icons: {} };
}
if (typeof window.mermaid === 'undefined') {
    window.mermaid = { initialize: function () {}, run: function () { return Promise.resolve(); } };
}

// ════════════════════════════════════════════════════════════════════
// X-Admin-Token: envia o token nas chamadas à própria API, quando houver.
//
// Os endpoints de escrita e de efeito pesado passam por `require_admin`
// (backend/services/auth.py). No uso local padrão o ADMIN_TOKEN é vazio e nada
// muda. Mas quem serve o app fora do loopback precisa de ADMIN_TOKEN, e a UI
// não tinha como mandá-lo: toda ação (analisar, reavaliar, escanear, apagar)
// respondia 401.
//
// Em vez de tocar nas dezenas de `fetch` espalhados pelo script, embrulhamos o
// `fetch` uma vez: se há token salvo e a URL é da PRÓPRIA origem, o header entra.
// Requisições para fora (CDN, GitHub) nunca recebem o token.
//
// O token é guardado em localStorage, por navegador. Defina-o no console com:
//     neuralRepoSetAdminToken('o-token-do-seu-.env')
// e limpe com neuralRepoSetAdminToken(null).
// ════════════════════════════════════════════════════════════════════
(function instalarAdminToken() {
    const CHAVE = 'neuralrepo.adminToken';

    const lerToken = () => {
        try { return localStorage.getItem(CHAVE) || ''; } catch { return ''; }
    };

    // Exposto para o usuário configurar/limpar o token sem editar código.
    window.neuralRepoSetAdminToken = function (token) {
        try {
            if (token) {
                localStorage.setItem(CHAVE, String(token));
                console.info('[NeuralRepo] X-Admin-Token salvo neste navegador.');
            } else {
                localStorage.removeItem(CHAVE);
                console.info('[NeuralRepo] X-Admin-Token removido.');
            }
            return true;
        } catch (e) {
            console.error('[NeuralRepo] Não foi possível salvar o token:', e);
            return false;
        }
    };

    // Só a própria origem recebe o header (o token nunca vaza para terceiros).
    const mesmaOrigem = (entrada) => {
        try {
            const alvo = (entrada && typeof entrada === 'object' && 'url' in entrada)
                ? entrada.url : String(entrada);
            return new URL(alvo, location.href).origin === location.origin;
        } catch { return false; }
    };

    const fetchOriginal = window.fetch.bind(window);
    window.fetch = function (entrada, init) {
        const token = lerToken();
        if (!token || !mesmaOrigem(entrada)) return fetchOriginal(entrada, init);
        // Headers pode vir de 3 formas (Headers, objeto, array): normalizamos.
        const opcoes = { ...(init || {}) };
        const headers = new Headers(
            (init && init.headers) ||
            (entrada && typeof entrada === 'object' && entrada.headers) || {}
        );
        if (!headers.has('X-Admin-Token')) headers.set('X-Admin-Token', token);
        opcoes.headers = headers;
        return fetchOriginal(entrada, opcoes);
    };
})();

// ════════════════════════════════════════════════════════════════════
// Sprint 24 (Lote D2): handler global para erros não-capturados
// Cobre as ~30 chamadas `await fetch()` no script que não têm .catch().
// Quando endpoint falha, mostra mensagem visível em vez de spinner eterno.
// ════════════════════════════════════════════════════════════════════
function showError(msg, details = '') {
    console.error('[NeuralRepo] Erro:', msg, details);
    // Tenta esconder spinners conhecidos para não ficarem girando eternamente
    document.querySelectorAll('.loading-state, [id*="Loading"], #loadingState')
        .forEach(el => el.classList?.add?.('hidden'));
    // Reabilita o botão de análise se estiver disabled
    const btn = document.getElementById('analyzeBtn');
    if (btn) btn.disabled = false;
    // Mensagem visível ao usuário (alert por simplicidade — pode virar toast futuramente)
    const fullMsg = details ? `${msg}\n\nDetalhes: ${details}` : msg;
    alert(fullMsg);
}

window.addEventListener('unhandledrejection', (event) => {
    const reason = event.reason;
    const msg = (reason && reason.message) ? reason.message : String(reason);
    showError('Erro inesperado na comunicação com o servidor.', msg);
    event.preventDefault();
});

window.addEventListener('error', (event) => {
    // Captura erros sincronos não-tratados (raros, mas úteis para regressões)
    if (event.error && !event.error._handled) {
        showError('Erro JavaScript não-tratado.', event.error.message || String(event.error));
        event.error._handled = true;
    }
});

// ════════════════════════════════════════════════════════════════════
// Notificações nativas: o navegador só entrega Notification se a permissão
// foi concedida. Pedimos a permissão UMA vez, na primeira interação do
// usuário (gesto exigido pelos navegadores), sem bloquear o load. Sem isto,
// Notification.permission ficava sempre "default" e NENHUMA das notificações
// de conclusão (análise, scan, roadmaps, sugestões) disparava.
// ════════════════════════════════════════════════════════════════════
function _ensureNotificationPermission() {
    try {
        if ('Notification' in window && Notification.permission === 'default') {
            const p = Notification.requestPermission();
            if (p && typeof p.then === 'function') p.catch(() => {});
        }
    } catch (e) {
        /* navegador sem suporte a Notification — ignora silenciosamente */
    }
}
window.addEventListener('pointerdown', _ensureNotificationPermission, { once: true });

document.addEventListener('DOMContentLoaded', () => {
    console.log(`NeuralRepo Scanner carregado. Usando rotas relativas (${window.location.origin}).`);
    console.log("Origem detectada pelo browser:", window.location.origin);

    // ══════════════════════════════════════════════════════════════════
    // Sprint 41 — botões de desligar / reiniciar no header
    // ══════════════════════════════════════════════════════════════════
    const shutdownServerBtn = document.getElementById('shutdownServerBtn');
    const restartServerBtn = document.getElementById('restartServerBtn');
    const activeTasksBadge = document.getElementById('activeTasksBadge');
    const activeTasksCount = document.getElementById('activeTasksCount');

    // ──────────────────────────────────────────────────────────────────
    // Sprint 41.D — badge de tasks ativas no header (poll a cada 4s)
    // ──────────────────────────────────────────────────────────────────
    async function _refreshActiveTasksBadge() {
        if (!activeTasksBadge) return;
        try {
            const r = await fetch('/api/tasks/active', { cache: 'no-store' });
            if (!r.ok) return;
            const data = await r.json();
            const total = (data.running_count || 0) + (data.pending_count || 0);
            if (total === 0) {
                activeTasksBadge.classList.add('hidden');
                activeTasksBadge.classList.remove('busy');
                return;
            }
            activeTasksBadge.classList.remove('hidden');
            if (activeTasksCount) activeTasksCount.textContent = total;
            // Anima quando há mais de 1 (sinal de competição pelo LLM)
            if (total > 1 || data.llm_lock_busy) {
                activeTasksBadge.classList.add('busy');
            } else {
                activeTasksBadge.classList.remove('busy');
            }
            // Tooltip detalhado
            const labels = (data.running || []).map(t => `${t.kind || 'unknown'} (${t.progress}%)`);
            activeTasksBadge.title = total === 1
                ? `1 task ativa: ${labels[0] || ''}`
                : `${total} tasks ativas — clique para detalhes`;
        } catch (_) { /* offline ou versão antiga sem endpoint */ }
    }

    if (activeTasksBadge) {
        activeTasksBadge.addEventListener('click', async () => {
            // Modal simples mostrando detalhes
            try {
                const r = await fetch('/api/tasks/active', { cache: 'no-store' });
                const data = await r.json();
                const lines = [];
                lines.push(`Tasks ativas: ${data.running_count} running, ${data.pending_count} pending`);
                lines.push(`Ollama ocupado: ${data.llm_lock_busy ? 'sim' : 'não'}`);
                lines.push('');
                (data.running || []).forEach(t => {
                    lines.push(`[${t.kind}] ${t.progress}% — ${t.message}`);
                    lines.push(`   id: ${t.task_id}`);
                });
                (data.pending || []).forEach(t => {
                    lines.push(`[PENDENTE ${t.kind}] ${t.message}`);
                });
                window.alert(lines.join('\n'));
            } catch (e) {
                window.alert('Não consegui buscar /api/tasks/active');
            }
        });
        // Poll inicial + recorrente
        _refreshActiveTasksBadge();
        setInterval(_refreshActiveTasksBadge, 4000);
    }

    // ══════════════════════════════════════════════════════════════════
    // Painel: custo computacional no dispositivo (aba Nova Análise)
    // ══════════════════════════════════════════════════════════════════
    // GET /api/device/metrics só com a aba Nova Análise ativa e a página visível
    // (o monitor não pode virar custo): a cada 2,5 s com geração em andamento e a
    // cada 6 s parado. A latência da API e os travamentos do navegador são medidos
    // aqui e entram na classificação de impacto junto com os sinais do servidor.
    const devicePanel = document.getElementById('devicePanel');
    if (devicePanel) _initDevicePanel(devicePanel);

    function _initDevicePanel(panel) {
        const INTERVALO_ATIVO_MS = 2500;
        const INTERVALO_OCIOSO_MS = 6000;
        const JANELA_TRAVAMENTOS_MS = 60000;
        // Limiares do lado do navegador (os do servidor ficam em device_telemetry.py).
        const LATENCIA_MODERADA_MS = 1000;
        const LATENCIA_ALTA_MS = 3000;
        const BLOQUEIO_MODERADO_MS = 1000;
        const BLOQUEIO_ALTO_MS = 5000;
        const CHAVE_ABERTO = 'neuralrepo.devicePanel.aberto';
        const NIVEIS = ['baixo', 'moderado', 'alto'];
        const ROTULO_NIVEL = { baixo: 'Baixo', moderado: 'Moderado', alto: 'Alto' };
        const ICONE_NIVEL = { baixo: 'check-circle', moderado: 'alert-triangle', alto: 'alert-octagon' };

        const byId = (id) => document.getElementById(id);
        const campo = (kpiId, nome) => byId(kpiId).querySelector(`[data-campo="${nome}"]`);
        const btnDetalhes = byId('deviceDetailsBtn');
        const detalhes = byId('deviceDetails');
        const nf0 = new Intl.NumberFormat('pt-BR', { maximumFractionDigits: 0 });
        const nf1 = new Intl.NumberFormat('pt-BR', { minimumFractionDigits: 1, maximumFractionDigits: 1 });
        const latencias = [];   // ms de fila + rede das últimas consultas (sem o tempo de coleta)
        const travamentos = []; // long tasks observadas: {fim, duracao} em ms
        let suportaTravamentos = false;
        let timer = null;
        let emVoo = false;
        let ultimo = null;

        // Long Tasks API (Chromium/Edge): blocos de mais de 50 ms na thread principal,
        // contados só a partir de agora (sem `buffered`, o carregamento da página não entra).
        try {
            if (window.PerformanceObserver
                    && (PerformanceObserver.supportedEntryTypes || []).includes('longtask')) {
                new PerformanceObserver((lista) => {
                    lista.getEntries().forEach(e =>
                        travamentos.push({ fim: e.startTime + e.duration, duracao: e.duration }));
                }).observe({ type: 'longtask' });
                suportaTravamentos = true;
            }
        } catch (_) { suportaTravamentos = false; }

        function bloqueioUltimoMinuto() {
            const limite = performance.now() - JANELA_TRAVAMENTOS_MS;
            while (travamentos.length && travamentos[0].fim < limite) travamentos.shift();
            return travamentos.reduce((soma, t) => soma + t.duracao, 0);
        }

        function mediana(valores) {
            if (!valores.length) return null;
            const v = valores.slice().sort((a, b) => a - b);
            const m = Math.floor(v.length / 2);
            return v.length % 2 ? v[m] : (v[m - 1] + v[m]) / 2;
        }

        function fmtBytes(b) {
            if (b == null) return '—';
            const gb = b / 1073741824;
            return gb >= 1 ? `${nf1.format(gb)} GB` : `${nf0.format(b / 1048576)} MB`;
        }

        function fmtSeg(s) {
            if (s == null) return '—';
            if (s < 1) return `${nf0.format(s * 1000)} ms`;
            if (s < 10) return `${nf1.format(s)} s`;
            if (s < 90) return `${nf0.format(s)} s`;
            return `${nf1.format(s / 60)} min`;
        }

        function plural(n, singular, pluralTexto) {
            return `${nf0.format(n)} ${n === 1 ? singular : pluralTexto}`;
        }

        function fmtPct(p) { return p == null ? 'medindo...' : `${nf0.format(p)}%`; }

        function hora(ts) {
            return new Date(ts * 1000).toLocaleTimeString('pt-BR',
                { hour: '2-digit', minute: '2-digit', second: '2-digit' });
        }

        // Ícone Feather como SVG inline (sem o feather.replace() global a cada consulta).
        function icone(nome) {
            try {
                const ic = window.feather && feather.icons && feather.icons[nome];
                return ic ? ic.toSvg({ 'aria-hidden': 'true' }) : '';
            } catch (_) { return ''; }
        }

        function nivelDaFaixa(valor, moderado, alto) {
            if (valor == null) return 'baixo';
            return valor >= alto ? 'alto' : (valor >= moderado ? 'moderado' : 'baixo');
        }

        // Medidor: o preenchimento carrega a severidade (azul, âmbar, vermelho).
        function medidor(el, pct, nivel, rotulo) {
            if (pct == null) { el.classList.add('hidden'); return; }
            el.classList.remove('hidden', 'nivel-moderado', 'nivel-alto');
            if (nivel !== 'baixo') el.classList.add(`nivel-${nivel}`);
            el.setAttribute('role', 'meter');
            el.setAttribute('aria-label', rotulo);
            el.setAttribute('aria-valuemin', '0');
            el.setAttribute('aria-valuemax', '100');
            el.setAttribute('aria-valuenow', String(Math.round(pct)));
            el.querySelector('span').style.width = `${Math.max(0, Math.min(100, pct))}%`;
        }

        // Sparkline de tokens/s (uma série, sem legenda): linha em cinza, ponto atual em
        // destaque; cada ponto tem alvo de hover com a leitura exata (a tabela de
        // "Últimas gerações" nos detalhes traz os mesmos números).
        function sparkline(el, pontos) {
            if (pontos.length < 2) { el.innerHTML = ''; return; }
            const W = Math.max(60, el.clientWidth || 140);
            const H = 28;
            const P = 5;
            const max = Math.max(...pontos.map(p => p.tokens_s)) || 1;
            const x = (i) => P + (i * (W - 2 * P)) / (pontos.length - 1);
            const y = (v) => H - P - (v / max) * (H - 2 * P);
            const linha = pontos.map((p, i) => `${x(i).toFixed(1)},${y(p.tokens_s).toFixed(1)}`).join(' ');
            const alvos = pontos.map((p, i) =>
                `<circle class="alvo" cx="${x(i).toFixed(1)}" cy="${y(p.tokens_s).toFixed(1)}" r="7">`
                + `<title>${hora(p.ts)}: ${nf1.format(p.tokens_s)} tokens/s (${escapeHtml(p.modelo)})</title></circle>`
            ).join('');
            const u = pontos.length - 1;
            el.innerHTML = `<svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" role="img"`
                + ` aria-label="Tokens por segundo nas últimas ${pontos.length} gerações">`
                + `<polyline class="linha" points="${linha}"></polyline>`
                + `<circle class="atual" cx="${x(u).toFixed(1)}" cy="${y(pontos[u].tokens_s).toFixed(1)}" r="4"></circle>`
                + alvos + '</svg>';
        }

        function motivosDoNavegador() {
            const motivos = [];
            const lat = mediana(latencias);
            const nivelLat = nivelDaFaixa(lat, LATENCIA_MODERADA_MS, LATENCIA_ALTA_MS);
            if (nivelLat !== 'baixo') {
                motivos.push({ nivel: nivelLat, texto: `A interface espera ${fmtSeg(lat / 1000)} `
                    + 'por resposta do servidor (mediana): cliques e atualizações demoram.' });
            }
            if (suportaTravamentos) {
                const bloqueio = bloqueioUltimoMinuto();
                const nivelBloq = nivelDaFaixa(bloqueio, BLOQUEIO_MODERADO_MS, BLOQUEIO_ALTO_MS);
                if (nivelBloq !== 'baixo') {
                    motivos.push({ nivel: nivelBloq, texto: `A página ficou travada por ${fmtSeg(bloqueio / 1000)} `
                        + 'no último minuto (tarefas longas no navegador).' });
                }
            }
            return motivos;
        }

        function renderKpis(d) {
            const mem = d.memoria || {};
            const ger = d.geracao || {};
            const imp = d.impacto || {};
            const modelos = d.modelos || [];
            const gpus = d.gpus || [];

            // RAM: faixas iguais às do servidor (livre < 20% moderado, < 10% alto).
            campo('deviceKpiRam', 'valor').innerHTML = mem.total_bytes
                ? `${fmtBytes(mem.usada_bytes)} <small>de ${fmtBytes(mem.total_bytes)}</small>`
                : 'Indisponível';
            medidor(campo('deviceKpiRam', 'medidor'), mem.uso_pct,
                nivelDaFaixa(mem.uso_pct, 80, 90), 'Uso da RAM do sistema');
            campo('deviceKpiRam', 'sub').textContent = [
                mem.uso_pct != null ? `${nf0.format(mem.uso_pct)}% em uso` : null,
                mem.processo_bytes != null ? `servidor: ${fmtBytes(mem.processo_bytes)}` : null,
            ].filter(Boolean).join(' · ');

            // VRAM: soma do que os modelos carregados ocupam na GPU de cada host Ollama.
            const naGpu = modelos.reduce((s, m) => s + (m.vram_bytes || 0), 0);
            const naRam = modelos.reduce((s, m) => s + (m.ram_bytes || 0), 0);
            const algumHost = (d.hosts || []).some(h => h.online);
            campo('deviceKpiVram', 'valor').innerHTML = modelos.length ? fmtBytes(naGpu) : '—';
            const subVram = [];
            if (modelos.length) {
                subVram.push(naRam > 0 ? `${fmtBytes(naRam)} fora da GPU (na RAM)` : 'Modelo inteiro na GPU');
                subVram.push(plural(modelos.length, 'modelo carregado', 'modelos carregados'));
            } else {
                subVram.push(algumHost ? 'Nenhum modelo carregado agora' : 'Nenhum host Ollama respondeu');
            }
            const gpu = gpus[0];
            if (gpu) subVram.push(`GPU desta máquina: ${fmtBytes(gpu.vram_usada_bytes)} de ${fmtBytes(gpu.vram_total_bytes)}`);
            medidor(campo('deviceKpiVram', 'medidor'), gpu ? gpu.vram_pct : null,
                nivelDaFaixa(gpu ? gpu.vram_pct : null, 95, 101), 'Uso da VRAM da GPU desta máquina');
            campo('deviceKpiVram', 'sub').textContent = subVram.join(' · ');

            // Geração: mediana da janela + sparkline das últimas gerações bem-sucedidas.
            const tps = ger.tokens_s_mediana;
            campo('deviceKpiGen', 'valor').innerHTML = tps != null
                ? `${nf1.format(tps)} <small>tokens/s</small>` : '—';
            sparkline(campo('deviceKpiGen', 'spark'), (ger.historico || []).filter(r => r.ok && r.tokens_s));
            campo('deviceKpiGen', 'sub').textContent = tps != null
                ? [`mediana de ${plural(ger.amostras, 'geração', 'gerações')}`,
                    ger.ttft_s_mediana != null ? `1º token em ${fmtSeg(ger.ttft_s_mediana)}` : null,
                    imp.segundos_por_1000_tokens ? `1.000 tokens em ~${fmtSeg(imp.segundos_por_1000_tokens)}` : null,
                ].filter(Boolean).join(' · ')
                : `Nenhuma geração local nos últimos ${ger.janela_min || 30} min`;

            // Geração em andamento: velocidade ao vivo (contagem de chunks do stream).
            const vivo = (ger.em_andamento || [])[0];
            const live = byId('deviceLive');
            if (vivo) {
                live.textContent = vivo.tokens_s != null
                    ? `Gerando: ${nf1.format(vivo.tokens_s)} tokens/s`
                    : `Gerando: aguardando o 1º token (${fmtSeg(vivo.decorrido_s)})`;
                live.title = `${vivo.modelo} em ${vivo.host}, há ${fmtSeg(vivo.decorrido_s)}`
                    + ` (${plural(vivo.tokens, 'token', 'tokens')} até agora)`;
                live.classList.remove('hidden');
            } else {
                live.classList.add('hidden');
            }

            // Impacto: pior nível entre os sinais do servidor e os do navegador.
            const motivos = [...(imp.motivos || []), ...motivosDoNavegador()]
                .map(m => ({ nivel: NIVEIS.includes(m.nivel) ? m.nivel : 'moderado', texto: String(m.texto || '') }))
                .sort((a, b) => NIVEIS.indexOf(b.nivel) - NIVEIS.indexOf(a.nivel));
            const nivel = motivos.length ? motivos[0].nivel : 'baixo';
            panel.dataset.impacto = nivel;
            campo('deviceKpiImpact', 'valor').innerHTML =
                `<span class="device-status nivel-${nivel}">${icone(ICONE_NIVEL[nivel])}</span>${ROTULO_NIVEL[nivel]}`
                + (motivos.length ? ` <small>${plural(motivos.length, 'sinal', 'sinais')}</small>` : '');
            let sub;
            if (motivos.length) {
                sub = motivos[0].texto;
            } else {
                sub = imp.com_dados_de_geracao
                    ? 'Sem sinais de degradação.'
                    : 'Sem sinais de degradação. Tokens/s aparecem depois da primeira geração local.';
            }
            campo('deviceKpiImpact', 'sub').textContent = sub;
            campo('deviceKpiImpact', 'sub').title = sub;
            return motivos;
        }

        function renderDetalhes(d, motivos) {
            const mem = d.memoria || {};
            const cpu = d.cpu || {};
            const ger = d.geracao || {};

            byId('deviceReasons').innerHTML = motivos.length
                ? motivos.map(m => `<li class="nivel-${m.nivel}">${icone(ICONE_NIVEL[m.nivel])}`
                    + `<span><strong>${ROTULO_NIVEL[m.nivel]}:</strong> ${escapeHtml(m.texto)}</span></li>`).join('')
                : `<li class="nivel-baixo">${icone(ICONE_NIVEL.baixo)}<span>Nenhum sinal de degradação medido.</span></li>`;

            const lat = mediana(latencias);
            const fatos = [
                ['CPU do sistema', fmtPct(cpu.sistema_pct)],
                ['CPU do servidor', fmtPct(cpu.processo_pct)],
                ['RAM do servidor', fmtBytes(mem.processo_bytes)],
                ['Latência da API (mediana)', lat == null ? '—' : `${nf0.format(lat)} ms`],
                ['Travamentos no último minuto', suportaTravamentos
                    ? `${fmtSeg(bloqueioUltimoMinuto() / 1000)} (${plural(travamentos.length, 'tarefa longa', 'tarefas longas')})`
                    : 'não medido neste navegador'],
                ['Leitura do prompt (mediana)', ger.prefill_tokens_s_mediana != null
                    ? `${nf0.format(ger.prefill_tokens_s_mediana)} tokens/s` : '—'],
                ['Carga do modelo (última)', fmtSeg(ger.carga_s_ultima)],
                ['Falhas de geração', ger.falhas_com_custo
                    ? `${nf0.format(ger.falhas_com_custo)} (${fmtSeg(ger.segundos_em_falhas)} perdidos)` : 'nenhuma'],
                ['Hosts Ollama', (d.hosts || []).map(h => `${h.host}: ${h.online ? 'online' : 'sem resposta'}`).join(', ') || '—'],
            ];
            (d.gpus || []).forEach(g => fatos.push([`GPU ${g.nome}`,
                `${fmtBytes(g.vram_usada_bytes)} de ${fmtBytes(g.vram_total_bytes)}`
                + (g.uso_pct != null ? ` · uso ${nf0.format(g.uso_pct)}%` : '')]));
            byId('deviceSystem').innerHTML = fatos.map(([k, v]) =>
                `<div><dt>${escapeHtml(k)}</dt><dd>${escapeHtml(v)}</dd></div>`).join('');

            const modelos = d.modelos || [];
            byId('deviceModels').innerHTML = modelos.length
                ? '<table class="device-table"><thead><tr><th>Host</th><th>Modelo</th>'
                    + '<th class="num">Tamanho</th><th class="num">Na GPU</th><th class="num">Na RAM</th>'
                    + '<th>Quantização</th></tr></thead><tbody>'
                    + modelos.map(m => `<tr><td>${escapeHtml(m.host)}</td><td>${escapeHtml(m.nome)}</td>`
                        + `<td class="num">${fmtBytes(m.tamanho_bytes)}</td>`
                        + `<td class="num">${fmtBytes(m.vram_bytes)} (${m.gpu_pct == null ? '—' : nf0.format(m.gpu_pct) + '%'})</td>`
                        + `<td class="num">${fmtBytes(m.ram_bytes)}</td>`
                        + `<td>${escapeHtml(m.quantizacao || '—')}</td></tr>`).join('')
                    + '</tbody></table>'
                : '<p class="device-empty">Nenhum modelo carregado nos hosts Ollama.</p>';

            const hist = (ger.historico || []).slice().reverse();
            byId('deviceHistory').innerHTML = hist.length
                ? '<table class="device-table"><thead><tr><th>Hora</th><th>Modelo</th><th>Host</th>'
                    + '<th class="num">Tokens/s</th><th class="num">1º token</th><th class="num">Duração</th>'
                    + '<th class="num">Tokens</th><th>Resultado</th></tr></thead><tbody>'
                    + hist.map(r => `<tr><td>${hora(r.ts)}</td><td>${escapeHtml(r.modelo)}</td><td>${escapeHtml(r.host)}</td>`
                        + `<td class="num">${r.tokens_s != null ? nf1.format(r.tokens_s) : '—'}</td>`
                        + `<td class="num">${fmtSeg(r.ttft_s)}</td><td class="num">${fmtSeg(r.duracao_s)}</td>`
                        + `<td class="num">${nf0.format(r.tokens || 0)}</td>`
                        + `<td>${r.ok ? 'OK' : 'Falhou (' + escapeHtml(r.tipo) + ')'}</td></tr>`).join('')
                    + '</tbody></table>'
                : `<p class="device-empty">Nenhuma geração local nos últimos ${ger.janela_min || 30} min.</p>`;
        }

        function render(d) {
            const motivos = renderKpis(d);
            if (!detalhes.classList.contains('hidden')) renderDetalhes(d, motivos);
        }

        function abaAtiva() {
            const aba = byId('analyzeTab');
            return !!(aba && aba.classList.contains('active'));
        }

        function agendar(ms) {
            clearTimeout(timer);
            timer = setTimeout(atualizar, ms);
        }

        async function atualizar() {
            clearTimeout(timer);
            timer = null;
            // Pausado fora da aba ou com a página oculta; retoma pelos eventos abaixo.
            if (emVoo || document.hidden || !abaAtiva()) return;
            emVoo = true;
            let proximo = INTERVALO_OCIOSO_MS;
            const t0 = performance.now();
            try {
                const r = await fetch('/api/device/metrics', { cache: 'no-store' });
                if (!r.ok) throw new Error(`HTTP ${r.status}`);
                const d = await r.json();
                // Latência vista por quem usa, menos o tempo que a própria coleta gastou.
                latencias.push(Math.max(0, performance.now() - t0 - (d.coleta_ms || 0)));
                if (latencias.length > 10) latencias.shift();
                ultimo = d;
                render(d);
                panel.classList.remove('stale');
                byId('deviceUpdated').textContent = `Atualizado às ${hora(d.timestamp)}`;
                if ((d.geracao && d.geracao.em_andamento || []).length) proximo = INTERVALO_ATIVO_MS;
            } catch (e) {
                console.warn('[devicePanel] falha ao atualizar:', e);
                panel.classList.add('stale');
                byId('deviceUpdated').textContent = 'Sem resposta do servidor';
            } finally {
                emVoo = false;
                if (!document.hidden && abaAtiva()) agendar(proximo);
            }
        }

        function definirAberto(aberto) {
            detalhes.classList.toggle('hidden', !aberto);
            btnDetalhes.setAttribute('aria-expanded', String(aberto));
            btnDetalhes.querySelector('span').textContent = aberto ? 'Ocultar detalhes' : 'Detalhes';
            try { localStorage.setItem(CHAVE_ABERTO, aberto ? '1' : '0'); } catch (_) { /* sem storage */ }
            if (aberto && ultimo) render(ultimo);
        }

        btnDetalhes.addEventListener('click', () => definirAberto(detalhes.classList.contains('hidden')));
        let abertoAntes = false;
        try { abertoAntes = localStorage.getItem(CHAVE_ABERTO) === '1'; } catch (_) { /* sem storage */ }
        definirAberto(abertoAntes);

        document.addEventListener('visibilitychange', () => {
            if (document.hidden) { clearTimeout(timer); timer = null; } else { atualizar(); }
        });
        // Este listener roda antes do que troca a aba ativa: deixa a troca acontecer.
        const btnAba = byId('tabBtnAnalyze');
        if (btnAba) btnAba.addEventListener('click', () => setTimeout(atualizar, 0));
        atualizar();
    }

    /** Banner não-modal para feedback rápido (sem usar alert nativo). */
    function _showSystemBanner(text, kind = 'info') {
        const existing = document.getElementById('systemBanner');
        if (existing) existing.remove();
        const div = document.createElement('div');
        div.id = 'systemBanner';
        div.className = `system-banner ${kind}`;
        div.textContent = text;
        document.body.appendChild(div);
        return div;
    }

    /** PID do processo servidor atual (via /api/system/ping), ou null. */
    async function _pidDoServidor() {
        try {
            const r = await fetch('/api/system/ping', { cache: 'no-store' });
            if (!r.ok) return null;
            const data = await r.json();
            return data.pid ?? null;
        } catch (_) { return null; }
    }

    /**
     * Aguarda o servidor responder /api/system/ping. Resolve quando vivo.
     * Com `pidAnterior`, só conta o ping de OUTRO processo: o antigo ainda
     * responde por ~1s depois de aceitar o restart (antes a página recarregava
     * nesse intervalo e caía no servidor já saindo).
     */
    async function _waitForServerBack(maxSeconds = 30, pidAnterior = null) {
        const start = Date.now();
        while ((Date.now() - start) / 1000 < maxSeconds) {
            try {
                const r = await fetch('/api/system/ping', { cache: 'no-store' });
                if (r.ok) {
                    const data = await r.json().catch(() => ({}));
                    if (pidAnterior == null || data.pid == null || data.pid !== pidAnterior) return true;
                }
            } catch (_) { /* ainda offline */ }
            await new Promise(res => setTimeout(res, 700));
        }
        return false;
    }

    /**
     * POST /api/system/{acao} (shutdown | restart) respeitando as recusas do backend.
     *
     * Etapa 3 (frontend#4 / services-misc#3): os handlers ignoravam `r.ok` — o 409
     * da guarda R3 (há tarefas em andamento) ou um 401/403 (ADMIN_TOKEN / acesso
     * remoto) viravam "Servidor encerrado" ou "Servidor de volta!" com o servidor
     * no ar. Agora: 409 → mostra `detail.message` + `hint` e pergunta se deve
     * forçar (reenvia com `?force=true`); 401/403/outros → mostra o erro.
     * Devolve `{ok: true, data}` quando o servidor ACEITOU (ou a conexão caiu antes
     * da resposta — no desligamento, o caminho feliz) e `{ok: false, msg}` quando recusou.
     */
    async function _postSystemAction(acao, verbo) {
        let force = false;
        for (;;) {
            let r;
            try {
                r = await fetch(`/api/system/${acao}${force ? '?force=true' : ''}`, { method: 'POST' });
            } catch (_) {
                return { ok: true, data: {} };  // o processo caiu antes de responder
            }
            const data = await r.json().catch(() => ({}));
            if (r.ok) return { ok: true, data };
            const det = (data && data.detail) || {};
            const msg = (typeof det === 'string') ? det : (det.message || `HTTP ${r.status}`);
            if (r.status === 409 && !force) {
                const dica = (typeof det === 'object' && det.hint) ? `\n\n${det.hint}` : '';
                if (window.confirm(`${msg}${dica}\n\n${verbo} mesmo assim (force)? ` +
                                   'As tarefas em andamento serão interrompidas.')) {
                    force = true;
                    continue;
                }
                return { ok: false, msg: `${msg} Nada foi feito: o servidor continua no ar.` };
            }
            return { ok: false, msg: `Não foi possível ${verbo.toLowerCase()} o servidor: ${msg}` };
        }
    }

    if (shutdownServerBtn) {
        shutdownServerBtn.addEventListener('click', async () => {
            if (!window.confirm(
                'Desligar o servidor NeuralRepo?\n\n' +
                '• O modelo Ollama será descarregado da VRAM\n' +
                '• Para reabrir, execute iniciar_servidor.bat'
            )) return;
            shutdownServerBtn.disabled = true;
            restartServerBtn && (restartServerBtn.disabled = true);
            const banner = _showSystemBanner('Desligando servidor...', 'warn');
            const res = await _postSystemAction('shutdown', 'Desligar');
            if (!res.ok) {
                banner.textContent = res.msg;
                banner.classList.add('err');
                shutdownServerBtn.disabled = false;
                restartServerBtn && (restartServerBtn.disabled = false);
                return;
            }
            banner.textContent = res.data.message || 'Servidor encerrado. Pode fechar esta aba.';
            banner.classList.add('ok');
        });
    }

    if (restartServerBtn) {
        restartServerBtn.addEventListener('click', async () => {
            if (!window.confirm(
                'Reiniciar o servidor NeuralRepo?\n\n' +
                '• O modelo Ollama será descarregado da VRAM\n' +
                '• O .env será relido na inicialização\n' +
                '• Esta página será recarregada em ~10s'
            )) return;
            shutdownServerBtn && (shutdownServerBtn.disabled = true);
            restartServerBtn.disabled = true;
            const banner = _showSystemBanner('Reiniciando servidor...', 'warn');
            const pidAntes = await _pidDoServidor();
            const res = await _postSystemAction('restart', 'Reiniciar');
            if (!res.ok) {
                banner.textContent = res.msg;
                banner.classList.add('err');
                shutdownServerBtn && (shutdownServerBtn.disabled = false);
                restartServerBtn.disabled = false;
                return;
            }
            banner.textContent = 'Aguardando servidor voltar...';
            const alive = await _waitForServerBack(45, pidAntes);
            if (alive) {
                banner.textContent = 'Servidor de volta! Recarregando página...';
                banner.classList.add('ok');
                setTimeout(() => window.location.reload(), 800);
            } else {
                banner.textContent = 'Timeout: o servidor não voltou em 45s. ' +
                    'Verifique o terminal e tente iniciar_servidor.bat manualmente.';
                banner.classList.add('err');
                shutdownServerBtn && (shutdownServerBtn.disabled = false);
                restartServerBtn.disabled = false;
            }
        });
    }
    // ══════ Referências aos Elementos Globais da Interface ══════
    // Botão que dispara a análise da URL do repositório
    const analyzeBtn = document.getElementById('analyzeBtn');
    // Campo de entrada de texto para a URL do GitHub
    const repoUrlInput = document.getElementById('repoUrl');
    // Container que exibe o estado de carregamento/spinner
    const loadingState = document.getElementById('loadingState');
    // Elemento de texto dentro do loading para mensagens dinâmicas
    const loadingText = document.getElementById('loadingText');
    // Painel principal que exibe os resultados detalhados da análise
    const resultDashboard = document.getElementById('resultDashboard');
    // Botão para reavaliar todos os repositórios salvos no histórico
    const updateAllBtn = document.getElementById('updateAllBtn');
    // Spinner específico para a operação de atualização em lote
    const updateLoading = document.getElementById('updateLoading');
    // Container da lista de itens do histórico
    const historyList = document.getElementById('historyList');
    // Mensagem exibida quando o histórico está vazio
    const statusListBody = document.getElementById('statusListBody');

    // Elementos da Barra de Progresso Real
    const progressBar = document.getElementById('progressBar');
    const progressPercent = document.getElementById('progressPercent');
    const progressETA = document.getElementById('progressETA');
    let progressTimer = null; // Armazena o intervalo de polling
    let activeFlowBtn = null; // Botão do fluxo dono do progressTimer atual
    // Cancela o polling em andamento e reabilita o botão do fluxo anterior,
    // evitando que ele fique preso em `disabled` quando um novo fluxo reusa o
    // progressTimer global (a callback que o reabilitaria nunca mais executa).
    // É também o encerramento de TODO fluxo (ramos concluído/erro): um
    // clearInterval solto deixava `activeFlowBtn` setado e a guarda de
    // startLocalScan recusava o scan local até recarregar a página.
    function stopActiveFlow() {
        if (progressTimer) clearInterval(progressTimer);
        progressTimer = null;
        if (activeFlowBtn) { activeFlowBtn.disabled = false; activeFlowBtn = null; }
    }

    /**
     * Etapa 3 (data-routers#17): status de GET /api/status/{id} que ENCERRAM um
     * fluxo sem resultado. Além de 'error': 'cancelled' (DELETE /api/status/{id} —
     * botão "Cancelar análise") e 'interrupted' (o servidor reiniciou com a tarefa
     * em andamento — recover_interrupted_tasks). Os pollers só conheciam
     * 'completed'/'error' e seguiam consultando para sempre, com spinner, ETA e o
     * botão do fluxo travados até recarregar a página.
     */
    function statusEncerraSemResultado(status) {
        return status === 'error' || status === 'cancelled' || status === 'interrupted';
    }

    /**
     * Texto do aviso de encerramento; `prefixoErro` rotula o 'error' de cada fluxo e
     * `erroPadrao` substitui um `error` vazio.
     *
     * Duas falhas comuns chegam do backend em texto técnico e ganham uma frase
     * simples: o Ollama fora do ar ('conexao recusada em <host>', do
     * OllamaProvider) vem primeiro, com o erro original como detalhe; a falta de
     * internet na coleta do repositório ('Não foi possível acessar <url>', do
     * github_scanner) ganha uma dica no fim.
     */
    function mensagemDeEncerramento(taskLog, prefixoErro, erroPadrao = 'erro desconhecido') {
        if (taskLog.status === 'cancelled') {
            return 'Cancelado pelo usuário.' + (taskLog.message ? `\n${taskLog.message}` : '');
        }
        if (taskLog.status === 'interrupted') {
            return 'Tarefa interrompida: ' + (taskLog.error || 'o servidor reiniciou durante a execução.') +
                '\nInicie-a novamente.';
        }
        const erro = String(taskLog.error || erroPadrao);
        const hostsSemResposta = [...new Set(
            [...erro.matchAll(/conexao recusada em ([^\s;|,]+)/g)].map(m => m[1]))];
        if (hostsSemResposta.length) {
            return `${prefixoErro}: O Ollama não respondeu em ${hostsSemResposta.join(', ')}: ` +
                `confira se ele está aberto.\n\nDetalhe: ${erro}`;
        }
        if (erro.includes('Não foi possível acessar')) {
            return `${prefixoErro}: ${erro}\nSem internet? Offline, use a aba Skills.`;
        }
        return `${prefixoErro}: ${erro}`;
    }

    /**
     * GET /api/status/{id} para os pollers. 404 = a tarefa não existe mais no
     * servidor (limpeza das tarefas antigas): vira um 'interrupted' em vez de ser
     * ignorado a cada tick para sempre. Outra falha HTTP → null (tenta no próximo tick).
     */
    async function lerStatusTarefa(taskId) {
        const res = await fetch(`/api/status/${taskId}`);
        if (res.status === 404) {
            return { status: 'interrupted', progress: 0, message: '', result: null,
                     error: 'a tarefa não existe mais no servidor (expirou ou o servidor foi reiniciado).' };
        }
        if (!res.ok) return null;
        return res.json();
    }

    /**
     * Atualiza a barra de progresso visual (preenchimento + número da %) de forma
     * uniforme em todos os fluxos de polling (análise, scan, busca proativa,
     * roadmaps, push de sugestões, reversa).
     *
     * Centraliza o tratamento defensivo: o backend pode enviar `progress` como
     * undefined/null no primeiro tick — sem o guard `|| 0` a barra receberia
     * `width: "undefined%"` e ficaria vazia. Também limita ao intervalo 0–100.
     *
     * @param {number} progress  Porcentagem 0-100 vinda de active_tasks[task_id].progress
     * @param {string} [message] Texto opcional para o #loadingText (já confiável; não-HTML)
     */
    function updateProgressUI(progress, message) {
        // Converte para número e protege contra NaN/undefined/null
        const pct = Math.max(0, Math.min(100, Math.round(Number(progress) || 0)));
        if (progressBar) progressBar.style.width = `${pct}%`;
        if (progressPercent) progressPercent.textContent = `${pct}%`;
        // O backend já controla a mensagem; só atualiza se vier algo.
        // Escape centralizado: a mensagem pode embutir nome/URL de repo derivado
        // do input do usuário (app.py:596/898/1083), então tratamos como não-HTML
        // — alinhado ao fluxo Reversa (linha ~2064), que já usa escHtml(s.message).
        if (message != null && loadingText) loadingText.innerHTML = escHtml(message);
        return pct;
    }
    // Badge que exibe o total de repositórios analisados
    const historyCount = document.getElementById('historyCount');

    // Elementos da Área de Upload de Arquivos
    // Zona de arraste e clique para envio de arquivos
    const uploadZone = document.getElementById('uploadZone');
    // Input de arquivo oculto disparado programaticamente
    const fileInput = document.getElementById('fileInput');
    // Container de resultados parciais encontrados em um arquivo
    const fileResults = document.getElementById('fileResults');
    // Título do painel de resultados de arquivo
    const fileResultsTitle = document.getElementById('fileResultsTitle');
    // Corpo do painel onde os itens de arquivo são injetados
    const fileResultsBody = document.getElementById('fileResultsBody');
    // Botão para fechar o painel de resultados de arquivo
    const closeFileResults = document.getElementById('closeFileResults');

    // Elementos do Seletor de Projetos Locais
    // Menu drop-down com os nomes dos projetos em PROJECTS_PATH
    const projectSelect = document.getElementById('projectSelect');
    // Botão para iniciar o escaneamento do projeto selecionado
    const scanProjectBtn = document.getElementById('scanProjectBtn');

    // Elementos da Engenharia Reversa de Programa Local (Sprint 47 — v1.1)
    // Campo de caminho da pasta de instalação a ser analisada
    const localPathInput = document.getElementById('localPathInput');
    // Botão que dispara a análise reversa local
    const localScanBtn = document.getElementById('localScanBtn');
    // Área de status/progresso do scan local
    const localScanStatus = document.getElementById('localScanStatus');

    // Seletor de Programas Instalados (2026-06-11) — lista os programas da
    // máquina e dispara a Eng. Reversa reusando o fluxo de startLocalScan.
    const loadProgramsBtn = document.getElementById('loadProgramsBtn');
    const programsFilterWrapper = document.getElementById('programsFilterWrapper');
    const programsFilterInput = document.getElementById('programsFilterInput');
    const installedProgramsList = document.getElementById('installedProgramsList');
    const installedProgramsStatus = document.getElementById('installedProgramsStatus');
    let _installedProgramsCache = [];

    // Elementos da Seção de Skills de IA
    // Botão para varrer projetos em busca de novas skills
    const scanSkillsBtn = document.getElementById('scanSkillsBtn');
    // Botão para reanalisar todas as skills do histórico
    const updateSkillsBtn = document.getElementById('updateSkillsBtn');
    // Spinner para operações com skills
    const skillsLoading = document.getElementById('skillsLoading');
    // Texto informativo do loading de skills
    const skillsLoadingText = document.getElementById('skillsLoadingText');
    // Container da lista de cards de skills
    const skillsList = document.getElementById('skillsList');
    // Estado vazio para a aba de skills
    const emptySkills = document.getElementById('emptySkills');
    // Badge que exibe o total de skills cadastradas
    const skillsCount = document.getElementById('skillsCount');

    // Elementos da Seção de Descoberta Proativa
    const filterMinStars = document.getElementById('filterMinStars');
    const filterTema = document.getElementById('filterTema');
    const proactiveSearchBtn = document.getElementById('proactiveSearchBtn');
    const processRoadmapsBtn = document.getElementById('processRoadmapsBtn');
    const proactivePushBtn = document.getElementById('proactivePushBtn');


    const discoveryResults = document.getElementById('discoveryResults');
    const discoveryResultsBody = document.getElementById('discoveryResultsBody');
    const closeDiscoveryResults = document.getElementById('closeDiscoveryResults');

    // Elementos do Dashboard de Resultados Detalhados
    // Nome do repositório/skill no resultado
    const rRepoName = document.getElementById('rRepoName');
    // Badge de classificação de risco (baixo, médio, alto)
    const rRiskBadge = document.getElementById('rRiskBadge');
    // Texto da descrição simplificada do propósito
    const rDescription = document.getElementById('rDescription');
    // Status booleano de segurança (Sim/Não)
    const rIsSafe = document.getElementById('rIsSafe');
    // Parágrafo com as observações técnicas de segurança
    const rSecurityObs = document.getElementById('rSecurityObs');
    // Texto sobre a aplicabilidade nos projetos locais do usuário
    const rApplicability = document.getElementById('rApplicability');
    // Orientações sobre cuidados necessários na implementação
    const rCare = document.getElementById('rCare');

    // ══════ Lógica do Sistema de Abas (Tabs) ══════
    // Seleciona todos os botões de controle de aba
    const tabBtns = document.querySelectorAll('.tab-btn');
    // Seleciona todas as seções de conteúdo das abas
    const tabContents = document.querySelectorAll('.tab-content');

    // Adiciona evento de clique para alternância entre as abas
    tabBtns.forEach(btn => {
        btn.addEventListener('click', () => {
            // Remove a classe ativa de todos os botões
            tabBtns.forEach(b => b.classList.remove('active'));
            // Remove a classe ativa de todos os conteúdos
            tabContents.forEach(c => c.classList.remove('active'));
            // Adiciona a classe ativa apenas no botão clicado
            btn.classList.add('active');
            // Exibe a seção de conteúdo correspondente ao dataset do botão
            document.getElementById(btn.dataset.tab).classList.add('active');
            // Carrega dinamicamente o histórico se a aba for aberta
            if (btn.dataset.tab === 'historyTab') loadHistory();
            // Carrega dinamicamente as skills se a aba for aberta
            if (btn.dataset.tab === 'skillsTab') loadSkillsHistory();
            // Sprint 25 (Bloco 2): inicializa a tab de busca
            if (btn.dataset.tab === 'searchTab') initSearchTab();
            if (btn.dataset.tab === 'conexoesTab') initConexoes();
            if (btn.dataset.tab === 'llmTab') {
                loadLlmProviders();
                const refreshBtn = document.getElementById('llmRefreshBtn');
                if (refreshBtn && !refreshBtn._wired) {
                    refreshBtn._wired = true;
                    refreshBtn.addEventListener('click', () => loadLlmProviders());
                }
            }
        });
    });

    // ══════════════════════════════════════════════════════════
    // Sprint 25 (Bloco 2): Tab Busca cross-repo
    // ══════════════════════════════════════════════════════════
    function initSearchTab() {
        const emptyState = document.getElementById('searchEmptyState');
        const hitsList = document.getElementById('searchHitsList');
        if (hitsList && hitsList.children.length === 0 && emptyState) {
            emptyState.classList.remove('hidden');
        }
        feather.replace();
    }

    // Filtro da aba LLM: o nome do provedor está em `allowed_providers`, a lista
    // dos permitidos no momento? Sem o campo na resposta, vale para todos, para
    // a aba não esconder nada por engano.
    function llmSoOsPermitidos(data) {
        const lista = Array.isArray(data.allowed_providers) ? data.allowed_providers : null;
        if (!lista) return () => true;
        const permitidos = new Set(lista.map(n => String(n).trim().toLowerCase()));
        return nome => permitidos.has(String(nome || '').trim().toLowerCase());
    }

    // Número vindo da resposta, para entrar no HTML dos cards: o que não for
    // número vira 0.
    function llmNumero(valor) {
        const n = Number(valor);
        return Number.isFinite(n) ? n : 0;
    }

    /**
     * Sprint 34.A: carrega painel LLM Providers
     *
     * GET /api/llm/providers retorna `providers[]` (com `usage` e `circuit`)
     * + `active_chain` + `order_configured`. Esta função renderiza:
     *  - Pílulas mostrando a cadeia de fallback ativa
     *  - Cards por provider com: status, latência, estatísticas, circuit state
     *
     * A aba mostra só os provedores permitidos no momento, os de
     * `allowed_providers`: com a nuvem desligada (o padrão), o Ollama e o
     * LM Studio; com a nuvem permitida na aba Conexões, também os de nuvem
     * permitidos. O filtro vale para os cards e para as pílulas da cadeia.
     */
    async function loadLlmProviders() {
        const list = document.getElementById('llmProvidersList');
        const chainBadge = document.getElementById('llmChainBadge');
        if (!list || !chainBadge) return;

        list.innerHTML = '<div style="grid-column:1/-1;text-align:center;padding:30px;opacity:0.6;">Carregando...</div>';

        try {
            const r = await fetch('/api/llm/providers');
            if (!r.ok) throw new Error(`HTTP ${r.status}`);
            const data = await r.json();

            const permitido = llmSoOsPermitidos(data);

            // Pílulas da chain ativa
            const chain = (data.active_chain || []).filter(permitido);
            chainBadge.innerHTML = '<strong style="font-size:0.75rem;text-transform:uppercase;opacity:0.7;">Cadeia ativa: </strong>' +
                chain.map((c, i) =>
                    `<span class="llm-chain-pill">${i + 1}. ${escHtml(c)}</span>` +
                    (i < chain.length - 1 ? ' <span style="opacity:0.4">→</span>' : '')
                ).join('');

            // Cards por provider, com o aviso de modelos ausentes acima deles
            const cards = (data.providers || []).filter(p => p && permitido(p.name))
                .map(p => renderLlmProviderCard(p)).join('');
            list.innerHTML = avisoDeModelos(data.models_validation) +
                (cards || '<div style="opacity:0.5;">Nenhum provedor em uso.</div>');
            if (typeof feather !== 'undefined') feather.replace();
        } catch (e) {
            list.innerHTML = `<div style="color:#ff8585;padding:20px;">Erro ao carregar: ${escHtml(e.message)}</div>`;
        }
    }

    /**
     * Aviso de modelos ausentes, acima dos cards da aba LLM. Vem de
     * `models_validation` (GET /api/llm/providers): a conferência de MODELO_ANALISE
     * e MODELO_BUSCA contra os hosts Ollama, feita no boot e a cada troca na aba
     * Conexões (services/model_validator.py). Sem problema, ou antes de a
     * conferência terminar, devolve ''. Os nomes vêm do .env e do Ollama, por
     * isso passam por escHtml.
     */
    function avisoDeModelos(validacao) {
        if (!validacao || validacao.all_ok !== false) return '';
        const inicio = '<div id="llmModelsWarning" class="llm-provider-circuit" role="status" ' +
            'style="grid-column:1/-1;margin-top:0;font-size:0.82rem;">';
        // Sem host no ar, todo modelo sai como ausente: o aviso certo é outro.
        if (Array.isArray(validacao.hosts_alive) && validacao.hosts_alive.length === 0) {
            return inicio + '<strong>⚠️ A conferência dos modelos não encontrou nenhum host Ollama no ar.</strong></div>';
        }
        const ausentes = [];
        const noLugar = [];
        const variaveis = [];
        for (const sub of [validacao.analise, validacao.busca]) {
            if (!sub) continue;
            const faltando = Array.isArray(sub.missing) ? sub.missing : [];
            const trocados = Object.entries(sub.partial_fallback || {});
            if (!faltando.length && !trocados.length) continue;
            ausentes.push(...faltando);
            noLugar.push(...trocados.map(([pedido, usado]) => `${pedido} → ${usado}`));
            if (sub.label) variaveis.push(sub.label);
        }
        if (!ausentes.length && !noLugar.length) return '';
        const linhas = [];
        if (ausentes.length) linhas.push(`Modelos ausentes: ${escHtml(ausentes.join(', '))}.`);
        if (noLugar.length) linhas.push(`Em uso no lugar: ${escHtml(noLugar.join('; '))}.`);
        const vars = (variaveis.length ? variaveis : ['MODELO_ANALISE']).map(v => `<code>${escHtml(v)}</code>`);
        linhas.push(`Rode <code>ollama pull &lt;modelo&gt;</code> ou ajuste ${vars.join(' ou ')} no .env.`);
        return inicio + '<strong>⚠️ Modelos configurados que não estão no Ollama</strong><br/>' +
            linhas.join('<br/>') + '</div>';
    }

    function renderLlmProviderCard(p) {
        const isOpen = p.circuit && p.circuit.is_open;
        let cls = 'llm-provider-card';
        if (isOpen) cls += ' circuit-open';
        else if (p.configured && p.available) cls += ' available';
        else cls += ' unavailable';

        const u = p.usage || {};
        const c = p.circuit || {};
        // Os números da resposta passam por llmNumero, e os textos, por escHtml:
        // nenhum valor do servidor entra no HTML do card como veio.
        const calls = llmNumero(u.calls);
        const successRate = calls > 0 ? Math.round((llmNumero(u.success) / calls) * 100) : 0;
        const latencia = llmNumero(p.latency_ms);
        const falhasSeguidas = llmNumero(c.consecutive_fatal);

        // O Ollama e o LM Studio são os provedores locais e não usam chave: sem
        // configuração, o que falta é o servidor deles responder.
        const local = ['ollama', 'lmstudio'].includes(String(p.name || '').toLowerCase());
        let statusLabel = 'Configurado: ' + (p.configured ? '✓' : '✗');
        if (!p.configured) statusLabel += local ? ' (o servidor não respondeu)' : ' (sem API key)';
        else if (!p.available) statusLabel += ' / Indisponível';
        else statusLabel += ' / Disponível';

        let circuitBlock = '';
        if (isOpen) {
            circuitBlock = `
                <div class="llm-provider-circuit">
                    <strong>⚠️ Circuit-breaker aberto</strong> — pulando este provider por ${llmNumero(c.cooldown_remaining_s)}s.<br/>
                    <small style="opacity:0.8;">Motivo: ${escHtml(c.last_reason || 'desconhecido')}</small>
                </div>
            `;
        } else if (falhasSeguidas > 0) {
            circuitBlock = `<div class="llm-provider-circuit" style="background:rgba(255,189,46,0.05);">
                ${falhasSeguidas} falha(s) seguida(s) — circuit fechará se atingir 2.</div>`;
        }

        return `
            <div class="${cls}">
                <h3>${escHtml(p.name)}</h3>
                <div style="font-size:0.78rem;opacity:0.8;margin-bottom:4px;">${escHtml(statusLabel)}</div>
                ${latencia ? `<div style="font-size:0.72rem;opacity:0.6;">Latência ping: ${latencia}ms</div>` : ''}
                <div class="llm-provider-stats">
                    <div class="label">Total calls</div><div class="value">${calls}</div>
                    <div class="label">Sucessos</div><div class="value" style="color:#86efac;">${llmNumero(u.success)}</div>
                    <div class="label">Falhas</div><div class="value" style="color:#ff8585;">${llmNumero(u.failed)}</div>
                    <div class="label">Taxa de sucesso</div><div class="value">${successRate}%</div>
                    <div class="label">Fallback acionado</div><div class="value">${llmNumero(u.fallback_triggered)}</div>
                    <div class="label">Último modelo</div><div class="value" style="font-size:0.7rem;">${escHtml(u.last_model || '—')}</div>
                </div>
                ${circuitBlock}
            </div>
        `;
    }

    // ════════════════════════════════════════════════════════════════════
    // Aba Conexões: onde a inferência roda (host local ou um dispositivo
    // remoto pela Tailscale) e chaves do OpenRouter salvas.
    //
    // O estado vem de GET /api/conexoes; cada ação chama a rota dela e recebe o
    // estado novo inteiro, que é redesenhado. A janela "Host remoto pela
    // Tailscale" edita a lista de dispositivos só na tela e grava tudo de uma
    // vez, ao salvar, em PUT /api/conexoes/tailscale. A chave do OpenRouter só
    // trafega na ida (POST/PUT): o servidor devolve apenas a máscara. O que vem
    // do usuário ou do servidor (nomes, endereços, mensagens) vai para a tela
    // com escapeHtml ou textContent.
    // ════════════════════════════════════════════════════════════════════
    let conexoesIniciada = false;
    let conexoesEstado = null;        // último estado recebido do servidor
    let conexoesCarga = null;         // GET /api/conexoes em andamento (promessa), ou null
    // Quantos estados devolvidos por ações (Usar, Salvar, host local...) já
    // foram desenhados. Uma carga pedida antes de um deles pode chegar depois
    // com o estado de antes da ação (o servidor lê o arquivo e só então resolve
    // os nomes, o que pode levar 1 s): essa carga não é desenhada.
    let conexoesAcoesDesenhadas = 0;

    async function conexoesApi(metodo, url, corpo) {
        const opcoes = { method: metodo, headers: {} };
        if (corpo !== undefined) {
            opcoes.headers['Content-Type'] = 'application/json';
            opcoes.body = JSON.stringify(corpo);
        }
        let res;
        try {
            res = await fetch(url, opcoes);
        } catch (_) {
            // Sem resposta nenhuma (servidor parado, rede): o navegador só diz
            // "Failed to fetch", em inglês e sem explicação.
            throw new Error('O servidor não respondeu. Confira se ele está rodando e tente de novo.');
        }
        let dados = null;
        try { dados = await res.json(); } catch (_) { dados = null; }
        if (!res.ok) {
            const d = dados && dados.detail;
            const msg = typeof d === 'string' ? d
                : (d && d.message) || (Array.isArray(d) ? 'Dados inválidos.' : `HTTP ${res.status}`);
            const erro = new Error(msg);
            erro.status = res.status;
            throw erro;
        }
        return dados;
    }

    // `origem` marca as mensagens que saem sozinhas quando deixam de valer: a
    // do arquivo ilegível ('arquivo'), a da carga que falhou ('carga') e o
    // aviso de espera da janela ('abrindo'). Qualquer outra mensagem toma o
    // lugar delas.
    function conexoesMensagem(texto, tipo, origem) {
        const el = document.getElementById('conexoesStatus');
        if (!el) return;
        el.textContent = texto || '';
        el.className = 'conexoes-status' + (tipo ? ` ${tipo}` : '');
        if (origem) el.dataset.origem = origem;
        else delete el.dataset.origem;
    }

    function conexoesOrigemDaMensagem() {
        const el = document.getElementById('conexoesStatus');
        return (el && el.dataset.origem) || '';
    }

    function conexoesData(iso) {
        if (!iso) return '';
        const d = new Date(iso);
        if (isNaN(d.getTime())) return '';
        return d.toLocaleString('pt-BR', { dateStyle: 'short', timeStyle: 'short' });
    }

    // Endereço de um host remoto para a tela: o ID na Tailscale e a porta. Um
    // host com https (salvo antes da janela, ou o do .env) mostra a URL inteira.
    function conexoesEnderecoDoHost(item) {
        if (!item.endereco || /^https:/i.test(item.url || '')) return item.url || '';
        return `${item.endereco}, porta ${item.porta}`;
    }

    function conexoesItemHtml(item, tipo) {
        const doEnv = item.origem === 'env';
        const ehHost = tipo === 'hosts';
        const valor = ehHost ? conexoesEnderecoDoHost(item) : item.mascara;
        const datas = [];
        if (item.criado_em) datas.push(`Adicionado em ${conexoesData(item.criado_em)}`);
        if (item.usado_em) datas.push(`último uso em ${conexoesData(item.usado_em)}`);
        if (doEnv) datas.push('definido no arquivo .env (edite lá)');
        const selos = [
            item.em_uso ? '<span class="conexao-selo em-uso">Em uso</span>' : '',
            item.nome_automatico ? '<span class="conexao-selo">nome automático</span>' : '',
            doEnv ? '<span class="conexao-selo">.env</span>' : '',
        ].join('');
        const id = escapeHtml(item.id);
        const idNome = `conexoesNome-${tipo}-${id}`;  // o nome do item descreve os botões dele
        // Host remoto: só Usar e Testar aqui; editar e remover ficam na janela da
        // Tailscale. O item do .env só se edita no próprio arquivo.
        const editavel = !doEnv && !ehHost;
        const botao = (acao, texto, classe = 'action-btn') =>
            `<button type="button" class="${classe}" data-acao="${acao}" data-id="${id}" aria-describedby="${idNome}">${texto}</button>`;
        const botoes = [
            item.em_uso ? '' : botao('usar', 'Usar'),
            ehHost ? botao('testar', 'Testar') : '',
            editavel ? botao('editar', 'Editar') : '',
            editavel ? botao('apagar', 'Apagar', 'action-btn conexao-apagar') : '',
        ].join('');
        const edicao = editavel ? `
            <div class="conexao-edicao hidden" data-edicao="${id}">
                <input class="search-regex-input" data-campo="valor" type="password" maxlength="300" autocomplete="new-password" placeholder="Nova chave (vazio mantém a atual)" aria-label="Nova chave">
                <input class="search-regex-input" data-campo="nome" maxlength="60" value="${item.nome_automatico ? '' : escapeHtml(item.nome)}" placeholder="Nome (vazio: o sistema preenche)" aria-label="Nome">
                <button type="button" class="primary-btn" data-acao="salvar" data-id="${id}">Salvar</button>
                <button type="button" class="action-btn" data-acao="cancelar" data-id="${id}">Cancelar</button>
            </div>` : '';
        return `
            <div class="conexao-item${item.em_uso ? ' em-uso' : ''}" data-id="${id}">
                <div class="conexao-linha">
                    <div class="conexao-principal">
                        <div><strong class="conexao-nome" id="${idNome}">${escapeHtml(item.nome)}</strong> ${selos}</div>
                        <div class="conexao-valor">${escapeHtml(valor)}</div>
                        <div class="conexao-datas">${escapeHtml(datas.join(' · '))}</div>
                    </div>
                    <div class="conexao-acoes">${botoes}</div>
                </div>
                ${edicao}
                <div class="conexoes-resultado" data-resultado="${id}" data-url="${escapeHtml(item.url || '')}"></div>
            </div>`;
    }

    // A lista é redesenhada a cada estado recebido, inclusive nas cargas (a
    // janela da Tailscale recarrega a cada abertura). O que o usuário tem aberto
    // nela não pode sumir: as edições abertas, com o que foi digitado, o foco
    // (com a seleção do texto) e o resultado do "Testar" de cada item, inclusive
    // o "Testando..." de um teste em andamento, voltam depois do redesenho, no
    // item de mesmo id.
    // `fecharEdicao` é o id de uma edição que acabou de ser salva: ela fecha.
    function conexoesGuardarLista(el, fecharEdicao) {
        const ativo = el.contains(document.activeElement) ? document.activeElement : null;
        const itemAtivo = ativo ? ativo.closest('.conexao-item') : null;
        const foco = itemAtivo ? {
            id: itemAtivo.dataset.id, campo: ativo.dataset.campo, acao: ativo.dataset.acao,
            inicio: ativo.selectionStart, fim: ativo.selectionEnd,
        } : null;
        const edicoes = [...el.querySelectorAll('.conexao-edicao:not(.hidden)')]
            .filter(d => d.dataset.edicao !== fecharEdicao)
            .map(d => ({
                id: d.dataset.edicao,
                campos: [...d.querySelectorAll('input[data-campo]')].map(c => [c.dataset.campo, c.value]),
            }));
        const resultados = [...el.querySelectorAll('.conexoes-resultado')]
            .filter(r => r.textContent || r.dataset.testando)
            .map(r => ({
                id: r.dataset.resultado, url: r.dataset.url || '', texto: r.textContent,
                tipo: ['ok', 'erro', 'aviso'].find(t => r.classList.contains(t)) || '',
                testando: !!r.dataset.testando,
            }));
        return { foco, edicoes, resultados };
    }

    // Elemento do resultado do "Testar" do item `id` numa lista do painel.
    function conexoesResultadoDoItem(el, id) {
        return [...el.querySelectorAll('.conexoes-resultado')].find(r => r.dataset.resultado === id) || null;
    }

    function conexoesRestaurarLista(el, guardado) {
        const itemDe = id => [...el.querySelectorAll('.conexao-item')].find(i => i.dataset.id === id);
        for (const ed of guardado.edicoes) {
            const edicao = itemDe(ed.id) && itemDe(ed.id).querySelector('.conexao-edicao');
            if (!edicao) continue;  // o item saiu da lista (apagado em outra aba)
            edicao.classList.remove('hidden');
            for (const [campo, valor] of ed.campos) {
                const input = edicao.querySelector(`input[data-campo="${campo}"]`);
                if (input) input.value = valor;
            }
        }
        for (const res of guardado.resultados) {
            const alvo = conexoesResultadoDoItem(el, res.id);
            if (!alvo) continue;
            // O endereço do item mudou (salvo pela janela): o resultado era do
            // endereço antigo e não volta.
            if ((alvo.dataset.url || '') !== res.url) continue;
            conexoesResultado(alvo, res.texto, res.tipo);
            // Teste em andamento: a marca volta, e a resposta acha este elemento.
            if (res.testando) alvo.dataset.testando = '1';
        }
        const f = guardado.foco;
        const item = f ? itemDe(f.id) : null;
        if (!item) return;
        const alvo = [...item.querySelectorAll('input[data-campo], button[data-acao]')].find(c => f.campo
            ? c.dataset.campo === f.campo : c.dataset.acao === f.acao);
        if (!alvo || alvo.closest('.hidden')) return;
        alvo.focus();
        if (f.campo && typeof f.inicio === 'number') {
            try { alvo.setSelectionRange(f.inicio, f.fim); } catch (_) { /* campo sem seleção */ }
        }
    }

    function conexoesRenderLista(idLista, itens, tipo, vazio, fecharEdicao) {
        const el = document.getElementById(idLista);
        if (!el) return;
        const guardado = conexoesGuardarLista(el, fecharEdicao);
        el.innerHTML = itens && itens.length
            ? itens.map(i => conexoesItemHtml(i, tipo)).join('')
            : `<p class="conexoes-vazio">${escapeHtml(vazio)}</p>`;
        conexoesRestaurarLista(el, guardado);
    }

    // Campo de formulário preenchido pelo servidor (o painel "Host local"). Só é
    // regravado se o usuário não o alterou desde a última vez que o servidor o
    // preencheu: uma carga (como a de abrir a janela da Tailscale) não apaga o
    // que ele digitou e ainda não salvou. `forcar` vale para o estado devolvido
    // pela ação do próprio campo (Salvar, Enter e "Restaurar padrão"), que mostra
    // a forma normalizada pelo servidor.
    function conexoesCampoDoServidor(campo, valor, forcar) {
        if (!campo) return;
        const anterior = campo.dataset.renderizado ?? campo.defaultValue;
        if (forcar || campo.value === anterior) campo.value = valor;
        campo.dataset.renderizado = valor;
    }

    // Rádios de "Onde a inferência roda": seguem o servidor. O id "nenhum" é o
    // host local; qualquer outro host em uso (inclusive o do .env) é o remoto.
    // Sem estado (a carga falhou), nenhum dos dois fica marcado.
    function conexoesMarcarModo(e) {
        const local = document.getElementById('conexoesModoLocal');
        const remoto = document.getElementById('conexoesModoRemoto');
        if (!local || !remoto) return;
        const id = e && e.host_remoto_em_uso ? e.host_remoto_em_uso.id : undefined;
        local.checked = id === 'nenhum';
        remoto.checked = typeof id === 'string' && id !== 'nenhum';
    }

    // Linha "Em uso": o host local, ou o dispositivo remoto (nome e endereço) com
    // o host local de reserva. O texto só é trocado quando muda, para o leitor de
    // tela não repetir a linha a cada recarga da aba.
    function conexoesRenderEmUso(e) {
        const el = document.getElementById('conexoesEmUso');
        if (!el) return;
        const local = (e.host_local && e.host_local.nome) || 'Este computador';
        const uso = e.host_remoto_em_uso || {};
        let texto = `Em uso: host local (${local}).`;
        if (uso.url) {
            const item = (e.hosts_remotos || []).find(h => h.em_uso);
            const nome = (item && item.nome) || uso.nome || 'Host remoto';
            const endereco = item ? conexoesEnderecoDoHost(item) : uso.url;
            texto = `Em uso: ${nome} (${endereco}). Se ele não responder, a análise usa o host local (${local}).`;
        }
        if (el.textContent !== texto) el.textContent = texto;
    }

    // `opcoes.forcarLocal`: regrava os campos do painel "Host local" mesmo
    // alterados; `opcoes.fecharEdicao`: id da edição de chave que foi salva.
    function conexoesRender(e, opcoes = {}) {
        conexoesEstado = e;
        conexoesRenderLista('conexoesHosts', e.hosts_remotos, 'hosts',
            'Nenhum dispositivo remoto salvo. Para adicionar um, use "Dispositivos na Tailscale…".',
            opcoes.fecharEdicao);
        conexoesRenderLista('conexoesChaves', e.chaves_openrouter, 'chaves',
            'Nenhuma chave salva.', opcoes.fecharEdicao);
        conexoesMarcarModo(e);
        conexoesRenderEmUso(e);
        const semChave = e.chave_em_uso && e.chave_em_uso.id === 'nenhum';
        const btnChave = document.getElementById('conexoesNenhumaChave');
        if (btnChave) btnChave.disabled = semChave;

        const local = e.host_local || {};
        const urlLocal = document.getElementById('conexoesLocalUrl');
        const nomeLocal = document.getElementById('conexoesLocalNome');
        conexoesCampoDoServidor(urlLocal, local.url_salva || '', opcoes.forcarLocal);
        conexoesCampoDoServidor(nomeLocal, local.nome_salvo || '', opcoes.forcarLocal);
        if (urlLocal) urlLocal.placeholder = local.url || 'http://127.0.0.1:11434';
        if (nomeLocal) nomeLocal.placeholder = `Nome (automático: ${local.nome || 'Este computador'})`;
        const origens = { interface: 'Definido aqui.', env: 'Vem do arquivo .env.', padrao: 'Usando o padrão.' };
        const origemLocal = document.getElementById('conexoesLocalOrigem');
        if (origemLocal) origemLocal.textContent = `Em uso: ${local.url || ''} (${local.nome || ''}). ${origens[local.origem] || ''}`;
        // O host local é sempre este computador. Quando o .env (ou um endereço
        // salvo antes dessa regra) aponta para outra máquina, o servidor ignora
        // o valor e manda o aviso pronto; "Em uso", acima, mostra o que vale.
        const avisoLocal = document.getElementById('conexoesLocalAviso');
        if (avisoLocal) {
            const aviso = local.aviso || '';
            if (avisoLocal.textContent !== aviso) avisoLocal.textContent = aviso;
        }

        const nuvem = document.getElementById('conexoesNuvem');
        if (nuvem) nuvem.checked = !!e.nuvem_permitida;
        const origemNuvem = document.getElementById('conexoesNuvemOrigem');
        if (origemNuvem) {
            origemNuvem.textContent = e.nuvem_permitida
                ? 'Nuvem permitida: com uma chave em uso, o OpenRouter pode receber o código analisado.'
                : 'Somente local: nenhum provedor de nuvem é usado, mesmo com chave salva.'
                  + (e.nuvem_origem === 'env' ? ' (definido pelo LLM_LOCAL_ONLY do .env)'
                     : e.nuvem_origem === 'padrao' ? ' (padrão)' : '');
        }
        // Arquivo de conexões ilegível: o servidor não grava nada nele e roda só
        // com o host local; a mensagem diz como sair disso. Com o estado em
        // mãos, a mensagem do arquivo (o servidor voltou ao normal) e a de uma
        // carga que falhou deixam de valer e saem.
        if (e.erro_arquivo) {
            conexoesMensagem(e.erro_arquivo, 'erro', 'arquivo');
        } else if (['arquivo', 'carga'].includes(conexoesOrigemDaMensagem())) {
            conexoesMensagem('', '');
        }
        if (typeof feather !== 'undefined') feather.replace();
    }

    // Carrega o estado da aba. A promessa fica em conexoesCarga enquanto a
    // resposta não chega (a janela da Tailscale espera por ela antes de abrir)
    // e diz se a carga deu certo.
    function conexoesCarregar() {
        const acoes = conexoesAcoesDesenhadas;
        const carga = (async () => {
            try {
                const e = await conexoesApi('GET', '/api/conexoes');
                if (acoes === conexoesAcoesDesenhadas) conexoesRender(e);
                return true;
            } catch (err) {
                conexoesMensagem(`Não foi possível carregar as conexões: ${err.message}`, 'erro', 'carga');
                return false;
            }
        })();
        conexoesCarga = carga;
        carga.finally(() => { if (conexoesCarga === carga) conexoesCarga = null; });
        return carga;
    }

    // Estado devolvido por uma ação: é o mais novo, e uma carga pedida antes
    // dele não o desfaz (conexoesCarregar).
    function conexoesRenderAcao(e, opcoes = {}) {
        conexoesAcoesDesenhadas += 1;
        conexoesRender(e, opcoes);
    }

    async function conexoesExecutar(promessa, sucesso, opcoes = {}) {
        try {
            conexoesRenderAcao(await promessa, opcoes);
            conexoesMensagem(sucesso, 'ok');
            return true;
        } catch (err) {
            conexoesMensagem(err.message, 'erro');
            // Item que já não existe (apagado em outra aba) ou arquivo ilegível:
            // a lista na tela está velha, então é recarregada do servidor. Devolve
            // null nesse caso, para quem chamou não desfazer o que a recarga mostrou.
            if (err.status === 404 || err.status === 409) {
                await conexoesCarregar();
                return null;
            }
            return false;
        }
    }

    const TAILSCALE_MAX = 50;          // o mesmo limite do servidor (MAX_ITENS)
    const TAILSCALE_PORTA = 11434;     // porta padrão do Ollama
    const TAILSCALE_SO_NOME = 'Coloque só o nome ou o IP; a porta tem campo próprio.';
    // A mesma mensagem do servidor (configuracao_local._MSG_NOME_CURTO).
    const TAILSCALE_NOME_CURTO = 'Use o IP 100.x.y.z ou o nome completo terminado em .ts.net (como '
        + 'mini-pc.tail1234.ts.net). Um nome curto pode ser achado na rede de casa quando a Tailscale '
        + 'está desligada.';
    const TAILSCALE_PORTA_INVALIDA = 'Use uma porta de 1 a 65535.';
    const TAILSCALE_DICA_SEM_RESPOSTA = 'Confira se a Tailscale está ligada nos dois dispositivos '
        + 'e se o Ollama do outro aceita conexões pela Tailscale.';
    const TAILSCALE_FORA = 'Esse nome não aponta para um IP da Tailscale: o tráfego não passaria por ela.';

    function conexoesResultado(alvo, texto, tipo) {
        alvo.textContent = texto;
        alvo.classList.remove('ok', 'erro', 'aviso');
        if (tipo) alvo.classList.add(tipo);
    }

    // Texto do resultado de POST /api/conexoes/testar. Sem `versao` na resposta,
    // o host nem respondeu (tempo esgotado, recusa ou DNS lento), e a dica da
    // Tailscale entra no fim. `na_tailscale` diz se o nome aponta para IPs da
    // Tailscale (null: o nome não foi resolvido, e nada é dito).
    function conexoesTextoDoTeste(r, comNomeSugerido) {
        const partes = [];
        if (r.ok) {
            partes.push(`Respondeu: Ollama ${r.versao} em ${r.url}.`);
            if (comNomeSugerido && r.nome_sugerido) partes.push(`Nome sugerido: ${r.nome_sugerido}.`);
        } else {
            partes.push(`${r.erro} (${r.url})`);
            if (!('versao' in r)) partes.push(TAILSCALE_DICA_SEM_RESPOSTA);
        }
        if (r.na_tailscale === true) partes.push('O endereço é da Tailscale.');
        else if (r.na_tailscale === false) partes.push(TAILSCALE_FORA);
        return partes.join(' ');
    }

    // `alvo` é o elemento que mostra o resultado ou, para um item de uma lista
    // do painel, uma função que o procura de novo. A lista pode ser redesenhada
    // durante o teste (por uma carga, como a de abrir a janela da Tailscale), e
    // o elemento de antes sai da página: a resposta vai para o elemento atual
    // do item.
    async function conexoesTestar(url, alvo, comNomeSugerido = false) {
        const atual = typeof alvo === 'function' ? alvo : () => alvo;
        const inicio = atual();
        if (!inicio || inicio.dataset.testando) return;  // um teste por vez em cada item
        if (!url) { conexoesResultado(inicio, 'Informe o endereço.', 'erro'); return; }
        inicio.dataset.testando = '1';
        conexoesResultado(inicio, 'Testando...', '');
        let texto;
        let tipo;
        try {
            const r = (await conexoesApi('POST', '/api/conexoes/testar', { url })) || {};
            tipo = !r.ok ? 'erro' : (r.na_tailscale === false ? 'aviso' : 'ok');
            texto = conexoesTextoDoTeste(r, comNomeSugerido);
        } catch (err) {
            texto = err.message;
            tipo = 'erro';
        }
        const fim = atual();
        if (!fim) return;  // o item saiu da lista durante o teste (apagado em outra aba)
        // O endereço do item mudou durante o teste: a resposta é do endereço antigo.
        if (fim !== inicio && fim.dataset.url !== undefined && fim.dataset.url !== (inicio.dataset.url || '')) return;
        conexoesResultado(fim, texto, tipo);
        delete fim.dataset.testando;
    }

    async function conexoesClique(ev, tipo) {
        const btn = ev.target.closest('button[data-acao]');
        if (!btn) return;
        const id = btn.dataset.id;
        const acao = btn.dataset.acao;
        const item = btn.closest('.conexao-item');
        const nome = item ? (item.querySelector('.conexao-nome') || {}).textContent : '';
        const base = `/api/conexoes/${tipo}/${encodeURIComponent(id)}`;
        const edicao = item ? item.querySelector('.conexao-edicao') : null;
        if (acao === 'usar') {
            await conexoesExecutar(conexoesApi('POST', `${base}/usar`), tipo === 'hosts'
                ? `Em uso: ${nome}. Se ele não responder, a análise usa o host local.`
                : `Em uso: ${nome}.`);
        } else if (acao === 'testar') {
            const host = ((conexoesEstado && conexoesEstado.hosts_remotos) || []).find(h => h.id === id);
            const lista = item ? item.parentElement : null;
            await conexoesTestar(host ? host.url : '', () => (lista ? conexoesResultadoDoItem(lista, id) : null));
        } else if (acao === 'editar') {
            if (edicao) edicao.classList.toggle('hidden');
        } else if (acao === 'cancelar') {
            if (edicao) edicao.classList.add('hidden');
        } else if (acao === 'salvar' && edicao) {  // só as chaves se editam aqui
            const campoChave = edicao.querySelector('[data-campo="valor"]');
            const corpo = { nome: edicao.querySelector('[data-campo="nome"]').value.trim() };
            if (campoChave.value.trim()) corpo.api_key = campoChave.value.trim();
            btn.disabled = true;
            const promessa = conexoesApi('PUT', base, corpo);
            // A chave nova não fica no campo, nem em caso de erro (como no formulário de adicionar).
            campoChave.value = '';
            await conexoesExecutar(promessa, 'Alterações salvas.', { fecharEdicao: id });
            btn.disabled = false;
        } else if (acao === 'apagar') {
            if (!confirm(`Apagar "${nome}"? Esta ação não pode ser desfeita.`)) return;
            await conexoesExecutar(conexoesApi('DELETE', base), `"${nome}" apagado.`);
        }
    }

    // ── Janela "Host remoto pela Tailscale" ─────────────────────────────────
    // Cada linha é um dispositivo remoto: o ID dele na Tailscale (o IP
    // 100.x.y.z ou o nome completo, terminado em .ts.net, como
    // mini-pc.tail1234.ts.net), a porta do Ollama e um nome opcional. As regras
    // de verdade (faixas de IP da Tailscale, nome completo, repetidos, este
    // mesmo dispositivo) ficam no servidor; a janela só confere a porta, se
    // algum dispositivo foi marcado para uso e, no "Testar", o nome curto.
    let tailscaleAbridor = null;   // quem abriu a janela: recebe o foco de volta
    let tailscaleAbertura = 0;     // conta as aberturas: um "Salvar" antigo não mexe numa janela nova
    let tailscalePedido = 0;       // numera os pedidos de abertura: só o último, se ainda valer, abre
    let tailscaleAguardando = 0;   // pedidos de abertura esperando a carga da aba
    let tailscaleSalvando = false;
    let tailscaleSeq = 0;          // numera os ids dos campos de cada linha
    let tailscaleCarregados = [];  // ids que a janela mostrou ao abrir: só eles podem ser apagados
    const TAILSCALE_AVISO_MS = 250;  // espera mais longa que isso mostra "Carregando os dispositivos..."
    // Campos em que o usuário digita: abrir a janela tiraria o foco deles.
    const TAILSCALE_SEM_DIGITACAO = new Set(['radio', 'checkbox', 'button', 'submit', 'reset', 'image',
                                             'file', 'range', 'color']);

    function tailscaleLinhas() {
        return [...document.querySelectorAll('#tailscaleDispositivos .tailscale-dispositivo')];
    }

    function tailscaleCampo(linha, nome) {
        return linha.querySelector(`[data-campo="${nome}"]`);
    }

    // Mensagem da janela. Erro vai com role="alert", para o leitor de tela
    // anunciar na hora; o resto, com role="status".
    function tailscaleMensagem(texto, tipo) {
        const el = document.getElementById('tailscaleStatus');
        if (!el) return;
        el.setAttribute('role', tipo === 'erro' ? 'alert' : 'status');
        el.textContent = texto || '';
        el.className = 'conexoes-status tailscale-status' + (tipo ? ` ${tipo}` : '');
    }

    // Numera as linhas ("Dispositivo N", a mesma contagem dos erros do
    // servidor), trava "Adicionar dispositivo" no limite e mostra o aviso de
    // lista vazia.
    function tailscaleRenumerar() {
        const linhas = tailscaleLinhas();
        linhas.forEach((linha, i) => {
            linha.querySelector('.tailscale-dispositivo-titulo').textContent = `Dispositivo ${i + 1}`;
        });
        const adicionar = document.getElementById('tailscaleAdicionar');
        if (adicionar) adicionar.disabled = linhas.length >= TAILSCALE_MAX;
        const vazio = document.getElementById('tailscaleVazio');
        if (vazio) vazio.classList.toggle('hidden', linhas.length > 0);
    }

    // Acrescenta uma linha. `item` é um host salvo pela interface, ou null para
    // uma linha nova. Só marcação fixa entra no innerHTML: os valores vão pelas
    // propriedades dos campos.
    function tailscaleNovaLinha(item, marcada) {
        const p = `tsLinha${++tailscaleSeq}`;
        const linha = document.createElement('div');
        linha.className = 'tailscale-dispositivo';
        linha.setAttribute('role', 'group');
        linha.setAttribute('aria-labelledby', `${p}Titulo`);
        linha.innerHTML = `
            <div class="tailscale-dispositivo-topo">
                <span class="tailscale-dispositivo-titulo" id="${p}Titulo"></span>
                <label class="tailscale-usar"><input type="radio" name="tailscaleAtivo" data-campo="ativo"> Usar</label>
            </div>
            <div class="tailscale-dispositivo-campos">
                <div class="tailscale-campo tailscale-campo-nome">
                    <label for="${p}Nome">Nome (opcional)</label>
                    <input id="${p}Nome" class="search-regex-input" data-campo="nome" maxlength="60" spellcheck="false">
                </div>
                <div class="tailscale-campo tailscale-campo-endereco">
                    <label for="${p}Endereco">ID na Tailscale</label>
                    <input id="${p}Endereco" class="search-regex-input" data-campo="endereco" required maxlength="253" placeholder="100.x.y.z ou nome completo .ts.net" spellcheck="false" autocapitalize="off">
                </div>
                <div class="tailscale-campo tailscale-campo-porta">
                    <label for="${p}Porta">Porta</label>
                    <input id="${p}Porta" class="search-regex-input" data-campo="porta" type="number" min="1" max="65535" step="1" inputmode="numeric" aria-label="Porta do Ollama">
                </div>
                <div class="tailscale-dispositivo-acoes">
                    <button type="button" class="action-btn" data-acao="testar">Testar</button>
                    <button type="button" class="action-btn tailscale-remover" data-acao="remover">Remover</button>
                </div>
            </div>
            <div class="conexoes-resultado tailscale-resultado" data-resultado aria-live="polite"></div>`;
        if (item && item.id) {
            linha.dataset.id = item.id;
            // A URL salva vale para o "Testar" enquanto o ID e a porta não mudam:
            // um host salvo antes da janela pode ter https.
            if (item.url && item.endereco) {
                linha.dataset.url = item.url;
                linha.dataset.endereco = item.endereco;
                linha.dataset.porta = String(item.porta);
            }
        }
        tailscaleCampo(linha, 'ativo').checked = !!marcada;
        const nome = tailscaleCampo(linha, 'nome');
        nome.value = item && !item.nome_automatico ? (item.nome || '') : '';
        nome.placeholder = item && item.nome_automatico && item.nome
            ? `Automático: ${item.nome}` : 'Automático se vazio';
        tailscaleCampo(linha, 'endereco').value = (item && item.endereco) || '';
        tailscaleCampo(linha, 'porta').value = String((item && item.porta) || TAILSCALE_PORTA);
        document.getElementById('tailscaleDispositivos').appendChild(linha);
        tailscaleRenumerar();
        return linha;
    }

    // Porta de uma linha. Vazia vale a padrão do Ollama (o servidor usa 11434).
    function tailscalePorta(campo) {
        if (campo.validity && campo.validity.badInput) return { erro: TAILSCALE_PORTA_INVALIDA };
        const texto = campo.value.trim();
        if (!texto) return { porta: null };
        const n = Number(texto);
        return Number.isInteger(n) && n >= 1 && n <= 65535 ? { porta: n } : { erro: TAILSCALE_PORTA_INVALIDA };
    }

    // O ID como o servidor o compara e o grava (forma_do_id): minúsculas, sem o
    // ponto final e sem colchetes; o IPv6 na forma curta (fd7a:115c:a1e0::1), e
    // o IPv4 escrito como IPv6 (::ffff:100.64.0.10) volta a ser o IPv4. O que
    // não é um IPv6 válido fica como está: o servidor explica ao salvar.
    function tailscaleFormaDoId(valor) {
        let texto = String(valor || '').trim().toLowerCase().replace(/\.+$/, '');
        if (texto.startsWith('[') && texto.endsWith(']')) texto = texto.slice(1, -1);
        if (!texto.includes(':') || !/^[0-9a-f:.]+$/.test(texto)) return texto;
        let ip;
        try {
            ip = new URL(`http://[${texto}]/`).hostname.slice(1, -1);
        } catch (_) {
            return texto;
        }
        const mapeado = /^::ffff:([0-9a-f]{1,4}):([0-9a-f]{1,4})$/.exec(ip);
        if (!mapeado) return ip;
        const [alto, baixo] = [parseInt(mapeado[1], 16), parseInt(mapeado[2], 16)];
        return [alto >> 8, alto & 255, baixo >> 8, baixo & 255].join('.');
    }

    // Nome curto da Tailscale (mini-pc): um rótulo de nome de máquina, sem
    // ponto, que não é um número (a forma numérica tem outra mensagem, do
    // servidor) nem localhost.
    function tailscaleNomeCurto(id) {
        return id !== 'localhost' && /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(id)
            && !/^(?:0x[0-9a-f]+|\d+)$/.test(id);
    }

    // URL para testar uma linha. Sem chamar o servidor, recusa o que não
    // formaria uma URL (esquema, caminho ou porta junto do ID) e o nome curto,
    // que o servidor recusa ao salvar: com a Tailscale desligada, ele pode ser
    // achado na rede de casa, e o teste daria certo por lá. As outras regras da
    // Tailscale valem ao salvar, no servidor. Enquanto o ID e a porta forem os
    // do dispositivo salvo, vale a URL salva, que o servidor mantém ao salvar
    // (pode ser https); senão, http://<ID>:<porta>, com o ID na forma em que o
    // servidor o grava e o IPv6 entre colchetes.
    function tailscaleUrlDoTeste(linha, endereco, porta) {
        let host = (endereco || '').trim();
        if (!host) return { erro: 'Informe o ID na Tailscale.' };
        if (host.startsWith('[') && host.endsWith(']')) host = host.slice(1, -1);
        const ipv6 = (host.match(/:/g) || []).length > 1;
        if (/[\s\/@[\]]/.test(host) || (!ipv6 && host.includes(':'))) return { erro: TAILSCALE_SO_NOME };
        const id = tailscaleFormaDoId(host);
        if (tailscaleNomeCurto(id)) return { erro: TAILSCALE_NOME_CURTO };
        const salva = tailscaleUrlSalva(linha, id, porta);
        if (salva) return { url: salva };
        return { url: `http://${id.includes(':') ? `[${id}]` : id}:${porta || TAILSCALE_PORTA}` };
    }

    // A linha ainda traz o ID (comparado como o servidor compara) e a porta do
    // dispositivo salvo? Então o "Testar" usa a URL salva.
    function tailscaleUrlSalva(linha, id, porta) {
        if (!linha.dataset.url) return '';
        const mesmoId = id === tailscaleFormaDoId(linha.dataset.endereco);
        const mesmaPorta = (porta === null ? TAILSCALE_PORTA : porta) === Number(linha.dataset.porta);
        return mesmoId && mesmaPorta ? linha.dataset.url : '';
    }

    async function tailscaleTestarLinha(linha) {
        const alvo = linha.querySelector('[data-resultado]');
        if (alvo.dataset.testando) return;  // um teste por vez em cada linha
        const porta = tailscalePorta(tailscaleCampo(linha, 'porta'));
        const montada = porta.erro ? porta
            : tailscaleUrlDoTeste(linha, tailscaleCampo(linha, 'endereco').value, porta.porta);
        if (montada.erro) { conexoesResultado(alvo, montada.erro, 'erro'); return; }
        await conexoesTestar(montada.url, alvo, !tailscaleCampo(linha, 'nome').value.trim());
    }

    // Tira a linha só da tela: um dispositivo salvo é apagado ao salvar. O foco
    // vai para a linha que ficou no lugar (ou a de cima), ou para "Adicionar
    // dispositivo" quando a lista esvazia.
    function tailscaleRemoverLinha(linha) {
        const posicao = tailscaleLinhas().indexOf(linha);
        const salva = !!linha.dataset.id;
        linha.remove();
        tailscaleRenumerar();
        const linhas = tailscaleLinhas();
        const vizinha = linhas[posicao] || linhas[posicao - 1];
        (vizinha ? tailscaleCampo(vizinha, 'endereco') : document.getElementById('tailscaleAdicionar')).focus();
        tailscaleMensagem(salva ? 'Dispositivo removido da lista. Ele é apagado ao salvar.' : 'Linha removida.', '');
    }

    function tailscaleLimparErros() {
        document.querySelectorAll('#conexoesTailscaleDialog [aria-invalid]').forEach(c => c.removeAttribute('aria-invalid'));
        tailscaleLinhas().forEach(l => l.classList.remove('tem-erro'));
    }

    function tailscaleMarcarErro(campo) {
        if (!campo) return;
        if (campo.type !== 'radio') {
            campo.setAttribute('aria-invalid', 'true');
            const linha = campo.closest('.tailscale-dispositivo');
            if (linha) linha.classList.add('tem-erro');
        }
        campo.focus();
    }

    // Campo de um erro 400 do servidor. "Dispositivo N: ..." é da linha N
    // (contando de 1, na ordem da tela); sem esse prefixo, é do campo "Este
    // dispositivo", salvo as mensagens gerais.
    function tailscaleCampoDoErro(msg) {
        const m = /^Dispositivo (\d+): ([\s\S]*)$/.exec(msg || '');
        if (m) {
            const linha = tailscaleLinhas()[Number(m[1]) - 1];
            if (!linha) return null;
            const campo = /^use uma porta/.test(m[2]) ? 'porta' : /nome de até/.test(m[2]) ? 'nome' : 'endereco';
            return tailscaleCampo(linha, campo);
        }
        if (/^(Escolha qual dispositivo|A lista pode ter)/.test(msg || '')) return null;
        return document.getElementById('tailscaleEsteDispositivo');
    }

    // O pedido de abertura em espera deixa de valer (veja tailscaleAbrir).
    function tailscaleDesistir() {
        tailscalePedido += 1;
        if (conexoesOrigemDaMensagem() === 'abrindo') conexoesMensagem('', '');
    }

    // O usuário foi digitar em outro campo enquanto a janela esperava a carga?
    function tailscaleDigitandoEmOutroCampo(abridor) {
        const a = document.activeElement;
        if (!a || a === abridor) return false;
        if (a.isContentEditable || a.tagName === 'TEXTAREA' || a.tagName === 'SELECT') return true;
        return a.tagName === 'INPUT' && !TAILSCALE_SEM_DIGITACAO.has(a.type);
    }

    // Abre a janela com o que o servidor tem salvo. Sem dispositivo salvo, abre
    // com uma linha vazia, já marcada para uso.
    //
    // A janela só abre com o estado do servidor recarregado (ou com a carga que
    // já está em andamento): outra aba pode ter salvo um dispositivo desde a
    // última carga, e com a lista velha a janela não o mostraria. Aberta sem
    // estado nenhum, ela mostraria uma lista vazia, e salvar apagaria os
    // dispositivos salvos. Se a carga falhar, a janela não abre e o erro fica na
    // aba.
    //
    // Durante a espera, a aba mostra um aviso, e o pedido deixa de valer se o
    // usuário escolher "Host local (padrão)", trocar de aba, apertar Esc ou
    // pedir de novo (só o último pedido abre). A janela também não abre se ele
    // foi digitar em outro campo: ela tomaria o foco, e o resto do texto iria
    // para ela. Aberta com a aba escondida, ela travaria a página sem aparecer.
    async function tailscaleAbrir(abridor) {
        const dialogo = document.getElementById('conexoesTailscaleDialog');
        if (!dialogo || dialogo.open || typeof dialogo.showModal !== 'function') return;
        if (tailscaleSalvando) {  // a janela fechou com o salvamento em andamento (Esc duas vezes)
            conexoesMensagem('Aguarde: ainda salvando.', '');
            conexoesMarcarModo(conexoesEstado);
            return;
        }
        const pedido = ++tailscalePedido;
        const aviso = setTimeout(() => {
            if (pedido === tailscalePedido) conexoesMensagem('Carregando os dispositivos...', '', 'abrindo');
        }, TAILSCALE_AVISO_MS);
        tailscaleAguardando += 1;
        let carregou = false;
        try {
            carregou = await (conexoesCarga || conexoesCarregar());
        } finally {
            tailscaleAguardando -= 1;
            clearTimeout(aviso);
        }
        if (!tailscaleAguardando && conexoesOrigemDaMensagem() === 'abrindo') conexoesMensagem('', '');
        if (dialogo.open) return;
        const aba = document.getElementById('conexoesTab');
        const valido = pedido === tailscalePedido && aba && aba.classList.contains('active')
            && !tailscaleDigitandoEmOutroCampo(abridor);
        if (!carregou || !conexoesEstado || !valido) {
            conexoesMarcarModo(conexoesEstado);  // os rádios voltam a mostrar o que o servidor usa
            return;
        }
        // A carga acertou os rádios pelo servidor; quem abriu pelo rádio remoto
        // continua vendo ele marcado enquanto a janela está aberta.
        if (abridor && abridor.type === 'radio') abridor.checked = true;
        const e = conexoesEstado;
        const salvos = (e.hosts_remotos || []).filter(h => h.origem === 'interface');
        tailscaleCarregados = salvos.map(h => h.id);
        const este = document.getElementById('tailscaleEsteDispositivo');
        este.value = (e.tailscale && e.tailscale.este_dispositivo) || '';
        document.getElementById('tailscaleDispositivos').textContent = '';
        if (salvos.length) salvos.forEach(h => tailscaleNovaLinha(h, h.em_uso));
        else tailscaleNovaLinha(null, true);
        tailscaleLimparErros();
        if (e.erro_arquivo) {
            tailscaleMensagem(e.erro_arquivo, 'erro');
        } else if (e.host_remoto_em_uso && e.host_remoto_em_uso.id === 'env') {
            tailscaleMensagem('Em uso agora: o host remoto do arquivo .env. Ao salvar, passa a valer o '
                              + 'dispositivo marcado em "Usar".', '');
        } else {
            tailscaleMensagem('', '');
        }
        tailscaleAbridor = abridor || null;
        tailscaleAbertura += 1;
        dialogo.showModal();
        // O foco vai para o primeiro campo obrigatório vazio.
        const campos = [este, ...tailscaleLinhas().map(l => tailscaleCampo(l, 'endereco'))];
        (campos.find(c => !c.value.trim()) || este).focus();
    }

    // Corpo de PUT /api/conexoes/tailscale, ou o erro que impede o envio.
    function tailscaleCorpo() {
        const linhas = tailscaleLinhas();
        const dispositivos = [];
        for (const [i, linha] of linhas.entries()) {
            const porta = tailscalePorta(tailscaleCampo(linha, 'porta'));
            if (porta.erro) {
                return { erro: `Dispositivo ${i + 1}: use uma porta de 1 a 65535.`, campo: tailscaleCampo(linha, 'porta') };
            }
            dispositivos.push({
                id: linha.dataset.id || null,
                nome: tailscaleCampo(linha, 'nome').value.trim(),
                endereco: tailscaleCampo(linha, 'endereco').value.trim(),
                porta: porta.porta,
            });
        }
        const ativo = linhas.findIndex(l => tailscaleCampo(l, 'ativo').checked);
        if (linhas.length && ativo < 0) {
            return { erro: 'Escolha qual dispositivo usar.', campo: tailscaleCampo(linhas[0], 'ativo') };
        }
        return { corpo: {
            este_dispositivo: document.getElementById('tailscaleEsteDispositivo').value.trim(),
            dispositivos,
            ativo: ativo < 0 ? null : ativo,
            // Um dispositivo salvo em outra aba depois que esta janela abriu
            // não está aqui e não pode ser apagado por ela.
            carregados: tailscaleCarregados,
        } };
    }

    function tailscaleSucesso(e) {
        const emUso = (e.hosts_remotos || []).find(h => h.em_uso && h.origem === 'interface');
        return emUso
            ? `Em uso: ${emUso.nome}, pela Tailscale. Se ele não responder, a análise usa o host local.`
            : 'Inferência no host local: nenhum dispositivo remoto na lista.';
    }

    // Depois de um 404 (um dispositivo foi apagado em outra aba ou janela): a
    // linha dele vira linha nova, para o próximo "Salvar" gravá-la de novo.
    function tailscaleSoltarApagadas() {
        const ids = new Set(((conexoesEstado && conexoesEstado.hosts_remotos) || []).map(h => h.id));
        for (const linha of tailscaleLinhas()) {
            if (linha.dataset.id && !ids.has(linha.dataset.id)) {
                ['id', 'url', 'endereco', 'porta'].forEach(k => delete linha.dataset[k]);
                conexoesResultado(linha.querySelector('[data-resultado]'),
                    'Apagado em outra aba: ao salvar, volta como dispositivo novo.', 'aviso');
            }
        }
    }

    // Erro ao salvar: a janela continua aberta, com tudo o que foi digitado. O
    // 404 e o 409 (arquivo ilegível) recarregam o estado da aba, como
    // conexoesExecutar faz. Se a janela já fechou, o erro vai para a aba.
    async function tailscaleFalhou(err, naJanela) {
        if (!naJanela) {
            conexoesMensagem(err.message, 'erro');
            if (err.status === 404 || err.status === 409) await conexoesCarregar();
            return;
        }
        if (err.status === 404) {
            tailscaleMensagem(`${err.message} A lista mudou em outra aba ou janela: confira e salve de novo.`, 'erro');
            await conexoesCarregar();
            tailscaleSoltarApagadas();
            return;
        }
        tailscaleMensagem(err.message, 'erro');
        if (err.status === 409) await conexoesCarregar();
        else if (err.status === 400) tailscaleMarcarErro(tailscaleCampoDoErro(err.message));
    }

    async function tailscaleSalvar() {
        const dialogo = document.getElementById('conexoesTailscaleDialog');
        if (!dialogo || !dialogo.open) return;
        if (tailscaleSalvando) { tailscaleMensagem('Aguarde: ainda salvando.', ''); return; }
        tailscaleLimparErros();
        const montado = tailscaleCorpo();
        if (montado.erro) {
            tailscaleMensagem(montado.erro, 'erro');
            tailscaleMarcarErro(montado.campo);
            return;
        }
        const abertura = tailscaleAbertura;
        const foco = document.activeElement;
        tailscaleTravar(true);
        tailscaleMensagem('Salvando...', '');
        try {
            const e = await conexoesApi('PUT', '/api/conexoes/tailscale', montado.corpo);
            tailscaleTravar(false);
            conexoesRenderAcao(e);
            if (dialogo.open && abertura === tailscaleAbertura) dialogo.close();
            conexoesMensagem(tailscaleSucesso(e), 'ok');
        } catch (err) {
            tailscaleTravar(false);
            // O campo travado perdeu o foco (Enter num campo envia): o foco volta
            // para ele, e o erro de uma linha o leva depois ao campo com o problema.
            if (foco && foco.isConnected && dialogo.contains(foco) && !dialogo.contains(document.activeElement)) {
                foco.focus();
            }
            await tailscaleFalhou(err, dialogo.open && abertura === tailscaleAbertura);
        } finally {
            tailscaleTravar(false);
        }
    }

    // Trava a janela durante o salvamento, e a solta no fim. O pedido já foi
    // enviado: "Cancelar" e Esc não o desfariam, e uma mudança feita agora não
    // iria nele (a janela fecharia sem gravá-la, ou o erro de uma linha cairia
    // em outra). Ficam travados o conteúdo editável (o fieldset
    // #tailscaleCampos) e "Cancelar"; "Salvar" fica com aria-disabled e mantém o
    // foco.
    function tailscaleTravar(travar) {
        tailscaleSalvando = travar;
        const salvar = document.getElementById('tailscaleSalvar');
        if (travar) salvar.setAttribute('aria-disabled', 'true');
        else salvar.removeAttribute('aria-disabled');
        document.getElementById('tailscaleCancelar').disabled = travar;
        const campos = document.getElementById('tailscaleCampos');
        if (campos) campos.disabled = travar;
    }

    function initTailscaleDialogo() {
        const dialogo = document.getElementById('conexoesTailscaleDialog');
        if (!dialogo) return;
        document.getElementById('tailscaleForm').addEventListener('submit', ev => {
            ev.preventDefault();
            tailscaleSalvar();
        });
        document.getElementById('tailscaleCancelar').addEventListener('click', () => {
            if (tailscaleSalvando) { tailscaleMensagem('Aguarde: ainda salvando.', ''); return; }
            dialogo.close();
        });
        // Esc durante o salvamento: a janela fica aberta até a resposta.
        dialogo.addEventListener('cancel', ev => {
            if (!tailscaleSalvando) return;
            ev.preventDefault();
            tailscaleMensagem('Aguarde: ainda salvando.', '');
        });
        document.getElementById('tailscaleAdicionar').addEventListener('click', () => {
            if (tailscaleLinhas().length >= TAILSCALE_MAX) return;
            const linha = tailscaleNovaLinha(null, tailscaleLinhas().length === 0);
            tailscaleCampo(linha, 'endereco').focus();
            if (tailscaleLinhas().length >= TAILSCALE_MAX) {
                tailscaleMensagem(`A lista chegou ao limite de ${TAILSCALE_MAX} dispositivos.`, '');
            }
        });
        document.getElementById('tailscaleDispositivos').addEventListener('click', ev => {
            const btn = ev.target.closest('button[data-acao]');
            const linha = btn && btn.closest('.tailscale-dispositivo');
            if (!linha) return;
            if (btn.dataset.acao === 'testar') tailscaleTestarLinha(linha);
            else if (btn.dataset.acao === 'remover') tailscaleRemoverLinha(linha);
        });
        // Campo corrigido deixa de aparecer como inválido.
        dialogo.addEventListener('input', ev => {
            if (ev.target.getAttribute('aria-invalid') !== 'true') return;
            ev.target.removeAttribute('aria-invalid');
            const linha = ev.target.closest('.tailscale-dispositivo');
            if (linha && !linha.querySelector('[aria-invalid="true"]')) linha.classList.remove('tem-erro');
        });
        // Fechou (Esc, "Cancelar" ou depois de salvar): os rádios voltam a mostrar
        // o que o servidor usa, e o foco volta para quem abriu a janela. O
        // navegador pode fechar a janela mesmo com o Esc travado (um segundo Esc
        // seguido): aí a aba avisa que o salvamento continua.
        dialogo.addEventListener('close', () => {
            tailscaleDesistir();
            if (tailscaleSalvando) {
                conexoesMensagem('A janela fechou, mas o salvamento já tinha sido enviado e continua: '
                                 + 'o resultado aparece aqui.', '');
            }
            conexoesMarcarModo(conexoesEstado);
            const abridor = tailscaleAbridor;
            tailscaleAbridor = null;
            if (abridor && abridor.isConnected) abridor.focus();
        });
    }

    function initConexoes() {
        conexoesCarregar();
        if (conexoesIniciada) return;
        conexoesIniciada = true;

        const listaHosts = document.getElementById('conexoesHosts');
        const listaChaves = document.getElementById('conexoesChaves');
        if (listaHosts) listaHosts.addEventListener('click', ev => conexoesClique(ev, 'hosts'));
        if (listaChaves) listaChaves.addEventListener('click', ev => conexoesClique(ev, 'chaves'));

        // "Onde a inferência roda": o host local vale na hora; o host remoto só
        // abre a janela, e nada muda até salvar nela.
        const modoLocal = document.getElementById('conexoesModoLocal');
        if (modoLocal) modoLocal.addEventListener('change', async () => {
            if (!modoLocal.checked) return;
            tailscaleDesistir();  // a janela que esperava a carga não abre mais
            const ok = await conexoesExecutar(conexoesApi('POST', '/api/conexoes/hosts/nenhum/usar'),
                                              'Inferência no host local.');
            if (ok === false) conexoesMarcarModo(conexoesEstado);  // null: a recarga já acertou os rádios
        });
        const modoRemoto = document.getElementById('conexoesModoRemoto');
        if (modoRemoto) {
            // click cobre o rádio que já estava marcado; change, a escolha pelas setas.
            modoRemoto.addEventListener('click', () => tailscaleAbrir(modoRemoto));
            modoRemoto.addEventListener('change', () => tailscaleAbrir(modoRemoto));
        }
        const abrirTailscale = document.getElementById('conexoesAbrirTailscale');
        if (abrirTailscale) abrirTailscale.addEventListener('click', () => tailscaleAbrir(abrirTailscale));
        // Trocar de aba ou apertar Esc também desiste da janela que espera a carga.
        document.querySelectorAll('.tab-btn').forEach(btn => btn.addEventListener('click', tailscaleDesistir));
        document.addEventListener('keydown', ev => { if (ev.key === 'Escape') tailscaleDesistir(); });
        initTailscaleDialogo();

        const formChave = document.getElementById('conexoesFormChave');
        if (formChave) formChave.addEventListener('submit', async ev => {
            ev.preventDefault();
            const campo = document.getElementById('conexoesChaveValor');
            const api_key = campo.value.trim();
            const nome = document.getElementById('conexoesChaveNome').value.trim();
            const usar = document.getElementById('conexoesChaveUsar').checked;
            const ok = await conexoesExecutar(conexoesApi('POST', '/api/conexoes/chaves', { api_key, nome, usar }),
                                              usar ? 'Chave adicionada e em uso.' : 'Chave adicionada.');
            campo.value = '';  // a chave não fica no campo, nem em caso de erro
            if (ok) {
                formChave.reset();
                document.getElementById('conexoesChaveUsar').checked = true;
            }
        });

        const formLocal = document.getElementById('conexoesFormLocal');
        if (formLocal) formLocal.addEventListener('submit', async ev => {
            ev.preventDefault();
            await conexoesExecutar(conexoesApi('PUT', '/api/conexoes/host-local', {
                url: document.getElementById('conexoesLocalUrl').value.trim(),
                nome: document.getElementById('conexoesLocalNome').value.trim(),
            }), 'Host local salvo.', { forcarLocal: true });
        });
        const restaurar = document.getElementById('conexoesLocalRestaurar');
        if (restaurar) restaurar.addEventListener('click', () => conexoesExecutar(
            conexoesApi('PUT', '/api/conexoes/host-local', { restaurar: true }), 'Host local restaurado.',
            { forcarLocal: true }));

        const nenhumaChave = document.getElementById('conexoesNenhumaChave');
        if (nenhumaChave) nenhumaChave.addEventListener('click', () => conexoesExecutar(
            conexoesApi('POST', '/api/conexoes/chaves/nenhum/usar'), 'Nenhuma chave em uso.'));

        const nuvem = document.getElementById('conexoesNuvem');
        if (nuvem) nuvem.addEventListener('change', async () => {
            const permitir = nuvem.checked;
            if (permitir && !confirm('Permitir provedores de nuvem? Com uma chave em uso, o código '
                                     + 'analisado passa a ser enviado ao OpenRouter.')) {
                nuvem.checked = false;
                return;
            }
            const ok = await conexoesExecutar(conexoesApi('PUT', '/api/conexoes/nuvem', { permitida: permitir }),
                permitir ? 'Nuvem permitida.' : 'Somente local: nuvem desligada.');
            if (ok === false) nuvem.checked = !permitir;  // null: a recarga já acertou a caixa
        });
    }

    async function executeSearchCrossRepo() {
        const queryInput = document.getElementById('searchQueryInput');
        const btn = document.getElementById('searchExecuteBtn');
        const metaEl = document.getElementById('searchMeta');
        const hitsList = document.getElementById('searchHitsList');
        const emptyState = document.getElementById('searchEmptyState');

        const query = (queryInput.value || '').trim();
        if (!query) {
            alert('Digite um termo para buscar.');
            return;
        }

        // Monta filtro de fontes
        const fontesSelected = [];
        if (document.getElementById('fonteGithub').checked) fontesSelected.push('github');
        if (document.getElementById('fonteHuggingface').checked) fontesSelected.push('huggingface');
        if (document.getElementById('fonteLocal').checked) fontesSelected.push('local');
        if (fontesSelected.length === 0) {
            alert('Selecione ao menos uma fonte.');
            return;
        }

        const maxResults = parseInt(document.getElementById('searchMaxResults').value || '50', 10);
        const status = document.getElementById('searchStatusFilter')?.value || null;
        const regexMode = !!(document.getElementById('searchRegexMode') && document.getElementById('searchRegexMode').checked);

        // UI: loading
        btn.disabled = true;
        const originalBtnHtml = btn.innerHTML;
        btn.innerHTML = '<i data-feather="loader" style="animation:spin 1s linear infinite;"></i> Analisando intenção...';
        feather.replace();
        emptyState && emptyState.classList.add('hidden');
        hitsList.innerHTML = '';
        metaEl.classList.add('hidden');

        try {
            const res = await fetch('/api/search/repos', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    query,
                    max_results: maxResults,
                    fontes: fontesSelected,
                    status: status || null,
                    regex: regexMode
                })
            });
            if (!res.ok) {
                const err = await res.json();
                throw new Error(err.detail || `HTTP ${res.status}`);
            }
            const data = await res.json();
            renderSearchHits(data);
        } catch (e) {
            hitsList.innerHTML = `<div class="search-hit-card" style="border-color:rgba(239,68,68,0.4);">
                <div class="hit-header"><span class="hit-repo" style="color:#fca5a5;">Erro na busca</span></div>
                <div class="hit-snippet">${escapeHtml(e.message)}</div>
            </div>`;
        } finally {
            btn.disabled = false;
            btn.innerHTML = originalBtnHtml;
            feather.replace();
        }
    }

    function renderSearchHits(data) {
        const metaEl = document.getElementById('searchMeta');
        const metaText = document.getElementById('searchMetaText');
        const elapsedBadge = document.getElementById('searchElapsedBadge');
        const hitsList = document.getElementById('searchHitsList');
        const emptyState = document.getElementById('searchEmptyState');

        const results = (data.results || []).slice().sort((a, b) => {
            const ra = (a.relevancia != null) ? Number(a.relevancia) : -1;
            const rb = (b.relevancia != null) ? Number(b.relevancia) : -1;
            if (rb !== ra) return rb - ra;             // ordena por relevância (★) desc
            return (b.score || 0) - (a.score || 0);    // desempate por score
        });
        lastSearchResults = new Map(results.filter(r => r.id != null).map(r => [String(r.id), r]));
        const modoLabel = data.modo === 'semantico' ? 'semântico (intenção)' : 'léxico (texto)';
        metaText.textContent = `"${data.query}" — ${data.total} resultado(s) · modo ${modoLabel} · ${data.total_reversa || 0} com Eng. Reversa, ${data.total_escaneados || 0} escaneados`;
        if (elapsedBadge) elapsedBadge.textContent = (data.elapsed_ms != null) ? `${data.elapsed_ms} ms` : '';
        metaEl.classList.remove('hidden');

        if (results.length === 0) {
            hitsList.innerHTML = '';
            if (emptyState) {
                emptyState.classList.remove('hidden');
                emptyState.querySelector('p').textContent = 'Nenhum repositório encontrado para essa busca.';
            }
            return;
        }
        emptyState && emptyState.classList.add('hidden');

        hitsList.innerHTML = results.map(r => {
            const isRev = r.status === 'reversa';
            const statusBadge = isRev
                ? '<span class="status-badge status-reversa" title="Engenharia Reversa concluída"><i data-feather="layers"></i> Eng. Reversa</span>'
                : '<span class="status-badge status-escaneado" title="Apenas escaneado (sem Blueprint)"><i data-feather="search"></i> Escaneado</span>';
            const risco = (r.nivel_risco || '').toLowerCase();
            const riscoCor = (risco.indexOf('crít') >= 0 || risco.indexOf('crit') >= 0) ? '#fca5a5'
                : (risco.indexOf('alto') >= 0) ? '#fcd34d'
                : (risco.indexOf('méd') >= 0 || risco.indexOf('med') >= 0) ? '#fde68a' : '#86efac';
            const bp = r.blueprint;
            const bpBlock = bp ? `
                <div class="hit-blueprint">
                    <span class="hit-location"><i data-feather="file-text" style="width:12px;height:12px;"></i> ${escapeHtml(bp.arquivo || '')}:${bp.linha || '?'}</span>
                    <div class="hit-snippet">${escapeHtml(bp.trecho || '')}</div>
                </div>` : '';
            // M-24: valida esquema (só http/https) antes de escapar para o href.
            const urlSafe = escapeHtml(safeUrl(r.url || ''));
            const relBadge = (r.relevancia != null)
                ? `<span class="rel-badge" title="Relevância para sua busca (LLM)">★ ${escapeHtml(String(r.relevancia))}/10</span>`
                : '';
            const motivoBlock = r.motivo
                ? `<div class="hit-motivo"><i data-feather="zap" style="width:12px;height:12px;"></i> ${escapeHtml(r.motivo)}</div>`
                : '';
            return `
            <div class="search-hit-card">
                <div class="hit-header">
                    ${statusBadge}
                    <a class="hit-repo" href="${urlSafe}" target="_blank" rel="noopener">${escapeHtml(r.nome || '?')}</a>
                    <span class="fonte-pill ${r.fonte || 'unknown'}">${escapeHtml(r.fonte || 'unknown')}</span>
                    ${relBadge}
                    <span style="font-size:11px;color:${riscoCor};margin-left:auto;">${escapeHtml(r.seguro || '')} · ${escapeHtml(r.nivel_risco || '')}</span>
                </div>
                ${motivoBlock}
                <div class="hit-snippet">${escapeHtml(r.descricao || '')}</div>
                ${bpBlock}
                <div class="hit-actions">${_reQueueBtnHtml(r)}</div>
            </div>`;
        }).join('');
        const qbar = document.getElementById('reversaQueueBar');
        if (qbar) qbar.classList.toggle('hidden', results.length === 0);
        renderReversaQueueBar();
        if (typeof feather !== 'undefined') feather.replace();
    }

    // ══════════════════════════════════════════════════════════════
    // Fila de Engenharia Reversa (a partir dos resultados da Busca)
    // ══════════════════════════════════════════════════════════════
    let lastSearchResults = new Map();          // id(string) -> resultado da busca
    const reversaQueue = new Map();             // id(string) -> { id, nome, url, status }
    let reversaQueueTaskId = null;
    let reversaQueuePollTimer = null;
    let reversaQueueStartTs = 0;       // início da fila (ms) — p/ o cronômetro de vida
    let reversaElapsedTimer = null;    // ticker 1s do tempo decorrido (independe do backend)
    let reversaLastMsgTs = 0;          // quando o message mudou pela última vez

    function _fmtDur(ms) {
        const s = Math.max(0, Math.floor(ms / 1000));
        const m = Math.floor(s / 60);
        return m > 0 ? `${m}m${String(s % 60).padStart(2, '0')}s` : `${s}s`;
    }

    // Atualiza o cronômetro de vida: tempo total decorrido + há quanto tempo a última
    // atualização do backend chegou (heartbeat). Roda a cada 1s, então a tela SEMPRE
    // se mexe — o usuário vê que está vivo mesmo entre os heartbeats de ~20s.
    function _tickReversaElapsed() {
        const curEl = document.getElementById('rqbCurrent');
        if (!curEl || !reversaQueueStartTs) return;
        let el = document.getElementById('rqbElapsed');
        if (!el) {
            curEl.innerHTML = '<span id="rqbElapsed" class="rqb-elapsed"></span>'
                + '<span id="rqbMsg" class="rqb-msg"></span>';
            el = document.getElementById('rqbElapsed');
        }
        const desde = reversaLastMsgTs ? Math.round((Date.now() - reversaLastMsgTs) / 1000) : 0;
        const aviso = desde > 90 ? ' ⚠ sem atualização' : '';   // heartbeat ~20s; >90s é suspeito
        el.textContent = `⏱ ${_fmtDur(Date.now() - reversaQueueStartTs)} · atualizado há ${desde}s${aviso} — `;
    }
    const RQ = { FILA: 'fila', RODANDO: 'analisando', OK: 'concluido', ERRO: 'erro' };

    function _reversaQueueRunning() { return reversaQueueTaskId !== null; }

    function _reQueueBtnHtml(r) {
        if (!r || r.id == null) return '<button class="re-queue-btn re-disabled" type="button" disabled>Indisponível</button>';
        const id = String(r.id);
        const q = reversaQueue.get(id);
        const st = q ? q.status : null;
        const running = _reversaQueueRunning();
        const dis = running ? 'disabled' : '';
        if (st === RQ.OK) return `<button class="re-queue-btn re-done" data-rid="${id}" type="button" disabled><i data-feather="check-circle"></i> Concluído</button>`;
        if (st === RQ.RODANDO) return `<button class="re-queue-btn re-running" data-rid="${id}" type="button" disabled><i data-feather="loader"></i> Analisando…</button>`;
        if (st === RQ.ERRO) return `<button class="re-queue-btn re-error" data-rid="${id}" type="button" ${dis}><i data-feather="alert-triangle"></i> Erro${running ? '' : ' — re-enfileirar'}</button>`;
        if (st === RQ.FILA) return `<button class="re-queue-btn re-queued" data-rid="${id}" type="button" ${dis}><i data-feather="${running ? 'clock' : 'check'}"></i> ${running ? 'Aguardando…' : 'Na fila (remover)'}</button>`;
        const isRev = r.status === 'reversa';
        return isRev
            ? `<button class="re-queue-btn re-reanalyze" data-rid="${id}" type="button" ${dis} title="Já tem Eng. Reversa — reanalisar"><i data-feather="rotate-ccw"></i> Reanalisar</button>`
            : `<button class="re-queue-btn re-add" data-rid="${id}" type="button" ${dis}><i data-feather="cpu"></i> Eng. Reversa</button>`;
    }

    function _syncReversaCard(id) {
        id = String(id);
        const btn = document.querySelector('#searchHitsList .re-queue-btn[data-rid="' + id + '"]');
        const r = lastSearchResults.get(id);
        if (!btn || !r) return;
        const tmp = document.createElement('div');
        tmp.innerHTML = _reQueueBtnHtml(r).trim();
        const fresh = tmp.firstElementChild;
        if (fresh) btn.replaceWith(fresh);
    }
    function _syncAllReversaCards() {
        for (const id of lastSearchResults.keys()) _syncReversaCard(id);
        if (typeof feather !== 'undefined') feather.replace();
    }

    function toggleReversaQueue(id) {
        if (_reversaQueueRunning()) return;
        id = String(id);
        const cur = reversaQueue.get(id);
        if (cur && cur.status === RQ.FILA) {
            reversaQueue.delete(id);
        } else {
            const r = lastSearchResults.get(id);
            if (!r) return;
            reversaQueue.set(id, { id, nome: r.nome || r.url || ('ID ' + id), url: r.url || '', status: RQ.FILA });
        }
        _syncAllReversaCards();
        renderReversaQueueBar();
    }

    function enqueueReversaAll(onlyPending) {
        if (_reversaQueueRunning()) return;
        for (const [id, r] of lastSearchResults.entries()) {
            if (onlyPending && r.status === 'reversa') continue;
            if (!reversaQueue.has(id)) reversaQueue.set(id, { id, nome: r.nome || r.url || ('ID ' + id), url: r.url || '', status: RQ.FILA });
        }
        _syncAllReversaCards();
        renderReversaQueueBar();
    }

    function clearReversaQueue() {
        if (_reversaQueueRunning()) return;
        reversaQueue.clear();
        _syncAllReversaCards();
        renderReversaQueueBar();
    }

    function renderReversaQueueBar() {
        const bar = document.getElementById('reversaQueueBar');
        if (!bar) return;
        const countEl = document.getElementById('rqbCount');
        const startBtn = document.getElementById('rqbStart');
        const clearBtn = document.getElementById('rqbClear');
        const allBtn = document.getElementById('rqbEnqueueAll');
        const pendBtn = document.getElementById('rqbEnqueuePending');
        const running = _reversaQueueRunning();
        const vals = [...reversaQueue.values()];
        const naFila = vals.filter(q => q.status === RQ.FILA).length;
        const ok = vals.filter(q => q.status === RQ.OK).length;
        const err = vals.filter(q => q.status === RQ.ERRO).length;
        const total = reversaQueue.size;
        if (countEl) {
            if (running) countEl.textContent = `Analisando… ${ok}/${total} concluído(s)${err ? ' · ' + err + ' erro(s)' : ''}`;
            else if (total > 0 && (ok + err) > 0) countEl.textContent = `Concluído: ${ok}/${total}${err ? ' · ' + err + ' erro(s)' : ''}`;
            else countEl.textContent = naFila > 0 ? `Fila: ${naFila} repositório(s)` : 'Fila vazia';
        }
        if (startBtn) startBtn.disabled = running || naFila === 0;
        if (clearBtn) clearBtn.disabled = running || total === 0;
        if (allBtn) allBtn.disabled = running;
        if (pendBtn) pendBtn.disabled = running;
    }

    async function startReversaQueue() {
        if (_reversaQueueRunning()) return;
        const ids = [...reversaQueue.values()].filter(q => q.status === RQ.FILA).map(q => Number(q.id));
        if (ids.length === 0) return;
        try {
            const res = await fetch('/api/reversa/queue', {
                method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ repo_ids: ids, doc_level: 'completo' }),
            });
            if (!res.ok) throw new Error('HTTP ' + res.status + ': ' + (await res.text()).slice(0, 200));
            const data = await res.json();
            reversaQueueTaskId = data.task_id;
            reversaQueueStartTs = Date.now();
            reversaLastMsgTs = Date.now();
            if (reversaElapsedTimer) clearInterval(reversaElapsedTimer);
            reversaElapsedTimer = setInterval(_tickReversaElapsed, 1000);
            _tickReversaElapsed();
            const wrap = document.getElementById('rqbProgressWrap');
            if (wrap) wrap.classList.remove('hidden');
            const pbar = document.getElementById('rqbProgressBar');
            if (pbar) pbar.style.width = '2%';
            _syncAllReversaCards();
            renderReversaQueueBar();
            _pollReversaQueue();
        } catch (e) {
            showError('Não foi possível iniciar a fila de Engenharia Reversa.', e.message || String(e));
            reversaQueueTaskId = null;
            renderReversaQueueBar();
        }
    }

    function _pollReversaQueue() {
        if (reversaQueuePollTimer) clearTimeout(reversaQueuePollTimer);
        const tick = async () => {
            if (!reversaQueueTaskId) return;
            let data;
            try {
                const res = await fetch('/api/status/' + encodeURIComponent(reversaQueueTaskId));
                if (res.status === 404) { _finishReversaQueue('A task da fila expirou ou não foi encontrada.'); return; }
                if (!res.ok) { reversaQueuePollTimer = setTimeout(tick, 4000); return; }
                data = await res.json();
            } catch (e) { reversaQueuePollTimer = setTimeout(tick, 4000); return; }
            const result = data.result || {};
            const done = new Set((result.done_ids || []).map(String));
            const errSet = new Set((result.erros || []).map(x => String(x.repo_id)));
            const curId = (result.current_id != null) ? String(result.current_id) : null;
            for (const [id, q] of reversaQueue.entries()) {
                if (done.has(id)) q.status = RQ.OK;
                else if (errSet.has(id)) q.status = RQ.ERRO;
                else if (id === curId) q.status = RQ.RODANDO;
                else q.status = RQ.FILA;
            }
            _syncAllReversaCards();
            const total = result.total || reversaQueue.size || 1;
            const proc = (result.processados != null) ? result.processados : done.size;
            const pct = Math.min(100, Math.round((proc / Math.max(total, 1)) * 100));
            const pbar = document.getElementById('rqbProgressBar');
            if (pbar) pbar.style.width = Math.max(2, pct) + '%';
            const msg = (data.status === 'running' && data.message) ? data.message : '';
            const msgEl = document.getElementById('rqbMsg');
            if (msgEl) {
                if (msg && msg !== msgEl.textContent) reversaLastMsgTs = Date.now();  // heartbeat chegou
                msgEl.textContent = msg;
            } else {
                const curEl = document.getElementById('rqbCurrent');
                if (curEl) curEl.textContent = msg;  // fallback se a estrutura ainda não existe
            }
            renderReversaQueueBar();
            if (data.status === 'completed') { _finishReversaQueue(null); return; }
            // Etapa 3 (data-routers#17): 'cancelled'/'interrupted' também encerram a fila
            if (statusEncerraSemResultado(data.status)) {
                _finishReversaQueue(data.status === 'error'
                    ? (data.error || 'Erro na fila de Engenharia Reversa.')
                    : mensagemDeEncerramento(data, 'Erro'));
                return;
            }
            reversaQueuePollTimer = setTimeout(tick, 4000);
        };
        tick();
    }

    function _finishReversaQueue(errMsg) {
        if (reversaQueuePollTimer) { clearTimeout(reversaQueuePollTimer); reversaQueuePollTimer = null; }
        if (reversaElapsedTimer) { clearInterval(reversaElapsedTimer); reversaElapsedTimer = null; }
        reversaQueueTaskId = null;
        reversaQueueStartTs = 0;
        const pbar = document.getElementById('rqbProgressBar');
        if (pbar) pbar.style.width = '100%';
        const curEl = document.getElementById('rqbCurrent');
        if (curEl) curEl.textContent = '';
        _syncAllReversaCards();
        renderReversaQueueBar();
        if (errMsg) { showError('Fila de Engenharia Reversa interrompida.', errMsg); return; }
        try {
            if ('Notification' in window && Notification.permission === 'granted') {
                const ok = [...reversaQueue.values()].filter(q => q.status === RQ.OK).length;
                new Notification('Fila de Engenharia Reversa concluída', { body: ok + '/' + reversaQueue.size + ' repositório(s) analisado(s).' });
            }
        } catch (e) { /* sem suporte a Notification */ }
        if (typeof loadHistory === 'function') { try { loadHistory(); } catch (e) { /* noop */ } }
    }

    async function rebuildSearchIndex() {
        const btn = document.getElementById('searchRebuildBtn');
        if (!confirm('Reconstruir os índices de busca?\n\n• Trigram (conteúdo dos Blueprints)\n• Embeddings semânticos (todos os repos)\n\nPode levar de segundos a 1-2 min.')) return;
        btn.disabled = true;
        const origHtml = btn.innerHTML;
        btn.innerHTML = '<i data-feather="loader" style="animation:spin 1s linear infinite;width:14px;height:14px;"></i> Indexando...';
        feather.replace();
        try {
            const [tri, emb] = await Promise.all([
                fetch('/api/search/rebuild_index', { method: 'POST' })
                    .then(r => r.ok ? r.json() : Promise.reject(new Error('trigram HTTP ' + r.status))),
                fetch('/api/search/rebuild_embeddings', { method: 'POST' })
                    .then(r => r.ok ? r.json() : Promise.reject(new Error('embeddings HTTP ' + r.status))),
            ]);
            let msg = `Trigram: ${tri.total_docs} Blueprint(s) indexado(s).\n`;
            if (emb.model_disponivel) {
                msg += `Embeddings: ${emb.total_items} repositórios indexados (modelo ${emb.model}).\n→ Busca semântica ATIVA.`;
            } else {
                msg += `Embeddings: modelo "${emb.model}" não encontrado no Ollama.\n→ Rode "ollama pull ${emb.model}" e reconstrua para ativar a busca semântica.\n(Por ora a busca usa modo léxico + refino por LLM.)`;
            }
            alert(msg);
        } catch (e) {
            alert('Falha ao reconstruir índices: ' + e.message);
        } finally {
            btn.disabled = false;
            btn.innerHTML = origHtml;
            feather.replace();
        }
    }

    // Helper de escape para conteúdo dinâmico
    function escapeHtml(str) {
        if (str === null || str === undefined) return '';
        return String(str).replace(/[&<>"']/g, c => ({
            '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
        })[c]);
    }

    // M-24: valida o esquema de URLs externas antes de injetá-las em href/data-url.
    // Só http(s) passam; javascript:, data:, vbscript:, file: etc. viram '#'.
    // Sempre combinar com escapeHtml() ao inserir no HTML, pois safeUrl devolve
    // a URL já normalizada (que ainda pode conter aspas/sinais a escapar).
    function safeUrl(u) {
        try {
            const x = new URL(u, location.origin);
            return (x.protocol === 'http:' || x.protocol === 'https:') ? x.href : '#';
        } catch {
            return '#';
        }
    }

    // Wire-up dos botões e Enter no input
    document.getElementById('searchExecuteBtn')?.addEventListener('click', executeSearchCrossRepo);
    document.getElementById('searchRebuildBtn')?.addEventListener('click', rebuildSearchIndex);
    document.getElementById('searchQueryInput')?.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') executeSearchCrossRepo();
    });

    // Fila de Engenharia Reversa: botões da barra + delegação de clique nos cards
    document.getElementById('rqbStart')?.addEventListener('click', startReversaQueue);
    document.getElementById('rqbClear')?.addEventListener('click', clearReversaQueue);
    document.getElementById('rqbEnqueueAll')?.addEventListener('click', () => enqueueReversaAll(false));
    document.getElementById('rqbEnqueuePending')?.addEventListener('click', () => enqueueReversaAll(true));

    // ════════ Sprint 58: Capacidades — Validar Repo + Benchmark A/B ════════
    // Anti-XSS: TODO conteúdo dinâmico passa por escapeHtml (markdown vai em <pre>,
    // nunca via innerHTML cru). O relatório HTML do benchmark abre em aba isolada
    // por Blob URL (documento standalone gerado pelo nosso backend), não inline.
    (function wireCapacidades() {
        const mdPre = (md) => '<pre style="white-space:pre-wrap;color:#cfcfcf;font-size:13px;'
            + 'background:rgba(0,0,0,0.25);border-radius:6px;padding:12px;margin-top:10px;">'
            + escapeHtml(md || '') + '</pre>';

        // ---- Validar Repositório ----
        const vInput = document.getElementById('validatorInput');
        const vPlanBtn = document.getElementById('validatorPlanBtn');
        const vRunBtn = document.getElementById('validatorRunBtn');
        const vCleanup = document.getElementById('validatorCleanup');
        const vResult = document.getElementById('validatorResult');
        let vRepoDir = '';
        // Etapa 4 (frontend#18): rótulo do alvo PLANEJADO. O "Aprovar e Rodar" mandava
        // repo_dir do último plano com `repo` = o texto ATUAL do campo: editar o campo
        // sem planejar de novo gravava o resultado de A no relatório/histórico de B.
        let vAlvo = '';

        async function validatorPlan() {
            const alvo = (vInput.value || '').trim();
            if (!alvo) { vInput.focus(); return; }
            vPlanBtn.disabled = true; vRunBtn.disabled = true;
            vRepoDir = ''; vAlvo = '';
            vResult.innerHTML = '<em style="color:rgba(255,255,255,0.5)">Planejando…</em>';
            try {
                const r = await fetch('/api/validate/plan', {
                    method: 'POST', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ repo_dir: alvo })
                });
                const data = await r.json();
                if (data.status === 'plano_pronto') {
                    vRepoDir = data.repo_dir || alvo;
                    vAlvo = alvo;
                    vResult.innerHTML = '<strong style="color:#fff;">Stack:</strong> '
                        + escapeHtml((data.stack && data.stack.linguagem) || '?') + mdPre(data.plano_md);
                    vRunBtn.disabled = false;
                } else {
                    vResult.innerHTML = '<span style="color:#F85149;">'
                        + escapeHtml(data.motivo || data.status || 'erro') + '</span>';
                }
            } catch (e) {
                vResult.innerHTML = '<span style="color:#F85149;">Falha: ' + escapeHtml(String(e)) + '</span>';
            } finally { vPlanBtn.disabled = false; }
        }

        async function validatorRun() {
            if (!vRepoDir) return;
            vRunBtn.disabled = true;
            vResult.innerHTML += '<p style="color:rgba(255,255,255,0.5)">Rodando em sandbox…</p>';
            try {
                const r = await fetch('/api/validate/run', {
                    method: 'POST', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        repo_dir: vRepoDir, aprovado: true,
                        repo: vAlvo, cleanup: vCleanup.checked
                    })
                });
                const data = await r.json();
                if (data.status === 'bloqueado') {
                    vResult.innerHTML = '<span style="color:#d29922;">Bloqueado: '
                        + escapeHtml(data.motivo || '') + '</span>';
                } else if (data.status === 'ok') {
                    vResult.innerHTML = '<strong style="color:#fff;">Veredito: '
                        + escapeHtml(data.veredito || '?') + '</strong>' + mdPre(data.report_md);
                } else {
                    vResult.innerHTML = '<span style="color:#F85149;">'
                        + escapeHtml(data.motivo || data.status || 'erro') + '</span>';
                }
            } catch (e) {
                vResult.innerHTML = '<span style="color:#F85149;">Falha: ' + escapeHtml(String(e)) + '</span>';
            } finally { vRunBtn.disabled = false; }
        }

        vPlanBtn?.addEventListener('click', validatorPlan);
        vRunBtn?.addEventListener('click', validatorRun);
        // Alvo editado depois do plano → o plano não vale mais: exige planejar de novo.
        vInput?.addEventListener('input', () => {
            if (vRepoDir && (vInput.value || '').trim() !== vAlvo) {
                vRepoDir = ''; vAlvo = '';
                vRunBtn.disabled = true;
            }
        });

        // ---- Benchmark A/B ----
        const bRuleset = document.getElementById('benchRuleset');
        const bTasks = document.getElementById('benchTasks');
        const bTipo = document.getElementById('benchTipo');
        const bN = document.getElementById('benchN');
        const bSeg = document.getElementById('benchSeg');
        const bRunBtn = document.getElementById('benchRunBtn');
        const bResult = document.getElementById('benchResult');

        async function benchRun() {
            const ruleset = (bRuleset.value || '').trim();
            const tasks = (bTasks.value || '').split('\n').map(s => s.trim()).filter(Boolean)
                .map((spec, i) => ({ nome: 'tarefa-' + (i + 1), spec }));
            if (!ruleset || !tasks.length) {
                bResult.innerHTML = '<span style="color:#d29922;">Informe o ruleset e ao menos 1 tarefa.</span>';
                return;
            }
            bRunBtn.disabled = true;
            bResult.innerHTML = '<em style="color:rgba(255,255,255,0.5)">Rodando benchmark no Ollama (pode demorar)…</em>';
            try {
                const r = await fetch('/api/benchmark/run', {
                    method: 'POST', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        ruleset, ruleset_nome: 'ruleset', tasks, tipo: bTipo.value,
                        n: parseInt(bN.value, 10) || 1, com_seguranca: bSeg.checked
                    })
                });
                const data = await r.json();
                if (data.status !== 'ok') {
                    // Etapa 3 (frontend#11): mostra também o `motivo` da recusa (como o painel
                    // do validador) — antes só o status ("indisponivel", "sem_tarefas"...).
                    const motivo = [data.status || 'erro', data.motivo].filter(Boolean).join(': ');
                    bResult.innerHTML = '<span style="color:#F85149;">' + escapeHtml(motivo) + '</span>';
                    return;
                }
                let html = '<strong style="color:#fff;">Gate:</strong> ' + escapeHtml(data.gate)
                    + ' · <strong style="color:#fff;">Ganho médio:</strong> ' + escapeHtml(String(data.media_delta))
                    + ' ' + escapeHtml(data.metric) + ' · modelo ' + escapeHtml(data.modelo) + mdPre(data.report_md);
                if (data.report_html) {
                    bResult._reportHtml = data.report_html;
                    html += '<button id="benchOpenHtml" class="btn-secondary" style="margin-top:8px;">Abrir relatório HTML</button>';
                }
                bResult.innerHTML = html;
                document.getElementById('benchOpenHtml')?.addEventListener('click', () => {
                    const blob = new Blob([bResult._reportHtml], { type: 'text/html' });
                    window.open(URL.createObjectURL(blob), '_blank', 'noopener');
                });
            } catch (e) {
                bResult.innerHTML = '<span style="color:#F85149;">Falha: ' + escapeHtml(String(e)) + '</span>';
            } finally { bRunBtn.disabled = false; }
        }

        bRunBtn?.addEventListener('click', benchRun);
    })();
    document.getElementById('searchHitsList')?.addEventListener('click', (e) => {
        const btn = e.target.closest('.re-queue-btn');
        if (!btn || btn.disabled) return;
        const rid = btn.getAttribute('data-rid');
        if (rid != null) toggleReversaQueue(rid);
    });

    // ══════════════════════════════════════════════════════════
    // ══════ Varredura Automática de INICIALIZAÇÃO ══════
    // ══════════════════════════════════════════════════════════
    (function pollStartup() {
        // Etapa 4: o #loadingState é compartilhado por TODOS os fluxos. A varredura
        // de inicialização só o usa quando ele está livre e só enquanto continua
        // "dela" (o texto do painel é o que ela escreveu): se o usuário iniciou outro
        // fluxo, ela não sobrescreve a barra dele nem esconde o painel ao terminar
        // (antes o escondia no meio da análise/reavaliação em andamento). O painel só
        // aparece quando a varredura está de fato rodando — com a varredura
        // desligada (padrão) ele não pisca a cada carga.
        let textoDaVarredura = null;
        const painelDaVarredura = () => !!(loadingState && loadingText) && textoDaVarredura !== null
            && !loadingState.classList.contains('hidden') && loadingText.innerHTML === textoDaVarredura;
        const liberarPainel = () => {
            if (painelDaVarredura()) loadingState.classList.add('hidden');
            textoDaVarredura = null;
        };
        const mostrarProgresso = (task) => {
            if (!(loadingState && progressBar && loadingText)) return;
            if (loadingState.classList.contains('hidden')) {  // painel livre: (re)assume
                progressETA.textContent = 'ETA: Calculando...';
                loadingState.classList.remove('hidden');
            } else if (!painelDaVarredura()) {
                return;  // painel ocupado por outro fluxo
            }
            updateProgressUI(task.progress, task.message
                || 'Iniciando varredura de projetos... Roadmaps, Radares e atualizações do histórico.');
            textoDaVarredura = loadingText.innerHTML;
        };
        feather.replace();

        const startupTimer = setInterval(async () => {
            try {
                const res = await fetch('/api/status/startup');
                if (res.status === 404) {  // tarefa inexistente: nada a acompanhar
                    clearInterval(startupTimer);
                    liberarPainel();
                    return;
                }
                if (!res.ok) return;
                const task = await res.json();

                if (task.status === 'not_found') {
                    clearInterval(startupTimer);
                    liberarPainel();
                    return;
                }

                if (task.status === 'completed') {
                    clearInterval(startupTimer);
                    liberarPainel();
                    _showStartupReport(task.result);
                    loadHistory();
                } else if (statusEncerraSemResultado(task.status)) {
                    clearInterval(startupTimer);
                    liberarPainel();
                    alert(mensagemDeEncerramento(task, 'Erro na varredura de inicialização'));
                } else {
                    // Barra de progresso visual centralizada (preenche conforme a % e mostra o número)
                    mostrarProgresso(task);
                }
            } catch (e) {
                console.warn('Startup poll error:', e);
            }
        }, 800);
    })();

    // Chave do relatório de inicialização já mostrado: o resultado fica persistido
    // (background_tasks) e voltaria em TODA recarga da página.
    async function _chaveDoRelatorioDeStartup(result) {
        let pid = '';
        try {
            const r = await fetch('/api/system/ping');
            if (r.ok) pid = String((await r.json()).pid ?? '');
        } catch (_) { /* sem ping: mostra o relatório */ }
        if (!pid) return null;
        const texto = JSON.stringify(result);
        let h = 5381;
        for (let i = 0; i < texto.length; i++) h = ((h * 33) ^ texto.charCodeAt(i)) >>> 0;
        return `neuralrepo.relatorioInicializacao.${pid}.${h.toString(36)}`;
    }

    async function _showStartupReport(result) {
        // Etapa 4 (frontend#14): com STARTUP_SCAN_ENABLED=false (padrão) o backend
        // registra a varredura como concluída com {skipped: true} — o alerta de zeros
        // bloqueava TODA carga da página. E o relatório real aparece uma vez só por
        // processo do servidor (não a cada recarga).
        if (!result || result.skipped) return;
        const chave = await _chaveDoRelatorioDeStartup(result);
        try {
            if (chave && localStorage.getItem(chave)) return;
        } catch (_) { /* storage bloqueado: mostra */ }
        const rm = result.roadmaps || {};
        const rd = result.radares || {};
        const up = result.atualizacoes || {};

        const respondidos = (rm.processados || []).length;
        const igRoadmap = (rm.ignorados || []).length;
        const radarProc = (rd.processados || []).length;
        const igRadar = (rd.ignorados || []).length;
        const reposUpd = up.repos_atualizados || 0;
        const skillsNovas = up.skills_novas || 0;

        const linhas = [
            '=== RELATÓRIO DE INICIALIZAÇÃO ===',
            '',
            '📋 ROADMAPS',
            `  ✅ RESPONDIDOS: ${respondidos}`,
            `  ⏭ IGNORADOS: ${igRoadmap}`,
            '',
            '📡 RADAR DE REAPROVEITAMENTO',
            `  ✅ SOLUÇÕES INJETADAS: ${radarProc}`,
            `  ⏭ IGNORADOS: ${igRadar}`,
            '',
            '🔄 ATUALIZAÇÕES DO HISTÓRICO',
            `  ↑ REPOS ATUALIZADOS: ${reposUpd}`,
            `  ✨ SKILLS NOVAS: ${skillsNovas}`,
        ];
        // brokers#24: broker que falhou devolve {error}; antes o relatório mostrava
        // só zeros, como se não houvesse nada a fazer.
        for (const [rotulo, parte] of [['ROADMAPS', rm], ['RADAR', rd], ['ATUALIZAÇÕES', up]]) {
            const erro = parte.error || '';
            if (erro) linhas.push('', `❌ ${rotulo}: ${erro}`);
        }

        try {
            if (chave) localStorage.setItem(chave, '1');
        } catch (_) { /* storage bloqueado: sem memória entre recargas */ }
        alert(linhas.join('\n'));

        if (typeof Notification !== 'undefined' && Notification.permission === 'granted') {
            new Notification('Varredura Concluída', {
                body: `Roadmaps: ${respondidos} | Radar: ${radarProc} | Repos atualizados: ${reposUpd}`,
            });
        }
    }

    // ══════════════════════════════════════════════════════════
    // ══════ Lógica de ANÁLISE DE REPOSITÓRIO VIA URL ══════
    // ══════════════════════════════════════════════════════════
    // Evento disparado ao clicar no botão de analisar URL do GitHub
    analyzeBtn.addEventListener('click', async () => {
        // Obtém e sanitiza o valor do input de URL
        const url = repoUrlInput.value.trim();
        // Valida se a URL é de um dos hosts que o backend sabe coletar
        // (github_scanner.get_repo_details e hf_scanner)
        const prefixosAceitos = ['https://github.com/', 'https://gitlab.com/',
            'https://bitbucket.org/', 'https://huggingface.co/'];
        if (!url || !prefixosAceitos.some(prefixo => url.startsWith(prefixo))) {
            alert('Por favor, insira uma URL válida do GitHub, GitLab, Bitbucket ou Hugging Face.');
            return;
        }

        // Esconde o dashboard e resultados de arquivos anteriores
        resultDashboard.classList.add('hidden');
        fileResults.classList.add('hidden');

        // Reinicia e exibe a barra de progresso visual
        progressBar.style.width = '0%';
        progressPercent.textContent = '0%';
        progressETA.textContent = 'ETA: Calculando...';
        loadingText.innerHTML = 'Inicializando robô de análise...';
        loadingState.classList.remove('hidden');
        analyzeBtn.disabled = true;
        // Sprint 29: oculta badge LLM até o backend reportar primeiro `llm_info`
        const llmBadge = document.getElementById('llmLiveBadge');
        if (llmBadge) llmBadge.classList.add('hidden');
        // Sprint 33.A: mostra botão cancelar (criado/atualizado abaixo)
        injectCancelButton();

        try {
            // Sprint 25 (Bloco 1): respeita o toggle de Engenharia Reversa.
            // Default = false → análise rápida (~1-2 min). Marcado = pipeline completo (15-30 min).
            const withReversaToggle = document.getElementById('withReversaToggle');
            const withReversa = !!(withReversaToggle && withReversaToggle.checked);

            // Sprint 30: chama o backend. Se retornar `advisor` (repo complexo),
            // mostra modal antes de iniciar a task. Quando o usuário confirma,
            // re-dispara com `acknowledged_size_warning: true` e opcional force_provider.
            const analyzePayload = async (forceProvider = null, ack = false, forceModel = null) => {
                const body = { url, with_reversa: withReversa, acknowledged_size_warning: ack };
                if (forceProvider) body.force_provider = forceProvider;
                if (forceModel) body.force_model = forceModel;
                const r = await fetch('/api/analyze', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(body),
                });
                if (!r.ok) {
                    const errData = await r.json().catch(() => ({}));
                    throw new Error(errData.detail || 'Erro na API');
                }
                return await r.json();
            };

            let response = await analyzePayload(null, false);
            if (response && response.advisor) {
                // Aguarda escolha do usuário no modal
                const choice = await showAdvisorModal(response.advisor);
                if (choice === null) {
                    loadingState.classList.add('hidden');
                    analyzeBtn.disabled = false;
                    return;  // usuário cancelou
                }
                response = await analyzePayload(choice.forceProvider, true, choice.model);
            }

            const { task_id } = response;
            const startTime = Date.now();
            // Sprint 33.A: armazena task_id para o botão cancelar usar
            window._activeTaskId = task_id;
            injectCancelButton();

            // Inicia o Polling (Consultas periódicas do status atual)
            stopActiveFlow();
            activeFlowBtn = analyzeBtn;

            progressTimer = setInterval(async () => {
                try {
                    const taskLog = await lerStatusTarefa(task_id);
                    if (!taskLog) return; // ignora falhas de polling síncrono temp

                    // Se falhou internamente, foi cancelada ou interrompida (restart do servidor)
                    if (statusEncerraSemResultado(taskLog.status)) {
                        stopActiveFlow();
                        loadingState.classList.add('hidden');
                        analyzeBtn.disabled = false;
                        alert(mensagemDeEncerramento(taskLog, 'Erro de processamento'));
                        return;
                    }

                    // Atualiza Interface de Progresso
                    console.log(`Polling task ${task_id}: status=${taskLog.status}, progress=${taskLog.progress}%`);
                    // Barra de progresso visual centralizada (preenche conforme a % e mostra o número)
                    updateProgressUI(taskLog.progress, taskLog.message);
                    // Sprint 29: badge ao vivo com provider/modelo em uso
                    updateLlmLiveBadge(taskLog.llm_info);

                    // Cálculo de Tempo Estimado de Chegada (ETA)
                    if (taskLog.progress > 0 && taskLog.progress < 100) {
                        const elapsedSeconds = (Date.now() - startTime) / 1000;
                        const estimatedTotalSeconds = (elapsedSeconds / taskLog.progress) * 100;
                        const remainingSeconds = Math.max(0, Math.round(estimatedTotalSeconds - elapsedSeconds));
                        progressETA.textContent = `ETA: ${remainingSeconds}s`;
                    }

                    // Se concluiu a extração e IA com sucesso
                    if (taskLog.status === 'completed') {
                        stopActiveFlow();
                        // Joga os JSON validos final para renderização na Tela
                        populateResult(taskLog.result);
                        loadingState.classList.add('hidden');
                        resultDashboard.classList.remove('hidden');
                        feather.replace();
                        analyzeBtn.disabled = false;
                        progressETA.textContent = 'Concluído!';

                        // Notificação nativa persistente se autorizado
                        if (Notification.permission === "granted") {
                            // Ícone local: buscar o logo no GitHub/Hugging Face fazia o
                            // navegador chamar sites de terceiros a cada análise.
                            new Notification("Ollama finalizou a análise!", {
                                body: `O recurso ${nomeDoResultado(taskLog.result) || 'solicitado'} foi inspecionado com sucesso.`,
                                icon: ICONE_NOTIFICACAO
                            });
                        }

                    }
                } catch (pe) {
                    console.error('Erro no polling:', pe);
                }
            }, 500); // 500ms de ping

        } catch (error) {
            console.error(error);
            alert(`Erro ao solicitar análise inicial: ${error.message}`);
            loadingState.classList.add('hidden');
            analyzeBtn.disabled = false;
        }
    });

    // Etapa 3 (frontend#6): o resultado do Hugging Face (analyze_hf_resource) usa
    // outro esquema de chaves — `recurso` (nome) e `analise_tecnica` (descrição) — e
    // o dashboard lia só as do GitHub: mostrava "Repositório" e "Sem descrição.".
    // Mesmo mapeamento que repo_persistence já aplica ao salvar no histórico.
    function nomeDoResultado(data) {
        return (data && (data.repositorio || data.recurso)) || '';
    }
    function descricaoDoResultado(data) {
        return (data && (data.descricao_simplificada || data.analise_tecnica || data.resumo)) || '';
    }

    // Função que distribui os dados da análise nos elementos do Dashboard
    function populateResult(data) {
        // Define o nome do repositório (GitHub) ou do recurso (Hugging Face)
        rRepoName.textContent = nomeDoResultado(data) || "Repositório";
        // Define a descrição simplificada do projeto (ou a análise técnica do HF)
        rDescription.textContent = descricaoDoResultado(data) || "Sem descrição.";
        // Define o texto de segurança
        rIsSafe.textContent = data.seguro || "Indeterminado";
        // Define a cor do texto de segurança (verde para sim, vermelho para não)
        rIsSafe.className = 'value ' + ((data.seguro && data.seguro.toLowerCase().includes('sim')) ? 'status-yes' : 'status-no');
        // Define o parágrafo de observações de segurança
        rSecurityObs.textContent = data.observacoes_seguranca || "Sem observações.";
        // Obtém o nível de risco em minúsculo para lógica visual
        const risk = (data.nivel_risco || "").toLowerCase();
        // Classe CSS padrão para risco médio
        let riskClass = "badge-medium";
        // Altera para classe de baixo risco se contiver a palavra baixo
        if (risk.includes("baixo")) riskClass = "badge-low";
        // Altera para classe de alto risco se contiver palavras graves
        if (risk.includes("alto") || risk.includes("crítico") || risk.includes("critico")) riskClass = "badge-high";
        // Define o texto do badge de risco
        rRiskBadge.textContent = `Risco ${data.nivel_risco || "Desconhecido"}`;
        // Aplica a classe CSS correspondente ao nível de risco
        rRiskBadge.className = `risk-badge ${riskClass}`;
        // Insere o texto de aplicabilidade convertendo quebras de linha em <br>
        // ANTI-XSS: estes campos vêm do LLM a partir do README (conteúdo NÃO
        // confiável de um repo arbitrário) e eram inseridos crus via innerHTML —
        // vetor de XSS persistente. Escapamos com escHtml ANTES de trocar \n por
        // <br/>, preservando só a quebra de linha como HTML.
        rApplicability.innerHTML = escHtml(data.aplicabilidade || "Indeterminado").replace(/\n/g, '<br/>');
        // Insere o texto de cuidados na implementação convertendo quebras de linha
        rCare.innerHTML = escHtml(data.cuidados_implementacao || "Requer cuidado.").replace(/\n/g, '<br/>');

        // Metadados técnicos extras (Hugging Face). Etapa 3 (frontend#12): o quadro era
        // ACRESCENTADO a cada análise e nunca removido — depois de dois modelos havia
        // dois quadros, e um repo do GitHub seguia exibindo a licença/VRAM de outro
        // modelo. Remove os anteriores e desenha no máximo um, do resultado atual.
        rDescription.parentElement.querySelectorAll('.hf-meta-board').forEach(el => el.remove());
        if (data.licenca_comercial || data.vram_estimada) {
            const techInfo = `
                <div class="hf-meta-board" style="margin-top: 15px; padding: 10px; background: rgba(0,0,0,0.2); border-radius: 8px; border-left: 3px solid #ffbd2e;">
                    <p style="font-size: 0.85rem; color: #ffbd2e; font-weight: 700; margin-bottom: 5px;">ESPECIFICAÇÕES IA</p>
                    <p style="font-size: 0.9rem; color: #fff;"><strong>Licença Comercial:</strong> ${escHtml(data.licenca_comercial || 'Desconhecida')}</p>
                    <p style="font-size: 0.9rem; color: #fff;"><strong>VRAM Estimada:</strong> ${escHtml(data.vram_estimada || 'N/A')}</p>
                </div>
            `;
            rDescription.insertAdjacentHTML('afterend', techInfo);
        }
    }


    // ══════════════════════════════════════════════════════════
    // ══════ Lógica de UPLOAD E PROCESSAMENTO DE ARQUIVOS ══════
    // ══════════════════════════════════════════════════════════
    // Simula clique no input de arquivo oculto ao clicar na zona visível
    uploadZone.addEventListener('click', () => fileInput.click());

    // Evento de arraste de arquivo sobre a zona (estilização)
    uploadZone.addEventListener('dragover', (e) => {
        // Previne o comportamento padrão do navegador de abrir o arquivo
        e.preventDefault();
        // Adiciona classe visual de destaque
        uploadZone.classList.add('drag-over');
    });
    // Remove destaque visual ao sair do arraste
    uploadZone.addEventListener('dragleave', () => {
        uploadZone.classList.remove('drag-over');
    });
    // Trata o evento de soltura do arquivo na zona (drop)
    uploadZone.addEventListener('drop', (e) => {
        // Previne abertura do arquivo
        e.preventDefault();
        // Limpa destaque visual
        uploadZone.classList.remove('drag-over');
        // Se houver arquivos na coleção, processa o primeiro
        if (e.dataTransfer.files.length > 0) {
            processFile(e.dataTransfer.files[0]);
        }
    });

    // Evento disparado quando o usuário seleciona um arquivo via diálogo clássico
    fileInput.addEventListener('change', () => {
        if (fileInput.files.length > 0) {
            // Encaminha o arquivo para a função de processamento
            processFile(fileInput.files[0]);
            // Reseta o valor do input para permitir re-upload do mesmo arquivo
            fileInput.value = '';
        }
    });

    // Fecha o painel de resultados temporários de arquivo
    if (closeFileResults) closeFileResults.addEventListener('click', () => {
        fileResults.classList.add('hidden');
    });

    // Envia arquivo, exibe tabela imediatamente e atualiza cada linha conforme análise termina
    async function processFile(file) {
        const validExts = ['.txt', '.pdf', '.docx', '.doc'];
        const ext = '.' + file.name.split('.').pop().toLowerCase();
        if (!validExts.includes(ext)) {
            alert(`Formato não suportado: ${ext}\nUse: .txt, .pdf ou .docx`);
            return;
        }

        resultDashboard.classList.add('hidden');
        fileResults.classList.add('hidden');
        loadingText.innerHTML = `Lendo arquivo <strong>${escHtml(file.name)}</strong>...`;
        loadingState.classList.remove('hidden');
        analyzeBtn.disabled = true;

        const formData = new FormData();
        formData.append('file', file);

        try {
            const response = await fetch('/api/analyze_file', { method: 'POST', body: formData });
            const data = await response.json();

            if (!response.ok) throw new Error(data.detail || 'Erro na análise do arquivo');

            const { task_id, urls } = data;

            // Mostra tabela imediatamente com todas as URLs
            renderFileTable(urls, file.name);
            loadingState.classList.add('hidden');

            // Map de URL → elemento DOM para atualização direta
            const rowMap = new Map();
            fileResultsBody.querySelectorAll('.repo-row').forEach(row => {
                rowMap.set(row.dataset.url, row);
            });

            // Contador de concluídos no cabeçalho
            let doneCount = 0;
            const total = urls.length;
            const updateCounter = () => {
                const counterEl = document.getElementById('fileRepoCounter');
                if (counterEl) counterEl.textContent = `${doneCount}/${total} analisados`;
            };

            // Polling: atualiza cada linha individualmente
            stopActiveFlow();
            activeFlowBtn = analyzeBtn;
            progressTimer = setInterval(async () => {
                try {
                    const taskLog = await lerStatusTarefa(task_id);
                    if (!taskLog) return;

                    if (statusEncerraSemResultado(taskLog.status)) {
                        stopActiveFlow();
                        analyzeBtn.disabled = false;
                        alert(mensagemDeEncerramento(taskLog, 'Erro ao processar arquivo'));
                        return;
                    }

                    if (taskLog.repos) {
                        for (const [url, repoStatus] of Object.entries(taskLog.repos)) {
                            const row = rowMap.get(url);
                            if (!row) continue;
                            const prev = row.dataset.status || 'pending';
                            if (prev !== repoStatus.status) {
                                row.dataset.status = repoStatus.status;
                                updateRepoRow(row, repoStatus);
                                if (repoStatus.status === 'done' || repoStatus.status === 'error') {
                                    doneCount++;
                                    updateCounter();
                                }
                            }
                        }
                    }

                    if (taskLog.status === 'completed') {
                        stopActiveFlow();
                        analyzeBtn.disabled = false;
                        const counterEl = document.getElementById('fileRepoCounter');
                        if (counterEl) counterEl.textContent = `${total}/${total} — concluído ✓`;
                    }
                } catch (pollErr) {
                    console.warn('Polling error:', pollErr);
                }
            }, 800);

        } catch (error) {
            console.error(error);
            alert(`Erro: ${error.message}`);
            loadingState.classList.add('hidden');
            analyzeBtn.disabled = false;
        }
    }

    // Renderiza a tabela de repositórios com todas as linhas em estado "Aguardando"
    function renderFileTable(urls, filename) {
        // Etapa 4 (frontend#20): textContent não interpreta HTML — escapar aqui
        // mostrava as entidades ("R&amp;D links.txt").
        fileResultsTitle.textContent = `"${filename}"`;
        fileResultsBody.innerHTML = `
            <div class="file-repo-summary">
                <span id="fileRepoTotal">${urls.length} repositórios detectados</span>
                <span id="fileRepoCounter" class="file-repo-counter">0/${urls.length} analisados</span>
            </div>`;

        urls.forEach(adicionarLinhaRepo);

        fileResults.classList.remove('hidden');
    }

    // Uma linha "Aguardando" da tabela de repositórios (também usada para reanexar
    // a uma reavaliação em lote já em andamento — frontend#15).
    function adicionarLinhaRepo(url) {
        const parts = url.replace(/\/$/, '').split('/');
        const repoLabel = parts.slice(-2).join('/');
        const row = document.createElement('div');
        row.className = 'repo-row';
        row.dataset.url = url;
        row.dataset.status = 'pending';
        row.innerHTML = `
            <div class="repo-row-header">
                <div class="repo-row-name">
                    <svg class="repo-icon" viewBox="0 0 16 16" fill="currentColor" width="14" height="14"><path d="M2 2.5A2.5 2.5 0 0 1 4.5 0h8.75a.75.75 0 0 1 .75.75v12.5a.75.75 0 0 1-.75.75h-2.5a.75.75 0 0 1 0-1.5h1.75v-2h-8a1 1 0 0 0-.714 1.7.75.75 0 1 1-1.072 1.05A2.495 2.495 0 0 1 2 11.5Zm10.5-1h-8a1 1 0 0 0-1 1v6.708A2.486 2.486 0 0 1 4.5 9h8Z"/></svg>
                    <a href="${escapeHtml(safeUrl(url))}" target="_blank" rel="noopener">${escHtml(repoLabel)}</a>
                </div>
                <span class="repo-badge pending">Aguardando</span>
            </div>
            <div class="repo-row-bar"><div class="repo-bar-fill"></div></div>
            <div class="repo-row-details"></div>`;
        fileResultsBody.appendChild(row);
        return row;
    }

    // Atualiza uma linha da tabela com o novo status do repositório
    function updateRepoRow(row, repoStatus) {
        const badge = row.querySelector('.repo-badge');
        const barFill = row.querySelector('.repo-bar-fill');
        const details = row.querySelector('.repo-row-details');

        if (repoStatus.status === 'analyzing') {
            badge.className = 'repo-badge analyzing';
            badge.textContent = 'Analisando...';
            barFill.className = 'repo-bar-fill analyzing';

        } else if (repoStatus.status === 'done') {
            const d = repoStatus.data || {};
            const risk = (d.nivel_risco || '').toLowerCase();
            const riskClass = risk.includes('baixo') ? 'low' : risk.includes('alto') || risk.includes('crít') ? 'high' : 'medium';
            badge.className = `repo-badge done risk-${riskClass}`;
            badge.textContent = d.nivel_risco || 'Analisado';
            barFill.className = 'repo-bar-fill done';
            barFill.style.width = '100%';

            // frontend#6: descrição do HF vem em `analise_tecnica`
            const desc = escHtml(descricaoDoResultado(d).substring(0, 200));
            const aplic = escHtml((d.aplicabilidade || '').substring(0, 150));
            const seguro = d.seguro || '';
            const segIcon = seguro === 'Sim' ? '✅' : seguro === 'Não' ? '🚫' : '⚠️';
            details.innerHTML = `
                <p class="repo-detail-desc">${desc}</p>
                <div class="repo-detail-tags">
                    <span class="repo-tag">${segIcon} ${escHtml(seguro)}</span>
                    ${aplic ? `<span class="repo-tag aplic">${escHtml(d.aplicabilidade || '').substring(0, 100)}</span>` : ''}
                    ${repoStatus.acao === 'novo' ? '<span class="repo-tag new">Novo</span>' : '<span class="repo-tag updated">Reavaliado</span>'}
                </div>`;
            feather.replace();

        } else if (repoStatus.status === 'error') {
            badge.className = 'repo-badge error';
            badge.textContent = 'Erro';
            barFill.className = 'repo-bar-fill error';
            barFill.style.width = '100%';
            details.innerHTML = `<span class="repo-error-msg">${escHtml(repoStatus.error || 'Erro desconhecido')}</span>`;
        }
    }

    /**
     * Exibe no painel #fileResults o resumo de um "Escanear Projeto" concluído
     * (`result` do scan_projects_runner): repositórios e skills analisados
     * (novos/reavaliados), erros por item e a Reversa agendada em background.
     * Usa as classes legadas do scan de projetos (.file-result-item +
     * .result-new/.result-updated/.result-error). Todo texto vem escapado.
     *
     * @param {object} result  {repos_analisados, skills_analisadas, errors, message, reversa_task_id?, ...}
     * @param {string} titulo  Título do painel (ex.: "Scan: MeuProjeto")
     */
    function displayFileResults(result, titulo) {
        const data = result || {};
        const repos = Array.isArray(data.repos_analisados) ? data.repos_analisados : [];
        const skills = Array.isArray(data.skills_analisadas) ? data.skills_analisadas : [];
        const erros = Array.isArray(data.errors) ? data.errors : [];

        fileResultsTitle.textContent = titulo || 'Resultados';
        const resumo = data.message || `${repos.length + skills.length} item(ns) analisado(s).`;
        let itens = '';

        repos.forEach(r => {
            const novo = r.acao === 'novo';
            const url = String(r.url || '');
            const rotulo = r.nome || url.replace(/\/$/, '').split('/').slice(-2).join('/');
            itens += `
                <div class="file-result-item ${novo ? 'result-new' : 'result-updated'}">
                    <i data-feather="${novo ? 'plus-circle' : 'refresh-cw'}"></i>
                    <a href="${escapeHtml(safeUrl(url))}" target="_blank" rel="noopener" style="color: inherit;">${escHtml(rotulo)}</a>
                    <span class="repo-tag ${novo ? 'new' : 'updated'}">${novo ? 'Novo' : 'Reavaliado'}</span>
                </div>`;
        });

        skills.forEach(s => {
            const nova = s.acao === 'nova';
            itens += `
                <div class="file-result-item ${nova ? 'result-new' : 'result-updated'}">
                    <i data-feather="zap"></i>
                    <span>Skill: ${escHtml(s.nome || '')}</span>
                    <span class="repo-tag ${nova ? 'new' : 'updated'}">${nova ? 'Nova' : 'Reavaliada'}</span>
                </div>`;
        });

        erros.forEach(e => {
            itens += `
                <div class="file-result-item result-error">
                    <i data-feather="alert-triangle"></i>
                    <span>${escHtml(e.item || e.tipo || 'item')}: ${escHtml(e.error || 'erro desconhecido')}</span>
                </div>`;
        });

        if (!repos.length && !skills.length && !erros.length) {
            itens += '<div class="file-result-item">Nenhum repositório ou skill analisado.</div>';
        }

        if (data.reversa_task_id) {
            itens += `
                <div class="file-result-item">
                    <i data-feather="cpu"></i>
                    <span>Engenharia Reversa agendada em background: ${Number(data.reversa_local_count) || 0} projeto(s) local(is) + ${Number(data.reversa_url_count) || 0} URL(s).</span>
                </div>`;
        }

        fileResultsBody.innerHTML = `
            <div class="file-repo-summary">
                <span>${escHtml(resumo)}</span>
                <span class="file-repo-counter">${repos.length} repo(s) · ${skills.length} skill(s) · ${erros.length} erro(s)</span>
            </div>
            <div style="display: flex; flex-direction: column; gap: 8px; padding-top: 12px;">${itens}</div>`;
        fileResults.classList.remove('hidden');
        feather.replace();
    }

    // ══════════════════════════════════════════════════════════
    // ══════ Lógica de SCAN DE PROJETOS LOCAIS ══════
    // ══════════════════════════════════════════════════════════
    // Função assíncrona para buscar a lista de pastas em PROJECTS_PATH
    async function loadProjects() {
        try {
            // Chama o endpoint que lista os diretórios locais
            const res = await fetch('/api/projects');
            // Converte para array de strings
            const projects = await res.json();
            // Reseta o select com as opções padrão e o item "Todos"
            projectSelect.innerHTML = '<option value="" disabled selected>📝 Selecione um projeto...</option><option value="Todos">💡 TODOS OS PROJETOS</option>';
            // Adiciona cada projeto encontrado como uma opção no select
            projects.forEach(p => {
                const opt = document.createElement('option');
                opt.value = p;
                opt.textContent = `📁 ${p}`;
                projectSelect.appendChild(opt);
            });
        } catch (err) {
            // Em caso de erro, exibe mensagem no console e no select
            console.error("Erro ao carregar projetos:", err);
            projectSelect.innerHTML = '<option value="" disabled selected>Erro ao carregar projetos</option>';
        }
    }

    // Evento de clique no botão de escanear projeto local
    scanProjectBtn.addEventListener('click', async () => {
        // Obtém o projeto selecionado no drop-down
        const project = projectSelect.value;
        // Valida seleção
        if (!project) {
            alert('Por favor, selecione um projeto para escanear.');
            return;
        }

        // Alerta especial para scan total devido ao tempo de execução
        if (project === "Todos") {
            if (!confirm('Tem certeza que deseja escanear TODOS os projetos? Isso pode levar muitos minutos e processar milhares de arquivos.')) return;
        }

        // Prepara UI de loading reusing os mesmos elementos do upload/URL
        resultDashboard.classList.add('hidden');
        fileResults.classList.add('hidden');

        progressBar.style.width = '0%';
        progressPercent.textContent = '0%';
        progressETA.textContent = 'ETA: Calculando...';

        // Texto informativo sobre a busca de links e skills
        loadingText.innerHTML = `Escaneando projeto(s): <strong>${escHtml(project)}</strong> localmente... <br><span class="micro-text">Lendo arquivos e varrendo diretórios usando IA local.</span>`;
        loadingState.classList.remove('hidden');
        // Bloqueia o botão durante o scan
        scanProjectBtn.disabled = true;

        try {
            // Requisição POST recebendo task_id
            const response = await fetch('/api/scan_projects', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ project })
            });

            if (!response.ok) {
                const errData = await response.json();
                throw new Error(errData.detail || 'Erro no agendamento do escaneamento');
            }

            const { task_id } = await response.json();
            const startTime = Date.now();

            stopActiveFlow();
            activeFlowBtn = scanProjectBtn;

            progressTimer = setInterval(async () => {
                try {
                    const taskLog = await lerStatusTarefa(task_id);
                    if (!taskLog) return;

                    if (statusEncerraSemResultado(taskLog.status)) {
                        stopActiveFlow();
                        loadingState.classList.add('hidden');
                        scanProjectBtn.disabled = false;
                        alert(mensagemDeEncerramento(taskLog, 'Erro no Scan'));
                        return;
                    }

                    // Barra de progresso visual centralizada (preenche conforme a % e mostra o número)
                    updateProgressUI(taskLog.progress, taskLog.message);

                    if (taskLog.progress > 0 && taskLog.progress < 100) {
                        const elapsed = (Date.now() - startTime) / 1000;
                        const totalEst = (elapsed / taskLog.progress) * 100;
                        const rem = Math.max(0, Math.round(totalEst - elapsed));
                        progressETA.textContent = `ETA: ${rem}s`;
                    }

                    if (taskLog.status === 'completed') {
                        stopActiveFlow();
                        loadingState.classList.add('hidden');
                        scanProjectBtn.disabled = false;
                        progressETA.textContent = 'Concluído!';

                        // Exibe os resultados usando a mesma lógica de painel de arquivos
                        displayFileResults(taskLog.result, `Scan: ${project}`);

                        if (Notification.permission === "granted") {
                            new Notification("Scan concluído!", { body: `A verificação do projeto ${project} finalizou.`, icon: ICONE_NOTIFICACAO });
                        }
                    }
                } catch (pe) { console.error('Polling error', pe); }
            }, 500);

        } catch (error) {
            console.error(error);
            alert(`Erro: ${error.message}`);
            loadingState.classList.add('hidden');
            scanProjectBtn.disabled = false;
        }
    });

    // ══════════════════════════════════════════════════════════
    // ══════ Engenharia Reversa de PROGRAMA LOCAL (Sprint 47 — v1.1) ══════
    // ══════════════════════════════════════════════════════════
    /**
     * Dispara a engenharia reversa completa da pasta de instalação de um
     * programa qualquer no computador (fora do sandbox de PROJECTS_PATH).
     *
     * Fluxo:
     *   1. Lê #localPathInput; se vazio, avisa e retorna.
     *   2. POST /api/reversa/scan_local com doc_level "completo".
     *   3. Se o backend recusar por "fora do sandbox" (400), oferece autorizar
     *      via POST /api/reversa/authorize_path e RE-TENTA o scan_local uma vez.
     *   4. No sucesso (task_id), faz polling em GET /api/status/{task_id}
     *      reusando o mesmo padrão dos demais fluxos, mostrando program_kind +
     *      progresso e, ao concluir, o resultado (Blueprint/Inventário) + token.
     */
    async function startLocalScan() {
        // 1. Lê e valida o caminho informado
        const path = (localPathInput.value || '').trim();
        if (!path) {
            if (localScanStatus) localScanStatus.textContent = 'Informe o caminho da pasta de instalação do programa.';
            localPathInput.focus();
            return;
        }

        // Guarda de re-entrância: há um ÚNICO progressTimer global (activeFlowBtn).
        // Iniciar outro fluxo órfã o polling do atual (o botão "Fazer Eng. Reversa"
        // do seletor dispara isto programaticamente, contornando o disabled). Bloqueia.
        if (activeFlowBtn) {
            if (localScanStatus) localScanStatus.textContent = 'Uma análise já está em andamento — aguarde concluir ou cancele antes de iniciar outra.';
            return;
        }

        // Corpo fixo: doc_level "completo" (Blueprint + plano de reconstrução)
        const scanBody = {
            path,
            recursivo: true,
            doc_level: "completo",
            incluir_assets: true,
            max_files: 5000,
        };

        // Dispara o scan_local; se cair em "fora do sandbox" (400), pergunta ao
        // usuário e tenta autorizar. Retorna a resposta final de scan_local.
        async function dispararScan() {
            return fetch('/api/reversa/scan_local', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(scanBody),
            });
        }

        localScanBtn.disabled = true;
        if (localScanStatus) localScanStatus.textContent = 'Agendando análise local...';

        try {
            let response = await dispararScan();

            // 3. Pasta fora do sandbox → oferecer autorização (admin/loopback)
            if (response.status === 400) {
                let errData = {};
                try { errData = await response.json(); } catch { errData = {}; }
                const detalhe = String(errData.detail || '');
                if (/sandbox/i.test(detalhe)) {
                    const autorizar = confirm("Pasta fora do sandbox. Autorizar e analisar?");
                    if (!autorizar) {
                        if (localScanStatus) localScanStatus.textContent = 'Análise cancelada (pasta não autorizada).';
                        localScanBtn.disabled = false;
                        return;
                    }
                    const authRes = await fetch('/api/reversa/authorize_path', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ path }),
                    });
                    let authData = {};
                    try { authData = await authRes.json(); } catch { authData = {}; }
                    if (!authRes.ok || !authData.authorized) {
                        // 403 denylist / 401 admin → mostra a mensagem do backend
                        const msg = authData.detail || `Autorização negada (HTTP ${authRes.status}).`;
                        if (localScanStatus) localScanStatus.innerHTML = escapeHtml(String(msg));
                        localScanBtn.disabled = false;
                        return;
                    }
                    // Autorizado → RE-TENTA o scan_local uma única vez
                    response = await dispararScan();
                } else {
                    const msg = detalhe || 'Falha ao agendar a análise local.';
                    if (localScanStatus) localScanStatus.innerHTML = escapeHtml(String(msg));
                    localScanBtn.disabled = false;
                    return;
                }
            }

            if (!response.ok) {
                let errData = {};
                try { errData = await response.json(); } catch { errData = {}; }
                const msg = errData.detail || `Falha ao agendar a análise local (HTTP ${response.status}).`;
                if (localScanStatus) localScanStatus.innerHTML = escapeHtml(String(msg));
                localScanBtn.disabled = false;
                return;
            }

            // 4. Sucesso → polling em /api/status/{task_id}
            const { task_id } = await response.json();
            if (localScanStatus) localScanStatus.textContent = 'Análise iniciada. Acompanhando o progresso...';

            // Reusa o progressTimer/activeFlowBtn global (mesmo padrão dos demais)
            stopActiveFlow();
            activeFlowBtn = localScanBtn;

            progressTimer = setInterval(async () => {
                try {
                    const taskLog = await lerStatusTarefa(task_id);
                    if (!taskLog) return;

                    if (statusEncerraSemResultado(taskLog.status)) {
                        stopActiveFlow();
                        if (localScanStatus) localScanStatus.innerHTML = escapeHtml(
                            mensagemDeEncerramento(taskLog, 'Erro', 'desconhecido'));
                        return;
                    }

                    // program_kind aparece no result assim que a classificação roda
                    const kind = taskLog.result && taskLog.result.program_kind;
                    const pct = Math.max(0, Math.min(100, Math.round(Number(taskLog.progress) || 0)));
                    const linhaKind = kind ? `[${escapeHtml(String(kind))}] ` : '';
                    if (localScanStatus) {
                        localScanStatus.innerHTML = `${linhaKind}${pct}% — ${escapeHtml(String(taskLog.message || ''))}`;
                    }

                    if (taskLog.status === 'completed') {
                        stopActiveFlow();
                        const result = taskLog.result || {};
                        const kindFinal = result.program_kind ? escapeHtml(String(result.program_kind)) : '?';
                        // Inventário (binário) vem em result.inventory_md; fonte gera Blueprint
                        const ehInventario = !!result.inventory_md;
                        const tipoDoc = ehInventario ? 'Inventário de Binário' : 'Blueprint + plano de reconstrução';
                        const token = result.token || result.repo_name || '';
                        const tokenLinha = token ? ` · token: <strong>${escapeHtml(String(token))}</strong>` : '';
                        if (localScanStatus) {
                            localScanStatus.innerHTML =
                                `Concluído — tipo <strong>${kindFinal}</strong>. ` +
                                `Gerado: ${escapeHtml(tipoDoc)}${tokenLinha}. ` +
                                `Artefatos em <code>_reversa_sdd/</code>.`;
                        }
                        if (Notification.permission === "granted") {
                            new Notification("Análise local concluída!", {
                                body: `Programa ${kindFinal} documentado.`,
                                icon: ICONE_NOTIFICACAO,
                            });
                        }
                    }
                } catch (pe) { console.error('Polling error (local scan)', pe); }
            }, 500);

        } catch (error) {
            console.error(error);
            if (localScanStatus) localScanStatus.innerHTML = escapeHtml(`Erro: ${error.message}`);
            localScanBtn.disabled = false;
        }
    }

    // Wire-up: clique no botão de análise local + Enter no campo de caminho
    localScanBtn?.addEventListener('click', startLocalScan);
    localPathInput?.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') { e.preventDefault(); startLocalScan(); }
    });

    // ══════════════════════════════════════════════════════════
    // ══════ Seletor de PROGRAMAS INSTALADOS (2026-06-11) ══════
    // ══════════════════════════════════════════════════════════
    // Lista os programas da máquina (GET /api/reversa/installed_programs) e, ao
    // clicar, preenche #localPathInput e dispara startLocalScan() — reuso TOTAL
    // do fluxo existente (scan_local + authorize_path + polling). Filtro client-side.

    // Rótulos amigáveis do badge de tipo (espelha os kinds do backend).
    const KIND_LABELS = {
        electron: 'Electron', dotnet: '.NET', java: 'Java',
        python_frozen: 'Python', native: 'Nativo', desconhecido: '?',
    };

    function renderInstalledPrograms(programs) {
        if (!installedProgramsList) return;
        installedProgramsList.innerHTML = '';
        if (!programs.length) {
            installedProgramsList.style.display = 'none';
            return;
        }
        for (const p of programs) {
            const li = document.createElement('li');
            li.className = 'program-item';
            const kind = p.kind || 'desconhecido';
            const meta = [p.publisher, p.version].filter(Boolean).join(' · ');
            const temPasta = !!p.install_location;
            const storeTag = p.source === 'store'
                ? ' <span class="program-store" title="App da Microsoft Store (MSIX)">Store</span>'
                : '';

            li.innerHTML = `
                <span class="program-kind kind-${escapeHtml(kind)}">${escapeHtml(KIND_LABELS[kind] || kind)}</span>
                <div class="program-info">
                    <div class="program-name">${escapeHtml(p.name)}${storeTag}</div>
                    <div class="program-meta">${escapeHtml(meta)}</div>
                    <div class="program-path">${escapeHtml(p.install_location || 'sem pasta de instalação')}</div>
                </div>`;

            const btn = document.createElement('button');
            btn.className = 'primary-btn program-re-btn';
            btn.textContent = 'Fazer Eng. Reversa';
            btn.disabled = !temPasta;
            if (!temPasta) btn.title = 'Sem pasta de instalação registrada — nada para escanear';
            btn.addEventListener('click', () => reverseInstalledProgram(p.install_location));
            li.appendChild(btn);
            installedProgramsList.appendChild(li);
        }
        installedProgramsList.style.display = '';
    }

    function applyProgramsFilter() {
        const q = (programsFilterInput?.value || '').trim().toLowerCase();
        const filtrados = q
            ? _installedProgramsCache.filter(p =>
                (p.name || '').toLowerCase().includes(q) ||
                (p.publisher || '').toLowerCase().includes(q))
            : _installedProgramsCache;
        renderInstalledPrograms(filtrados);
        if (installedProgramsStatus) {
            installedProgramsStatus.textContent =
                `${filtrados.length} de ${_installedProgramsCache.length} programa(s)`;
        }
    }

    async function loadInstalledPrograms() {
        if (!loadProgramsBtn) return;
        loadProgramsBtn.disabled = true;
        if (installedProgramsStatus) installedProgramsStatus.textContent = 'Listando programas instalados...';
        try {
            const res = await fetch('/api/reversa/installed_programs');
            if (!res.ok) {
                if (installedProgramsStatus) installedProgramsStatus.textContent = `Erro ao listar programas (HTTP ${res.status}).`;
                return;
            }
            const data = await res.json();
            if (!data.supported) {
                if (installedProgramsStatus) installedProgramsStatus.textContent =
                    'Enumeração de programas só é suportada no Windows.';
                return;
            }
            _installedProgramsCache = data.programs || [];
            if (programsFilterWrapper) {
                programsFilterWrapper.style.display = _installedProgramsCache.length ? '' : 'none';
            }
            applyProgramsFilter();
        } catch (error) {
            console.error(error);
            if (installedProgramsStatus) installedProgramsStatus.textContent = `Erro ao listar: ${error.message}`;
        } finally {
            loadProgramsBtn.disabled = false;
        }
    }

    // Reusa TODO o fluxo de scan local: preenche o caminho e dispara startLocalScan
    // (que já trata scan_local + autorização de pasta fora do sandbox + polling).
    function reverseInstalledProgram(path) {
        if (!path) return;
        if (localPathInput) localPathInput.value = path;
        localPathInput?.scrollIntoView({ behavior: 'smooth', block: 'center' });
        startLocalScan();
    }

    loadProgramsBtn?.addEventListener('click', loadInstalledPrograms);
    programsFilterInput?.addEventListener('input', applyProgramsFilter);

    // ══════════════════════════════════════════════════════════
    // ══════ Lógica de DESCOBERTA PROATIVA (WEB) ══════
    // ══════════════════════════════════════════════════════════
    proactiveSearchBtn.addEventListener('click', async () => {
        proactiveSearchBtn.disabled = true;
        discoveryResults.classList.add('hidden');
        discoveryResultsBody.innerHTML = '';

        progressBar.style.width = '0%';
        progressPercent.textContent = '0%';
        progressETA.textContent = 'ETA: Inicializando...';

        loadingText.innerHTML = 'Agente de Busca Proativa em ação... <br><span class="micro-text">Lendo contexto dos seus projetos e pesquisando no GitHub.</span>';
        loadingState.classList.remove('hidden');

        try {
            const filters = {
                language: filterLanguage.value || "",
                min_stars: parseInt(filterMinStars.value || "0", 10) || 0,
                tema: filterTema.value.trim() || "",
            };
            const res = await fetch('/api/proactive_search', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(filters),
            });
            if (!res.ok) {
                const errData = await res.json();
                throw new Error(errData.detail || 'Falha na inicialização da busca');
            }

            const { task_id } = await res.json();
            const startTime = Date.now();

            stopActiveFlow();
            activeFlowBtn = proactiveSearchBtn;

            progressTimer = setInterval(async () => {
                try {
                    const taskLog = await lerStatusTarefa(task_id);
                    if (!taskLog) return;

                    if (statusEncerraSemResultado(taskLog.status)) {
                        stopActiveFlow();
                        loadingState.classList.add('hidden');
                        proactiveSearchBtn.disabled = false;
                        alert(mensagemDeEncerramento(taskLog, 'Erro de Agente'));
                        return;
                    }

                    // Barra de progresso visual centralizada (preenche conforme a % e mostra o número)
                    updateProgressUI(taskLog.progress, taskLog.message);

                    if (taskLog.progress > 0 && taskLog.progress < 100) {
                        const elapsed = (Date.now() - startTime) / 1000;
                        const totalEst = (elapsed / taskLog.progress) * 100;
                        const rem = Math.max(0, Math.round(totalEst - elapsed));
                        progressETA.textContent = `ETA: ${rem}s`;
                    }

                    if (taskLog.status === 'completed') {
                        stopActiveFlow();
                        loadingState.classList.add('hidden');
                        proactiveSearchBtn.disabled = false;
                        progressETA.textContent = 'Concluído!';

                        const data = taskLog.result;
                        if (data.suggestions && data.suggestions.length > 0) {
                            data.suggestions.forEach(item => {
                                discoveryResultsBody.appendChild(createDiscoveryCard(item));
                            });
                            discoveryResults.classList.remove('hidden');
                            feather.replace();
                        } else {
                            alert('Nenhuma sugestão nova baseada nos seus projetos locais hoje.');
                        }
                    }
                } catch (pe) { console.error('Polling error', pe); }
            }, 500);

        } catch (err) {
            alert('Erro Crítico: ' + err.message);
            proactiveSearchBtn.disabled = false;
            loadingState.classList.add('hidden');
        }
    });

    // ══════════════════════════════════════════════════════════
    // ══════ Lógica do ORQUESTRADOR DE ROADMAPS ══════
    // ══════════════════════════════════════════════════════════
    if (processRoadmapsBtn) {
        console.log("Orquestrador de Roadmaps: Botão encontrado e ativo.");
        processRoadmapsBtn.addEventListener('click', async () => {
            console.log("Clique detectado no Processar Roadmaps.");
            if (!confirm('Deseja varrer todos os projetos em busca de Roadmaps de Necessidades? Isso processará todos os pedidos pendentes na pasta de projetos (PROJECTS_PATH).')) {
                console.log("Operação cancelada pelo usuário.");
                return;
            }

            console.log("Iniciando requisição para /api/process_roadmaps...");
            processRoadmapsBtn.disabled = true;

            // Garantir que os elementos globais de progresso existam
            if (loadingState && progressBar && loadingText) {
                progressBar.style.width = '0%';
                progressPercent.textContent = '0%';
                progressETA.textContent = 'ETA: Inicializando...';
                loadingText.innerHTML = 'Verificando roadmaps locais na <strong>pasta de projetos</strong>... <br><span class="micro-text">Cada novo repositório encontrado será analisado cognitivamente via Ollama.</span>';

                loadingState.style.display = 'flex'; // Forçar exibição CSS
                loadingState.classList.remove('hidden');
                console.log("Loader exibido com sucesso.");
            } else {
                console.error("Erro: Elementos de loading não encontrados no DOM.");
            }

            feather.replace();



            try {
                const res = await fetch('/api/process_roadmaps', { method: 'POST' });
                if (!res.ok) throw new Error('Erro ao iniciar processamento de roadmaps');

                const { task_id } = await res.json();
                const startTime = Date.now();

                stopActiveFlow();
                activeFlowBtn = processRoadmapsBtn;
                progressTimer = setInterval(async () => {
                    try {
                        const taskLog = await lerStatusTarefa(task_id);
                        if (!taskLog) return;

                        if (statusEncerraSemResultado(taskLog.status)) {
                            stopActiveFlow();
                            loadingState.classList.add('hidden');
                            processRoadmapsBtn.disabled = false;
                            alert(mensagemDeEncerramento(taskLog, 'Erro no Orquestrador'));
                            return;
                        }

                        // Barra de progresso visual centralizada (preenche conforme a % e mostra o número)
                        updateProgressUI(taskLog.progress, taskLog.message);

                        if (taskLog.status === 'completed') {
                            stopActiveFlow();
                            loadingState.classList.add('hidden');
                            processRoadmapsBtn.disabled = false;

                            const proc = taskLog.result.processados || [];
                            const ignored = taskLog.result.ignorados || [];
                            const errors = taskLog.result.erros || [];

                            const folderName = p => p.split(/[\\/]/).slice(-2, -1)[0] || p;

                            let msg = '=== RELATÓRIO DE ROADMAPS ===\n\n';

                            if (proc.length > 0) {
                                msg += `✅ RESPONDIDOS (${proc.length}):\n`;
                                proc.forEach(p => msg += `  • ${folderName(p.path)} — pedido de '${p.pedido}'\n`);
                            } else {
                                msg += '✅ RESPONDIDOS: nenhum\n';
                            }

                            if (ignored.length > 0) {
                                msg += `\n⏭ IGNORADOS (${ignored.length}):\n`;
                                ignored.forEach(i => msg += `  • ${folderName(i.path)} — ${i.motivo}\n`);
                            }

                            if (errors.length > 0) {
                                msg += `\n❌ ERROS (${errors.length}):\n`;
                                errors.forEach(e => msg += `  • ${folderName(e.path)} — ${e.error}\n`);
                            }

                            alert(msg);

                            if (Notification.permission === "granted") {
                                new Notification("Roadmaps Atualizados!", {
                                    body: proc.length > 0 ? `${proc.length} pedido(s) respondido(s).` : "Varredura concluída, sem novos pedidos.",
                                });
                            }
                        }
                    } catch (pe) { console.error('Polling error', pe); }
                }, 800);
            } catch (err) {
                alert('Erro Crítico: ' + err.message);
                processRoadmapsBtn.disabled = false;
                loadingState.classList.add('hidden');
            }
        });
    }

    // ══════════════════════════════════════════════════════════
    // ══════ Lógica do MOTOR DE SUGESTÕES PROATIVAS ══════
    // ══════════════════════════════════════════════════════════
    if (proactivePushBtn) {
        proactivePushBtn.addEventListener('click', async () => {
            if (!confirm('Deseja que o Verificador analise os Blueprints e códigos de todos os seus projetos para sugerir melhorias proativas? As sugestões serão anexadas aos Roadmaps correspondentes.')) {
                return;
            }

            proactivePushBtn.disabled = true;
            if (loadingState && progressBar && loadingText) {
                progressBar.style.width = '0%';
                progressPercent.textContent = '0%';
                loadingText.innerHTML = 'Analisando o <strong>Cérebro dos Projetos</strong>... <br><span class="micro-text">Lendo Blueprints e cruzando com tecnologias auditadas no histórico local.</span>';
                loadingState.style.display = 'flex';
                loadingState.classList.remove('hidden');
            }
            feather.replace();

            try {
                const res = await fetch('/api/push_suggestions', { method: 'POST' });
                if (!res.ok) throw new Error('Erro ao iniciar motor de sugestões');

                const { task_id } = await res.json();
                stopActiveFlow();
                activeFlowBtn = proactivePushBtn;

                progressTimer = setInterval(async () => {
                    try {
                        const taskLog = await lerStatusTarefa(task_id);
                        if (!taskLog) return;

                        if (statusEncerraSemResultado(taskLog.status)) {
                            stopActiveFlow();
                            loadingState.classList.add('hidden');
                            proactivePushBtn.disabled = false;
                            alert(mensagemDeEncerramento(taskLog, 'Erro no Motor de Sugestões'));
                            return;
                        }

                        // Barra de progresso visual centralizada (preenche conforme a % e mostra o número)
                        updateProgressUI(taskLog.progress, taskLog.message);

                        if (taskLog.status === 'completed') {
                            stopActiveFlow();
                            loadingState.classList.add('hidden');
                            proactivePushBtn.disabled = false;

                            const total = taskLog.result?.sugestoes_geradas || 0;
                            alert(`Motor de Sugestões finalizado!\nForam geradas ${total} sugestões proativas baseadas no DNA dos seus projetos.`);

                            if (Notification.permission === "granted") {
                                new Notification("Sugestões Proativas Prontas!", {
                                    body: `Análise de portfólio concluída. ${total} novas ideias inseridas nos roadmaps.`,
                                    icon: ICONE_NOTIFICACAO
                                });
                            }
                        }
                    } catch (pe) { console.error('Push Polling error', pe); }
                }, 800);
            } catch (err) {
                alert('Erro Crítico no Push: ' + err.message);
                proactivePushBtn.disabled = false;
                loadingState.classList.add('hidden');
            }
        });
    }


    if (closeDiscoveryResults) closeDiscoveryResults.addEventListener('click', () => {
        discoveryResults.classList.add('hidden');
    });

    /**
     * Sprint 35: Modal com prompt sintético para AI coding agents.
     *
     * Busca GET /api/reversa/synthetic_prompt/{repo}?mode=quick ou ?mode=llm
     * Mostra preview do prompt, botão de copiar, toggle quick/llm.
     */
    async function showSyntheticPromptModal(repoName) {
        // Carrega quick primeiro (instantâneo)
        const fetchPrompt = async (mode) => {
            const r = await fetch(`/api/reversa/synthetic_prompt/${encodeURIComponent(repoName)}?mode=${mode}`);
            if (!r.ok) {
                const data = await r.json().catch(() => ({}));
                throw new Error(data.detail || `HTTP ${r.status}`);
            }
            return await r.json();
        };

        const initial = await fetchPrompt('quick');

        const overlay = document.createElement('div');
        overlay.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,0.75);z-index:9999;display:flex;align-items:center;justify-content:center;padding:20px;';

        const modal = document.createElement('div');
        modal.style.cssText = 'background:#1a1f2e;border:1px solid rgba(126,182,255,0.4);border-radius:12px;max-width:800px;width:100%;max-height:90vh;overflow-y:auto;padding:24px;color:#eee;';

        const renderBody = (data) => `
            <h2 style="margin:0 0 4px;color:#7eb6ff;display:flex;align-items:center;gap:8px;">
                <i data-feather="terminal"></i> Prompt sintético — ${escHtml(repoName)}
            </h2>
            <p style="opacity:0.75;font-size:0.85rem;margin:0 0 16px;">
                Pronto para colar em Cursor, Claude Code, Codex ou qualquer AI coding agent.
                Esse prompt foi destilado do seu Blueprint Reversa.
            </p>

            <div style="display:flex;gap:8px;margin-bottom:12px;align-items:center;flex-wrap:wrap;">
                <strong style="font-size:0.78rem;text-transform:uppercase;opacity:0.6;">Modo:</strong>
                <button class="prompt-mode-btn" data-mode="quick"
                    style="padding:4px 12px;border-radius:6px;cursor:pointer;font-size:0.8rem;
                    ${data.mode === 'quick'
                        ? 'background:#7eb6ff;color:#0d1117;border:none;font-weight:600;'
                        : 'background:transparent;color:#aaa;border:1px solid rgba(255,255,255,0.2);'}">
                    ⚡ Quick (determinístico, ~50ms)
                </button>
                <button class="prompt-mode-btn" data-mode="llm"
                    style="padding:4px 12px;border-radius:6px;cursor:pointer;font-size:0.8rem;
                    ${data.mode === 'llm'
                        ? 'background:#7eb6ff;color:#0d1117;border:none;font-weight:600;'
                        : 'background:transparent;color:#aaa;border:1px solid rgba(255,255,255,0.2);'}">
                    🤖 LLM polido (5-15s)
                </button>
                <span style="font-size:0.72rem;opacity:0.6;">${data.char_count} chars · seções: ${(data.sections_used || []).join(', ') || 'nenhuma'}</span>
            </div>

            ${data.fallback_reason ? `<div style="padding:8px 12px;background:rgba(255,189,46,0.1);border:1px dashed #ffbd2e;border-radius:6px;font-size:0.75rem;color:#ffbd2e;margin-bottom:12px;">
                ⚠️ Modo LLM falhou: ${escHtml(data.fallback_reason)} — mostrando versão quick.
            </div>` : ''}

            <textarea id="syntheticPromptText" readonly rows="20"
                style="width:100%;background:#0d1117;border:1px solid rgba(126,182,255,0.3);border-radius:8px;padding:14px;color:#eee;font-family:'SF Mono','Consolas',monospace;font-size:0.85rem;line-height:1.5;resize:vertical;">${escHtml(data.prompt)}</textarea>

            <div style="display:flex;gap:8px;justify-content:flex-end;margin-top:16px;">
                <button id="promptCloseBtn" style="padding:10px 16px;background:transparent;border:1px solid rgba(255,255,255,0.2);color:#eee;border-radius:8px;cursor:pointer;">Fechar</button>
                <button id="promptCopyBtn" style="padding:10px 20px;background:#7eb6ff;border:none;color:#0d1117;border-radius:8px;cursor:pointer;font-weight:600;">
                    📋 Copiar para área de transferência
                </button>
            </div>
        `;

        modal.innerHTML = renderBody(initial);
        // Etapa 4 (frontend#17): o modo EXIBIDO agora — comparar com `initial` (a 1ª
        // resposta) ignorava o "Quick" depois de trocar para "LLM polido".
        let atual = initial;
        overlay.appendChild(modal);
        document.body.appendChild(overlay);
        if (typeof feather !== 'undefined') feather.replace();

        const close = () => overlay.remove();
        const wire = () => {
            modal.querySelector('#promptCloseBtn').addEventListener('click', close);
            modal.querySelector('#promptCopyBtn').addEventListener('click', async () => {
                const text = modal.querySelector('#syntheticPromptText').value;
                try {
                    await navigator.clipboard.writeText(text);
                    const btn = modal.querySelector('#promptCopyBtn');
                    const orig = btn.innerHTML;
                    btn.innerHTML = '✅ Copiado!';
                    setTimeout(() => { btn.innerHTML = orig; }, 1500);
                } catch (err) {
                    alert('Falha ao copiar: ' + err.message + '\n\nSelecione e Ctrl+C manualmente.');
                }
            });
            modal.querySelectorAll('.prompt-mode-btn').forEach(b => {
                b.addEventListener('click', async (e) => {
                    const newMode = e.currentTarget.dataset.mode;
                    if (newMode === atual.mode && !atual.fallback_reason) return;
                    const txtArea = modal.querySelector('#syntheticPromptText');
                    const oldVal = txtArea.value;
                    txtArea.value = newMode === 'llm'
                        ? 'Gerando via LLM... isso leva 5-15 segundos. Por favor aguarde.'
                        : 'Carregando...';
                    txtArea.disabled = true;
                    try {
                        const data = await fetchPrompt(newMode);
                        atual = data;
                        modal.innerHTML = renderBody(data);
                        if (typeof feather !== 'undefined') feather.replace();
                        wire();
                    } catch (err) {
                        txtArea.value = oldVal;
                        txtArea.disabled = false;
                        alert('Erro: ' + err.message);
                    }
                });
            });
        };
        wire();
        overlay.addEventListener('click', (e) => { if (e.target === overlay) close(); });
    }

    /**
     * Sprint 30: Modal de aviso de complexidade do repositório.
     *
     * `advisor` é o dict retornado pelo backend quando o repo é grande:
     *   {recommend_cloud, reasons[], metrics{total_files, total_size_mb, languages, max_depth},
     *    suggested_provider, suggested_model, estimated_time_local_min, estimated_time_cloud_min}
     *
     * Resolve a Promise com:
     *   - null se o usuário cancelar
     *   - {forceProvider: "openrouter"|"ollama"|null} conforme a escolha
     */
    function showAdvisorModal(advisor) {
        return new Promise((resolve) => {
            const overlay = document.createElement('div');
            overlay.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,0.75);z-index:9999;display:flex;align-items:center;justify-content:center;padding:20px;';

            const modal = document.createElement('div');
            // Etapa 3 (frontend#5): max-height + overflow-y como os demais modais — com
            // os 5 modelos sugeridos o modal passava de 1100px e, centralizado num
            // overlay fixo sem rolagem, cortava os botões Nuvem/Local/Cancelar.
            modal.style.cssText = 'background:#1a1f2e;border:1px solid rgba(255,189,46,0.5);border-radius:12px;max-width:600px;width:100%;max-height:90vh;overflow-y:auto;padding:24px;color:#eee;box-shadow:0 8px 40px rgba(255,189,46,0.2);';

            const m = advisor.metrics || {};
            const reasons = (advisor.reasons || []).map(r => `<li>${escapeHtml(r)}</li>`).join('');
            const langs = (m.languages || []).join(', ');
            // Top-N modelos OpenRouter (melhor->pior) com preco REAL desta tarefa,
            // buscado ao vivo. NAO travamos modelo: o usuario ve e escolhe.
            const _models = advisor.suggested_models || [];
            const _fx = advisor.usd_brl
                ? ` · câmbio R$ ${Number(advisor.usd_brl).toFixed(2)}/US$ (${escapeHtml(advisor.fx_source || 'ao vivo')})`
                : '';
            const modelsHtml = _models.length ? `
                <strong style="font-size:0.8rem;text-transform:uppercase;opacity:0.7;">Modelos (melhor → pior) — preço para ESTE projeto${_fx}:</strong>
                <div style="display:flex;flex-direction:column;gap:4px;margin:6px 0 16px;">
                    ${_models.map((md, i) => `
                        <label style="display:flex;align-items:center;gap:8px;padding:6px 8px;background:rgba(126,182,255,${i === 0 ? '0.14' : '0.05'});border-radius:6px;cursor:pointer;font-size:0.8rem;">
                            <input type="radio" name="advisorModel" value="${escapeHtml(md.id)}" ${i === 0 ? 'checked' : ''}>
                            <span style="flex:1;"><strong>${i + 1}.</strong> ${escapeHtml(md.id)}</span>
                            <span style="opacity:0.7;">qual. ${escapeHtml(String(md.quality))}</span>
                            <span style="font-weight:600;color:#7eb6ff;white-space:nowrap;">R$ ${Number(md.cost_brl).toFixed(2)} <span style="opacity:0.6;font-weight:400;">(US$ ${Number(md.cost_usd).toFixed(2)})</span></span>
                        </label>`).join('')}
                </div>
                <span style="display:block;font-size:0.7rem;opacity:0.55;margin:-10px 0 8px;">Preços e câmbio buscados ao vivo. Custo p/ ~${Number(advisor.estimated_tokens_in || 0).toLocaleString()} tokens de entrada.</span>
                <label style="display:block;font-size:0.78rem;margin:0 0 14px;">
                    <input type="radio" name="advisorModel" value="__custom__" style="vertical-align:middle;">
                    Outro modelo (digite o id OpenRouter):
                    <input type="text" id="advisorCustomModel" placeholder="ex.: x-ai/grok-4, mistralai/mistral-large"
                        oninput="{const r=document.querySelector('input[name=&quot;advisorModel&quot;][value=&quot;__custom__&quot;]'); if(this.value.trim()) r.checked=true;}"
                        style="width:100%;margin-top:4px;background:#0d1117;border:1px solid rgba(126,182,255,0.3);border-radius:6px;padding:6px 8px;color:#eee;font-size:0.8rem;font-family:'SF Mono','Consolas',monospace;">
                </label>` : '';

            modal.innerHTML = `
                <h2 style="margin:0 0 4px;color:#ffbd2e;display:flex;align-items:center;gap:8px;">
                    <i data-feather="alert-triangle"></i> Repositório complexo detectado
                </h2>
                <p style="opacity:0.85;font-size:0.9rem;margin:0 0 16px;">
                    Análise local com modelo 32B levará cerca de
                    <strong style="color:#ff8585;">${advisor.estimated_time_local_min} min</strong>.
                    OpenRouter (nuvem) faz em
                    <strong style="color:#7eb6ff;">${advisor.estimated_time_cloud_min} min</strong>.
                </p>

                <div style="background:rgba(255,189,46,0.08);border-left:3px solid #ffbd2e;padding:12px 16px;border-radius:6px;margin-bottom:16px;">
                    <strong style="font-size:0.8rem;text-transform:uppercase;color:#ffbd2e;">Métricas detectadas:</strong>
                    <div style="display:grid;grid-template-columns:repeat(2,1fr);gap:6px;margin-top:8px;font-size:0.85rem;font-family:'SF Mono','Consolas',monospace;">
                        <div>📄 ${escapeHtml(String(m.total_files || 0))} arquivos</div>
                        <div>💾 ${escapeHtml(String(m.total_size_mb || 0))} MB</div>
                        <div>🔤 ${(m.languages || []).length} linguagens</div>
                        <div>📂 ${escapeHtml(String(m.max_depth || 0))} níveis</div>
                    </div>
                    ${langs ? `<div style="margin-top:6px;font-size:0.75rem;opacity:0.7;">${escapeHtml(langs)}</div>` : ''}
                </div>

                <strong style="font-size:0.8rem;text-transform:uppercase;opacity:0.7;">Por que recomendamos cloud:</strong>
                <ul style="margin:6px 0 16px;padding-left:22px;font-size:0.85rem;line-height:1.6;">${reasons}</ul>

                ${modelsHtml}

                <!-- A escolha é binária e deve ficar explícita: nuvem (paga) vs. local (Ollama, grátis).
                     Ambos os botões têm o mesmo peso visual para o usuário sentir que LOCAL é opção de 1ª classe. -->
                <p style="font-size:0.8rem;opacity:0.7;margin:0 0 8px;">Escolha onde rodar a análise:</p>
                <div style="display:flex;flex-direction:column;gap:10px;">
                    <button id="advisorUseCloud" style="padding:12px 16px;background:#7eb6ff;border:none;color:#0d1117;border-radius:8px;cursor:pointer;font-weight:600;font-size:0.9rem;text-align:left;">
                        ☁️ Usar ${escapeHtml(advisor.suggested_provider || 'OpenRouter')} (nuvem) com o modelo marcado
                        <span style="display:block;font-weight:400;font-size:0.75rem;opacity:0.75;margin-top:2px;">Mais rápido (~${advisor.estimated_time_cloud_min} min) · custo por token · marque acima o modelo desejado</span>
                    </button>
                    <!-- Botão LOCAL proeminente: borda/realce verde indicando "grátis", mesmo destaque do botão nuvem.
                         Resolve com forceProvider:'ollama' → o backend ignora OpenRouter e usa os modelos locais. -->
                    <button id="advisorUseLocal" style="padding:12px 16px;background:rgba(63,185,80,0.15);border:1.5px solid #3fb950;color:#eee;border-radius:8px;cursor:pointer;font-weight:600;font-size:0.9rem;text-align:left;">
                        🖥️ Usar modelos LOCAIS (Ollama) — sem custo
                        <span style="display:block;font-weight:400;font-size:0.75rem;opacity:0.8;margin-top:2px;">Ollama nos seus hosts (aba Conexões) · 100% local e air-gapped · grátis · ~${advisor.estimated_time_local_min} min</span>
                    </button>
                    <button id="advisorCancel" style="padding:8px;background:transparent;border:none;color:#888;cursor:pointer;font-size:0.8rem;">
                        Cancelar análise
                    </button>
                </div>
            `;

            overlay.appendChild(modal);
            document.body.appendChild(overlay);
            if (typeof feather !== 'undefined') feather.replace();

            const close = (val) => { overlay.remove(); resolve(val); };
            modal.querySelector('#advisorUseCloud').addEventListener('click',
                () => {
                    const _sel = modal.querySelector('input[name="advisorModel"]:checked');
                    let _model = _sel ? _sel.value : (advisor.suggested_model || null);
                    if (_model === '__custom__') {
                        const _custom = (modal.querySelector('#advisorCustomModel')?.value || '').trim();
                        _model = _custom || advisor.suggested_model || null;
                    }
                    close({ forceProvider: advisor.suggested_provider || 'openrouter', model: _model });
                });
            modal.querySelector('#advisorUseLocal').addEventListener('click',
                () => close({ forceProvider: 'ollama' }));
            modal.querySelector('#advisorCancel').addEventListener('click',
                () => close(null));
            overlay.addEventListener('click', (e) => { if (e.target === overlay) close(null); });
        });
    }

    /**
     * Sprint 26 (Bloco 3): Modal para responder clarifications.
     * `data` é o JSON retornado por GET /api/reversa/clarify/{repo_name}.
     * Quando o usuário envia, faz POST com as respostas e atualiza a UI.
     */
    function showClarifyModal(repoName, data) {
        const overlay = document.createElement('div');
        overlay.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,0.7);z-index:9999;display:flex;align-items:center;justify-content:center;padding:20px;';

        const modal = document.createElement('div');
        modal.style.cssText = 'background:#1a1f2e;border:1px solid rgba(255,255,255,0.1);border-radius:12px;max-width:800px;width:100%;max-height:90vh;overflow-y:auto;padding:24px;color:#eee;';

        const items = (data.clarifications || []).map(c => {
            const prioColor = c.priority === 'alta' ? '#ff5e5e' : c.priority === 'media' ? '#ffbd2e' : '#7eb6ff';
            const answered = c.answer ? c.answer : '';
            return `
                <div style="margin-bottom:16px;padding:12px;background:rgba(255,255,255,0.03);border-left:3px solid ${prioColor};border-radius:6px;">
                    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">
                        <strong style="color:${prioColor};font-size:0.8rem;text-transform:uppercase;">${c.priority} — ${c.category}</strong>
                        <span style="font-size:0.7rem;opacity:0.6;">${c.id}</span>
                    </div>
                    <p style="margin:6px 0;font-size:0.9rem;">${escHtml(c.question)}</p>
                    <small style="opacity:0.6;display:block;margin-bottom:8px;">${escHtml(c.context || '')}</small>
                    <textarea data-cid="${c.id}" rows="2" placeholder="Sua resposta..." style="width:100%;background:#0d1117;border:1px solid rgba(255,255,255,0.1);border-radius:6px;padding:8px;color:#eee;font-family:inherit;font-size:0.85rem;">${escHtml(answered)}</textarea>
                </div>
            `;
        }).join('');

        modal.innerHTML = `
            <h2 style="margin:0 0 4px;color:#7eb6ff;">🔍 Esclarecimentos — ${escHtml(repoName)}</h2>
            <p style="opacity:0.9;font-size:0.85rem;margin:0 0 16px;padding:10px 12px;background:rgba(126,182,255,0.08);border:1px solid rgba(126,182,255,0.25);border-radius:6px;line-height:1.5;">
                <strong>Responder é opcional.</strong> Pule o que não souber — o Blueprint é gerado do mesmo jeito,
                com as lacunas marcadas <span style="color:#ff5e5e;">🔴 LACUNA</span>. O que você responder entra
                no Blueprint marcado <span style="color:#3fb950;">🟢 (confirmado por você)</span> e é reaplicado
                nas próximas reanálises. Você pode voltar aqui a qualquer momento, na primeira análise ou depois.
            </p>
            <div id="clarifyItems">${items || '<p style="opacity:0.6;">Nenhuma clarificação detectada.</p>'}</div>
            <div style="display:flex;gap:8px;justify-content:flex-end;margin-top:16px;">
                <button id="clarifyCancel" style="padding:8px 16px;background:transparent;border:1px solid rgba(255,255,255,0.2);color:#eee;border-radius:6px;cursor:pointer;">Pular por enquanto</button>
                <button id="clarifySave" style="padding:8px 16px;background:#7eb6ff;border:none;color:#0d1117;border-radius:6px;cursor:pointer;font-weight:600;">Salvar respostas</button>
            </div>
        `;

        overlay.appendChild(modal);
        document.body.appendChild(overlay);

        const close = () => overlay.remove();
        modal.querySelector('#clarifyCancel').addEventListener('click', close);
        overlay.addEventListener('click', (e) => { if (e.target === overlay) close(); });

        modal.querySelector('#clarifySave').addEventListener('click', async () => {
            const answers = {};
            modal.querySelectorAll('textarea[data-cid]').forEach(t => {
                const v = t.value.trim();
                if (v) answers[t.dataset.cid] = v;
            });
            try {
                const r = await fetch(`/api/reversa/clarify/${encodeURIComponent(repoName)}`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ answers })
                });
                if (!r.ok) throw new Error('Falha ao salvar');
                const updated = await r.json();
                alert(`✅ ${updated.updated_count || 0} resposta(s) salva(s). Pendentes: ${updated.pending}.`);
                close();
                // Recarrega lista para atualizar a badge
                if (typeof loadHistory === 'function') loadHistory();
            } catch (err) {
                alert('Erro ao salvar: ' + err.message);
            }
        });
    }

    function createDiscoveryCard(item) {
        const card = document.createElement('div');
        card.className = 'discovery-card glass-panel';

        // Define badge de fonte
        const isHF = item.source === 'huggingface';
        const sourceBadge = isHF
            ? '<span class="source-badge badge-huggingface">Hugging Face</span>'
            : '<span class="source-badge badge-github">GitHub</span>';

        // Define ícone de tipo (apenas para HF por enquanto)
        // M-23: item.type vem de fonte externa (GitHub/HF) — escapar com escapeHtml forte.
        const typeTag = (isHF && item.type)
            ? `<span class="discovery-type-tag">${escapeHtml(String(item.type ?? ''))}</span>`
            : '';

        // M-24: URL validada (só http/https) antes de ir para href/data-url, e escapada no HTML.
        const itemUrlSafe = escapeHtml(safeUrl(item.url));

        card.innerHTML = `
            <div class="discovery-card-header">
                <div class="discovery-title">
                    <i data-feather="${isHF ? (item.type === 'dataset' ? 'database' : 'cpu') : 'package'}"></i>
                    <h3>${escapeHtml(String(item.name ?? ''))}</h3>
                    ${typeTag}
                </div>
                <div class="discovery-stars"><i data-feather="star"></i><span>${escapeHtml(String(item.stars ?? ''))}</span></div>
            </div>
            <div style="margin-bottom: 8px;">${sourceBadge}</div>
            <p class="discovery-desc">${escapeHtml(String(item.description ?? '') || '...')}</p>
            <div class="discovery-footer">
                <span class="discovery-lang">${escapeHtml(String(item.language ?? '') || (isHF ? 'AI Resource' : 'Geral'))}</span>
                <div class="discovery-actions">
                    <a href="${itemUrlSafe}" target="_blank" rel="noopener" class="icon-link"><i data-feather="external-link"></i></a>
                    <button class="mini-btn analyze-suggestion-btn" data-url="${itemUrlSafe}" data-source="${escapeHtml(String(item.source ?? ''))}">Analisar</button>
                </div>
            </div>`;

        card.querySelector('.analyze-suggestion-btn').addEventListener('click', (e) => {
            repoUrlInput.value = e.target.dataset.url;
            window.scrollTo({ top: 0, behavior: 'smooth' });
            analyzeBtn.click();
            discoveryResults.classList.add('hidden');
        });
        return card;
    }


    // ══════════════════════════════════════════════════════════
    // ══════ Lógica de HISTÓRICO DE REPOSITÓRIOS ══════
    // ══════════════════════════════════════════════════════════
    // Variaveis globais de estado para buscas dinâmicas
    let currentHistoryData = [];
    let currentSkillsData = [];

    // Elementos de busca de histórico
    const historySearchInput = document.getElementById('historySearchInput');
    const historyDynamicFilters = document.getElementById('historyDynamicFilters');
    const emptyHistorySearch = document.getElementById('emptyHistorySearch');
    const btnNewSearchHistory = document.getElementById('btnNewSearchHistory');

    // Elementos de busca de skills
    const skillsSearchInput = document.getElementById('skillsSearchInput');
    const skillsDynamicFilters = document.getElementById('skillsDynamicFilters');
    const emptySkillsSearch = document.getElementById('emptySkillsSearch');
    const btnNewSearchSkills = document.getElementById('btnNewSearchSkills');

    // Função assíncrona que carrega e exibe o histórico de análises do DB
    async function loadHistory() {
        try {
            // Requisição GET para o histórico
            const res = await fetch('/api/history');
            // Converte para lista de objetos de repositório
            const list = await res.json();
            currentHistoryData = list; // Armazena estado global

            // Atualiza o contador de itens na badge da aba
            historyCount.textContent = list.length;
            // Caso não existam registros, exibe estado vazio
            if (list.length === 0) {
                emptyHistory.classList.remove('hidden');
                // Remove cards antigos que possam estar na tela
                historyList.querySelectorAll('.history-card').forEach(c => c.remove());
                feather.replace();
                return;
            }
            // Esconde estado vazio se houver dados
            emptyHistory.classList.add('hidden');

            // Constrói os filtros dinâmicos
            buildHistoryFilters(list);

            // Filtra e renderiza a lista inicial
            filterHistory();
        } catch (err) { console.error("Erro ao carregar histórico:", err); }
    }

    /**
     * Etapa 3 (frontend#3 / reversa-router#9 / live#1): nome da PASTA de artefatos
     * Reversa de um repo do histórico — basename de `reversa_artifacts_dir` (o banco
     * guarda caminhos do Windows; para homônimos a pasta é `<repo>__<owner>`).
     * '' quando a linha não registra a pasta (sem Reversa, ou análise antiga).
     * `repo.nome` NÃO serve: é o nome de exibição escolhido pelo LLM ('node-rapids'
     * para a pasta `node`, 'Buscador de Produtos e Descontos' → 400 no router).
     */
    function pastaDeArtefatos(repo) {
        const partes = String(repo.reversa_artifacts_dir || '').split(/[\\/]+/).filter(Boolean);
        return partes.length ? partes[partes.length - 1] : '';
    }

    /**
     * Pasta de artefatos para os botões PDF / AI Prompt de um card: a registrada
     * (`data-pasta`) ou, em linhas antigas, a que o backend resolve pela URL do repo
     * (POST /api/reversa/identity — mesma regra do "Artefatos Reversa").
     */
    async function resolverPastaDoCard(btn) {
        if (btn.dataset.pasta) return btn.dataset.pasta;
        const r = await fetch('/api/reversa/identity', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ url: btn.dataset.fonte || '' }),
        });
        const data = await r.json().catch(() => ({}));
        if (!r.ok || !data.repo_name) throw new Error(data.detail || `HTTP ${r.status}`);
        return data.repo_name;
    }

    // Função que gera o elemento HTML (Card) para cada item do histórico
    function createRepoCard(repo, index) {
        // Pasta de artefatos Reversa (PDF, AI Prompt, esclarecimentos, abrir pasta)
        const pastaReversa = pastaDeArtefatos(repo);
        // Lógica de classificação de risco para estilização do badge
        const risk = (repo.nivel_risco || "").toLowerCase();
        let badgeClass = "badge-medium";
        if (risk.includes("baixo")) badgeClass = "badge-low";
        if (risk.includes("alto") || risk.includes("crítico") || risk.includes("critico")) badgeClass = "badge-high";
        // Cria container do card
        const card = document.createElement('div');
        // Aplica classe de estilo e animação
        card.className = 'history-card';
        // Adiciona atraso escalonado para efeito visual suave na entrada
        card.style.animationDelay = `${index * 0.06}s`;
        // Define badge de fonte e ícone
        const isHF = repo.fonte === 'huggingface';
        const sourceBadge = isHF
            ? '<span class="source-badge badge-huggingface">Hugging Face</span>'
            : '<span class="source-badge badge-github">GitHub</span>';

        // Metadados técnicos extras (Hugging Face)
        const hfSpecs = (repo.licenca_comercial || repo.vram_estimada) ? `
            <div class="hf-meta-board history-hf-specs" style="margin-top: 10px; padding: 8px; background: rgba(0,0,0,0.15); border-radius: 6px; border-left: 2px solid #ffbd2e;">
                <p style="font-size: 0.75rem; color: #ffbd2e; font-weight: 700; margin-bottom: 3px; display: flex; align-items: center; gap: 5px;">
                    <i data-feather="cpu" style="width: 12px; height: 12px;"></i> ESPECIFICAÇÕES IA
                </p>
                <p style="font-size: 0.8rem; color: #eee; margin: 0;"><strong>Licença:</strong> ${escapeHtml(repo.licenca_comercial || 'N/A')} | <strong>vRAM:</strong> ${escapeHtml(repo.vram_estimada || 'N/A')}</p>
            </div>
        ` : '';

        // Define o conteúdo HTML do card com os dados do repositório
        card.innerHTML = `
            <div class="history-card-header">
                <div class="history-card-title"><i data-feather="${isHF ? 'cpu' : 'package'}"></i>
                    <div>
                        <h3>${escapeHtml(repo.nome)}</h3>
                        <div style="display: flex; align-items: center; gap: 8px; margin-top: 2px;">
                            ${sourceBadge}
                            <a href="${escapeHtml(safeUrl(repo.url))}" target="_blank" rel="noopener" style="font-size: 0.75rem; opacity: 0.7;">${escapeHtml(String(repo.url ?? ''))}</a>
                        </div>
                    </div>
                </div>
                <div class="history-card-actions">
                    <span class="risk-badge ${badgeClass}">${escapeHtml(repo.nivel_risco)}</span>
                    <button class="action-btn update-btn reanalyze-btn" title="Reavaliar (análise rápida, 1-2 min)" data-url="${escapeHtml(safeUrl(repo.url))}"><i data-feather="refresh-cw"></i></button>
                    <!-- Sprint 37: gerar artefatos Reversa para este repo do histórico -->
                    <button class="action-btn generate-reversa-btn" title="Gerar Engenharia Reversa completa (Blueprint, C4, ERD — 10-30 min)" data-repo-id="${repo.id}" data-repo-name="${escapeHtml(repo.nome)}" data-pasta="${escapeHtml(pastaReversa)}"><i data-feather="cpu"></i></button>
                    <button class="delete-btn" title="Remover" data-id="${repo.id}"><i data-feather="trash-2"></i></button>
                </div>
            </div>
            <div class="history-card-body">
                <div class="history-field"><label>Descrição</label><p>${escapeHtml(repo.descricao)}</p></div>
                ${hfSpecs}
                <div class="history-field"><label>Aplicabilidade</label><p>${escapeHtml(repo.aplicabilidade)}</p></div>
                <div class="history-field"><label>Seguro?</label><p>${escapeHtml(repo.seguro)}</p></div>
                <div class="history-field"><label>Cuidados</label><p>${escapeHtml(repo.cuidados)}</p></div>
                ${repo.ultimas_atualizacoes ? `<div class="history-field history-field--updates"><label>Ultimas Atualizacoes</label><p>${escapeHtml(repo.ultimas_atualizacoes)}</p></div>` : ''}

                <div style="margin-top: 12px; padding-top: 12px; border-top: 1px solid rgba(255,255,255,0.07);">
                    <button class="action-btn open-reversa-btn" data-url="${escapeHtml(safeUrl(repo.url))}" data-pasta="${escapeHtml(pastaReversa)}" title="Abrir pasta com artefatos da Engenharia Reversa">
                        <i data-feather="folder" style="width:15px;height:15px;"></i>
                        <span>Artefatos Reversa</span>
                    </button>
                    <!-- Sprint 33.D: botão exportar PDF (endereça a PASTA de artefatos — etapa 3) -->
                    <button class="action-btn export-pdf-btn" data-pasta="${escapeHtml(pastaReversa)}" data-fonte="${escapeHtml(String(repo.url ?? ''))}" title="Exportar Blueprint em PDF" style="margin-left: 6px;">
                        <i data-feather="file-text" style="width:15px;height:15px;"></i>
                        <span>PDF</span>
                    </button>
                    <!-- Sprint 35: gerar prompt sintético para AI coding agents -->
                    <button class="action-btn synthetic-prompt-btn" data-pasta="${escapeHtml(pastaReversa)}" data-fonte="${escapeHtml(String(repo.url ?? ''))}" title="Gerar prompt para Cursor/Claude/Codex" style="margin-left: 6px;">
                        <i data-feather="terminal" style="width:15px;height:15px;"></i>
                        <span>AI Prompt</span>
                    </button>
                    <!-- Sprints 26-27: badge dinâmica de clarifications + links para timeline e traceability -->
                    <span class="clarify-badge clarify-badge--${repo.id}" style="display: none; margin-left: 8px; padding: 3px 8px; background: rgba(255,189,46,0.2); border: 1px solid #ffbd2e; border-radius: 12px; font-size: 0.7rem; color: #ffbd2e; cursor: pointer;" data-pasta="${escapeHtml(pastaReversa)}" title="Clique para ver perguntas de clarificação"></span>
                    <!-- Sprint 29: tag fixa do LLM que gerou esta análise -->
                    ${repo.provider_usado ? `
                        <span class="history-llm-tag" title="Provider e modelo que geraram esta análise">
                            <i data-feather="cpu" style="width:11px;height:11px;"></i>
                            <span class="history-llm-prov">${escapeHtml(repo.provider_usado)}</span>
                            <span>${escapeHtml(repo.modelo_usado || '?')}</span>
                        </span>` : ''}
                </div>
                <!-- Sprint 33.B: chips de tags + edit -->
                <div class="history-tags" data-repo-id="${repo.id}">
                    ${(repo.tags || []).map(t => `<span class="tag-chip">${escapeHtml(t)}</span>`).join('')}
                    <button class="tag-edit-btn" data-repo-id="${repo.id}" data-tags="${escapeHtml((repo.tags || []).join(','))}">
                        <i data-feather="tag" style="width:10px;height:10px;"></i> ${(repo.tags || []).length ? 'editar' : '+ tag'}
                    </button>
                </div>
                <!-- Sprint 33.C: badge de licença -->
                ${repo.licenca_info && repo.licenca_info.tier ? `
                    <div>
                        <span class="license-badge ${escapeHtml(repo.licenca_info.tier)}" title="${escapeHtml(repo.licenca_info.alert || '')}">
                            <i data-feather="${repo.licenca_info.commercial_safe ? 'check' : 'alert-triangle'}" style="width:10px;height:10px;"></i>
                            ${escapeHtml(repo.licenca_info.identifier || 'desconhecida')}
                        </span>
                    </div>` : ''}
            </div>
            <div class="history-card-footer">
                <span>Analisado: ${formatDate(repo.analisado_em)}</span>
                <span>Atualizado: ${formatDate(repo.atualizado_em)}</span>
                ${repo.ultima_verificacao ? `<span>Verificado: ${formatDate(repo.ultima_verificacao)}</span>` : ''}
            </div>`;

        // Botão de reavaliação individual
        card.querySelector('.reanalyze-btn').addEventListener('click', async (e) => {
            const btn = e.currentTarget;
            const url = btn.dataset.url;
            btn.disabled = true;
            btn.innerHTML = '<i data-feather="loader" style="animation: spin 1s linear infinite;"></i>';
            feather.replace();

            try {
                const res = await fetch('/api/analyze', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ url })
                });
                const data = await res.json();
                if (!res.ok) throw new Error(data.detail || 'Erro ao iniciar reavaliação');

                const { task_id } = data;
                const poll = setInterval(async () => {
                    try {
                        const s = await lerStatusTarefa(task_id);
                        if (!s) return;
                        if (s.status === 'completed' || statusEncerraSemResultado(s.status)) {
                            clearInterval(poll);
                            loadHistory();
                        }
                    } catch (_) { clearInterval(poll); loadHistory(); }
                }, 3000);
            } catch (err) {
                btn.disabled = false;
                btn.innerHTML = '<i data-feather="refresh-cw"></i>';
                feather.replace();
                alert('Erro ao reavaliar: ' + err.message);
            }
        });

        // Sprint 37: Botão "Gerar Reversa" — dispara POST /api/reversa/analyze_by_id/{id}.
        // Diferente do Reavaliar (que só atualiza análise textual), este gera todos
        // os artefatos (Blueprint, C4, ERD, soul_md etc.) na pasta _reversa_sdd/<repo>/.
        const genReversaBtn = card.querySelector('.generate-reversa-btn');
        if (genReversaBtn) {
            genReversaBtn.addEventListener('click', async (e) => {
                const btn = e.currentTarget;
                const repoId = btn.dataset.repoId;
                const repoName = btn.dataset.repoName;
                // A pasta é a identidade do pipeline (derivada da URL), não o nome de exibição
                const destino = btn.dataset.pasta
                    ? `_reversa_sdd/${btn.dataset.pasta}/`
                    : '_reversa_sdd/ (pasta derivada da URL do repositório)';
                if (!confirm(
                    `Gerar Engenharia Reversa completa para "${repoName}"?\n\n` +
                    `Vai criar Blueprint, C4, ERD, knowledge graph e demais artefatos em\n` +
                    `${destino}.\n\n` +
                    `Duração estimada: 10-30 min (varia com tamanho do repo e provider LLM).`
                )) return;

                btn.disabled = true;
                btn.innerHTML = '<i data-feather="loader" style="animation:spin 1s linear infinite;"></i>';
                feather.replace();

                try {
                    const res = await fetch(`/api/reversa/analyze_by_id/${repoId}`, { method: 'POST' });
                    const data = await res.json();
                    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);

                    const taskId = data.task_id;
                    window._activeTaskId = taskId;

                    // Mostra card de progresso global (com badge LLM e botão cancelar)
                    if (typeof loadingState !== 'undefined' && loadingState) {
                        loadingState.classList.remove('hidden');
                        if (typeof progressBar !== 'undefined') progressBar.style.width = '0%';
                        if (typeof progressPercent !== 'undefined') progressPercent.textContent = '0%';
                        if (typeof loadingText !== 'undefined') loadingText.innerHTML =
                            `Reversa em andamento para <strong>${escHtml(repoName)}</strong>...`;
                        if (typeof injectCancelButton === 'function') injectCancelButton();
                    }

                    // Polling até completar
                    const poll = setInterval(async () => {
                        try {
                            const s = await lerStatusTarefa(taskId);
                            if (!s) return;
                            // Barra de progresso visual (preenche conforme a %); mensagem escapada à parte
                            updateProgressUI(s.progress);
                            if (typeof loadingText !== 'undefined' && loadingText && s.message)
                                loadingText.innerHTML = escHtml(s.message);
                            if (typeof updateLlmLiveBadge === 'function')
                                updateLlmLiveBadge(s.llm_info);
                            // Etapa 3 (data-routers#17): 'interrupted' (restart do servidor) também encerra
                            if (s.status === 'completed' || statusEncerraSemResultado(s.status)) {
                                clearInterval(poll);
                                if (typeof loadingState !== 'undefined' && loadingState)
                                    loadingState.classList.add('hidden');
                                if (s.status === 'completed') {
                                    alert(`Engenharia Reversa concluída para "${repoName}"!\n\nClique em "Artefatos Reversa" para abrir a pasta.`);
                                } else {
                                    alert(mensagemDeEncerramento(s, 'Falha na geração da Reversa'));
                                }
                                loadHistory();
                            }
                        } catch (_) {
                            clearInterval(poll);
                            if (typeof loadingState !== 'undefined' && loadingState)
                                loadingState.classList.add('hidden');
                            loadHistory();
                        }
                    }, 3000);
                } catch (err) {
                    alert('Erro ao iniciar Reversa: ' + err.message);
                    btn.disabled = false;
                    btn.innerHTML = '<i data-feather="cpu"></i>';
                    feather.replace();
                }
            });
        }

        // Botão de abrir pasta Reversa
        const reversaBtn = card.querySelector('.open-reversa-btn');
        if (reversaBtn) {
            reversaBtn.addEventListener('click', async (e) => {
                const btn = e.currentTarget;
                btn.disabled = true;
                try {
                    const res = await fetch('/api/reversa/open_folder', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        // repo_name: a pasta registrada (etapa 3); sem ela, o backend resolve pela URL
                        body: JSON.stringify({ url: btn.dataset.url, repo_name: btn.dataset.pasta || undefined })
                    });
                    const data = await res.json();
                    if (!res.ok) {
                        const raw = data.detail || 'Pasta não encontrada';
                        // Sprint 37: detecta "pasta não encontrada" e sugere ação clara
                        const ehSemArtefatos = /n.{0,2}o encontrada|nao encontrada|not found|n.{0,2}o existe/i.test(raw);
                        if (ehSemArtefatos) {
                            // Acha o botão "Gerar Reversa" do mesmo card para apontar pra ele
                            const sameCard = btn.closest('.history-card');
                            const genBtn = sameCard && sameCard.querySelector('.generate-reversa-btn');
                            const acao = genBtn
                                ? 'Clique no botão 🧠 (ícone CPU) ao lado do botão de reavaliar para gerar agora.'
                                : 'Use POST /api/reversa/analyze_by_id/<id> para gerar.';
                            // Etapa 3 (reversa-router#1): pastas só PARECIDAS não são mais abertas
                            // (eram de outros repositórios); o backend as lista como sugestão.
                            const similares = (raw.match(/Pastas similares: (.+)$/) || [])[1];
                            const dica = similares
                                ? `\n\nPastas com nome parecido (podem ser de OUTROS repositórios): ${similares}`
                                : '';
                            alert(`Este repositório ainda não tem artefatos Reversa gerados.${dica}\n\n${acao}\n\nDuração estimada: 10-30 min.`);
                        } else {
                            alert('Erro ao abrir pasta: ' + raw);
                        }
                        return;
                    }
                } catch (err) {
                    alert('Erro ao abrir pasta: ' + err.message);
                } finally {
                    btn.disabled = false;
                }
            });
        }

        // Sprint 33.D: botão Exportar PDF
        const pdfBtn = card.querySelector('.export-pdf-btn');
        if (pdfBtn) {
            pdfBtn.addEventListener('click', async (e) => {
                const btn = e.currentTarget;
                btn.disabled = true;
                btn.innerHTML = '<i data-feather="loader" style="width:15px;height:15px;animation:spin 1s linear infinite;"></i><span>...</span>';
                feather.replace();
                try {
                    // Endereça a PASTA de artefatos (etapa 3), não o nome de exibição.
                    const name = await resolverPastaDoCard(btn);
                    // Um ÚNICO GET: a rota é só-GET (um HEAD de pré-checagem caía no
                    // StaticFiles → 404) e gerar o PDF é caro — o corpo recebido é
                    // o próprio arquivo baixado. Erro → `detail` do backend no alerta.
                    const url = `/api/reversa/blueprint/${encodeURIComponent(name)}/pdf`;
                    const res = await fetch(url);
                    const tipo = res.headers.get('content-type') || '';
                    if (!res.ok || !tipo.includes('application/pdf')) {
                        const data = await res.json().catch(() => ({}));
                        throw new Error(data.detail || (res.ok ? 'o servidor não devolveu um PDF' : `HTTP ${res.status}`));
                    }
                    const blobUrl = URL.createObjectURL(await res.blob());
                    const link = document.createElement('a');
                    link.href = blobUrl;
                    link.download = `Blueprint_Reversa_${name}.pdf`;
                    document.body.appendChild(link);
                    link.click();
                    link.remove();
                    // Revoga depois: revogar logo após o click pode abortar o download
                    setTimeout(() => URL.revokeObjectURL(blobUrl), 60000);
                } catch (err) {
                    alert('Erro ao exportar PDF: ' + err.message);
                } finally {
                    btn.disabled = false;
                    btn.innerHTML = '<i data-feather="file-text" style="width:15px;height:15px;"></i><span>PDF</span>';
                    feather.replace();
                }
            });
        }

        // Sprint 35: botão AI Prompt — abre modal com prompt sintético
        const promptBtn = card.querySelector('.synthetic-prompt-btn');
        if (promptBtn) {
            promptBtn.addEventListener('click', async (e) => {
                const btn = e.currentTarget;
                btn.disabled = true;
                btn.innerHTML = '<i data-feather="loader" style="width:15px;height:15px;animation:spin 1s linear infinite;"></i><span>...</span>';
                feather.replace();
                try {
                    // Endereça a PASTA de artefatos (etapa 3), não o nome de exibição.
                    await showSyntheticPromptModal(await resolverPastaDoCard(btn));
                } catch (err) {
                    alert('Erro: ' + err.message);
                } finally {
                    btn.disabled = false;
                    btn.innerHTML = '<i data-feather="terminal" style="width:15px;height:15px;"></i><span>AI Prompt</span>';
                    feather.replace();
                }
            });
        }

        // Sprint 33.B: edit de tags
        const tagEditBtn = card.querySelector('.tag-edit-btn');
        if (tagEditBtn) {
            tagEditBtn.addEventListener('click', async (e) => {
                const btn = e.currentTarget;
                const repoId = btn.dataset.repoId;
                const current = btn.dataset.tags || '';
                const novo = prompt('Tags (separadas por vírgula):\nEx.: favorito, produção, backend', current);
                if (novo === null) return;  // cancelou
                try {
                    const r = await fetch(`/api/history/${repoId}/tags`, {
                        method: 'PUT',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ tags: novo }),
                    });
                    if (!r.ok) throw new Error(`HTTP ${r.status}`);
                    if (typeof loadHistory === 'function') loadHistory();
                } catch (err) {
                    alert('Erro: ' + err.message);
                }
            });
        }

        // Sprint 26 (Bloco 3): badge de clarifications pendentes.
        // Carrega em background — se houver lacunas, mostra contagem clicável.
        // Etapa 3 (live#1 / frontend#3): SÓ para repos com Reversa (pasta registrada) e
        // pela PASTA — antes era um GET por card a cada render (dezenas por carga do
        // histórico e por tecla na busca), por `repo.nome`: 400 para nomes com espaço e
        // badge oculto quando o nome de exibição diferia da pasta.
        const clarifyBadge = card.querySelector(`.clarify-badge--${repo.id}`);
        if (clarifyBadge && pastaReversa) {
            (async () => {
                try {
                    const r = await fetch(`/api/reversa/clarify/${encodeURIComponent(pastaReversa)}`);
                    if (!r.ok) return;
                    const data = await r.json();
                    const total = data.total || 0;
                    const pending = data.pending !== undefined ? data.pending : total;
                    if (total > 0) {
                        clarifyBadge.textContent = pending > 0
                            ? `🟡 ${pending} esclarecimento${pending > 1 ? 's' : ''}`
                            : `✅ ${total} respondido${total > 1 ? 's' : ''}`;
                        clarifyBadge.style.display = 'inline-block';
                        clarifyBadge.addEventListener('click', () => showClarifyModal(pastaReversa, data));
                    }
                } catch (_) { /* silencioso — badge fica oculto */ }
            })();
        }

        // Adiciona evento ao botão de deletar do card
        card.querySelector('.delete-btn').addEventListener('click', async (e) => {
            if (!confirm('Remover este repositório do histórico?')) return;
            try {
                await fetch(`/api/history/${e.currentTarget.dataset.id}`, { method: 'DELETE' });
                loadHistory();
            }
            catch (err) { alert('Erro: ' + err.message); }
        });
        // Retorna o elemento pronto para ser inserido no DOM
        return card;
    }

    updateAllBtn.addEventListener('click', async () => {
        // Confirmação de ação pesada
        if (!confirm('Reavaliar TODOS os repositórios? Pode levar vários minutos.')) return;

        // Bloqueia botão e prepara UI
        updateAllBtn.disabled = true;
        resultDashboard.classList.add('hidden');
        fileResults.classList.add('hidden');
        loadingText.innerHTML = `Agendando reavaliação de todos os repositórios...`;
        loadingState.classList.remove('hidden');

        try {
            // Requisição POST para o processo de atualização de histórico
            const res = await fetch('/api/update_all', { method: 'POST' });
            const data = await res.json();

            if (!res.ok) throw new Error(data.detail || 'Erro ao agendar reavaliação');

            const { task_id } = data;
            let urls = Array.isArray(data.urls) ? data.urls : [];
            // Etapa 4 (frontend#15): `dedup` = já existe uma reavaliação em andamento
            // (outra aba, ou a página foi recarregada no meio do lote). Reanexa à task
            // existente: as linhas vêm das URLs dela (resposta ou `repos` do status) e o
            // polling acrescenta as que faltarem. Antes: TypeError em `urls.length`.
            if (data.dedup && !urls.length) {
                const atual = await lerStatusTarefa(task_id).catch(() => null);
                urls = Object.keys((atual && atual.repos) || {});
            }

            // Mostra tabela imediatamente com todas as URLs
            renderFileTable(urls, data.dedup ? 'Reavaliação em Lote (já em andamento)' : 'Reavaliação em Lote');
            loadingState.classList.add('hidden');

            // Map de URL → elemento DOM para atualização direta
            const rowMap = new Map();
            fileResultsBody.querySelectorAll('.repo-row').forEach(row => {
                rowMap.set(row.dataset.url, row);
            });

            // Contador de concluídos no cabeçalho
            let doneCount = 0;
            let total = urls.length;
            const updateCounter = () => {
                const counterEl = document.getElementById('fileRepoCounter');
                if (counterEl) counterEl.textContent = `${doneCount}/${total} analisados`;
                const totalEl = document.getElementById('fileRepoTotal');
                if (totalEl) totalEl.textContent = `${total} repositórios detectados`;
            };

            // Polling: atualiza cada linha individualmente
            stopActiveFlow();
            activeFlowBtn = updateAllBtn;
            progressTimer = setInterval(async () => {
                try {
                    const taskLog = await lerStatusTarefa(task_id);
                    if (!taskLog) return;

                    if (statusEncerraSemResultado(taskLog.status)) {
                        stopActiveFlow();
                        updateAllBtn.disabled = false;
                        alert(mensagemDeEncerramento(taskLog, 'Erro na reavaliação em lote'));
                        return;
                    }

                    if (taskLog.repos) {
                        for (const [url, repoStatus] of Object.entries(taskLog.repos)) {
                            let row = rowMap.get(url);
                            if (!row) {
                                // frontend#15: lote reanexado cujas URLs ainda não estavam na tabela
                                row = adicionarLinhaRepo(url);
                                rowMap.set(url, row);
                                total = rowMap.size;
                                updateCounter();
                            }
                            const prev = row.dataset.status || 'pending';
                            if (prev !== repoStatus.status) {
                                row.dataset.status = repoStatus.status;
                                // Adapta a nomenclatura de 'completed' para 'done' esperado pelo updateRepoRow
                                const statusToRender = { ...repoStatus };
                                if (statusToRender.status === 'completed') statusToRender.status = 'done';

                                updateRepoRow(row, statusToRender);
                                if (statusToRender.status === 'done' || statusToRender.status === 'error') {
                                    doneCount++;
                                    updateCounter();
                                }
                            }
                        }
                    }

                    if (taskLog.status === 'completed') {
                        stopActiveFlow();
                        updateAllBtn.disabled = false;
                        const counterEl = document.getElementById('fileRepoCounter');
                        if (counterEl) counterEl.textContent = `${total}/${total} — concluído ✓`;
                        alert(`Reavaliação concluída!\n${(taskLog.result && taskLog.result.message) || ''}`);
                        // Recarrega o histórico atualizado
                        loadHistory();
                    }
                } catch (pollErr) {
                    console.warn('Polling error:', pollErr);
                }
            }, 800);

        } catch (err) {
            alert('Erro: ' + err.message);
            updateAllBtn.disabled = false;
            loadingState.classList.add('hidden');
        }
    });

    // ══════════════════════════════════════════════════════════
    // ══════ Lógica de GESTÃO DE SKILLS DE IA ══════
    // ══════════════════════════════════════════════════════════
    // Carrega o histórico de skills cadastradas no banco de dados
    async function loadSkillsHistory() {
        try {
            // Chamada GET para o endpoint de histórico de skills
            const res = await fetch('/api/skills/history');
            const list = await res.json();
            currentSkillsData = list; // Armazena estado global

            // Atualiza badge de contagem
            skillsCount.textContent = list.length;
            // Trata estado vazio
            if (list.length === 0) {
                emptySkills.classList.remove('hidden');
                skillsList.querySelectorAll('.history-card').forEach(c => c.remove());
                feather.replace();
                return;
            }
            // Repopula a lista de cards de skills
            emptySkills.classList.add('hidden');

            // Constrói filtros dinâmicos
            buildSkillsFilters(list);

            // Filtra e renderiza a lista inicial
            filterSkills();
        } catch (err) { console.error("Erro ao carregar skills:", err); }
    }

    // Gera o card visual para uma Skill específica do histórico
    function createSkillCard(skill, index) {
        // Classificação de risco similar aos repositórios
        const risk = (skill.nivel_risco || "").toLowerCase();
        let badgeClass = "badge-medium";
        if (risk.includes("baixo")) badgeClass = "badge-low";
        if (risk.includes("alto") || risk.includes("crítico") || risk.includes("critico")) badgeClass = "badge-high";
        const card = document.createElement('div');
        card.className = 'history-card';
        card.style.animationDelay = `${index * 0.06}s`;
        // Monta HTML com destaque para o projeto de origem da skill
        card.innerHTML = `
            <div class="history-card-header">
                <div class="history-card-title"><i data-feather="zap"></i>
                    <div><h3>${escHtml(skill.nome)}</h3><span class="skill-project-tag">${escHtml(skill.projeto)}</span></div>
                </div>
                <div class="history-card-actions">
                    <span class="risk-badge ${badgeClass}">${escHtml(skill.nivel_risco)}</span>
                    <button class="delete-btn" title="Remover" data-id="${skill.id}"><i data-feather="trash-2"></i></button>
                </div>
            </div>
            <div class="history-card-body">
                <div class="history-field"><label>Descrição</label><p>${escHtml(skill.descricao)}</p></div>
                <div class="history-field"><label>Aplicabilidade Cruzada</label><p>${escHtml(skill.aplicabilidade)}</p></div>
                <div class="history-field"><label>Seguro?</label><p>${escHtml(skill.seguro)}</p></div>
                <div class="history-field"><label>Cuidados</label><p>${escHtml(skill.cuidados)}</p></div>
            </div>
            <div class="history-card-footer">
                <span>Analisado: ${formatDate(skill.analisado_em)}</span>
                <span>Atualizado: ${formatDate(skill.atualizado_em)}</span>
            </div>`;
        // Evento de deleção de skill
        card.querySelector('.delete-btn').addEventListener('click', async (e) => {
            if (!confirm('Remover esta skill do histórico?')) return;
            try {
                await fetch(`/api/skills/${e.currentTarget.dataset.id}`, { method: 'DELETE' });
                loadSkillsHistory();
            }
            catch (err) { alert('Erro: ' + err.message); }
        });
        return card;
    }

    // Evento para varredura e descoberta de novas skills nos projetos locais
    scanSkillsBtn.addEventListener('click', async () => {
        if (!confirm('Escanear e analisar TODAS as skills encontradas nos projetos? Pode levar vários minutos.')) return;
        // Bloqueia interface e muda texto informativo do loading
        scanSkillsBtn.disabled = true; updateSkillsBtn.disabled = true;
        skillsLoadingText.innerHTML = 'Escaneando e analisando skills locais via Ollama... <br><span class="micro-text">Isso pode levar vários minutos.</span>';
        skillsLoading.classList.remove('hidden');
        try {
            // Chama endpoint de varredura global de skills
            const res = await fetch('/api/skills/scan', { method: 'POST' });
            const data = await res.json();
            // Alerta conclusivo com logs de erro de itens individuais
            alert(`Scan concluído!\n${data.message}${data.errors?.length ? '\n\nErros:\n' + data.errors.map(e => e.skill + ': ' + e.error).join('\n') : ''}`);
            loadSkillsHistory();
        } catch (err) { alert('Erro: ' + err.message); }
        finally {
            // Libera interface
            scanSkillsBtn.disabled = false; updateSkillsBtn.disabled = false; skillsLoading.classList.add('hidden');
        }
    });

    // Evento para reavaliação de todas as skills persistidas no histórico
    updateSkillsBtn.addEventListener('click', async () => {
        if (!confirm('Reavaliar TODAS as skills do histórico? Pode levar vários minutos.')) return;
        scanSkillsBtn.disabled = true; updateSkillsBtn.disabled = true;
        skillsLoadingText.innerHTML = 'Reavaliando todas as skills via Ollama... <br><span class="micro-text">Aguarde o processamento local.</span>';
        skillsLoading.classList.remove('hidden');
        try {
            // Chamada POST para trigger de reanálise de skills salvas
            const res = await fetch('/api/skills/update_all', { method: 'POST' });
            const data = await res.json();
            alert(`Reavaliação concluída!\n${data.message}${data.errors?.length ? '\n\nErros:\n' + data.errors.map(e => e.skill + ': ' + e.error).join('\n') : ''}`);
            loadSkillsHistory();
        } catch (err) { alert('Erro: ' + err.message); }
        finally {
            scanSkillsBtn.disabled = false; updateSkillsBtn.disabled = false; skillsLoading.classList.add('hidden');
        }
    });

    // ══════════════════════════════════════════════════════════
    // ══════ Lógica de MONITORAMENTO DE ATUALIZAÇÕES ══════
    // ══════════════════════════════════════════════════════════
    async function checkUpdates() {
        try {
            const res = await fetch('/api/check_updates');
            if (!res.ok) return;
            const { task_id } = await res.json();

            const poll = setInterval(async () => {
                try {
                    const statusRes = await fetch(`/api/status/${task_id}`);
                    if (!statusRes.ok) { clearInterval(poll); return; }
                    const task = await statusRes.json();

                    if (task.status === 'completed') {
                        clearInterval(poll);
                        const { atualizados } = task.result;
                        if (atualizados && atualizados.length > 0) {
                            showUpdatesBanner(atualizados);
                            loadHistory();
                        }
                    }
                    // verificação silenciosa: erro, cancelamento ou restart só param o polling
                    if (statusEncerraSemResultado(task.status)) clearInterval(poll);
                } catch (e) { clearInterval(poll); }
            }, 2000);
        } catch (e) { console.error('Erro ao verificar atualizacoes:', e); }
    }

    function showUpdatesBanner(atualizados) {
        const existing = document.getElementById('updates-banner');
        if (existing) existing.remove();

        const banner = document.createElement('div');
        banner.id = 'updates-banner';
        banner.className = 'updates-banner updates-banner--list';

        // Sprint 50 (Bloco B): cada repo atualizado oferece a Eng. Reversa completa
        // com decisao do usuario (aceitar/recusar) — nada de RE silenciosa.
        const itens = atualizados.map(r => {
            const nome = escHtml(r.nome || r.url);
            if (r.re_disponivel && r.repo_id != null) {
                const rid = parseInt(r.repo_id, 10);
                return `<div class="update-item" data-repo-id="${rid}">
                    <span class="update-item__name">${nome}</span>
                    <span class="update-item__actions">
                        <button class="mini-btn mini-btn--accept" onclick="acceptUpdate(${rid}, true, this)">Fazer Eng. Reversa</button>
                        <button class="mini-btn mini-btn--decline" onclick="acceptUpdate(${rid}, false, this)">Dispensar</button>
                    </span>
                </div>`;
            }
            return `<div class="update-item"><span class="update-item__name">${nome}</span></div>`;
        }).join('');

        banner.innerHTML = `
            <div class="updates-banner__head">
                <i data-feather="bell"></i>
                <strong>${atualizados.length} repositorio(s) com atualizacao</strong>
                <button class="banner-close" onclick="this.closest('#updates-banner').remove()"><i data-feather="x"></i></button>
            </div>
            <div class="updates-banner__body">${itens}</div>`;
        document.body.prepend(banner);
        feather.replace();
    }

    // Sprint 50 (Bloco B): aceita ou recusa a RE completa de um repo atualizado.
    // Aceitar dispara o pipeline; recusar so limpa a pendencia (nao repergunta).
    async function acceptUpdate(repoId, accept, btn) {
        const row = btn.closest('.update-item');
        if (row) row.querySelectorAll('button').forEach(b => b.disabled = true);
        // Etapa 4 (frontend#16): falha (404 repo removido, 403/401 admin, 409 Reversa em
        // andamento, 500) NÃO é dispensar — a linha fica, com o motivo e os botões de
        // volta. Antes qualquer resposta não-2xx removia a linha em silêncio, a Reversa
        // não começava e a pendência continuava no backend.
        const mostrarErro = (msg) => {
            if (!row) return;
            row.querySelectorAll('button').forEach(b => b.disabled = false);
            let erro = row.querySelector('.update-item__erro');
            if (!erro) {
                erro = document.createElement('span');
                erro.className = 'update-item__erro';
                row.querySelector('.update-item__actions')?.before(erro);
            }
            erro.textContent = msg;
        };
        try {
            const res = await fetch(`/api/reversa/accept_update/${repoId}`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ accept: !!accept })
            });
            if (!res.ok) {
                const data = await res.json().catch(() => ({}));
                const detalhe = typeof data.detail === 'string' ? data.detail
                    : (data.detail && data.detail.message) || `HTTP ${res.status}`;
                mostrarErro(`${accept ? 'Não foi possível iniciar a Eng. Reversa' : 'Não foi possível dispensar'}: ${detalhe}`);
                return;
            }
            if (!row) return;
            if (accept) {
                row.querySelector('.update-item__erro')?.remove();
                const slot = row.querySelector('.update-item__actions');
                if (slot) slot.innerHTML = '<span class="update-ok">Eng. Reversa iniciada</span>';
            } else {
                row.remove();
            }
        } catch (e) {
            mostrarErro('Falha de conexão com o servidor: ' + e.message);
            console.error('acceptUpdate falhou:', e);
        }
    }
    window.acceptUpdate = acceptUpdate;

    // ══════ Funções Utilitárias (Helpers) ══════
    // Função que sanitiza strings para exibição segura no HTML (XSS Protection)
    function escHtml(str) {
        if (!str) return '';
        const div = document.createElement('div');
        div.textContent = str;
        return div.innerHTML;
    }

    const _ROTULO_CANCELAR = '<i data-feather="x-circle" style="width:14px;height:14px;"></i> Cancelar análise';

    /** Devolve o botão "Cancelar análise" ao estado inicial (habilitado, rótulo original). */
    function _resetarBotaoCancelar(btn) {
        btn.disabled = false;
        btn.innerHTML = _ROTULO_CANCELAR;
        if (typeof feather !== 'undefined') feather.replace();
    }

    /**
     * Sprint 33.A: injeta botão "Cancelar análise" no card de progresso.
     *
     * Idempotente: pode ser chamado várias vezes durante uma análise; só
     * insere o botão na primeira vez. Quando clicado, faz DELETE /api/status/{id}.
     *
     * Etapa 3 (frontend#9): o botão é REAPROVEITADO entre tarefas — depois de um
     * cancelamento ele ficava desabilitado em "Cancelando..." e nenhuma análise
     * seguinte podia ser cancelada sem recarregar a página. Cada nova tarefa (nova
     * chamada) o devolve ao estado inicial; falha no DELETE também o reabilita.
     */
    function injectCancelButton() {
        const ls = document.getElementById('loadingState');
        if (!ls) return;
        let btn = document.getElementById('cancelTaskBtn');
        if (btn) { _resetarBotaoCancelar(btn); return; }  // já existe: pronto para a nova tarefa
        btn = document.createElement('button');
        btn.id = 'cancelTaskBtn';
        btn.className = 'cancel-task-btn';
        btn.innerHTML = _ROTULO_CANCELAR;
        btn.addEventListener('click', async () => {
            const tid = window._activeTaskId;
            if (!tid) { alert('Nenhuma análise ativa.'); return; }
            if (!confirm('Cancelar a análise em andamento?\n\nChamadas LLM já em execução continuam, mas o pipeline para entre fases.')) return;
            btn.disabled = true;
            btn.innerHTML = '<i data-feather="loader" style="width:14px;height:14px;animation:spin 1s linear infinite;"></i> Cancelando...';
            try {
                const r = await fetch(`/api/status/${tid}`, { method: 'DELETE' });
                const data = await r.json().catch(() => ({}));
                if (!r.ok) throw new Error(data.detail || 'Falha ao cancelar');
                if (data.cancelled === false) {
                    // A tarefa já tinha terminado: nada a cancelar.
                    alert(data.message || 'A tarefa já havia terminado.');
                    _resetarBotaoCancelar(btn);
                }
                // Cancelada: o polling do fluxo vê 'cancelled', avisa e encerra a tela.
            } catch (e) {
                alert('Erro: ' + e.message);
                _resetarBotaoCancelar(btn);
            } finally {
                if (typeof feather !== 'undefined') feather.replace();
            }
        });
        ls.appendChild(btn);
        if (typeof feather !== 'undefined') feather.replace();
    }

    /**
     * Sprint 29: atualiza o badge ao vivo do LLM em uso durante uma análise.
     * `llmInfo` é o dict retornado por GET /api/status/{task_id}["llm_info"]:
     *   {provider, model, success, fallback_from: [...], host, updated_at}
     *
     * `host` é o nome do dispositivo ou da chave que atendeu, como o usuário o
     * chamou na aba Conexões (nunca a URL).
     */
    function updateLlmLiveBadge(llmInfo) {
        const badge = document.getElementById('llmLiveBadge');
        if (!badge) return;
        if (!llmInfo || !llmInfo.provider) {
            badge.classList.add('hidden');
            return;
        }
        const provider = llmInfo.provider || '';
        const model = llmInfo.model || '';
        const success = llmInfo.success !== false;
        const fb = (llmInfo.fallback_from || []);

        // Quem atendeu: o backend manda o nome do dispositivo (Ollama) ou da chave
        // (OpenRouter) dado na aba Conexões em llm_info.host. Antes o host era
        // adivinhado pelo tamanho do modelo, o que errava com frequência.
        const quem = (llmInfo.host || '').trim();
        let hostLabel = '';
        if (provider === 'ollama') {
            hostLabel = quem ? `@ ${quem}` : '@ Ollama';
        } else if (provider === 'openrouter') {
            hostLabel = quem ? `@ OpenRouter (${quem})` : '@ OpenRouter';
        } else if (provider === 'openai') {
            hostLabel = '@ OpenAI';
        } else if (provider === 'xai') {
            hostLabel = '@ xAI';
        } else if (provider === 'google') {
            hostLabel = '@ Google';
        }

        badge.querySelector('.llm-live-provider').textContent = provider;
        badge.querySelector('.llm-live-model').textContent = model || '(modelo desconhecido)';
        badge.querySelector('.llm-live-host').textContent = hostLabel;

        // Cor: vermelho se falhou, amarelo se houve fallback, azul se OK
        badge.classList.remove('failed', 'fallback');
        if (!success) badge.classList.add('failed');
        else if (fb.length > 0) badge.classList.add('fallback');

        badge.classList.remove('hidden');
        // Re-renderiza ícone Feather (caso seja a primeira vez que aparece)
        if (typeof feather !== 'undefined') feather.replace();
    }
    // Função que formata strings de data ISO para o padrão brasileiro DD/MM/AAAA HH:MM
    function formatDate(isoStr) {
        if (!isoStr) return '—';
        try {
            const utc = isoStr.endsWith('Z') ? isoStr : isoStr + 'Z';
            const d = new Date(utc);
            return d.toLocaleDateString('pt-BR') + ' ' + d.toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' });
        } catch { return isoStr; }
    }

    // ══════ Motor de Busca e Filtros Dinâmicos (Histórico) ══════
    function buildHistoryFilters(data) {
        const fontes = [...new Set(data.map(i => i.fonte).filter(Boolean))];
        const niveisRisco = [...new Set(data.map(i => i.nivel_risco).filter(Boolean))];
        const seguros = [...new Set(data.map(i => i.seguro).filter(Boolean))];

        historyDynamicFilters.innerHTML = ''; // Limpa filtros existentes

        if (fontes.length > 0) historyDynamicFilters.appendChild(createSelectFilter('filterFonteHistory', 'Qualquer Fonte', fontes));
        if (niveisRisco.length > 0) historyDynamicFilters.appendChild(createSelectFilter('filterRiscoHistory', 'Qualquer Risco', niveisRisco));
        if (seguros.length > 0) historyDynamicFilters.appendChild(createSelectFilter('filterSeguroHistory', 'Qualquer Segurança', seguros));

        // Adiciona listeners para os selects gerados
        historyDynamicFilters.querySelectorAll('select').forEach(sel => {
            sel.addEventListener('change', filterHistory);
        });

        // Sprint 25 (Bloco 3): pills de filtro por fonte com contagem
        buildHistoryFontePills(data);
    }

    // ══════════════════════════════════════════════════════════
    // Sprint 25 (Bloco 3): pills de filtro por fonte
    // ══════════════════════════════════════════════════════════
    let currentFonteFilter = 'all'; // 'all' | 'github' | 'huggingface' | 'local'

    function buildHistoryFontePills(data) {
        const container = document.getElementById('historyFontePills');
        if (!container) return;

        const counts = {
            all: data.length,
            github: 0,
            huggingface: 0,
            local: 0,
        };
        data.forEach(repo => {
            const f = (repo.fonte || '').toLowerCase();
            if (f.startsWith('github')) counts.github++;
            else if (f.startsWith('huggingface')) counts.huggingface++;
            else if (f.startsWith('local')) counts.local++;
        });

        const pills = [
            { key: 'all', label: 'Todas' },
            { key: 'github', label: 'GitHub' },
            { key: 'huggingface', label: 'Hugging Face' },
            { key: 'local', label: 'Local' },
        ];

        container.innerHTML = pills.map(p => {
            const isActive = currentFonteFilter === p.key;
            return `<button type="button" class="history-filter-pill ${isActive ? 'active' : ''}" data-fonte="${p.key}">
                ${p.label}<span class="count">${counts[p.key] || 0}</span>
            </button>`;
        }).join('');

        container.querySelectorAll('.history-filter-pill').forEach(btn => {
            btn.addEventListener('click', () => {
                currentFonteFilter = btn.dataset.fonte || 'all';
                container.querySelectorAll('.history-filter-pill').forEach(b => b.classList.toggle('active', b.dataset.fonte === currentFonteFilter));
                currentHistoryPage = 1; // reset paginação ao mudar filtro
                filterHistory();
            });
        });
    }

    function createSelectFilter(id, defaultLabel, optionsList) {
        const sel = document.createElement('select');
        sel.id = id;
        sel.className = 'filter-select';
        sel.style.minWidth = '140px';
        sel.innerHTML = `<option value="">${defaultLabel}</option>`;
        optionsList.forEach(opt => {
            const option = document.createElement('option');
            option.value = opt;
            option.textContent = opt;
            sel.appendChild(option);
        });
        return sel;
    }

    // Sprint 25 (Bloco 4): paginação client-side
    let currentHistoryPage = 1;
    let currentHistoryPageSize = 50;

    function filterHistory() {
        const searchTerm = (historySearchInput?.value || '').toLowerCase();

        const filterFonte = document.getElementById('filterFonteHistory')?.value || '';
        const filterRisco = document.getElementById('filterRiscoHistory')?.value || '';
        const filterSeguro = document.getElementById('filterSeguroHistory')?.value || '';

        const filtered = currentHistoryData.filter(repo => {
            // Busca textual flexível por tokens (AND lógico)
            const searchTokens = searchTerm.split(/\s+/).filter(t => t.length > 0);
            const matchText = searchTokens.length === 0 || searchTokens.every(token =>
                (repo.nome || '').toLowerCase().includes(token) ||
                (repo.descricao || '').toLowerCase().includes(token) ||
                (repo.url || '').toLowerCase().includes(token) ||
                (repo.aplicabilidade || '').toLowerCase().includes(token) ||
                (repo.cuidados || '').toLowerCase().includes(token)
            );

            // Filtros exatos dinâmicos
            const matchFonte = !filterFonte || repo.fonte === filterFonte;
            const matchRisco = !filterRisco || repo.nivel_risco === filterRisco;
            const matchSeguro = !filterSeguro || repo.seguro === filterSeguro;

            // Sprint 25 (Bloco 3): pill de fonte (sobrepõe-se aos selects quando setada)
            const matchPill = currentFonteFilter === 'all' ||
                              (repo.fonte || '').toLowerCase().startsWith(currentFonteFilter);

            return matchText && matchFonte && matchRisco && matchSeguro && matchPill;
        });

        // Sprint 25 (Bloco 4): pagina o resultado filtrado
        const total = filtered.length;
        const totalPages = Math.max(1, Math.ceil(total / currentHistoryPageSize));
        if (currentHistoryPage > totalPages) currentHistoryPage = totalPages;
        const start = (currentHistoryPage - 1) * currentHistoryPageSize;
        const pageItems = filtered.slice(start, start + currentHistoryPageSize);
        updateHistoryPaginationBar(total, totalPages, start, pageItems.length);

        // Limpa a view atual
        historyList.querySelectorAll('.history-card').forEach(c => c.remove());

        if (filtered.length === 0) {
            emptyHistorySearch?.classList.remove('hidden');
            emptyHistory?.classList.add('hidden');
        } else {
            emptyHistorySearch?.classList.add('hidden');
            // Hide the default empty state only if it was showing
            emptyHistory?.classList.add('hidden');
            pageItems.forEach((repo, i) => historyList.appendChild(createRepoCard(repo, i)));
            feather.replace();
            try {
                if (window.mermaid) {
                    mermaid.run({ nodes: document.querySelectorAll('.mermaid') });
                }
            } catch (e) {
                console.warn('Erro ao renderizar Mermaid:', e);
            }
        }
    }

    // Sprint 25 (Bloco 4): atualiza barra de paginação visual
    function updateHistoryPaginationBar(total, totalPages, start, shownCount) {
        const bar = document.getElementById('historyPaginationBar');
        const info = document.getElementById('historyPageInfo');
        const prev = document.getElementById('historyPrevBtn');
        const next = document.getElementById('historyNextBtn');
        if (!bar || !info || !prev || !next) return;

        // Esconde a barra quando não há paginação útil
        if (total <= currentHistoryPageSize) {
            bar.classList.add('hidden');
            return;
        }
        bar.classList.remove('hidden');

        const from = total === 0 ? 0 : start + 1;
        const to = start + shownCount;
        info.textContent = `[${from}-${to} de ${total}] · página ${currentHistoryPage}/${totalPages}`;
        prev.disabled = currentHistoryPage <= 1;
        next.disabled = currentHistoryPage >= totalPages;
    }

    document.getElementById('historyPrevBtn')?.addEventListener('click', () => {
        if (currentHistoryPage > 1) {
            currentHistoryPage--;
            filterHistory();
        }
    });
    document.getElementById('historyNextBtn')?.addEventListener('click', () => {
        currentHistoryPage++;
        filterHistory();
    });
    document.getElementById('historyPageSize')?.addEventListener('change', (e) => {
        currentHistoryPageSize = parseInt(e.target.value, 10) || 50;
        currentHistoryPage = 1;
        filterHistory();
    });

    if (historySearchInput) {
        historySearchInput.addEventListener('input', () => {
            currentHistoryPage = 1; // reset paginação quando muda busca
            filterHistory();
        });
    }

    if (btnNewSearchHistory) {
        btnNewSearchHistory.addEventListener('click', () => {
            // Preenche busca direcionada e navega para aba
            const searchTerm = historySearchInput?.value || '';
            const descInput = document.getElementById('searchDescricao');
            if (descInput) descInput.value = searchTerm;

            // Navegar para aba de Análise
            const analyzeTabBtn = document.querySelector('[data-tab="analyzeTab"]');
            if (analyzeTabBtn) analyzeTabBtn.click();

            // Scroll para painel de busca direcionada
            setTimeout(() => {
                const searchPanel = document.getElementById('directedSearchPanel');
                if (searchPanel) searchPanel.scrollIntoView({ behavior: 'smooth', block: 'start' });
            }, 100);
        });
    }

    // ══════ Motor de Busca e Filtros Dinâmicos (Skills) ══════
    function buildSkillsFilters(data) {
        const projetos = [...new Set(data.map(i => i.projeto).filter(Boolean))];
        const niveisRisco = [...new Set(data.map(i => i.nivel_risco).filter(Boolean))];
        const seguros = [...new Set(data.map(i => i.seguro).filter(Boolean))];

        if (!skillsDynamicFilters) return;
        skillsDynamicFilters.innerHTML = ''; // Limpa filtros existentes

        if (projetos.length > 0) skillsDynamicFilters.appendChild(createSelectFilter('filterProjetoSkills', 'Qualquer Projeto', projetos));
        if (niveisRisco.length > 0) skillsDynamicFilters.appendChild(createSelectFilter('filterRiscoSkills', 'Qualquer Risco', niveisRisco));
        if (seguros.length > 0) skillsDynamicFilters.appendChild(createSelectFilter('filterSeguroSkills', 'Qualquer Segurança', seguros));

        skillsDynamicFilters.querySelectorAll('select').forEach(sel => {
            sel.addEventListener('change', filterSkills);
        });
    }

    function filterSkills() {
        const searchTerm = (skillsSearchInput?.value || '').toLowerCase();

        const filterProjeto = document.getElementById('filterProjetoSkills')?.value || '';
        const filterRisco = document.getElementById('filterRiscoSkills')?.value || '';
        const filterSeguro = document.getElementById('filterSeguroSkills')?.value || '';

        const filtered = currentSkillsData.filter(skill => {
            // Busca textual flexível por tokens (AND lógico)
            const searchTokens = searchTerm.split(/\s+/).filter(t => t.length > 0);
            const matchText = searchTokens.length === 0 || searchTokens.every(token =>
                (skill.nome || '').toLowerCase().includes(token) ||
                (skill.descricao || '').toLowerCase().includes(token) ||
                (skill.projeto || '').toLowerCase().includes(token) ||
                (skill.aplicabilidade || '').toLowerCase().includes(token) ||
                (skill.cuidados || '').toLowerCase().includes(token)
            );

            const matchProjeto = !filterProjeto || skill.projeto === filterProjeto;
            const matchRisco = !filterRisco || skill.nivel_risco === filterRisco;
            const matchSeguro = !filterSeguro || skill.seguro === filterSeguro;

            return matchText && matchProjeto && matchRisco && matchSeguro;
        });

        skillsList.querySelectorAll('.history-card').forEach(c => c.remove());

        if (filtered.length === 0) {
            emptySkillsSearch?.classList.remove('hidden');
            emptySkills?.classList.add('hidden');
        } else {
            emptySkillsSearch?.classList.add('hidden');
            emptySkills?.classList.add('hidden');
            filtered.forEach((skill, i) => skillsList.appendChild(createSkillCard(skill, i)));
            feather.replace();
        }
    }

    if (skillsSearchInput) {
        skillsSearchInput.addEventListener('input', filterSkills);
    }

    if (btnNewSearchSkills) {
        btnNewSearchSkills.addEventListener('click', () => {
            const searchTerm = skillsSearchInput?.value || '';
            const descInput = document.getElementById('searchDescricao');
            if (descInput) descInput.value = searchTerm;

            const analyzeTabBtn = document.querySelector('[data-tab="analyzeTab"]');
            if (analyzeTabBtn) analyzeTabBtn.click();

            setTimeout(() => {
                const searchPanel = document.getElementById('directedSearchPanel');
                if (searchPanel) searchPanel.scrollIntoView({ behavior: 'smooth', block: 'start' });
            }, 100);
        });
    }

    // ══════ Busca Direcionada ══════

    // Popula o select de projetos assim que a lista estiver disponivel
    async function populateSearchProjeto() {
        try {
            const res = await fetch('/api/projects');
            const projects = await res.json();
            const sel = document.getElementById('searchProjeto');
            projects.forEach(p => {
                const opt = document.createElement('option');
                opt.value = p;
                opt.textContent = p;
                sel.appendChild(opt);
            });
        } catch (_) { }
    }

    const directedSearchBtn = document.getElementById('directedSearchBtn');
    const directedResultsPanel = document.getElementById('directedResults');
    const directedResultsBody = document.getElementById('directedResultsBody');
    const closeDirectedResults = document.getElementById('closeDirectedResults');

    if (closeDirectedResults) closeDirectedResults.addEventListener('click', () => {
        directedResultsPanel.classList.add('hidden');
    });

    directedSearchBtn.addEventListener('click', async () => {
        const descricao = document.getElementById('searchDescricao').value.trim();
        if (!descricao) {
            alert('Descreva o que você precisa antes de buscar.');
            return;
        }
        directedSearchBtn.disabled = true;
        directedSearchBtn.querySelector('span').textContent = 'Iniciando...';

        const payload = {
            descricao,
            projeto: document.getElementById('searchProjeto').value,
            language: document.getElementById('dsFilterLanguage').value,
            min_stars: parseInt(document.getElementById('dsFilterMinStars').value || '0') || 0,
        };

        try {
            const startRes = await fetch('/api/directed_search', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload),
            });
            const inicio = await startRes.json().catch(() => ({}));
            if (!startRes.ok) throw new Error(inicio.detail || `HTTP ${startRes.status}`);
            const { task_id } = inicio;

            // Etapa 3 (frontend#7): o backend deduplica a busca por SUBSTRING do projeto
            // na mensagem de QUALQUER tarefa ativa e pode devolver (`dedup`) o id de um
            // "Escanear Projeto" ou da Reversa local do mesmo projeto. Acompanhar essa
            // tarefa mostrava o progresso dela no botão e terminava em "Nenhum
            // repositório encontrado" sem a busca ter rodado. Só acompanha a tarefa
            // deduplicada se ela for a busca direcionada DESTE projeto.
            if (inicio.dedup) {
                const existente = await lerStatusTarefa(task_id).catch(() => null);
                if (!existente || existente.kind !== `directed_search:${payload.projeto}`) {
                    const qual = existente && existente.message ? ` ("${existente.message}")` : '';
                    throw new Error(`há outra tarefa em andamento para este projeto${qual}. ` +
                        'Aguarde ela terminar e busque de novo.');
                }
            }

            // Poll — mesmo padrão dos outros handlers
            let result = null;
            let polls = 0;
            const MAX_POLLS = 2250; // ~30 min @ 800ms — teto de segurança
            while (true) {
                await new Promise(r => setTimeout(r, 800));
                if (++polls > MAX_POLLS) throw new Error('Tempo limite da busca excedido.');
                const statusRes = await fetch(`/api/status/${task_id}`);
                if (!statusRes.ok) {
                    // task evicta/não encontrada: encerra com aviso (antes: "Nenhum repositório encontrado")
                    if (statusRes.status === 404) throw new Error('a tarefa não existe mais no servidor.');
                    throw new Error('HTTP ' + statusRes.status);
                }
                const taskData = await statusRes.json();
                directedSearchBtn.querySelector('span').textContent = taskData.message || 'Buscando...';
                if (taskData.status === 'completed') { result = taskData.result; break; }
                // erro, cancelamento ou restart do servidor: avisa em vez de "nada encontrado"
                if (statusEncerraSemResultado(taskData.status)) {
                    throw new Error(taskData.status === 'error'
                        ? taskData.error : mensagemDeEncerramento(taskData, 'Erro'));
                }
            }

            const suggestions = result?.suggestions || [];
            if (suggestions.length === 0) {
                directedResultsBody.innerHTML = '<p class="empty-state">Nenhum repositório encontrado. Tente uma descrição diferente.</p>';
            } else {
                directedResultsBody.innerHTML = '';
                suggestions.forEach(item => directedResultsBody.appendChild(createDiscoveryCard(item)));
                feather.replace();
            }
            directedResultsPanel.classList.remove('hidden');
            directedResultsPanel.scrollIntoView({ behavior: 'smooth', block: 'start' });
        } catch (e) {
            alert('Erro na busca direcionada: ' + e.message);
        } finally {
            directedSearchBtn.disabled = false;
            directedSearchBtn.querySelector('span').textContent = 'Buscar Repositórios';
        }
    });

    // Inicializa a interface carregando os dados do banco e lista de projetos
    loadHistory();
    loadSkillsHistory();
    loadProjects();
    checkUpdates();
    populateSearchProjeto();
});
// Fim do arquivo script.js
