// ===================================================
// LAVA PET - PORTAL DO GESTOR & ENGINE ADMINISTRATIVA
// ===================================================

// ESTADO GLOBAL DO PAINEL DO DONO
let agendamentosReais = [];
let statusFiltroAtual = 'todos';
let notificacoesAtivas = false;
let audioCtx = null;
let timerAgenda = null;
let relogioIniciado = false;
let consultaHorarios = 0;
let versaoAgenda = 0; // sobe a cada alteração feita nesta tela
let idsConhecidos = null; // null até a primeira carga, para não alertar reservas antigas
const INTERVALO_AGENDA_MS = 30000;

// ===================================================
//   1. SEGURANÇA & AUTENTICAÇÃO (WEB CRYPTO SHA-256)
// ===================================================

const LAVAPET_API_BASE = obterSaasBase();
const LAVAPET_AUTH_STATE = {
  token: null,
  user: null,
  petshops: [],
  multiLoja: false,
  selectedPetshopId: null,
};

async function apiFetch(path, options = {}) {
  const headers = { 'Content-Type': 'application/json', ...(options.headers || {}) };
  if (LAVAPET_AUTH_STATE.token) {
    headers.Authorization = `Bearer ${LAVAPET_AUTH_STATE.token}`;
  }

  const res = await fetch(`${LAVAPET_API_BASE}${path}`, {
    ...options,
    headers,
  }).catch(() => { throw new Error('sem conexão com o servidor.'); });

  const text = await res.text();
  let payload = null;
  try {
    payload = text ? JSON.parse(text) : null;
  } catch (e) {
    payload = { error: text };
  }

  if (res.status === 401 && LAVAPET_AUTH_STATE.token) {
    realizarLogout();
    const msg = document.getElementById('msgErroLogin');
    msg.innerText = 'Sua sessão expirou. Entre de novo.';
    msg.classList.remove('hidden');
  }

  if (!res.ok) {
    throw new Error(payload?.error || 'Erro na requisição ao backend do SaaS.');
  }

  return payload;
}

async function realizarLogin(e) {
  e.preventDefault();
  const emailInput = document.getElementById('adminEmail').value.trim();
  const senhaInput = document.getElementById('adminSenha').value;
  const msgErro = document.getElementById('msgErroLogin');
  const btn = document.getElementById('btnEntrarAdmin');

  if (!emailInput.includes('@') || senhaInput.length < 6) {
    msgErro.classList.remove('hidden');
    msgErro.innerText = 'Informe um e-mail válido e senha com 6+ caracteres.';
    return;
  }

  btn.innerHTML = `<span class="animate-pulse">Validando credenciais...</span>`;
  btn.disabled = true;

  try {
    const data = await apiFetch('/auth/login', {
      method: 'POST',
      body: JSON.stringify({ email: emailInput, password: senhaInput }),
    });

    LAVAPET_AUTH_STATE.token = data.token;
    LAVAPET_AUTH_STATE.user = data.user;
    LAVAPET_AUTH_STATE.petshops = data.petshops || [];
    LAVAPET_AUTH_STATE.selectedPetshopId = data.user?.selected_petshop_id || null;

    msgErro.classList.add('hidden');
    await carregarPetshopsDisponiveis();
    await carregarConfigDoPetshop();
    mostrarDashboard();
  } catch (err) {
    console.error('Erro na autenticação:', err);
    msgErro.classList.remove('hidden');
    msgErro.innerText = err.message || 'E-mail ou senha incorretos.';
  } finally {
    btn.innerHTML = `<span>Entrar no Painel</span> <span>→</span>`;
    btn.disabled = false;
  }
}

async function carregarPetshopsDisponiveis() {
  if (!LAVAPET_AUTH_STATE.token) return;
  try {
    const data = await apiFetch('/petshops');
    LAVAPET_AUTH_STATE.petshops = data.petshops || [];
    LAVAPET_AUTH_STATE.multiLoja = Boolean(data.multi_loja);
    const selected = LAVAPET_AUTH_STATE.user?.selected_petshop_id || LAVAPET_AUTH_STATE.petshops[0]?.id || null;
    LAVAPET_AUTH_STATE.selectedPetshopId = selected;
    renderizarSeletorPetshop();
  } catch (err) {
    console.error('Erro ao carregar petshops:', err);
  }
}

function renderizarSeletorPetshop() {
  const container = document.getElementById('petshopSelectorWrap');
  if (!container) return;

  if (!LAVAPET_AUTH_STATE.multiLoja || !LAVAPET_AUTH_STATE.petshops.length) {
    container.innerHTML = '';
    return;
  }

  const options = LAVAPET_AUTH_STATE.petshops
    .map((petshop) => `<option value="${escaparHtml(petshop.id)}" ${petshop.id === LAVAPET_AUTH_STATE.selectedPetshopId ? 'selected' : ''}>${escaparHtml(petshop.name)}</option>`)
    .join('');

  container.innerHTML = `
    <label class="block text-[10px] uppercase tracking-[0.18em] text-slate-400 mb-1.5">Petshop</label>
    <select id="petshopSelector" class="w-full rounded-xl border border-white/10 bg-slate-900/80 text-slate-100 text-xs p-2.5 outline-none">
      ${options}
    </select>
  `;

  const select = document.getElementById('petshopSelector');
  if (select) {
    select.addEventListener('change', () => trocarPetshop(select.value));
  }
}

async function trocarPetshop(petshopId) {
  try {
    await apiFetch('/auth/select-petshop', {
      method: 'POST',
      body: JSON.stringify({ petshop_id: petshopId }),
    });
    LAVAPET_AUTH_STATE.selectedPetshopId = petshopId;
    LAVAPET_AUTH_STATE.user.selected_petshop_id = petshopId;
    agendamentosReais = [];
    idsConhecidos = null;
    renderizarListaFiltrada();
    await carregarConfigDoPetshop();
    await carregarAgendamentosReais();
  } catch (err) {
    alert(`Não foi possível trocar de loja: ${err.message}`);
  }
  renderizarSeletorPetshop();
}

