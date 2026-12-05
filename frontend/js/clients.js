document.addEventListener("DOMContentLoaded", () => {
    const token = sessionStorage.getItem("access_token") || localStorage.getItem("access_token");
    if (!token) { window.location.href = "index.html"; return; }

const API = window.API || 'http://127.0.0.1:8000';
    const tableBody = document.getElementById("clients-table-body");
    const modal = document.getElementById("client-modal");
    const openModalBtn = document.getElementById("open-client-modal");
    const closeModalBtn = document.getElementById("close-modal");
    const clientForm = document.getElementById("client-form");

const kpiTotal = document.getElementById("kpi-total-clients");
    const kpiB2b = document.getElementById("kpi-b2b-count");
    const kpiB2c = document.getElementById("kpi-b2c-count");
    const kpiPortal = document.getElementById("kpi-portal-count");

let useBackend = true; // bascule automatique si le backend ne répond pas

function authHeaders() { return { 'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json' }; }

function escapeHtml(text) {
        if (!text) return "";
        return String(text).replace(/&/g, "&amp;").replace(/</g, "&lt;")
            .replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#039;");
    }

// --- Fallback local (si backend indisponible) ---
    function getLocalClients() {
        const tenantId = window.NexaTenant ? window.NexaTenant.getTenantId() : 'default';
        try { return JSON.parse(localStorage.getItem(`nexa_${tenantId}_clients`)) || []; } catch (_) { return []; }
    }
    function saveLocalClients(list) {
        const tenantId = window.NexaTenant ? window.NexaTenant.getTenantId() : 'default';
        localStorage.setItem(`nexa_${tenantId}_clients`, JSON.stringify(list));
    }

// --- Lecture : backend puis fallback ---
    async function fetchClients() {
        let clients = [];
        if (useBackend) {
            try {
                const res = await fetch(`${API}/clients/`, { headers: authHeaders() });
                if (res.ok) {
                    clients = await res.json();
                } else if (res.status === 401) {
                    window.location.href = "index.html";
                    return;
                } else {
                    useBackend = false;
                }
            } catch (_) { useBackend = false; }
        }
        if (!useBackend) clients = getLocalClients();
        renderTable(clients);
        updateKPIs(clients);
    }

function updateKPIs(list) {
        if (!list) return;
        if (kpiTotal) kpiTotal.textContent = list.length;
        if (kpiB2b) kpiB2b.textContent = list.filter(c => c.type === "B2B").length;
        if (kpiB2c) kpiB2c.textContent = list.filter(c => c.type === "B2C").length;
        if (kpiPortal) kpiPortal.textContent = list.filter(c => c.portal_active).length;
    }

function renderTable(clients) {
        const currentUser = window.NexaTenant ? window.NexaTenant.getCurrentUser() : {};
        const companyName = currentUser.company_name || currentUser.tenant_id || "votre entreprise";

if (!clients || clients.length === 0) {
            tableBody.innerHTML = `<tr><td colspan="7" style="text-align:center; padding: 28px; color: #64748b;">
                <i class="fa-solid fa-users" style="font-size:24px; color:#cbd5e1; margin-bottom:8px; display:block;"></i>
                Aucun client enregistré pour <strong>${escapeHtml(companyName)}</strong>.<br>
                <span style="font-size:12px;">Cliquez sur <strong>+ Nouveau Client</strong> ci-dessus pour ajouter votre premier partenaire.</span>
            </td></tr>`;
            return;
        }

tableBody.innerHTML = clients.map(c => {
            const badgeType = c.type === "B2B" ? "badge-b2b" : "badge-b2c";
            const portalStatus = c.portal_active
                ? `<span style="color:#16a34a; font-weight:600; font-size:12px;"><i class="fa-solid fa-circle-check"></i> Actif</span>`
                : `<span style="color:#94a3b8; font-size:12px;"><i class="fa-solid fa-circle-xmark"></i> Inactif</span>`;
            return `
            <tr>
                <td><strong>${escapeHtml(c.code)}</strong></td>
                <td>
                    <div style="font-weight:600; color:#111827;">${escapeHtml(c.name)}</div>
                    <small style="color:#64748b;">${c.tax_id && c.tax_id !== '-' ? 'MF: ' + escapeHtml(c.tax_id) : 'Client Particulier'}</small>
                </td>
                <td><span class="client-badge ${badgeType}">${escapeHtml(c.type)}</span></td>
                <td>
                    <div><a href="mailto:${escapeHtml(c.email)}" style="color:#1a73e8; text-decoration:none; font-size:13px;">${escapeHtml(c.email)}</a></div>
                    <small style="color:#64748b;">${escapeHtml(c.phone || '-')}</small>
                </td>
                <td>
                    <div style="font-weight:500; font-size:13px;">${escapeHtml(c.city || '—')}</div>
                    <small style="color:#64748b;">${escapeHtml(c.address || '')}</small>
                </td>
                <td>${portalStatus}</td>
                <td style="text-align: center;">
                    <button class="btn-action-small create-inv-btn" data-name="${encodeURIComponent(c.name)}" title="Émettre une facture pour ce client">
                        <i class="fa-solid fa-file-invoice" style="color:#1a73e8;"></i> Facturer
                    </button>
                    <button class="btn-action-small delete-client-btn" data-id="${c.id}" style="color:#dc2626; border-color:#fecaca; margin-left:4px;" title="Supprimer ce client">
                        <i class="fa-solid fa-trash"></i>
                    </button>
                </td>
            </tr>`;
        }).join("");

document.querySelectorAll(".create-inv-btn").forEach(btn => {
            btn.addEventListener("click", () => {
                localStorage.setItem("prefill_invoice_customer", decodeURIComponent(btn.dataset.name));
                window.location.href = "factures.html";
            });
        });
        document.querySelectorAll(".delete-client-btn").forEach(btn => {
            btn.addEventListener("click", () => handleDeleteClient(btn.dataset.id));
        });
    }

// --- Création ---
    clientForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const newClient = {
            code: "CLI-" + String(Date.now()).slice(-6), // code unique généré
            name: document.getElementById("client-name").value.trim(),
            type: document.getElementById("client-type").value,
            tax_id: document.getElementById("client-tax-id").value.trim() || null,
            email: document.getElementById("client-email").value.trim() || null,
            phone: document.getElementById("client-phone").value.trim() || null,
            city: document.getElementById("client-city").value.trim() || null,
            address: document.getElementById("client-address").value.trim() || null,
            portal_active: document.getElementById("client-portal-access")?.checked || false
        };

if (useBackend) {
            try {
                const res = await fetch(`${API}/clients/`, {
                    method: "POST", headers: authHeaders(), body: JSON.stringify(newClient)
                });
                if (res.status === 401) { window.location.href = "index.html"; return; }
                if (!res.ok) {
                    const err = await res.json().catch(() => ({}));
                    alert(`❌ ${err.detail || "Erreur lors de l'enregistrement."}`);
                    return;
                }
            } catch (_) {
                useBackend = false; // backend injoignable → mode local
            }
        }
        if (!useBackend) {
            const list = getLocalClients();
            newClient.id = list.length ? Math.max(...list.map(c => c.id)) + 1 : 1;
            list.unshift(newClient);
            saveLocalClients(list);
        }

modal.style.display = "none";
        clientForm.reset();
        fetchClients();
        alert(`✅ Client « ${newClient.name} » enregistré avec succès !`);
    });

async function handleDeleteClient(clientId) {
        if (!confirm("Voulez-vous vraiment supprimer ce client ?")) return;
        if (useBackend) {
            try {
                const res = await fetch(`${API}/clients/${clientId}`, {
                    method: "DELETE", headers: authHeaders()
                });
                if (res.status === 401) { window.location.href = "index.html"; return; }
                if (res.status === 403) { alert("⛔ Seuls les administrateurs peuvent supprimer un client."); return; }
                if (!res.ok && res.status !== 204) { alert("❌ Suppression impossible."); return; }
            } catch (_) { useBackend = false; }
        }
        if (!useBackend) {
            saveLocalClients(getLocalClients().filter(c => String(c.id) !== String(clientId)));
        }
        fetchClients();
    }

// --- Modale ---
    if (openModalBtn) openModalBtn.addEventListener("click", () => { clientForm.reset(); modal.style.display = "block"; });
    if (closeModalBtn) closeModalBtn.addEventListener("click", () => { modal.style.display = "none"; });
    window.addEventListener("click", (e) => { if (e.target === modal) modal.style.display = "none"; });

fetchClients();
});
