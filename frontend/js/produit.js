const API = window.API || 'http://127.0.0.1:8000';

 document.addEventListener("DOMContentLoaded", () => {
    const token = sessionStorage.getItem("access_token");
    if (!token) {
        window.location.href = "index.html";
        return;
    }

    const tableBody = document.getElementById("products-table-body");
    const modal = document.getElementById("product-modal");
    const openModalBtn = document.getElementById("open-add-modal");
    const closeModalBtn = document.getElementById("close-modal");
    const productForm = document.getElementById("product-form");
    const modalTitle = document.getElementById("modal-title");

    const formatFcfa = value => `${(Number(value) || 0).toLocaleString('fr-FR', { maximumFractionDigits: 0 })} FCFA`;
    const priceLabel = document.querySelector('label[for="price"]');
    if (priceLabel) priceLabel.textContent = 'Prix unitaire (FCFA) *';
    const priceInput = document.getElementById('price');
    if (priceInput) {
        priceInput.step = '1';
        priceInput.placeholder = 'Ex: 25000';
    }
    document.querySelectorAll('.table-container > div > span').forEach(el => {
        if (el.textContent.includes('Euros')) el.textContent = 'Prix TTC en FCFA';
    });

    function getDefaultProductsForDemo() {
        return [
            { id: 1, name: 'Ordinateur Portable Pro 15"', description: 'Intel i7, 16GB RAM, 512GB SSD', price: 557500, stock: 12 },
            { id: 2, name: 'Écran 27" 4K UHD', description: 'Dalle IPS, USB-C, 60Hz', price: 209900, stock: 8 },
            { id: 3, name: 'Clavier Mécanique Sans Fil', description: 'Switches tactiles silencieux', price: 58900, stock: 25 },
            { id: 4, name: 'Souris Ergonomique', description: 'Capteur optique 4000 DPI', price: 29500, stock: 3 },
            { id: 5, name: 'Imprimante Laser Multifonction', description: 'Wifi, Recto-verso automatique', price: 189900, stock: 0 }
        ];
    }

    function getTenantProducts() {
        const tenantId = window.NexaTenant ? window.NexaTenant.getTenantId() : 'default';
        const fallback = tenantId === 'entreprise_demo' ? getDefaultProductsForDemo() : [];
        if (window.NexaTenant) return window.NexaTenant.getData('products', fallback);
        const stored = localStorage.getItem(`nexa_${tenantId}_products`);
        return stored ? JSON.parse(stored) : fallback;
    }

    function saveTenantProducts(list) {
        if (window.NexaTenant) {
            window.NexaTenant.setData('products', list);
        } else {
            localStorage.setItem('nexa_default_products', JSON.stringify(list));
        }
    }

    async function fetchProducts() {
        try {
            const response = await fetch(`${API}/products/`, {
                headers: { 'Authorization': `Bearer ${token}` }
            });
            if (response.status === 401) {
                localStorage.removeItem('access_token');
                window.location.href = 'index.html';
                return;
            }
            if (response.ok) {
                const products = await response.json();
                saveTenantProducts(products);
                renderTable(products);
                return;
            }
        } catch (_) {
            // Le backend est indisponible : utiliser les données locales du tenant.
        }
        renderTable(getTenantProducts());
    }

    function renderTable(products) {
        const currentUser = window.NexaTenant ? window.NexaTenant.getCurrentUser() : {};
        const companyName = currentUser.company_name || currentUser.tenant_id || 'votre entreprise';
        if (!products || products.length === 0) {
            tableBody.innerHTML = `<tr><td colspan="6" style="text-align:center; padding: 28px; color: #64748b;">
                <i class="fa-solid fa-box-open" style="font-size:24px; color:#cbd5e1; margin-bottom:8px; display:block;"></i>
                Aucun produit au catalogue pour <strong>${escapeHtml(companyName)}</strong>.<br>
                <span style="font-size:12px;">Cliquez sur <strong>+ Nouveau Produit</strong> ci-dessus pour ajouter votre premier article.</span>
            </td></tr>`;
            return;
        }

        tableBody.innerHTML = products.map(product => {
            const stockQty = Number(product.stock ?? product.stock_quantity ?? 0);
            const stockBadgeClass = stockQty <= 0 ? 'badge-danger' : (stockQty <= 5 ? 'badge-warning' : 'badge-success');
            const stockLabel = stockQty <= 0 ? 'Rupture (0)' : `${stockQty} en stock`;
            return `
            <tr>
                <td><strong>#${escapeHtml(product.id)}</strong></td>
                <td><strong>${escapeHtml(product.name)}</strong></td>
                <td><small style="color:#6b7280;">${escapeHtml(product.description || '—')}</small></td>
                <td><span style="font-weight:600; color:#1a73e8;">${formatFcfa(product.price)}</span></td>
                <td><span class="stock-pill ${stockBadgeClass}">${stockLabel}</span></td>
                <td style="text-align:center;">
                    <button class="btn-icon delete-btn" data-id="${escapeHtml(product.id)}" title="Supprimer ce produit" style="color: #dc2626; cursor: pointer;">
                        <i class="fa-solid fa-trash"></i>
                    </button>
                </td>
            </tr>`;
        }).join('');

        document.querySelectorAll('.delete-btn').forEach(btn => {
            btn.addEventListener('click', () => handleDelete(btn.dataset.id));
        });
    }

    function escapeHtml(text) {
        return String(text ?? '').replace(/[&<>"']/g, char => ({
            '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#039;'
        }[char]));
    }

    if (openModalBtn) {
        openModalBtn.addEventListener('click', () => {
            productForm.reset();
            document.getElementById('product-id').value = '';
            modalTitle.textContent = 'Ajouter un nouveau produit';
            modal.style.display = 'block';
        });
    }

    closeModalBtn?.addEventListener('click', () => { modal.style.display = 'none'; });
    window.addEventListener('click', event => {
        if (event.target === modal) modal.style.display = 'none';
    });

    productForm.addEventListener('submit', async event => {
        event.preventDefault();
        const nameInput = document.getElementById('name').value.trim();
        const descInput = document.getElementById('description').value.trim();
        const priceInput = parseFloat(document.getElementById('price').value);
        const stockInput = parseInt(document.getElementById('stock').value, 10) || 0;
        if (!nameInput || !Number.isFinite(priceInput) || priceInput < 0) {
            alert('Veuillez renseigner un nom et un prix valide en FCFA.');
            return;
        }

        const productPayload = { name: nameInput, description: descInput, price: priceInput, stock: stockInput };
        const localList = getTenantProducts();
        const newId = localList.length ? Math.max(...localList.map(product => Number(product.id) || 0)) + 1 : 1;
        localList.push({ id: newId, ...productPayload });
        saveTenantProducts(localList);

        try {
            await fetch(`${API}/products/`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${token}` },
                body: JSON.stringify(productPayload)
            });
        } catch (_) {}

        modal.style.display = 'none';
        fetchProducts();
        alert(`✅ Produit « ${nameInput} » ajouté au catalogue de votre entreprise !`);
    });

    async function handleDelete(id) {
        if (!confirm('Voulez-vous vraiment supprimer ce produit ?')) return;
        const list = getTenantProducts().filter(product => String(product.id) !== String(id));
        saveTenantProducts(list);
        try {
            await fetch(`${API}/products/${id}`, {
                method: 'DELETE',
                headers: { 'Authorization': `Bearer ${token}` }
            });
        } catch (_) {}
        fetchProducts();
    }

    fetchProducts();
});