async function carregarConfigDoPetshop() {
  if (!LAVAPET_AUTH_STATE.token || !LAVAPET_AUTH_STATE.selectedPetshopId) return;
  try {
    const data = await apiFetch(`/config?petshop_id=${encodeURIComponent(LAVAPET_AUTH_STATE.selectedPetshopId)}`);
    const cfg = data.config || obterConfig();
    localStorage.setItem(LAVAPET_CONFIG_KEY, JSON.stringify(cfg));
    aplicarIdentidadeVisual(cfg);
    await migrarBloqueiosLocais();
  } catch (err) {
    console.error('Erro ao carregar configuração do petshop:', err);
  }
}

// Alterar senha nas configurações do gestor
async function alterarSenhaGestor(e) {
  e.preventDefault();
  const atual = document.getElementById('confSenhaAtual').value;
  const nova = document.getElementById('confSenhaNova').value;
  const msg = document.getElementById('msgAlterarSenha');
  try {
    await apiFetch('/auth/change-password', {
      method: 'POST',
      body: JSON.stringify({ current_password: atual, new_password: nova }),
    });
    msg.innerText = 'Senha alterada com sucesso.';
    msg.classList.remove('hidden');
    document.getElementById('formAlterarSenha').reset();
  } catch (err) {
    msg.innerText = err.message;
    msg.classList.remove('hidden');
  }
}

function alternarVisibilidadeSenha() {
  const senhaEl = document.getElementById('adminSenha');
  const iconEl = document.getElementById('txtIconEye');
  if (senhaEl.type === 'password') {
    senhaEl.type = 'text';
    iconEl.innerText = '🙈';
  } else {
    senhaEl.type = 'password';
    iconEl.innerText = '👁️';
  }
}

function podeAdministrar() {
  return ['super_admin', 'admin_petshop'].includes(LAVAPET_AUTH_STATE.user?.role);
}

function verificarSessaoAtiva() {
  return Boolean(LAVAPET_AUTH_STATE.token);
}

function realizarLogout() {
  LAVAPET_AUTH_STATE.token = null;
  LAVAPET_AUTH_STATE.user = null;
  LAVAPET_AUTH_STATE.petshops = [];
  LAVAPET_AUTH_STATE.selectedPetshopId = null;
  clearInterval(timerAgenda);
  timerAgenda = null;
  agendamentosReais = [];
  idsConhecidos = null;
  document.getElementById('dashboardScreen').classList.add('hidden');
  document.getElementById('authScreen').classList.remove('hidden');
}

function mostrarDashboard() {
  document.getElementById('authScreen').classList.add('hidden');
  document.getElementById('dashboardScreen').classList.remove('hidden');

  // Órbita do dashboard (mesma linguagem do portal, versão mini)
  try {
    const slot = document.getElementById('dashOrbitSlot');
    if (slot && slot.animate && !slot.getAnimations().length) {
      slot.animate([
        { transform: 'rotate(0deg) translate(12px, 0px)' },
        { transform: 'rotate(360deg) translate(12px, 0px)' }
      ], { duration: 1600, iterations: Infinity, easing: 'cubic-bezier(0.16, 1, 0.3, 1)' });
    }
  } catch (e) {}

  // Iniciar relógio e carregar dados reais
  iniciarRelogio();
  document.getElementById('btnConfiguracoes').classList.toggle('hidden', !podeAdministrar());
  carregarAgendamentosReais();
  clearInterval(timerAgenda);
  timerAgenda = setInterval(carregarAgendamentosReais, INTERVALO_AGENDA_MS);
}


// ===================================================
//   2. SINTETIZADOR DE SOM HARMÔNICO & NOTIFICAÇÕES
// ===================================================

function getAudioContext() {
  if (!audioCtx) {
    const AudioContext = window.AudioContext || window.webkitAudioContext;
    if (AudioContext) audioCtx = new AudioContext();
  }
  if (audioCtx && audioCtx.state === 'suspended') {
    audioCtx.resume();
  }
  return audioCtx;
}

function somChimeNotificacao() {
  try {
    const ctx = getAudioContext();
    if (!ctx) return;
    const agora = ctx.currentTime;
    [659.25, 987.77].forEach((freq, i) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = 'sine';
      osc.frequency.setValueAtTime(freq, agora + (i * 0.09));
      gain.gain.setValueAtTime(0, agora + (i * 0.09));
      gain.gain.linearRampToValueAtTime(0.2, agora + (i * 0.09) + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, agora + (i * 0.09) + 0.6);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(agora + (i * 0.09));
      osc.stop(agora + (i * 0.09) + 0.65);
    });
  } catch (e) {}
}

function alternarNotificacoesDono() {
  if (!("Notification" in window)) {
    alert("Seu navegador não possui suporte a notificações de desktop.");
    return;
  }

  if (Notification.permission === "granted") {
    notificacoesAtivas = true;
    somChimeNotificacao();
    atualizarBotaoNotificacao(true);
    new Notification("Lava Pet Gestor", {
      body: "Alertas sonoros e notificações ativados com sucesso!",
    });
  } else {
    Notification.requestPermission().then(permission => {
      if (permission === "granted") {
        notificacoesAtivas = true;
        somChimeNotificacao();
        atualizarBotaoNotificacao(true);
      } else {
        atualizarBotaoNotificacao(false);
      }
    });
  }
}

function atualizarBotaoNotificacao(ativo) {
  const btn = document.getElementById('btnAlertaDono');
  const txt = document.getElementById('textoAlertaSino');
  if (ativo) {
    btn.className = "lp-btn-wine flex items-center gap-1.5 px-3 py-1.5 text-xs card-touch";
    btn.setAttribute('aria-pressed', 'true');
    txt.innerText = "Alertas Ativos";
  } else {
    btn.className = "lp-btn-ghost flex items-center gap-1.5 px-3 py-1.5 text-xs card-touch";
    btn.setAttribute('aria-pressed', 'false');
    txt.innerText = "Ativar Alertas";
  }
}


// ===================================================
//   3. GESTÃO DOS AGENDAMENTOS REAIS (SEM MOCKS)
// ===================================================

