// ===================================================
// LAVA PET - CAMADA DE CONFIGURAÇÃO
// Gerencia identidade da empresa, serviços, horários, Pix,
// templates de WhatsApp e bloqueios. Editável pelo gestor.
// ===================================================

// Endereço da loja no portal: /patinhas ou ?loja=patinhas. Vazio nas demais páginas.
const LAVAPET_LOJA = (() => {
  const paginas = ['agendar', 'admin', 'gestor', 'sobre', 'privacidade'];
  const slug = new URLSearchParams(location.search).get('loja') || location.pathname.split('/').pop();
  const limpo = String(slug).toLowerCase();
  return /^[a-z0-9-]+$/.test(limpo) && !paginas.includes(limpo) ? limpo : '';
})();

// Todas as lojas dividem o mesmo domínio, e portanto o mesmo localStorage: cada uma usa suas chaves.
function chaveDaLoja(chave) {
  return LAVAPET_LOJA ? `${chave}:${LAVAPET_LOJA}` : chave;
}

function urlPublica(caminho, parametros = {}) {
  const query = new URLSearchParams(parametros);
  if (LAVAPET_LOJA) query.set('loja', LAVAPET_LOJA);
  return `${obterSaasBase()}/public/${caminho}?${query}`;
}

const LAVAPET_CONFIG_KEY = chaveDaLoja('lavapet_empresa_config');
const LAVAPET_BLOQUEIOS_KEY = 'lavapet_bloqueios'; // legado: hoje os bloqueios vêm do servidor

// Todo texto digitado por alguém passa por aqui antes de entrar em innerHTML.
function escaparHtml(valor) {
  return String(valor ?? '').replace(/[&<>"']/g, c => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
  ));
}

// A URL da planilha legada (modo antigo) e a URL do backend SaaS
// são fornecidas pelo api-config.js da instalação.
function obterApiUrl() {
  return String(window.LAVAPET_API_URL || '').trim();
}

function obterApiToken() {
  return String(window.LAVAPET_API_TOKEN || '').trim();
}

// Base do backend próprio (Flask server.py). Quando o front é servido
// pelo próprio Flask, o default '' usa mesma origem.
// Para Vercel + backend separado, defina window.LAVAPET_SAAS_URL.
function obterSaasBase() {
  const base = String(window.LAVAPET_SAAS_URL || '').trim().replace(/\/$/, '');
  if (base) return `${base}/api`;
  // Mesma origem: funciona quando server.py serve o front.
  if (window.location.protocol.startsWith('http')) return `${window.location.origin}/api`;
  return 'http://127.0.0.1:5000/api';
}

const CONFIG_PADRAO = {
  configurado: false,
  nome: 'Lava Pet',
  slogan: 'Estética e Conforto Animal',
  whatsapp: '',
  corPrimaria: '#84364c',
  horarios: ['08:00', '09:00', '10:00', '11:00', '13:00', '14:00', '15:00', '16:00', '17:00'],
  diasFechados: [0],
  capacidade: 1,
  bloqueios: { datas: [] },
  pix: { chave: '', nome: '', sinal: 30 },
  servicos: [
    { nome: 'Banho', descricao: 'Banho hidratante com shampoo neutro', preco: 50, duracao: 60 },
    { nome: 'Tosa', descricao: 'Tosa higiênica ou geral', preco: 60, duracao: 60 },
    { nome: 'Banho e Tosa', descricao: 'Combo completo com perfume', preco: 90, duracao: 90 }
  ],
  templates: {
    confirmacao: 'Olá {tutor}! Agendamento confirmado: {pet} - {servico} em {data} às {hora}. Código {codigo}. {empresa}',
    lembrete: 'Olá {tutor}! Lembrete: {pet} tem {servico} amanhã às {hora}. {empresa}'
  }
};

function obterConfig() {
  try {
    const salva = JSON.parse(localStorage.getItem(LAVAPET_CONFIG_KEY) || 'null');
    if (!salva) return JSON.parse(JSON.stringify(CONFIG_PADRAO));
    // merge seguro com defaults para permitir novos campos
    const cfg = Object.assign({}, CONFIG_PADRAO, salva);
    cfg.pix = Object.assign({}, CONFIG_PADRAO.pix, salva.pix || {});
    cfg.templates = Object.assign({}, CONFIG_PADRAO.templates, salva.templates || {});
    if (!Array.isArray(cfg.servicos)) cfg.servicos = JSON.parse(JSON.stringify(CONFIG_PADRAO.servicos));
    if (!Array.isArray(cfg.horarios)) cfg.horarios = CONFIG_PADRAO.horarios.slice();
    if (!Array.isArray(cfg.diasFechados)) cfg.diasFechados = CONFIG_PADRAO.diasFechados.slice();
    return cfg;
  } catch (e) {
    return JSON.parse(JSON.stringify(CONFIG_PADRAO));
  }
}

