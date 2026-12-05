const API = window.API || 'http://127.0.0.1:8000';

function getToken() {
  return sessionStorage.getItem('access_token');
}

const isDemo = () => {
  const token = getToken();
  return !token || token.startsWith('demo_');
};

const formatFcfa = value => `${(Number(value) || 0).toLocaleString('fr-FR', {
  maximumFractionDigits: 0
})} FCFA`;

async function apiFetch(endpoint) {
  if (isDemo()) {
    if (endpoint.startsWith('/products/')) {
      if (window.NexaTenant) return window.NexaTenant.getData('products', []);
      try { return JSON.parse(localStorage.getItem('demo_products')) || []; } catch (_) { return []; }
    }
    if (endpoint.startsWith('/invoices/')) {
      if (window.NexaTenant) return window.NexaTenant.getData('invoices', []);
      try { return JSON.parse(localStorage.getItem('demo_invoices')) || []; } catch (_) { return []; }
    }
    if (endpoint.startsWith('/warehouses/')) return [{ id: 1, name: 'Entrepôt Principal', code: 'WH-01' }];
    return [];
  }

  try {
    const res = await fetch(`${API}${endpoint}`, {
      headers: { 'Authorization': 'Bearer ' + getToken() }
    });
    if (res.status === 401) {
      console.warn('Session expirée ou non autorisée');
      return null;
    }
    if (!res.ok) throw new Error('API non disponible');
    const result = await res.json();
    return Array.isArray(result) ? result : [];
  } catch (err) {
    console.warn(`Erreur de connexion vers ${endpoint}`, err);
    return [];
  }
}

function afficherDate() {
  const el = document.getElementById('current-date');
  if (el) el.textContent = '📅 ' + new Date().toLocaleDateString('fr-FR', {
    day: '2-digit', month: 'long', year: 'numeric'
  });
}

function setKpi(id, valeur) {
  const el = document.getElementById(id);
  if (el) el.textContent = valeur;
}

// Les API peuvent renvoyer les enums sous la forme "InvoiceStatus.PAID" ou "PAID".
const normalizeEnum = value => String(value ?? '').trim().toLowerCase().split('.').pop();
const invoiceStatus = invoice => normalizeEnum(invoice.status);
const invoiceType = invoice => normalizeEnum(invoice.doc_type);
const isSalesInvoice = invoice => !invoice.doc_type || ['invoice', 'facture'].includes(invoiceType(invoice));
const isDraftInvoice = invoice => ['draft', 'brouillon'].includes(invoiceStatus(invoice));
const isPaidInvoice = invoice => ['paid', 'payee', 'payée'].includes(invoiceStatus(invoice));
const isPendingInvoice = invoice => ['pending', 'validated', 'partially_paid', 'partial', 'overdue', 'en_attente'].includes(invoiceStatus(invoice));

function ensureInvoiceStatusKpis() {
  const pending = document.getElementById('kpi-en-attente');
  const section = pending?.closest('.kpi-section');
  if (!section) return;

  const addCard = (id, label, color) => {
    if (document.getElementById(id)) return;
    const card = document.createElement('div');
    card.className = 'kpi-card clickable invoice-status-kpi';
    card.style.setProperty('--invoice-kpi-color', color);
    card.setAttribute('role', 'link');
    card.setAttribute('tabindex', '0');
    card.setAttribute('aria-label', `${label} — ouvrir les factures`);
    card.innerHTML = `<p>${label}</p><h2 id="${id}">0</h2><span class="kpi-action-link">Voir les factures →</span>`;
    card.addEventListener('click', () => { window.location.href = 'factures.html'; });
    card.addEventListener('keydown', event => {
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        window.location.href = 'factures.html';
      }
    });
    section.appendChild(card);
  };

  addCard('kpi-factures-payees', 'Factures payées', '#16a34a');
  addCard('kpi-factures-brouillons', 'Brouillons', '#64748b');
}

async function chargerProduits() {
  const data = await apiFetch('/products/');
  const products = data || [];
  setKpi('kpi-produits', products.length);
  setKpi('kpi-rupture', products.filter(p => Number(p.stock ?? p.stock_quantity ?? 0) <= 0).length);
}

async function chargerFactures() {
  ensureInvoiceStatusKpis();
  const allInvoices = (await apiFetch('/invoices/')) || [];
  const invoices = allInvoices.filter(isSalesInvoice);
  const drafts = invoices.filter(isDraftInvoice).length;
  const paidInvoices = invoices.filter(isPaidInvoice);
  const pending = invoices.filter(invoice => isDraftInvoice(invoice) || isPendingInvoice(invoice)).length;
  const revenue = paidInvoices.reduce((sum, invoice) => sum + (Number(invoice.total_ttc) || 0), 0);

  setKpi('kpi-ca', formatFcfa(revenue));
  setKpi('kpi-en-attente', pending.toLocaleString('fr-FR'));
  setKpi('kpi-factures-payees', paidInvoices.length.toLocaleString('fr-FR'));
  setKpi('kpi-factures-brouillons', drafts.toLocaleString('fr-FR'));
}

function chargerClients() {
  let list = [];
  if (window.NexaTenant) {
    list = window.NexaTenant.getData('clients', []);
  } else {
    try { list = JSON.parse(localStorage.getItem('demo_clients')) || []; } catch (_) { list = []; }
  }
  setKpi('kpi-clients-total', list.length);
}