async function carregarAgendamentosReais() {
  if (LAVAPET_AUTH_STATE.token && LAVAPET_AUTH_STATE.selectedPetshopId) {
    const petshopId = LAVAPET_AUTH_STATE.selectedPetshopId;
    const versao = versaoAgenda;
    try {
      const data = await apiFetch(`/appointments?petshop_id=${encodeURIComponent(petshopId)}`);
      mostrarAvisoAgenda('');
      // Descarta resposta de outra loja ou anterior a uma alteração feita na tela.
      if (petshopId !== LAVAPET_AUTH_STATE.selectedPetshopId || versao !== versaoAgenda) return;
      const novos = (data.appointments || []).map((item) => ({
        ...item,
        id: String(item.id),
        data: normalizarDataAgenda(item.data),
        hora: normalizarHoraAgenda(item.hora),
        pet: item.pet || 'Agendamento',
        tutor: item.tutor || 'Cliente',
        telefone: item.telefone || '',
        servico: item.servico || 'Serviço não informado',
        preco: Number(item.preco) || 0,
        status: item.status || 'Confirmado',
        origem: item.origem || 'SaaS'
      }));
      avisarReservasDoSite(novos);
      const mudou = JSON.stringify(novos) !== JSON.stringify(agendamentosReais);
      agendamentosReais = novos;
      if (mudou || !novos.length) renderizarListaFiltrada();
    } catch (e) {
      console.warn('Falha ao carregar agenda do backend:', e);
      if (LAVAPET_AUTH_STATE.token) mostrarAvisoAgenda('Sem conexão com o servidor. A agenda abaixo pode estar desatualizada.');
    }
    return;
  }

  const gravados = localStorage.getItem('lavapet_real_appointments');
  let locais = [];
  try {
    locais = gravados ? JSON.parse(gravados) : [];
  } catch (e) {
    locais = [];
  }

  const apiUrl = obterApiUrl();
  if (!apiUrl) {
    agendamentosReais = locais;
    renderizarListaFiltrada();
    return;
  }

  // Fallback legado: planilha Google (só se api-config.js tiver URL).
  try {
    const url = new URL(apiUrl);
    const token = obterApiToken();
    if (token) url.searchParams.set('token', token);
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), 5000);
    const res = await fetch(url, { signal: controller.signal });
    clearTimeout(timeoutId);
    const dados = await res.json();
    const lista = Array.isArray(dados) ? dados : (dados.agendamentos || dados.rows || []);
    agendamentosReais = lista.map((item, indice) => {
      const local = locais[indice] || {};
      const data = normalizarDataAgenda(item.data || item.Data || local.data);
      const hora = normalizarHoraAgenda(item.hora || item.Hora || local.hora);
      return {
        ...item,
        ...local,
        id: String(local.id || item.id || item.codigo || `remoto-${indice}`),
        data,
        hora,
        pet: item.pet || local.pet || 'Agendamento remoto',
        tutor: item.tutor || local.tutor || 'Cliente online',
        telefone: item.telefone || local.telefone || '',
        servico: item.servico || item['serviço'] || local.servico || 'Serviço não informado',
        preco: Number(item.preco || local.preco) || 0,
        status: item.status || local.status || 'Confirmado',
        origem: item.origem || local.origem || 'Planilha'
      };
    });
    localStorage.setItem('lavapet_real_appointments', JSON.stringify(agendamentosReais));
  } catch (e) {
    agendamentosReais = locais;
  }

  renderizarListaFiltrada();
}

function mostrarAvisoAgenda(texto) {
  const aviso = document.getElementById('avisoAgenda');
  aviso.innerText = texto;
  aviso.classList.toggle('hidden', !texto);
}

function avisarReservasDoSite(lista) {
  const chegaram = idsConhecidos ? lista.filter(a => a.origem === 'Site' && !idsConhecidos.has(a.id)) : [];
  idsConhecidos = new Set(lista.map(a => a.id));
  if (!chegaram.length) return;
  somChimeNotificacao();
  if (notificacoesAtivas && "Notification" in window && Notification.permission === "granted") {
    new Notification("Novo agendamento recebido", {
      body: chegaram.map(a => `${formatarDataBr(a.data)} às ${a.hora}: ${a.servico}`).join('\n'),
    });
  }
}

function normalizarDataAgenda(valor) {
  if (!valor) return '';
  const texto = String(valor);
  const iso = texto.match(/(\d{4}-\d{2}-\d{2})/);
  return iso ? iso[1] : texto;
}

function normalizarHoraAgenda(valor) {
  if (!valor) return '';
  const texto = String(valor);
  const hora = texto.match(/(\d{1,2}:\d{2})/);
  return hora ? hora[1].padStart(5, '0') : texto;
}

function salvarAgendamentosReais() {
  versaoAgenda++;
  if (!LAVAPET_AUTH_STATE.token) {
    localStorage.setItem('lavapet_real_appointments', JSON.stringify(agendamentosReais));
  }
  renderizarListaFiltrada();
}

async function alterarStatus(id, novoStatus) {
  if (!agendamentosReais.some(a => a.id === id)) return;
  if (LAVAPET_AUTH_STATE.token) {
    try {
      await apiFetch(`/appointments/${encodeURIComponent(id)}`, {
        method: 'PUT',
        body: JSON.stringify({ status: novoStatus }),
      });
    } catch (err) {
      alert(`O status não foi alterado: ${err.message}`);
      return;
    }
  }
  // Busca de novo: a lista pode ter sido recarregada enquanto o servidor respondia.
  const item = agendamentosReais.find(a => a.id === id);
  if (item) item.status = novoStatus;
  salvarAgendamentosReais();
}

async function excluirAgendamento(id) {
  if (!confirm("Deseja realmente remover este agendamento da agenda?")) return;
  if (LAVAPET_AUTH_STATE.token) {
    try {
      await apiFetch(`/appointments/${encodeURIComponent(id)}`, { method: 'DELETE' });
    } catch (err) {
      alert(`O agendamento não foi removido: ${err.message}`);
      return;
    }
  }
  agendamentosReais = agendamentosReais.filter(a => a.id !== id);
  salvarAgendamentosReais();
}


// ===================================================
//   4. RENDERIZAÇÃO DO DASHBOARD & MÉTRICAS
// ===================================================