function salvarConfig(cfg) {
  localStorage.setItem(LAVAPET_CONFIG_KEY, JSON.stringify(cfg));
}

function obterBloqueios() {
  const datas = (obterConfig().bloqueios || {}).datas;
  return { datas: Array.isArray(datas) ? datas : [] };
}

// Verifica se uma data está disponível (não fechada/bloqueada)
function dataDisponivel(dataISO, config) {
  const cfg = config || obterConfig();
  const diaSemana = new Date(dataISO + 'T12:00:00').getDay();
  if (cfg.diasFechados.includes(diaSemana)) return false;
  const bloqueios = obterBloqueios();
  if ((bloqueios.datas || []).includes(dataISO)) return false;
  return true;
}

// Cor da marca em todas as telas; o tom escuro (hover, gradiente) sai da mesma cor.
function luminancia(rgb) {
  const [r, g, b] = rgb.map(v => (v /= 255) <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contraste(a, b) {
  const [x, y] = [luminancia(a), luminancia(b)].sort((m, n) => n - m);
  return (x + 0.05) / (y + 0.05);
}

// Aproxima a cor do preto ou do branco até dar leitura (4,5:1) sobre o fundo.
function corLegivel(rgb, fundo, destino) {
  let cor = rgb;
  for (let i = 0; i < 20 && contraste(cor, fundo) < 4.5; i++) {
    cor = cor.map(v => Math.round(v + (destino - v) * 0.12));
  }
  return cor;
}

function aplicarCorDaMarca(cor) {
  if (!/^#[0-9a-fA-F]{6}$/.test(cor || '')) return;
  const rgb = [1, 3, 5].map(i => parseInt(cor.slice(i, i + 2), 16));
  const hex = valores => '#' + valores.map(v => v.toString(16).padStart(2, '0')).join('');
  const branco = [255, 255, 255];
  const tinta = [47, 40, 51];
  const letra = contraste(rgb, branco) >= contraste(rgb, tinta) ? branco : tinta;
  const fundo = corLegivel(rgb, letra, letra === branco ? 0 : 255);
  const raiz = document.documentElement.style;
  raiz.setProperty('--lavapet-wine', hex(fundo));
  // O degradê se afasta da cor da letra, para o contraste nunca cair.
  raiz.setProperty('--lavapet-wine-dark', hex(fundo.map(v => Math.round(letra === branco ? v * 0.8 : v + (255 - v) * 0.2))));
  raiz.setProperty('--sobre-marca', hex(letra));
  raiz.setProperty('--marca-texto-claro', hex(corLegivel(rgb, [232, 229, 234], 0)));
  raiz.setProperty('--marca-texto-escuro', hex(corLegivel(rgb, [43, 39, 46], 255)));
}

// Formata data ISO para texto brasileiro curto
function formatarDataBr(dataISO) {
  if (!dataISO) return '';
  const p = dataISO.split('-');
  if (p.length !== 3) return dataISO;
  return `${p[2]}/${p[1]}/${p[0]}`;
}

// Preenche placeholders {tutor} {pet} {servico} {data} {hora} {codigo} {empresa} {valor}
function preencherTemplate(template, dados) {
  return (template || '')
    .replace('{tutor}', dados.tutor || '')
    .replace('{pet}', dados.pet || '')
    .replace('{servico}', dados.servico || '')
    .replace('{data}', dados.data || '')
    .replace('{hora}', dados.hora || '')
    .replace('{codigo}', dados.codigo || '')
    .replace('{empresa}', dados.empresa || '')
    .replace('{valor}', dados.valor !== undefined ? `R$ ${dados.valor}` : '');
}

// Abre WhatsApp com mensagem renderizada
function abrirWhatsApp(numero, mensagem) {
  const fone = String(numero || '').replace(/\D/g, '');
  const url = fone
    ? `https://api.whatsapp.com/send?phone=55${fone}&text=${encodeURIComponent(mensagem)}`
    : `https://api.whatsapp.com/send?text=${encodeURIComponent(mensagem)}`;
  window.open(url, '_blank');
}

// Mascara telefone: (11) 90000-0000
function mascaraTelefone(valor) {
  const d = String(valor || '').replace(/\D/g, '').slice(0, 11);
  if (d.length <= 2) return d;
  if (d.length <= 6) return `(${d.slice(0, 2)}) ${d.slice(2)}`;
  if (d.length <= 10) return `(${d.slice(0, 2)}) ${d.slice(2, 6)}-${d.slice(6)}`;
  return `(${d.slice(0, 2)}) ${d.slice(2, 7)}-${d.slice(7)}`;
}
