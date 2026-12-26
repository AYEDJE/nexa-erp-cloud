const API = window.API || "http://127.0.0.1:8000";

document.addEventListener("DOMContentLoaded", () => {
    const token = sessionStorage.getItem("access_token");
    if (!token) {
        window.location.href = "index.html";
        return;
    }
    const headers = { Authorization: `Bearer ${token}` };
    function escapeHtml(value) {
        return String(value ?? "").replace(/[&<>"']/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[char]));
    }
    function showTab(name) {
        ["session", "journal", "backup"].forEach((tab) => {
            document.getElementById(`panel-${tab}`).hidden = tab !== name;
            document.querySelector(`[data-tab="${tab}"]`).classList.toggle("active", tab === name);
        });
    }
    document.querySelectorAll(".tab").forEach((button) => button.addEventListener("click", () => showTab(button.dataset.tab)));
    if (window.NexaTenant) {
        const user = window.NexaTenant.getCurrentUser();
        document.getElementById("company-context").textContent = `Entreprise connectée : ${user.company_name || user.tenant_id || "votre espace"}. Une seule session est autorisée par compte.`;
    }

    async function load() {
        const [sessionRes, alertRes, journalRes] = await Promise.all([
            fetch(`${API}/auth/session`, { headers }),
            fetch(`${API}/admin/security/alerts`, { headers }),
            fetch(`${API}/audit/logs`, { headers }),
        ]);
        if (sessionRes.status === 401) {
            window.location.href = "index.html";
            return;
        }
        const session = sessionRes.ok ? await sessionRes.json() : {};
        document.getElementById("kpi-sessions").textContent = session.open_sessions ?? 0;
        document.getElementById("kpi-idle").textContent = `${session.idle_minutes || 30} min`;
        document.getElementById("session-text").textContent = session.active
            ? `Cette connexion est la seule session active. Elle se ferme après ${session.idle_minutes || 30} minutes sans activité, ou dès qu'une nouvelle connexion utilise le même compte.`
            : "Aucune session active.";
        const alerts = alertRes.ok ? await alertRes.json() : [];
        document.getElementById("kpi-alerts").textContent = alerts.length;
        document.getElementById("alerts-body").innerHTML = alerts.map((row) => `
            <tr>
                <td>${escapeHtml(row.alert_type)}</td>
                <td>${escapeHtml(row.severity)}</td>
                <td>${escapeHtml(row.ip_address || "—")}</td>
                <td>${escapeHtml(row.details || "")}</td>
                <td>${row.created_at ? new Date(row.created_at).toLocaleString("fr-FR") : "—"}</td>
            </tr>`).join("") || `<tr><td colspan="5">Aucune alerte.</td></tr>`;
        const journal = journalRes.ok ? await journalRes.json() : [];
        document.getElementById("journal-body").innerHTML = journal.map((row) => `
            <tr>
                <td>${escapeHtml(row.date || "")}</td>
                <td>${escapeHtml(row.time || "")}</td>
                <td>${escapeHtml(row.email || "—")}</td>
                <td>${escapeHtml(row.action)}</td>
                <td>${escapeHtml(row.resource)}</td>
            </tr>`).join("") || `<tr><td colspan="5">${journalRes.ok ? "Aucune opération journalisée." : "Le journal est réservé à l'administrateur."}</td></tr>`;
    }

    const TABLE_LABELS = {
        clients: "clients", products: "produits", warehouses: "entrepôts", stock_movements: "mouvements de stock",
        suppliers: "fournisseurs", purchase_orders: "commandes d'achat", purchase_order_lines: "lignes de commande",
        invoices: "factures", invoice_items: "lignes de facture", cash_accounts: "comptes de trésorerie",
        cash_movements: "mouvements de trésorerie", company_profiles: "fiche entreprise", roles: "rôles", permissions: "droits",
        security_policies: "réglages de sécurité", rooms: "salles", room_messages: "messages", room_files: "fichiers des salles",
    };
    const exportButton = document.getElementById("export-backup");
    const restoreInput = document.getElementById("restore-file");

    function say(message) {
        document.getElementById("backup-message").textContent = message;
    }

    function errorText(data, fallback) {
        return typeof data.detail === "string" ? data.detail : (data.detail?.message || fallback);
    }

    // Le texte reçu est enregistré tel quel : le relire puis le réécrire modifierait les nombres.
    async function downloadBackup(prefix) {
        const res = await fetch(`${API}/admin/backups/export`, { method: "POST", headers });
        const text = await res.text();
        let data = {};
        try { data = JSON.parse(text); } catch (_) { /* réponse non JSON : message par défaut */ }
        if (!res.ok || !data.metadata) throw new Error(errorText(data, "Export refusé."));
        const link = document.createElement("a");
        link.href = URL.createObjectURL(new Blob([text], { type: "application/json" }));
        link.download = `${prefix}-${data.metadata.tenant_id}-${data.metadata.created_at.slice(0, 19).replace(/:/g, "-")}.json`;
        link.click();
        setTimeout(() => URL.revokeObjectURL(link.href), 10000);
        return data.metadata;
    }

    async function sendRestore(text, confirmToken) {
        const res = await fetch(`${API}/admin/backups/restore`, {
            method: "POST",
            headers: { ...headers, "Content-Type": "application/json" },
            body: `{"snapshot":${text},"confirm":${JSON.stringify(confirmToken)}}`,
        });
        return { status: res.status, ok: res.ok, data: await res.json().catch(() => ({})) };
    }

    function describeChanges(changes) {
        return Object.entries(changes)
            .filter(([, count]) => count.changed || count.removed)
            .map(([table, count]) => `• ${TABLE_LABELS[table] || table} : ${count.removed} supprimé(s), ${count.changed} modifié(s)`)
            .join("\n");
    }

    function describeResult(data) {
        if (data.status === "partial") {
            return "Restauration partielle : cet ancien fichier ne permet de rétablir que les produits et les entrepôts. Les factures, le stock et les comptes n'ont pas été rétablis.";
        }
        const parts = [`Restauration terminée et vérifiée : ${data.restored_elements.invoices} facture(s), ${data.restored_elements.clients} client(s), ${data.restored_elements.products} produit(s).`];
        if (data.accounts_to_reset.length) {
            parts.push(`Comptes recréés, qui doivent passer par « Mot de passe oublié » : ${data.accounts_to_reset.join(", ")}.`);
        }
        if (data.files_missing.length) parts.push(`Fichiers introuvables : ${data.files_missing.join(", ")}.`);
        return parts.join(" ");
    }

    exportButton.addEventListener("click", async () => {
        exportButton.disabled = true;
        try {
            const metadata = await downloadBackup("sauvegarde");
            const omitted = metadata.files_omitted.length
                ? ` Attention, fichiers non inclus : ${metadata.files_omitted.join(", ")}.` : "";
            say(`Sauvegarde créée. Empreinte ${metadata.checksum.slice(0, 12)}…${omitted}`);
            load();
        } catch (error) {
            say(error.message);
        } finally {
            exportButton.disabled = false;
        }
    });

    restoreInput.addEventListener("change", async () => {
        const file = restoreInput.files[0];
        if (!file) return;
        restoreInput.disabled = true;
        try {
            const text = await file.text();
            try { JSON.parse(text); } catch (_) { throw new Error("Ce fichier n'est pas une sauvegarde lisible."); }
            say("Vérification de la sauvegarde…");
            let result = await sendRestore(text, null);
            while (result.status === 409 && result.data.detail?.confirm) {
                await downloadBackup("avant-restauration");
                const accepted = window.confirm(
                    `Des données présentes vont être remplacées :\n\n${describeChanges(result.data.detail.changes)}\n\n`
                    + "Une sauvegarde de l'état actuel vient d'être téléchargée. Continuer ?"
                );
                if (!accepted) {
                    say("Restauration annulée. Rien n'a été modifié.");
                    return;
                }
                result = await sendRestore(text, result.data.detail.confirm);
            }
            if (!result.ok) throw new Error(errorText(result.data, "Restauration refusée."));
            say(describeResult(result.data));
            load();
        } catch (error) {
            say(error.message);
        } finally {
            restoreInput.disabled = false;
            restoreInput.value = "";
        }
    });

    load();
});