function renderizarListaFiltrada() {
  const dataFiltro = document.getElementById('filtroDataAdmin').value;
  const busca = (document.getElementById('buscaTexto').value || '').toLowerCase().trim();
  const container = document.getElementById('containerAgendamentos');
  const estadoVazio = document.getElementById('estadoVazio');

  // Filtrar apenas agendamentos da data selecionada
  let filtrados = agendamentosReais.filter(item => {
    const bateData = !dataFiltro || item.data === dataFiltro;
    const bateStatus = statusFiltroAtual === 'todos' || item.status === statusFiltroAtual;
    const bateBusca = !busca || 
      (item.pet && item.pet.toLowerCase().includes(busca)) || 
      (item.tutor && item.tutor.toLowerCase().includes(busca)) ||
      (item.telefone && item.telefone.includes(busca));

    return bateData && bateStatus && bateBusca;
  });

  // Ordenar cronologicamente por horário (08:00, 09:00...)
  filtrados.sort((a, b) => (a.hora || '').localeCompare(b.hora || ''));

  // Atualizar Contagem e Métricas
  document.getElementById('badgeContagem').innerText = filtrados.length;
  atualizarMetricasDoDia(dataFiltro);

  if (filtrados.length === 0) {
    container.innerHTML = '';
    estadoVazio.classList.remove('hidden');
    return;
  }

  estadoVazio.classList.add('hidden');

  container.innerHTML = filtrados.map(item => {
    const cfg = obterConfig();
    const foneLimpo = (item.telefone || '').replace(/\D/g, "");
    const msgWhats = encodeURIComponent(preencherTemplate(cfg.templates.confirmacao, {
      tutor: item.tutor,
      pet: item.pet,
      servico: item.servico,
      data: formatarDataBr(item.data),
      hora: item.hora,
      codigo: item.codigo || '',
      empresa: cfg.nome,
      valor: item.preco
    }));
    const linkWhats = `https://api.whatsapp.com/send?phone=55${foneLimpo}&text=${msgWhats}`;
    const itemId = escaparHtml(JSON.stringify(String(item.id)));

    // Cor do status (design system: .st-confirm/.st-doing/.st-done)
    let corBadge = "st st-confirm";
    let corBorda = "border-l-[#0d7a5f]";
    if (item.status === 'Em Atendimento') {
      corBadge = "st st-doing";
      corBorda = "border-l-amber-500";
    } else if (item.status === 'Concluído') {
      corBadge = "st st-done";
      corBorda = "border-l-[#84364c]";
    } else if (item.status === 'Cancelado') {
      corBadge = "st";
      corBorda = "border-l-[--bad]";
    }

    return `
      <div class="glass-panel p-4 rounded-2xl border border-white/5 border-l-4 ${corBorda} shadow-lg transition-all flex flex-col justify-between gap-3 card-touch">
        
        <!-- Topo do Card -->
        <div class="flex items-start justify-between">
          <div class="flex items-center gap-3">
            <div class="w-12 h-12 rounded-xl bg-slate-800/90 border border-white/10 flex flex-col items-center justify-center font-mono shadow-inner">
              <span class="text-xs font-extrabold text-white">${escaparHtml(item.hora)}</span>
              <span class="text-[9px] text-slate-400">HORA</span>
            </div>
            <div>
              <h4 class="font-extrabold text-white text-sm flex items-center gap-1.5">
                ${escaparHtml(item.pet)}
                ${item.raca ? `<span class="text-[10px] font-normal text-slate-400">(${escaparHtml(item.raca)})</span>` : ''}
              </h4>
              <p class="text-xs font-semibold mt-0.5" style="color: var(--lavapet-wine);">
                ${escaparHtml(item.servico)} • <span style="color: var(--lavapet-ink); font-weight: 800;">R$ ${Number(item.preco) || 0}</span>
              </p>
            </div>
          </div>

          <span class="${corBadge}">
            ${escaparHtml(item.status)}
          </span>
        </div>

        <!-- Informações do Tutor -->
        <div class="bg-slate-900/40 p-2.5 rounded-xl border border-white/5 flex items-center justify-between text-xs">
          <div>
            <span class="text-slate-400 text-[10px] block">Tutor Responsável</span>
            <span class="font-semibold text-slate-200">${escaparHtml(item.tutor)}</span>
          </div>
          <div class="text-right">
            <span class="text-slate-400 text-[10px] block">Contato</span>
            <span class="font-mono text-slate-300 text-[11px]">${escaparHtml(item.telefone)}</span>
          </div>
        </div>

        <!-- Barra de Ações Rápidas -->
        <div class="flex flex-wrap items-center justify-between gap-2 pt-1 border-t border-white/5">
          <!-- Botão WhatsApp -->
          <div class="flex items-center gap-1.5">
            <a href="${linkWhats}" target="_blank" rel="noopener" class="lp-btn-ghost px-3 py-1.5 text-xs flex items-center gap-1.5 transition-all card-touch">
              <span>WhatsApp</span>
            </a>
            <button onclick="enviarLembreteWhatsApp(${itemId})" class="lp-chip card-touch" title="Enviar lembrete">
              Lembrete
            </button>
          </div>

          <!-- Ações de Status -->
          <div class="flex items-center gap-1">
            ${item.status !== 'Em Atendimento' && item.status !== 'Concluído' ? `
              <button onclick="alterarStatus(${itemId}, 'Em Atendimento')" class="px-2.5 py-1.5 rounded-xl text-xs font-semibold card-touch lp-chip" title="Iniciar Banho/Tosa">
                Iniciar
              </button>
            ` : ''}

            ${item.status !== 'Concluído' ? `
              <button onclick="alterarStatus(${itemId}, 'Concluído')" class="lp-chip card-touch" title="Marcar como Concluído">
                Pronto
              </button>
            ` : `
              <button onclick="alterarStatus(${itemId}, 'Confirmado')" class="px-2 py-1 text-slate-400 text-[10px] hover:text-slate-200">
                Reabrir
              </button>
            `}

            <button onclick="excluirAgendamento(${itemId})" class="p-1.5 text-xs text-slate-500 hover:text-[--bad] rounded-lg transition-colors" title="Excluir agendamento">
              Excluir
            </button>
          </div>
        </div>

      </div>
    `;
  }).join('');
}