function chargerIdentite() {
  // Affiche le vrai nom de l'utilisateur connecté (connexion classique OU Google)
  let user = null;
  try { user = JSON.parse(sessionStorage.getItem('current_user') || localStorage.getItem('current_user') || 'null'); } catch (_) {}
  const name = user?.full_name || user?.username || user?.email || 'Utilisateur';
  const company = user?.company_name || '';

setKpi('user-display-name', name);
  const avatar = document.getElementById('user-avatar');
  if (avatar) avatar.src = `https://ui-avatars.com/api/?name=${encodeURIComponent(name)}&background=1a73e8&color=fff`;

const title = document.getElementById('welcome-title');
  if (title) title.textContent = company ? `Bienvenue dans ${company} 👋` : `Bienvenue ${name.split(' ')[0]} 👋`;
  const sub = document.getElementById('welcome-sub');
  if (sub) sub.textContent = 'Voici l\u2019activit\u00e9 de votre entreprise aujourd\u2019hui.';
}

async function chargerClientsApi() {
  // Essaie le vrai backend, sinon retombe sur les données locales de démo
  const data = await apiFetch('/clients/');
  if (data && data.length) {
    setKpi('kpi-clients-total', data.length);
    return;
  }
  chargerClients(); // fallback localStorage / NexaTenant existant
}

async function chargerCollaborateurs() {
  let count = 0;
  if (window.NexaTenant) {
    const users = window.NexaTenant.getData('users', []);
    count = Array.isArray(users) ? users.length : 0;
  }
  setKpi('kpi-entrepots', count);
}

function toggleSidebar() {
  document.getElementById('sidebar')?.classList.toggle('collapsed');
}

let stockChartInstance = null;
async function dessinerchartStock() {
  const canvas = document.getElementById('chart-stock');
  if (!canvas || typeof Chart === 'undefined') return;

  const data = (await apiFetch('/products/')) || [];
  stockChartInstance?.destroy();
  const products = data.map(product => ({
    name: product.name || product.designation || 'Article',
    price: Number(product.price ?? product.price_ht ?? 0) || 0,
    stock: Number(product.stock ?? product.stock_quantity ?? 0) || 0
  }));
  const labels = products.length ? products.map(product => product.name) : ['Aucun produit'];
  const values = products.length ? products.map(product => product.price * product.stock) : [0];
  canvas.style.height = `${Math.max(280, labels.length * 32)}px`;

  stockChartInstance = new Chart(canvas, {
    type: 'bar',
    data: {
      labels,
      datasets: [{
        label: 'Valeur du stock (FCFA)',
        data: values,
        backgroundColor: products.map(product => product.stock > 0 ? '#1a73e8' : '#cbd5e1'),
        borderRadius: 6
      }]
    },
    options: {
      indexAxis: 'y',
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: { display: false },
        tooltip: {
          callbacks: {
            label: context => ` Valeur : ${formatFcfa(context.raw)}`,
            afterLabel: context => `Stock : ${products[context.dataIndex]?.stock ?? 0}`
          }
        }
      },
      scales: {
        x: {
          beginAtZero: true,
          ticks: { callback: value => Number(value).toLocaleString('fr-FR') }
        },
        y: { ticks: { autoSkip: false } }
      }
    }
  });
}

let facturesChartInstance = null;
async function dessinerchartFactures() {
  const canvas = document.getElementById('chart-factures');
  if (!canvas || typeof Chart === 'undefined') return;

  const allInvoices = (await apiFetch('/invoices/')) || [];
  const invoices = allInvoices.filter(isSalesInvoice);
  const drafts = invoices.filter(isDraftInvoice).length;
  const paid = invoices.filter(isPaidInvoice).length;
  const pending = invoices.filter(isPendingInvoice).length;
  const cancelled = invoices.filter(invoiceStatus).filter(status => ['cancelled', 'canceled', 'annulee', 'annulée'].includes(status)).length;
  const knownStatuses = ['paid', 'payee', 'payée', 'draft', 'brouillon', 'pending', 'validated', 'partially_paid', 'partial', 'overdue', 'en_attente', 'cancelled', 'canceled', 'annulee', 'annulée'];
  const other = invoices.filter(invoice => !knownStatuses.includes(invoiceStatus(invoice))).length;
  const groups = [
    { label: 'Payées', color: '#16a34a', count: paid },
    { label: 'Brouillons', color: '#64748b', count: drafts },
    { label: 'En attente', color: '#d97706', count: pending },
    { label: 'Annulées', color: '#dc2626', count: cancelled },
    { label: 'Autres statuts', color: '#2563eb', count: other }
  ].filter(group => group.count > 0);

  facturesChartInstance?.destroy();
  const hasInvoices = invoices.length > 0;
  const labels = hasInvoices ? groups.map(group => `${group.label} (${group.count})`) : ['Aucune facture'];
  const values = hasInvoices ? groups.map(group => group.count) : [1];
  const colors = hasInvoices ? groups.map(group => group.color) : ['#e2e8f0'];

  facturesChartInstance = new Chart(canvas, {
    type: 'doughnut',
    data: { labels, datasets: [{ data: values, backgroundColor: colors, borderWidth: 0 }] },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      cutout: '68%',
      plugins: {
        legend: { position: 'bottom', labels: { padding: 14, font: { size: 12 } } },
        tooltip: {
          enabled: hasInvoices,
          callbacks: { label: context => ` ${context.label}` }
        }
      }
    }
  });
}

async function init() {
  ensureInvoiceStatusKpis();
  afficherDate();
  chargerIdentite();
  await Promise.all([chargerProduits(), chargerFactures(), chargerClientsApi()]);
  await chargerCollaborateurs();
  await Promise.all([dessinerchartStock(), dessinerchartFactures()]);
}

document.getElementById('toggle-sidebar')?.addEventListener('click', toggleSidebar);
document.addEventListener('langchange', () => {
  dessinerchartStock();
  dessinerchartFactures();
});

init();
