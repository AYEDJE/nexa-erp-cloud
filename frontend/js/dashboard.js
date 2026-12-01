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

const invoiceStatus = invoice => String(invoice.status || '').toLowerCase().split('.').pop();
const isSalesInvoice = invoice => !invoice.doc_type || ['invoice', 'facture'].includes(String(invoice.doc_type).toLowerCase().split('.').pop());
const isPendingInvoice = invoice => ['pending', 'draft', 'validated', 'partially_paid', 'overdue'].includes(invoiceStatus(invoice));

async function chargerProduits() {
  const data = await apiFetch('/products/');
  const products = data || [];
  setKpi('kpi-produits', products.length);
  setKpi('kpi-rupture', products.filter(p => Number(p.stock ?? p.stock_quantity ?? 0) <= 0).length);
}

async function chargerFactures() {
  const allInvoices = (await apiFetch('/invoices/')) || [];
  const invoices = allInvoices.filter(isSalesInvoice);
  const pending = invoices.filter(isPendingInvoice).length;
  const revenue = invoices
    .filter(invoice => invoiceStatus(invoice) === 'paid')
    .reduce((sum, invoice) => sum + (Number(invoice.total_ttc) || 0), 0);

  setKpi('kpi-ca', formatFcfa(revenue));
  setKpi('kpi-en-attente', pending.toLocaleString('fr-FR'));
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
  const statuses = invoices.map(invoiceStatus);
  const groups = [
    { label: 'Payées', color: '#16a34a', count: statuses.filter(status => status === 'paid').length },
    { label: 'En attente', color: '#d97706', count: invoices.filter(isPendingInvoice).length },
    { label: 'Annulées', color: '#dc2626', count: statuses.filter(status => status === 'cancelled').length },
    { label: 'Autres statuts', color: '#64748b', count: statuses.filter(status => !['paid', 'pending', 'draft', 'validated', 'partially_paid', 'overdue', 'cancelled'].includes(status)).length }
  ].filter(group => group.count > 0);

  facturesChartInstance?.destroy();
  const hasInvoices = invoices.length > 0;
  const labels = hasInvoices ? groups.map(group => group.label) : ['Aucune facture'];
  const values = hasInvoices ? groups.map(group => group.count) : [1];
  const colors = hasInvoices ? groups.map(group => group.color) : ['#e2e8f0'];

  facturesChartInstance = new Chart(canvas, {
    type: 'doughnut',
    data: {
      labels,
      datasets: [{ data: values, backgroundColor: colors, borderWidth: 0 }]
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      cutout: '68%',
      plugins: {
        legend: { position: 'bottom', labels: { padding: 14, font: { size: 12 } } },
        tooltip: {
          enabled: hasInvoices,
          callbacks: { label: context => ` ${context.label} : ${context.raw}` }
        }
      }
    }
  });
}

async function init() {
  afficherDate();
  await Promise.all([chargerProduits(), chargerFactures()]);
  chargerClients();
  await chargerCollaborateurs();
  await Promise.all([dessinerchartStock(), dessinerchartFactures()]);
}

document.getElementById('toggle-sidebar')?.addEventListener('click', toggleSidebar);
document.addEventListener('langchange', () => {
  dessinerchartStock();
  dessinerchartFactures();
});

init();