function atualizarMetricasDoDia(dataFiltro) {
  const agendadosDia = agendamentosReais.filter(item => !dataFiltro || item.data === dataFiltro);
  
  const total = agendadosDia.length;
  const receita = agendadosDia
    .filter(i => i.status !== 'Cancelado')
    .reduce((acc, curr) => acc + (Number(curr.preco) || 0), 0);
  const concluidos = agendadosDia.filter(i => i.status === 'Concluído').length;

  document.getElementById('metricaTotal').innerText = total;
  document.getElementById('metricaReceita').innerText = `R$ ${receita}`;
  document.getElementById('metricaConcluidos').innerText = concluidos;

  // Próximo agendamento pendente
  const pendentes = agendadosDia.filter(i => i.status === 'Confirmado' || i.status === 'Em Atendimento');
  if (pendentes.length > 0) {
    pendentes.sort((a, b) => a.hora.localeCompare(b.hora));
    document.getElementById('metricaProximo').innerText = pendentes[0].pet;
    document.getElementById('metricaProximoHora').innerText = `Às ${pendentes[0].hora} • ${pendentes[0].servico}`;
  } else {
    document.getElementById('metricaProximo').innerText = "Nenhum";
    document.getElementById('metricaProximoHora').innerText = "Todos atendidos ou sem fila";
  }
}

function formatarDataBr(dataStr) {
  if (!dataStr) return "";
  const partes = dataStr.split('-');
  return partes.length === 3 ? `${partes[2]}/${partes[1]}/${partes[0]}` : dataStr;
}


// ===================================================
//   5. CONTROLE DE FILTROS & MODAL MANUAL
// ===================================================

// Data no fuso do aparelho. toISOString() usa UTC e vira o dia às 21h no Brasil.
function dataLocalISO(d = new Date()) {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

function definirDataFiltroHoje() {
  const hoje = dataLocalISO();
  document.getElementById('filtroDataAdmin').value = hoje;
  renderizarListaFiltrada();
}

function definirDataFiltroAmanha() {
  const amanhaObj = new Date();
  amanhaObj.setDate(amanhaObj.getDate() + 1);
  const amanha = dataLocalISO(amanhaObj);
  document.getElementById('filtroDataAdmin').value = amanha;
  renderizarListaFiltrada();
}

function filtrarStatus(status, botaoEl) {
  statusFiltroAtual = status;
  document.querySelectorAll('.btn-filtro-status').forEach(b => {
    b.classList.remove('lp-btn-wine');
    b.classList.add('lp-btn-ghost');
    b.setAttribute('aria-pressed', 'false');
  });
  if (botaoEl) {
    botaoEl.classList.remove('lp-btn-ghost');
    botaoEl.classList.add('lp-btn-wine');
    botaoEl.setAttribute('aria-pressed', 'true');
  }
  renderizarListaFiltrada();
}

// Modal de Agendamento Manual (Balcão/Telefone)
function abrirModalManual() {
  document.getElementById('mData').value = document.getElementById('filtroDataAdmin').value;
  popularServicosManual();
  atualizarHorariosManual();
  document.getElementById('modalManual').classList.remove('hidden');
}

function fecharModalManual() {
  document.getElementById('modalManual').classList.add('hidden');
}

// Popular select de serviços a partir da configuração da empresa
function popularServicosManual() {
  const cfg = obterConfig();
  const select = document.getElementById('mServico');
  select.innerHTML = cfg.servicos.map(s =>
    `<option value="${escaparHtml(s.nome)}" data-preco="${Number(s.preco)}">${escaparHtml(s.nome)} (R$ ${Number(s.preco)})</option>`
  ).join('');
}

// Recalcular horários livres quando data muda no modal
async function atualizarHorariosManual() {
  const data = document.getElementById('mData').value;
  const servico = document.getElementById('mServico').value;
  const selectHora = document.getElementById('mHora');
  const mostrar = (texto) => { selectHora.innerHTML = `<option value="">${escaparHtml(texto)}</option>`; };
  const consulta = ++consultaHorarios;
  if (!data) return mostrar('Escolha a data');
  mostrar('Consultando...');
  try {
    const query = new URLSearchParams({ petshop_id: LAVAPET_AUTH_STATE.selectedPetshopId, data, servico });
    const { livres } = await apiFetch(`/slots?${query}`);
    if (consulta !== consultaHorarios) return;
    if (!livres.length) return mostrar('Sem horário livre');
    selectHora.innerHTML = livres.map(h => `<option value="${escaparHtml(h)}">${escaparHtml(h)}</option>`).join('');
  } catch (err) {
    if (consulta === consultaHorarios) mostrar('Erro ao consultar');
  }
}

async function salvarAgendamentoManual(e) {
  e.preventDefault();
  const pet = document.getElementById('mPetNome').value.trim();
  const raca = document.getElementById('mPetRaca').value.trim();
  const tutor = document.getElementById('mTutorNome').value.trim();
  const telefone = document.getElementById('mTutorTelefone').value.trim();
  const selectServico = document.getElementById('mServico');
  const servico = selectServico.value;
  const preco = Number(selectServico.options[selectServico.selectedIndex].getAttribute('data-preco')) || 0;
  const hora = document.getElementById('mHora').value;
  const data = document.getElementById('mData').value;
  if (!hora) {
    alert('Escolha um horário livre.');
    return;
  }

  const novo = {
    id: Date.now(),
    pet,
    raca: raca || "Não informada",
    tutor,
    telefone,
    servico,
    preco,
    data,
    hora,
    status: 'Confirmado',
    origem: 'Balcão / Telefone',
    criadoEm: new Date().toISOString()
  };

  if (LAVAPET_AUTH_STATE.token && LAVAPET_AUTH_STATE.selectedPetshopId) {
    try {
      const resposta = await apiFetch('/appointments', {
        method: 'POST',
        body: JSON.stringify({
          petshop_id: LAVAPET_AUTH_STATE.selectedPetshopId,
          data, hora, pet, raca, tutor, telefone, servico,
        }),
      });
      // O pet já volta com a raça, no mesmo formato da agenda.
      Object.assign(novo, resposta.appointment, { raca: undefined });
    } catch (err) {
      alert(`Não foi possível gravar o agendamento: ${err.message}`);
      atualizarHorariosManual();
      return;
    }
  }

  if (!agendamentosReais.some(a => a.id === novo.id)) agendamentosReais.push(novo);
  salvarAgendamentosReais();

  // Enviar também para o Google Sheets em segundo plano
  const apiUrl = obterApiUrl();
  if (apiUrl) fetch(apiUrl, {
    method: "POST",
    mode: "no-cors",
    headers: { "Content-Type": "text/plain;charset=utf-8" },
    body: JSON.stringify({
      token: obterApiToken(),
      pet: pet + (raca ? ` (${raca})` : ""),
      cliente: `${tutor} / ${telefone}`,
      servico,
      data,
      hora
    })
  }).catch(() => {});

  somChimeNotificacao();
  fecharModalManual();
  document.getElementById('formManual').reset();
}

// Enviar lembrete por WhatsApp com template configurável
function enviarLembreteWhatsApp(id) {
  const item = agendamentosReais.find(a => a.id === id);
  if (!item) return;
  const cfg = obterConfig();
  const msg = preencherTemplate(cfg.templates.lembrete, {
    tutor: item.tutor,
    pet: item.pet,
    servico: item.servico,
    data: formatarDataBr(item.data),
    hora: item.hora,
    empresa: cfg.nome
  });
  const fone = (item.telefone || '').replace(/\D/g, '');
  window.open(`https://api.whatsapp.com/send?phone=55${fone}&text=${encodeURIComponent(msg)}`, '_blank');
}

// Aspas protegem o separador; o apóstrofo impede o Excel de executar texto como fórmula.
function celulaCsv(valor) {
  let texto = String(valor ?? '');
  if (/^[=+\-@\t\r]/.test(texto)) texto = `'${texto}`;
  return `"${texto.replace(/"/g, '""')}"`;
}

// Exportar relatório do dia filtrado em CSV
function exportarRelatorioCSV() {
  const dataFiltro = document.getElementById('filtroDataAdmin').value;
  const linhas = agendamentosReais.filter(a => !dataFiltro || a.data === dataFiltro);
  if (linhas.length === 0) {
    alert('Sem agendamentos para exportar nesta data.');
    return;
  }
  const cab = 'Data;Hora;Pet;Raca;Tutor;Telefone;Servico;Preco;Status;Origem';
  const corpo = linhas.map(a =>
    [a.data, a.hora, a.pet, a.raca, a.tutor, a.telefone, a.servico, a.preco, a.status, a.origem].map(celulaCsv).join(';')
  ).join('\n');
  const blob = new Blob(['\ufeff' + cab + '\n' + corpo], { type: 'text/csv;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = `lavapet-relatorio-${dataFiltro || 'geral'}.csv`;
  a.click();
  URL.revokeObjectURL(url);
}


// ===================================================
//   6. RELÓGIO EM TEMPO REAL & ESCUTA DE EVENTOS
// ===================================================

function iniciarRelogio() {
  if (relogioIniciado) return;
  relogioIniciado = true;
  const atualizar = () => {
    const agora = new Date();
    const relogioEl = document.getElementById('relogioTopo');
    const dataEl = document.getElementById('dataTopo');
    if (relogioEl) {
      relogioEl.innerText = agora.toLocaleTimeString('pt-BR');
    }
    if (dataEl) {
      dataEl.innerText = agora.toLocaleDateString('pt-BR', { weekday: 'short', day: '2-digit', month: 'short' });
    }
  };
  atualizar();
  setInterval(atualizar, 1000);
}

// Escutar novos agendamentos salvos pelo cliente na mesma janela/outra aba
window.addEventListener('storage', (e) => {
  if (e.key === 'lavapet_real_appointments') {
    carregarAgendamentosReais();
    somChimeNotificacao();
    if (notificacoesAtivas && "Notification" in window && Notification.permission === "granted") {
      new Notification("Novo agendamento recebido", {
        body: "Um cliente acabou de realizar um agendamento no site.",
      });
    }
  }
});


// ===================================================
//   7. INICIALIZAÇÃO DO SISTEMA
// ===================================================
document.addEventListener("DOMContentLoaded", async () => {
  const hoje = dataLocalISO();
  const filtroData = document.getElementById('filtroDataAdmin');
  if (filtroData) {
    filtroData.value = hoje;
    filtroData.addEventListener('change', renderizarListaFiltrada);
  }

  if (verificarSessaoAtiva()) {
    mostrarDashboard();
  } else {
    document.getElementById('authScreen').classList.remove('hidden');
    document.getElementById('dashboardScreen').classList.add('hidden');
  }

  // Notificações
  if ("Notification" in window && Notification.permission === "granted") {
    notificacoesAtivas = true;
    atualizarBotaoNotificacao(true);
  }
});

// ===================================================
//   8. CONFIGURAÇÕES DA EMPRESA (WHITE-LABEL / ONBOARDING)
// ===================================================

async function abrirConfiguracoes() {
  await carregarConfigDoPetshop();
  const cfg = obterConfig();
  document.getElementById('confNome').value = cfg.nome;
  document.getElementById('confSlogan').value = cfg.slogan;
  document.getElementById('confWhatsapp').value = cfg.whatsapp;
  document.getElementById('confCor').value = cfg.corPrimaria;
  document.getElementById('confCapacidade').value = cfg.capacidade;
  document.querySelectorAll('.conf-dia-fechado').forEach(el => { el.checked = cfg.diasFechados.includes(Number(el.value)); });
  document.getElementById('confHorarios').value = cfg.horarios.join(', ');
  document.getElementById('confPixChave').value = cfg.pix.chave;
  document.getElementById('confPixNome').value = cfg.pix.nome;
  document.getElementById('confPixSinal').value = cfg.pix.sinal;
  document.getElementById('confTemplateConfirmacao').value = cfg.templates.confirmacao;
  document.getElementById('confTemplateLembrete').value = cfg.templates.lembrete;
  renderizarServicosConfig();
  renderizarBloqueiosConfig();
  renderizarEnderecoLoja();
  carregarUsuariosDoPetshop();
  document.getElementById('modalConfiguracoes').classList.remove('hidden');
}

function fecharConfiguracoes() {
  carregarConfigDoPetshop(); // descarta serviços incluídos ou removidos sem salvar
  document.getElementById('modalConfiguracoes').classList.add('hidden');
}

function linkDaLoja() {
  const loja = LAVAPET_AUTH_STATE.petshops.find(p => p.id === LAVAPET_AUTH_STATE.selectedPetshopId);
  if (!loja) return '';
  // Com uma loja só, o link é o próprio site.
  return new URL(LAVAPET_AUTH_STATE.multiLoja ? loja.slug : '.', location.href.split(/[?#]/)[0]).href;
}

function renderizarEnderecoLoja() {
  const link = document.getElementById('linkLoja');
  link.href = linkDaLoja();
  link.innerText = linkDaLoja();
  document.getElementById('avisoLojaFechada').classList.toggle('hidden', obterConfig().configurado);
  document.getElementById('areaSuperAdmin').classList.toggle('hidden',
    !LAVAPET_AUTH_STATE.multiLoja || LAVAPET_AUTH_STATE.user?.role !== 'super_admin');
}

function msgEndereco(texto) {
  document.getElementById('msgEnderecoLoja').innerText = texto;
}

async function copiarLinkLoja() {
  try {
    await navigator.clipboard.writeText(linkDaLoja());
    msgEndereco('Link copiado.');
  } catch (e) {
    msgEndereco('Não foi possível copiar. Selecione o link e copie manualmente.');
  }
}

async function mudarEnderecoLoja(e) {
  e.preventDefault();
  const campo = document.getElementById('novoSlugLoja');
  if (!confirm('O link e os QR codes com o endereço atual vão parar de funcionar. Mudar mesmo assim?')) return;
  try {
    await apiFetch(`/petshops/${encodeURIComponent(LAVAPET_AUTH_STATE.selectedPetshopId)}`, {
      method: 'PUT',
      body: JSON.stringify({ slug: campo.value }),
    });
    campo.value = '';
    await carregarPetshopsDisponiveis();
    renderizarEnderecoLoja();
    msgEndereco('Endereço alterado.');
  } catch (err) {
    msgEndereco(err.message);
  }
}

async function criarLoja(e) {
  e.preventDefault();
  try {
    const { petshop } = await apiFetch('/petshops', {
      method: 'POST',
      body: JSON.stringify({
        name: document.getElementById('novaLojaNome').value,
        slug: document.getElementById('novaLojaSlug').value,
      }),
    });
    document.getElementById('formNovaLoja').reset();
    LAVAPET_AUTH_STATE.petshops.push(petshop);
    await trocarPetshop(petshop.id);
    await abrirConfiguracoes();
    msgEndereco(`Loja ${petshop.name} criada. Preencha e salve a configuração dela e cadastre o administrador.`);
  } catch (err) {
    msgEndereco(err.message);
  }
}

async function carregarUsuariosDoPetshop() {
  const lista = document.getElementById('listaUsuariosPainel');
  if (!lista || !LAVAPET_AUTH_STATE.token || !LAVAPET_AUTH_STATE.selectedPetshopId) return;
  lista.innerHTML = '<p class="text-xs text-slate-500">Carregando usuários...</p>';
  try {
    const data = await apiFetch(`/users?petshop_id=${encodeURIComponent(LAVAPET_AUTH_STATE.selectedPetshopId)}`);
    lista.innerHTML = (data.users || []).map((user) => `
      <div class="flex items-center justify-between gap-3 p-3 rounded-xl bg-white/50 border border-white/10">
        <div class="min-w-0">
          <p class="text-xs font-bold text-slate-800 truncate">${escaparHtml(user.name)}</p>
          <p class="text-[11px] text-slate-500 truncate">${escaparHtml(user.email)}</p>
        </div>
        <span class="shrink-0 text-[10px] font-bold uppercase tracking-wide text-[#84364c]">${escaparHtml(user.role)}</span>
      </div>
    `).join('') || '<p class="text-xs text-slate-500">Nenhum usuário cadastrado.</p>';
  } catch (err) {
    lista.innerHTML = `<p class="text-xs text-red-500">${escaparHtml(err.message)}</p>`;
  }
}

async function criarUsuarioNoPainel(e) {
  e.preventDefault();
  const msg = document.getElementById('msgUsuarios');
  try {
    await apiFetch('/users', {
      method: 'POST',
      body: JSON.stringify({
        name: document.getElementById('novoUsuarioNome').value.trim(),
        email: document.getElementById('novoUsuarioEmail').value.trim(),
        password: document.getElementById('novoUsuarioSenha').value,
        role: document.getElementById('novoUsuarioRole').value,
        petshop_id: LAVAPET_AUTH_STATE.selectedPetshopId,
      }),
    });
    msg.innerText = 'Usuário cadastrado com sucesso.';
    msg.className = 'text-xs font-semibold text-emerald-600';
    document.getElementById('formNovoUsuario').reset();
    await carregarUsuariosDoPetshop();
  } catch (err) {
    msg.innerText = err.message;
    msg.className = 'text-xs font-semibold text-red-500';
  }
}

function renderizarServicosConfig() {
  const cfg = obterConfig();
  const container = document.getElementById('listaServicosConfig');
  container.innerHTML = '';
  cfg.servicos.forEach((s, i) => {
    const linha = document.createElement('div');
    linha.className = 'flex items-center gap-2';
    linha.innerHTML = `
      <input type="text" value="${escaparHtml(s.nome)}" data-idx="${i}" data-campo="nome" class="srv-input flex-1 glass-input p-2.5 rounded-xl text-xs" placeholder="Nome">
      <input type="text" value="${escaparHtml(s.descricao)}" data-idx="${i}" data-campo="descricao" class="srv-input flex-1 glass-input p-2.5 rounded-xl text-xs" placeholder="Descrição">
      <input type="number" value="${Number(s.preco)}" data-idx="${i}" data-campo="preco" class="srv-input w-20 glass-input p-2.5 rounded-xl text-xs" placeholder="R$">
      <input type="number" value="${Number(s.duracao) || 60}" data-idx="${i}" data-campo="duracao" class="srv-input w-20 glass-input p-2.5 rounded-xl text-xs" placeholder="min">
      <button type="button" onclick="removerServicoConfig(${i})" class="px-2 py-2.5 rounded-xl bg-red-50 text-red-500 text-xs font-bold card-touch">Remover</button>`;
    container.appendChild(linha);
  });
}

function removerServicoConfig(indice) {
  const cfg = obterConfig();
  cfg.servicos.splice(indice, 1);
  salvarConfig(cfg);
  renderizarServicosConfig();
}

function adicionarServicoConfig() {
  const cfg = obterConfig();
  cfg.servicos.push({ nome: 'Novo Serviço', descricao: '', preco: 50, duracao: 60 });
  salvarConfig(cfg);
  renderizarServicosConfig();
}

function renderizarBloqueiosConfig() {
  const bloqueios = obterBloqueios();
  const container = document.getElementById('listaBloqueiosConfig');
  container.innerHTML = (bloqueios.datas || []).length === 0
    ? '<p class="text-xs text-slate-400">Nenhuma data bloqueada.</p>'
    : '';
  (bloqueios.datas || []).forEach(d => {
    const chip = document.createElement('span');
    chip.className = 'inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-rose-50 text-rose-700 text-xs font-bold border border-rose-100';
    chip.innerHTML = `${escaparHtml(formatarDataBr(d))} <button type="button" onclick="desbloquearData(${escaparHtml(JSON.stringify(d))})" class="font-black">x</button>`;
    container.appendChild(chip);
  });
}

async function bloquearDataConfig() {
  const input = document.getElementById('confBloquearData');
  if (!input.value) return;
  if (await gravarBloqueio(input.value, true)) input.value = '';
}

function desbloquearData(dataISO) {
  return gravarBloqueio(dataISO, false);
}

// Grava na hora no servidor, para o portal do cliente respeitar a folga.
async function gravarBloqueio(data, bloqueado) {
  try {
    const resposta = await apiFetch('/bloqueios', {
      method: 'POST',
      body: JSON.stringify({ petshop_id: LAVAPET_AUTH_STATE.selectedPetshopId, data, bloqueado }),
    });
    const cfg = obterConfig();
    cfg.bloqueios = resposta.bloqueios;
    salvarConfig(cfg);
    renderizarBloqueiosConfig();
    return true;
  } catch (err) {
    alert(`A data não foi ${bloqueado ? 'bloqueada' : 'liberada'}: ${err.message}`);
    return false;
  }
}

// Versões antigas guardavam as folgas só neste navegador: envia uma vez ao servidor.
async function migrarBloqueiosLocais() {
  if (!podeAdministrar()) return;
  try {
    const antigos = JSON.parse(localStorage.getItem(LAVAPET_BLOQUEIOS_KEY) || 'null');
    for (const data of antigos?.datas || []) {
      if (!(await gravarBloqueio(data, true))) return;
    }
    localStorage.removeItem(LAVAPET_BLOQUEIOS_KEY);
  } catch (e) {
    console.warn('Folgas antigas não migradas:', e);
  }
}

// Salvar todas as configurações do formulário
async function salvarConfiguracoesEmpresa(e) {
  if (e) e.preventDefault();
  const cfg = obterConfig();

  cfg.nome = document.getElementById('confNome').value.trim() || cfg.nome;
  cfg.slogan = document.getElementById('confSlogan').value.trim();
  cfg.whatsapp = document.getElementById('confWhatsapp').value.trim();
  cfg.corPrimaria = document.getElementById('confCor').value;
  cfg.diasFechados = [...document.querySelectorAll('.conf-dia-fechado:checked')].map(el => Number(el.value));
  cfg.capacidade = Number(document.getElementById('confCapacidade').value) || 1;
  cfg.horarios = document.getElementById('confHorarios').value
    .split(',')
    .map(h => h.trim())
    .filter(h => /^\d{1,2}:\d{2}$/.test(h));
  if (cfg.horarios.length === 0) cfg.horarios = CONFIG_PADRAO.horarios.slice();

  cfg.pix.chave = document.getElementById('confPixChave').value.trim();
  cfg.pix.nome = document.getElementById('confPixNome').value.trim();
  cfg.pix.sinal = Math.max(0, Math.min(100, Number(document.getElementById('confPixSinal').value) || 0));

  cfg.templates.confirmacao = document.getElementById('confTemplateConfirmacao').value.trim() || CONFIG_PADRAO.templates.confirmacao;
  cfg.templates.lembrete = document.getElementById('confTemplateLembrete').value.trim() || CONFIG_PADRAO.templates.lembrete;

  const linhas = document.querySelectorAll('#listaServicosConfig .srv-input');
  const servicos = [];
  linhas.forEach(inp => {
    const idx = Number(inp.dataset.idx);
    if (!servicos[idx]) servicos[idx] = { nome: '', descricao: '', preco: 0, duracao: 60 };
    const campo = inp.dataset.campo;
    servicos[idx][campo] = campo === 'preco' || campo === 'duracao' ? Number(inp.value) || 0 : inp.value.trim();
  });
  cfg.servicos = servicos.filter(s => s.nome);
  if (cfg.servicos.length === 0) cfg.servicos = JSON.parse(JSON.stringify(CONFIG_PADRAO.servicos));

  cfg.configurado = true;
  let gravada = cfg;
  try {
    const resposta = await apiFetch('/config', {
      method: 'POST',
      body: JSON.stringify({ petshop_id: LAVAPET_AUTH_STATE.selectedPetshopId, config: cfg }),
    });
    gravada = resposta.config;
  } catch (err) {
    alert(`A configuração não foi salva: ${err.message}`);
    return;
  }
  salvarConfig(gravada);

  aplicarIdentidadeVisual(gravada);
  fecharConfiguracoes();
  carregarAgendamentosReais();
}

// Exportar backup completo (dados + configuração)
function exportarBackup() {
  const dados = {
    exportadoEm: new Date().toISOString(),
    config: obterConfig(),
    agendamentos: agendamentosReais,
    bloqueios: obterBloqueios()
  };
  const blob = new Blob([JSON.stringify(dados, null, 2)], { type: 'application/json' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = `lavapet-backup-${new Date().toISOString().split('T')[0]}.json`;
  a.click();
  URL.revokeObjectURL(url);
}

// LGPD: apagar dados locais do navegador.
// Os dados oficiais ficam no backend (saas.db); para apagar tudo,
// exclua ou reinicie o banco no servidor após limpar o navegador.
function apagarDadosLGPD() {
  if (!confirm('Isso apagará os dados locais deste navegador (agenda em cache, configuração e sessão). Os dados oficiais no servidor NÃO são apagados aqui. Confirmar?')) return;
  [LAVAPET_CONFIG_KEY, LAVAPET_BLOQUEIOS_KEY, 'lavapet_real_appointments']
    .forEach(k => { localStorage.removeItem(k); sessionStorage.removeItem(k); });
  realizarLogout();
  location.reload();
}

// Aplicar identidade visual da empresa (white-label)
function aplicarIdentidadeVisual(cfg) {
  aplicarCorDaMarca(cfg.corPrimaria);
  // Aplicar nome/slogan em todos os elementos marcados
  document.querySelectorAll('[data-empresa-nome]').forEach(el => el.innerText = cfg.nome);
  document.querySelectorAll('[data-empresa-slogan]').forEach(el => el.innerText = cfg.slogan);
}

