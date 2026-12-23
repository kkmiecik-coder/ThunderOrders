/**
 * Stock Orders - Proxy & Poland tabs
 * Handles sorting, filtering, modals, and order management
 */

/**
 * Paski akcji masowych (wspólny komponent BulkToolbar).
 * Strona ma trzy paski; każdy jest renderowany warunkowo (aktywna zakładka),
 * więc init() może zwrócić null — stąd guardy przy każdym użyciu.
 */
let paskToOrder = null;
let paskAkcji = null;
let paskArchiwum = null;

document.addEventListener('DOMContentLoaded', function () {
    paskToOrder = BulkToolbar.init('toOrderBulkToolbar');
    paskAkcji = BulkToolbar.init('bulkActionsModal');
    paskArchiwum = BulkToolbar.init('archiwumBulkToolbar');
});

/**
 * Sortowanie i filtrowanie zakładek jest SERWEROWE (parametry ?sort/?dir oraz
 * pola filtrów w formularzu GET) — lista jest paginowana, więc układanie
 * i chowanie wierszy w przeglądarce obejmowałoby tylko bieżącą stronę.
 * Nagłówki kolumn to linki generowane w stock_orders_macros.html.
 */


/**
 * Formatuj kwotę po polsku: 1 000,00 PLN (decimals=2) lub 1 000 KRW (decimals=0)
 */
function formatCurrencyPL(value, currency = 'PLN', decimals = 2) {
    const num = Number(value);
    if (!isFinite(num)) {
        const zero = decimals === 0 ? '0' : '0,' + '0'.repeat(decimals);
        return `${zero} ${currency}`;
    }
    const formatted = num.toLocaleString('pl-PL', {
        minimumFractionDigits: decimals,
        maximumFractionDigits: decimals,
    });
    return `${formatted} ${currency}`;
}

/**
 * Zbuduj dwuwierszową komórkę ceny: PLN na górze (pogrubione), waluta oryginalna pod spodem.
 * Gdy currency === 'PLN' lub original brak — pokazuje tylko jeden wiersz PLN.
 */
function buildPriceCell(plnValue, originalValue, currency, plnDecimals = 2, origDecimals = 0) {
    const pln = `<div class="price-pln">${formatCurrencyPL(plnValue, 'PLN', plnDecimals)}</div>`;
    if (!currency || currency === 'PLN' || !originalValue) {
        return pln;
    }
    const orig = `<div class="price-krw">${formatCurrencyPL(originalValue, currency, origDecimals)}</div>`;
    return pln + orig;
}

/**
 * Get CSRF token from meta tag or cookie
 */
function getCsrfToken() {
    const meta = document.querySelector('meta[name="csrf-token"]');
    if (meta) return meta.getAttribute('content');

    // Fallback to cookie
    const cookies = document.cookie.split(';');
    for (let cookie of cookies) {
        const [name, value] = cookie.trim().split('=');
        if (name === 'csrf_token') return value;
    }
    return '';
}

/**
 * Handle fetch response — detect CSRF/session errors (400 HTML) and auto-reload
 */
function handleFetchResponse(response) {
    if (!response.ok) {
        if (response.status === 400) {
            if (typeof window.showToast === 'function') window.showToast('Sesja wygasła. Odświeżam stronę...', 'warning');
            setTimeout(() => window.location.reload(), 1000);
            return Promise.resolve(null);
        }
        throw new Error(`HTTP ${response.status}`);
    }
    return response.json();
}

/**
 * Escape HTML to prevent XSS
 */
function escapeHtml(text) {
    const div = document.createElement('div');
    div.textContent = text;
    return div.innerHTML;
}

// ============================================
// Poland Order Modal Functions
// ============================================

// Poland order data state
let polandOrderData = {
    proxyOrders: [],     // fetched proxy order details
    totalShipping: 0,    // total shipping cost declared
    items: []            // flat list of items with shipping costs
};

/**
 * Open Poland order modal - fetch proxy order details and display
 */
function openPolandOrderModal() {
    const checkedBoxes = document.querySelectorAll('.proxy-checkbox:checked');
    if (checkedBoxes.length === 0) {
        if (typeof window.showToast === 'function') {
            window.showToast('Zaznacz zamówienia Proxy do wysłania do Polski', 'warning');
        }
        return;
    }

    const proxyOrderIds = Array.from(checkedBoxes).map(cb => parseInt(cb.value));

    // Show loading state
    const modal = document.getElementById('orderToPolandModal');
    const productsContainer = document.getElementById('polandProductsTable');
    productsContainer.innerHTML = '<p class="text-muted">Ładowanie danych zamówień...</p>';
    modal.classList.add('active');
    document.body.style.overflow = 'hidden';

    // Reset state
    polandOrderData = {
        proxyOrders: [],
        totalShipping: 0,
        items: []
    };
    const totalInput = document.getElementById('totalShippingCost');
    totalInput.value = '';
    totalInput.oninput = calculateShippingCascade;
    document.getElementById('polandTrackingNumber').value = '';
    document.getElementById('polandOrderNote').value = '';
    const deadlineDateInput = document.getElementById('polandPaymentDeadlineDate');
    const deadlineTimeInput = document.getElementById('polandPaymentDeadlineTime');
    if (deadlineDateInput) deadlineDateInput.value = '';
    if (deadlineTimeInput) deadlineTimeInput.value = '23:59';
    document.getElementById('sumShippingCost').textContent = '0.00 PLN';
    document.getElementById('shippingDifference').textContent = '0.00 PLN';
    document.getElementById('shippingDifference').style.color = '#059669';

    // Fetch proxy order details
    fetch('/admin/products/api/get-proxy-orders-details', {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': getCsrfToken()
        },
        body: JSON.stringify({ proxy_order_ids: proxyOrderIds })
    })
    .then(handleFetchResponse)
    .then(data => {
        if (!data) return;
        if (data.success) {
            polandOrderData.proxyOrders = data.orders;
            renderPolandModal(data.orders);
        } else {
            productsContainer.innerHTML = '<p class="text-muted" style="color: #dc2626;">Błąd ładowania danych: ' + (data.error || 'Nieznany błąd') + '</p>';
        }
    })
    .catch(error => {
        console.error('Error fetching proxy orders:', error);
        productsContainer.innerHTML = '<p class="text-muted" style="color: #dc2626;">Błąd połączenia z serwerem</p>';
    });
}

/**
 * Render the Poland modal products table
 */
function renderPolandModal(orders) {
    const container = document.getElementById('polandProductsTable');
    polandOrderData.items = [];

    let html = '';

    orders.forEach((order, orderIndex) => {
        if (orderIndex > 0) {
            html += `<hr class="poland-package-separator">`;
        }
        html += `<div class="poland-package" data-order-id="${order.id}">`;
        html += `<div class="poland-package-header">`;
        html += `<span class="poland-package-title">Paczka: ${escapeHtml(order.order_number)}</span>`;
        // Samo incl dotyczy tylko dropów exclusive (album da się rozdzielić).
        // Paczka z samymi preorderami (np. pluszaki) nie dostaje przełącznika ani
        // stawek album/incl — wysyłkę wpisuje się jak dawniej, Cena/szt i Wartość.
        const paczkaMaIncl = order.items.some(
            item => (item.clients || []).some(c => c.incl_mozliwe !== false));
        // Skrót na częsty przypadek: cała paczka jedzie jako samo incl. Ustawia
        // maksimum u wszystkich klientów wszystkich produktów tej paczki, żeby nie
        // klikać każdego z osobna. Nie zmienia niczego w kontrakcie wysyłanym do
        // serwera — wpisuje te same liczby, które admin wpisałby ręcznie.
        if (paczkaMaIncl) {
            html += `<label class="poland-package-incl">`;
            html += `<input type="checkbox" class="poland-package-incl-input" `;
            html += `data-order-index="${orderIndex}" `;
            html += `onchange="handlePackageInclToggle(${orderIndex})">`;
            html += `<span>cała paczka na samo incl</span>`;
            html += `</label>`;
        }
        html += `<div class="poland-package-shipping">`;
        html += `<label>Wysyłka:</label>`;
        html += `<input type="number" class="form-input package-shipping-input" `;
        html += `data-order-index="${orderIndex}" `;
        html += `placeholder="0,00" step="0.01" min="0" `;
        html += `oninput="handlePackageShippingChange(${orderIndex})">`;
        html += `<span class="input-suffix">PLN</span>`;
        html += `</div>`;
        html += `</div>`;

        // Stawki dla CAŁEJ paczki. Partia do Polski to zawsze jedna wysyłka jednego
        // typu rzeczy (albumy z jednego wydania), więc koszt za sztukę jest w niej
        // wszędzie taki sam — wpisywanie go osobno przy każdym z kilkunastu produktów
        // było mozolne i to właśnie przy takim powtórzeniu stawki raz wylądowały
        // odwrotnie (PRX/PL/14, 2026-09-01).
        //
        // Pola przy produktach nie znikają z kodu, tylko z widoku: wartość stąd jest
        // do nich wpisywana, dzięki czemu walidacja, payload i licznik różnicy czytają
        // dokładnie to co dotąd i nie wymagają żadnej zmiany.
        if (paczkaMaIncl) {
            html += `<div class="poland-package-rates" data-order-index="${orderIndex}">`;
            html += `<span class="poland-package-rates-label">Stawki paczki:</span>`;
            html += `<label class="poland-package-rate">cały album`;
            html += `<input type="number" class="form-input poland-package-rate-input" `;
            html += `data-order-index="${orderIndex}" data-role="pkg-album-rate" `;
            html += `placeholder="0,00" step="0.01" min="0" `;
            html += `oninput="handlePackageRateChange(${orderIndex})">`;
            html += `<span class="poland-package-rate-unit">zł/szt</span></label>`;
            html += `<label class="poland-package-rate">samo incl`;
            html += `<input type="number" class="form-input poland-package-rate-input" `;
            html += `data-order-index="${orderIndex}" data-role="pkg-incl-rate" `;
            html += `placeholder="0,00" step="0.01" min="0" `;
            html += `oninput="handlePackageRateChange(${orderIndex})">`;
            html += `<span class="poland-package-rate-unit">zł/szt</span></label>`;
            html += `<div class="poland-rate-warning" data-role="pkg-rate-warning" style="display: none"></div>`;
            html += `</div>`;
        }

        html += `<table class="data-table poland-products-table">`;
        // Szerokości w procentach, nie `auto` + piksele. Tabela ma
        // `table-layout: fixed` (stock-orders.css), a przy tym trybie kolumna
        // `width: auto` dostaje resztkę ~7px, podczas gdy kolumny pikselowe
        // rozdmuchują się proporcjonalnie na całą szerokość — nazwa produktu
        // znikała, a nagłówki "Produkt" i "Cena/szt" nachodziły na siebie.
        html += `<colgroup>`;
        html += `<col style="width: 49%">`;
        html += `<col style="width: 19%">`;
        html += `<col style="width: 13%">`;
        html += `<col style="width: 19%">`;
        html += `</colgroup>`;
        html += `<thead><tr>`;
        html += `<th>Produkt</th>`;
        html += `<th>Cena/szt</th>`;
        html += `<th>Ilość</th>`;
        html += `<th>Wartość</th>`;
        html += `</tr></thead>`;
        html += `<tbody>`;

        order.items.forEach((item) => {
            const globalItemIndex = polandOrderData.items.length;

            polandOrderData.items.push({
                proxy_order_item_id: item.id,
                product_id: item.product.id,
                product_name: item.product.name,
                quantity: item.quantity,
                shipping_cost: 0,
                order_index: orderIndex,
                clients: (item.clients || []).map(c => ({
                    order_id: c.order_id,
                    order_number: c.order_number,
                    client_name: c.client_name,
                    quantity: c.quantity,
                    order_total_quantity: c.order_total_quantity,
                    // Preorder nie ma samo incl — wymuszamy 0, żeby żadne liczenie
                    // album/incl w oknie go nie złapało, a serwer dostał 0.
                    incl_mozliwe: c.incl_mozliwe !== false,
                    incl_only_quantity: c.incl_mozliwe === false ? 0 : (c.incl_only_quantity || 0),
                    // Strona „sprzedaż samych POB-ów” — też bez samo incl (sama karta).
                    sam_pob: c.sam_pob === true
                }))
            });

            const hasRealImage = item.product.image_url && !item.product.image_url.includes('placeholder');
            const imageHTML = hasRealImage
                ? `<img src="${item.product.image_url}" alt="${escapeHtml(item.product.name)}" class="product-thumb-compact">`
                : `<div class="product-thumb-compact product-thumb-placeholder"><svg width="14" height="14" viewBox="0 0 16 16" fill="currentColor"><path d="M6.002 5.5a1.5 1.5 0 11-3 0 1.5 1.5 0 013 0z"></path><path d="M2.002 1a2 2 0 00-2 2v10a2 2 0 002 2h12a2 2 0 002-2V3a2 2 0 00-2-2h-12zm12 1a1 1 0 011 1v6.5l-3.777-1.947a.5.5 0 00-.577.093l-3.71 3.71-2.66-1.772a.5.5 0 00-.63.062L1.002 12V3a1 1 0 011-1h12z"></path></svg></div>`;

            html += `<tr>`;
            html += `<td><div class="product-item-compact">${imageHTML}<span class="product-item-name">${escapeHtml(item.product.name)}</span></div></td>`;
            html += `<td>`;
            html += `<input type="number" class="form-input shipping-price-input" `;
            html += `data-item-index="${globalItemIndex}" `;
            html += `placeholder="0,00" step="0.01" min="0" `;
            html += `oninput="handleShippingPriceChange(${globalItemIndex})">`;
            html += `</td>`;
            html += `<td>${item.quantity} szt</td>`;
            html += `<td>`;
            html += `<input type="number" class="form-input shipping-value-input" `;
            html += `data-item-index="${globalItemIndex}" `;
            html += `placeholder="0,00" step="0.01" min="0" `;
            html += `oninput="handleShippingValueChange(${globalItemIndex})">`;
            html += `</td>`;
            html += `</tr>`;

            const klienci = polandOrderData.items[globalItemIndex].clients;
            if (klienci.length) {
                html += `<tr class="poland-incl-row"><td colspan="4">`;
                html += `<div class="poland-incl-clients">`;
                klienci.forEach((k, clientIndex) => {
                    html += `<div class="poland-incl-client">`;
                    html += `<span class="poland-incl-client-name">${escapeHtml(k.client_name)}</span>`;
                    html += `<span class="poland-incl-client-order">${escapeHtml(k.order_number)}</span>`;
                    html += `<span class="poland-incl-client-qty">${k.quantity} szt</span>`;
                    if (!k.incl_mozliwe) {
                        // Preorder / same POB-y: sam podgląd, kto dostanie sztuki z tej partii.
                        if (k.sam_pob) {
                            html += `<span class="poland-incl-pob">sam POB</span>`;
                        }
                        html += `</div>`;
                        return;
                    }
                    if (k.order_total_quantity > k.quantity) {
                        html += `<span class="poland-incl-warning" title="Reszta sztuk tego klienta jest w innej partii. Liczba „samo incl” dotyczy całego zamówienia (${k.order_total_quantity} szt.), nie tylko tej partii.">⚠ ${k.quantity} z ${k.order_total_quantity} szt. w tej partii</span>`;
                    }
                    html += `<label class="poland-incl-label">samo incl:`;
                    html += `<input type="number" class="form-input poland-incl-input" `;
                    html += `data-item-index="${globalItemIndex}" data-client-index="${clientIndex}" `;
                    html += `value="${k.incl_only_quantity}" min="0" max="${k.order_total_quantity}" step="1" `;
                    html += `oninput="handleInclQtyChange(${globalItemIndex}, ${clientIndex})">`;
                    html += `<span class="poland-incl-of">z ${k.order_total_quantity}</span>`;
                    html += `</label>`;
                    html += `</div>`;
                });
                html += `</div>`;

                if (klienci.some(k => k.incl_mozliwe)) {
                    html += `<div class="poland-rates" data-item-index="${globalItemIndex}">`;
                    html += `<div class="poland-rate-line" data-role="album-line">`;
                    html += `<span class="poland-rate-label">cały album</span>`;
                    html += `<span class="poland-rate-qty" data-role="album-qty">0 szt</span>`;
                    html += `<span class="poland-rate-times">×</span>`;
                    html += `<input type="number" class="form-input poland-rate-input" `;
                    html += `data-item-index="${globalItemIndex}" data-role="album-rate" `;
                    html += `placeholder="0,00" step="0.01" min="0" `;
                    html += `oninput="handleRateChange(${globalItemIndex}, this)">`;
                    html += `<span class="poland-rate-value" data-role="album-rate-text"></span>`;
                    html += `<span class="poland-rate-sum" data-role="album-sum">0,00 zł</span>`;
                    html += `</div>`;
                    html += `<div class="poland-rate-line">`;
                    html += `<span class="poland-rate-label">samo incl</span>`;
                    html += `<span class="poland-rate-qty" data-role="incl-qty">0 szt</span>`;
                    html += `<span class="poland-rate-times">×</span>`;
                    html += `<input type="number" class="form-input poland-rate-input" `;
                    html += `data-item-index="${globalItemIndex}" data-role="incl-rate" `;
                    html += `placeholder="0,00" step="0.01" min="0" `;
                    html += `oninput="handleRateChange(${globalItemIndex}, this)">`;
                    html += `<span class="poland-rate-value" data-role="incl-rate-text"></span>`;
                    html += `<span class="poland-rate-sum" data-role="incl-sum">0,00 zł</span>`;
                    html += `</div>`;
                    html += `<div class="poland-rate-warning" data-role="rate-warning" style="display: none"></div>`;
                    html += `</div>`;
                }
                html += `</td></tr>`;
            }
        });

        html += `</tbody></table>`;
        html += `</div>`;
    });

    container.innerHTML = html;

    // Double-click on any shipping input: placeholder → value
    container.querySelectorAll('.shipping-price-input, .shipping-value-input, .package-shipping-input, .poland-rate-input').forEach(input => {
        input.addEventListener('dblclick', function() {
            if (!this.value && this.placeholder && this.placeholder !== '0,00') {
                this.value = this.placeholder.replace(',', '.');
                this.dispatchEvent(new Event('input', { bubbles: true }));
            }
        });
        // Clear validation error on input
        input.addEventListener('input', function() {
            this.classList.remove('input-error');
        });
    });

    polandOrderData.items.forEach((_, idx) => refreshRatesRow(idx));
    [...new Set(polandOrderData.items.map(i => i.order_index))]
        .forEach(oi => refreshPackageRates(oi));
    // Przełączniki paczek muszą od razu odzwierciedlać stan wczytany z serwera —
    // paczka, w której wszyscy klienci mają już maksimum, otwiera się zaznaczona.
    [...new Set(polandOrderData.items.map(i => i.order_index))]
        .forEach(oi => refreshPackageInclToggle(oi));
}

/**
 * CASCADE DOWN: Total → Packages → Products (Wartość)
 * Distributes total shipping cost as PLACEHOLDER hints on Wartość inputs.
 * Also sets Cena/szt placeholder = wartość / ilość.
 */
function calculateShippingCascade() {
    const totalShipping = parseFloat(document.getElementById('totalShippingCost').value) || 0;
    polandOrderData.totalShipping = totalShipping;

    const orders = polandOrderData.proxyOrders;
    if (orders.length === 0) return;

    // Calculate: how much is manually entered in packages, how many are empty
    let enteredPackageSum = 0;
    let emptyPackageCount = 0;

    orders.forEach((order, orderIndex) => {
        const packageInput = document.querySelector(`.package-shipping-input[data-order-index="${orderIndex}"]`);
        if (packageInput && packageInput.value !== '') {
            enteredPackageSum += parseFloat(packageInput.value) || 0;
        } else {
            emptyPackageCount++;
        }
    });

    const remainingForEmpty = emptyPackageCount > 0 ? (totalShipping - enteredPackageSum) / emptyPackageCount : 0;

    orders.forEach((order, orderIndex) => {
        const packageInput = document.querySelector(`.package-shipping-input[data-order-index="${orderIndex}"]`);
        let packageCost;

        if (packageInput && packageInput.value !== '') {
            // Package has manual value — keep it, don't overwrite placeholder
            packageCost = parseFloat(packageInput.value) || 0;
        } else {
            // Package is empty — set placeholder to remaining share
            if (packageInput) {
                packageInput.placeholder = remainingForEmpty.toFixed(2).replace('.', ',');
            }
            packageCost = remainingForEmpty;
        }

        // Store original package cost for product-level redistribution
        if (packageInput) {
            packageInput.dataset.originalCost = packageCost.toFixed(2);
        }

        // Cascade down to products
        distributeToProducts(orderIndex, packageCost);
    });

    updateShippingSummary();
    // Kaskada przepisała placeholdery Wartość WSZYSTKICH wierszy, ale refreshRatesRow
    // czyta ten placeholder do podpowiedzi stawki incl — bez przemiecenia wszystkich
    // wierszy tutaj tylko wiersz ostatnio edytowany dostałby świeżą podpowiedź.
    polandOrderData.items.forEach((_, idx) => refreshRatesRow(idx));
    [...new Set(polandOrderData.items.map(i => i.order_index))]
        .forEach(oi => refreshPackageRates(oi));
}

/**
 * Handle manual change to a package's shipping cost
 * CASCADE DOWN: Package → Products Wartość (placeholder hints)
 */
function handlePackageShippingChange(orderIndex) {
    // Mark this package as manually edited
    const thisInput = document.querySelector(`.package-shipping-input[data-order-index="${orderIndex}"]`);
    if (thisInput) {
        if (thisInput.value !== '') {
            thisInput.dataset.manual = 'true';
            thisInput.dataset.originalCost = thisInput.value;
        } else {
            delete thisInput.dataset.manual;
        }
    }

    const totalShipping = parseFloat(document.getElementById('totalShippingCost').value) || 0;
    const orders = polandOrderData.proxyOrders;

    // Recalculate placeholders for OTHER packages
    let enteredSum = 0;
    let emptyPackageCount = 0;

    orders.forEach((order, idx) => {
        const inp = document.querySelector(`.package-shipping-input[data-order-index="${idx}"]`);
        if (inp && inp.value !== '') {
            enteredSum += parseFloat(inp.value) || 0;
        } else {
            emptyPackageCount++;
        }
    });

    const remainingForEmpty = emptyPackageCount > 0 ? (totalShipping - enteredSum) / emptyPackageCount : 0;

    orders.forEach((order, idx) => {
        const inp = document.querySelector(`.package-shipping-input[data-order-index="${idx}"]`);
        let packageCost;

        if (inp && inp.value !== '') {
            packageCost = parseFloat(inp.value) || 0;
        } else {
            if (inp) {
                inp.placeholder = remainingForEmpty.toFixed(2).replace('.', ',');
            }
            packageCost = remainingForEmpty;
        }

        // Store original package cost for product-level redistribution
        if (inp) {
            inp.dataset.originalCost = packageCost.toFixed(2);
        }

        // Cascade down to products for this package
        distributeToProducts(idx, packageCost);
    });

    updateShippingSummary();
    // Patrz komentarz w calculateShippingCascade — kaskada dotyka placeholdery
    // Wartość wszystkich pozycji, więc podpowiedź stawki incl trzeba odświeżyć wszędzie.
    polandOrderData.items.forEach((_, idx) => refreshRatesRow(idx));
    [...new Set(polandOrderData.items.map(i => i.order_index))]
        .forEach(oi => refreshPackageRates(oi));
}

/**
 * Distribute package cost to products, respecting manually entered values.
 * Products with manual Wartość keep their value; remaining cost is split among empty ones.
 */
function distributeToProducts(orderIndex, packageCost) {
    const itemsInPackage = polandOrderData.items.filter(item => item.order_index === orderIndex);
    if (itemsInPackage.length === 0) return;

    // Calculate how much is manually entered in product Wartość, how many are empty
    let enteredProductSum = 0;
    let emptyProductCount = 0;

    itemsInPackage.forEach(item => {
        const globalIndex = polandOrderData.items.indexOf(item);
        const valueInput = document.querySelector(`.shipping-value-input[data-item-index="${globalIndex}"]`);
        if (valueInput && valueInput.value !== '') {
            enteredProductSum += parseFloat(valueInput.value) || 0;
        } else {
            emptyProductCount++;
        }
    });

    const remainingForEmptyProducts = emptyProductCount > 0 ? (packageCost - enteredProductSum) / emptyProductCount : 0;

    itemsInPackage.forEach(item => {
        const globalIndex = polandOrderData.items.indexOf(item);
        const qty = item.quantity || 1;
        const valueInput = document.querySelector(`.shipping-value-input[data-item-index="${globalIndex}"]`);
        const priceInput = document.querySelector(`.shipping-price-input[data-item-index="${globalIndex}"]`);

        if (valueInput && valueInput.value !== '') {
            // Product has manual value — update Cena/szt placeholder only
            const manualValue = parseFloat(valueInput.value) || 0;
            if (priceInput && priceInput.value === '') {
                priceInput.placeholder = (manualValue / qty).toFixed(2).replace('.', ',');
            }
        } else {
            // Product is empty — set placeholder
            if (valueInput) {
                valueInput.placeholder = remainingForEmptyProducts.toFixed(2).replace('.', ',');
            }
            if (priceInput) {
                priceInput.placeholder = (remainingForEmptyProducts / qty).toFixed(2).replace('.', ',');
            }
        }
    });

    // Update package placeholder
    const pkgInput = document.querySelector(`.package-shipping-input[data-order-index="${orderIndex}"]`);
    if (pkgInput && pkgInput.value === '') {
        if (enteredProductSum > 0) {
            // Products have values — show their sum
            pkgInput.placeholder = enteredProductSum.toFixed(2).replace('.', ',');
        } else if (pkgInput.dataset.originalCost) {
            // No products entered yet — show original budget from cascade
            pkgInput.placeholder = parseFloat(pkgInput.dataset.originalCost).toFixed(2).replace('.', ',');
        }
    }
}

/**
 * Handle manual change to Cena/szt (price per item)
 * AUTO: Cena × Ilość = Wartość
 */
function handleShippingPriceChange(itemIndex) {
    const item = polandOrderData.items[itemIndex];
    const qty = item.quantity || 1;

    const priceInput = document.querySelector(`.shipping-price-input[data-item-index="${itemIndex}"]`);
    const valueInput = document.querySelector(`.shipping-value-input[data-item-index="${itemIndex}"]`);

    if (priceInput.value === '') {
        // Price cleared — also clear Wartość so product becomes empty for redistribution
        if (valueInput) valueInput.value = '';
    } else {
        const price = parseFloat(priceInput.value) || 0;
        const calculatedValue = price * qty;
        if (valueInput) {
            valueInput.value = calculatedValue.toFixed(2);
        }
    }

    // Recalculate placeholders using ORIGINAL package cost (not sum of products)
    const packageInput = document.querySelector(`.package-shipping-input[data-order-index="${item.order_index}"]`);
    const originalPackageCost = packageInput ? (parseFloat(packageInput.dataset.originalCost) || parseFloat(packageInput.value) || parseFloat(packageInput.placeholder.replace(',', '.')) || 0) : 0;
    distributeToProducts(item.order_index, originalPackageCost);

    updateShippingSummary();
    // distributeToProducts przepisuje placeholder Wartość WSZYSTKICH pozycji tej
    // paczki (patrz komentarz w calculateShippingCascade) — odświeżenie tylko
    // itemIndex zostawiłoby nieaktualną podpowiedź stawki incl na innych wierszach,
    // która i tak wysyła się do bazy jako realna stawka (parseValueOrPlaceholder).
    polandOrderData.items.forEach((_, idx) => refreshRatesRow(idx));
    [...new Set(polandOrderData.items.map(i => i.order_index))]
        .forEach(oi => refreshPackageRates(oi));
}

/**
 * Handle manual change to Wartość (total shipping for this row)
 * AUTO: Wartość / Ilość = Cena/szt (as placeholder)
 */
function handleShippingValueChange(itemIndex) {
    const item = polandOrderData.items[itemIndex];
    const qty = item.quantity || 1;

    const valueInput = document.querySelector(`.shipping-value-input[data-item-index="${itemIndex}"]`);
    const priceInput = document.querySelector(`.shipping-price-input[data-item-index="${itemIndex}"]`);

    const value = parseFloat(valueInput.value) || 0;
    const calculatedPrice = value / qty;

    if (priceInput) {
        priceInput.placeholder = calculatedPrice.toFixed(2).replace('.', ',');
        priceInput.value = '';
    }

    // Recalculate placeholders using ORIGINAL package cost (not sum of products)
    const packageInput = document.querySelector(`.package-shipping-input[data-order-index="${item.order_index}"]`);
    const originalPackageCost = packageInput ? (parseFloat(packageInput.dataset.originalCost) || parseFloat(packageInput.value) || parseFloat(packageInput.placeholder.replace(',', '.')) || 0) : 0;
    distributeToProducts(item.order_index, originalPackageCost);

    updateShippingSummary();
    // Patrz komentarz w handleShippingPriceChange — distributeToProducts dotyka
    // placeholdery Wartość wszystkich pozycji paczki, więc trzeba odświeżyć wszystkie.
    polandOrderData.items.forEach((_, idx) => refreshRatesRow(idx));
    [...new Set(polandOrderData.items.map(i => i.order_index))]
        .forEach(oi => refreshPackageRates(oi));
}

/**
 * SUM UP: Recalculate package cost from product Wartość inputs.
 * If package was manually edited (data-manual), do NOT overwrite its value.
 */
function sumUpToPackage(orderIndex) {
    const packageInput = document.querySelector(`.package-shipping-input[data-order-index="${orderIndex}"]`);
    if (!packageInput) return;

    // If package was manually set, don't overwrite
    if (packageInput.dataset.manual === 'true') return;

    const itemsInPackage = polandOrderData.items.filter(item => item.order_index === orderIndex);
    const packageSum = itemsInPackage.reduce((sum, item) => {
        const idx = polandOrderData.items.indexOf(item);
        const inp = document.querySelector(`.shipping-value-input[data-item-index="${idx}"]`);
        return sum + (inp ? (parseFloat(inp.value) || 0) : 0);
    }, 0);

    if (packageSum > 0) {
        packageInput.value = packageSum.toFixed(2);
    } else {
        packageInput.value = '';
    }
}

/**
 * Update the shipping summary (sum and difference)
 * Reads actual Wartość values from inputs (not placeholders)
 */
function updateShippingSummary() {
    const totalDeclared = parseFloat(document.getElementById('totalShippingCost').value) || 0;

    // Sum all Wartość inputs that have actual values entered — ALE dla pozycji
    // z aktywnym wierszem stawek (album/incl) liczymy albumRate * albumQty +
    // inclRate * inclQty, dokładnie jak refreshRatesRow, bo to ta suma faktycznie
    // idzie do bazy (serwer ignoruje pole Wartość i liczy ją sam ze stawek).
    // Inaczej ten licznik mógł pokazywać "różnica 0,00", gdy pole Wartość akurat
    // sumowało się do zadeklarowanej kwoty, a zapisana suma linijek była inna.
    let totalCalculated = 0;
    polandOrderData.items.forEach((item, idx) => {
        const box = document.querySelector(`.poland-rates[data-item-index="${idx}"]`);
        const inclQty = (item.clients || []).reduce(
            (s, c) => s + Math.min(c.incl_only_quantity || 0, c.quantity), 0);
        const rateRowActive = box && inclQty > 0;

        if (rateRowActive) {
            const albumQty = (item.quantity || 0) - inclQty;
            const albumRate = parseValueOrPlaceholder(box.querySelector('[data-role="album-rate"]'));
            const inclRate = parseValueOrPlaceholder(box.querySelector('[data-role="incl-rate"]'));
            totalCalculated += albumRate * albumQty + inclRate * inclQty;
        } else {
            const input = document.querySelector(`.shipping-value-input[data-item-index="${idx}"]`);
            if (input) {
                totalCalculated += parseFloat(input.value) || 0;
            }
        }
    });

    const difference = totalCalculated - totalDeclared;

    document.getElementById('sumShippingCost').textContent = totalCalculated.toFixed(2) + ' PLN';

    const diffElement = document.getElementById('shippingDifference');
    diffElement.textContent = difference.toFixed(2) + ' PLN';

    // Color: green if balanced or surplus, red if deficit
    if (difference < -0.01) {
        diffElement.style.color = '#dc2626'; // red - deficit
    } else {
        diffElement.style.color = '#059669'; // green - balanced or surplus
    }
}

/**
 * Close Poland order modal
 */
function closePolandModal() {
    const modal = document.getElementById('orderToPolandModal');
    if (modal) {
        modal.classList.add('closing');
        setTimeout(() => {
            modal.classList.remove('active');
            modal.classList.remove('closing');
            document.body.style.overflow = '';
        }, 350);
    }
}

/**
 * Confirm and create Poland order (with validation)
 */
function confirmPolandOrder() {
    const trackingNum = document.getElementById('polandTrackingNumber').value.trim();
    const totalShippingRaw = document.getElementById('totalShippingCost').value.trim();
    const totalShipping = parseFloat(totalShippingRaw);
    const note = document.getElementById('polandOrderNote').value.trim();

    // --- Validation ---
    const errors = [];

    if (polandOrderData.items.length === 0) {
        errors.push('Brak produktów do zamówienia');
    }

    if (!trackingNum) {
        errors.push('Uzupełnij numer kfriday (KB88900-RS...)');
        document.getElementById('polandTrackingNumber').classList.add('input-error');
    } else {
        document.getElementById('polandTrackingNumber').classList.remove('input-error');
    }

    if (totalShippingRaw === '' || isNaN(totalShipping) || totalShipping < 0) {
        errors.push('Wpisz całkowity koszt wysyłki (może być 0)');
        document.getElementById('totalShippingCost').classList.add('input-error');
    } else {
        document.getElementById('totalShippingCost').classList.remove('input-error');
    }

    // Check that every product has a Wartość filled in
    let allItemsHaveShipping = true;
    polandOrderData.items.forEach((item, idx) => {
        const input = document.querySelector(`.shipping-value-input[data-item-index="${idx}"]`);
        if (input) {
            const raw = (input.value || '').trim();
            const val = parseFloat(raw);
            if (raw === '' || isNaN(val) || val < 0) {
                allItemsHaveShipping = false;
                input.classList.add('input-error');
            } else {
                input.classList.remove('input-error');
            }
        }
    });

    if (!allItemsHaveShipping) {
        errors.push('Uzupełnij wartość wysyłki dla każdego produktu (może być 0)');
    }

    let stawkiOk = true;
    let inclStawkaOk = true;
    polandOrderData.items.forEach((item, idx) => {
        // incl_only_quantity dotyczy CAŁEGO zamówienia klienta i może przekraczać jego
        // sztuki w TEJ partii (rozjechany przypadek) — do liczenia album/incl w tej
        // partii bierzemy tylko część mieszczącą się w tej partii, inaczej album_qty
        // wyszedłby ujemny.
        const inclQty = item.clients.reduce(
            (s, c) => s + Math.min(c.incl_only_quantity || 0, c.quantity), 0);
        if (inclQty === 0) return;
        const box = document.querySelector(`.poland-rates[data-item-index="${idx}"]`);
        const albumInput = box.querySelector('[data-role="album-rate"]');
        const inclInput = box.querySelector('[data-role="incl-rate"]');
        const albumQty = (item.quantity || 0) - inclQty;
        const raw = (albumInput.value || '').trim();
        const albumParsed = parseFloat(raw);
        // Pustość pola ma znaczenie tylko, gdy ktoś faktycznie bierze cały album w tej
        // partii (albumQty > 0) — ale ujemna wartość jest błędem zawsze, inaczej przy
        // wszystkich sztukach na incl admin mógłby wpisać "-5" i dostać surowe 400
        // z serwera zamiast podświetlenia pola tutaj.
        const albumPuste = albumQty > 0 && (raw === '' || isNaN(albumParsed));
        const albumUjemne = raw !== '' && !isNaN(albumParsed) && albumParsed < 0;
        if (albumPuste || albumUjemne) {
            stawkiOk = false;
            albumInput.classList.add('input-error');
        } else {
            albumInput.classList.remove('input-error');
        }

        // Stawka incl: puste pole korzysta z podpowiedzi (dozwolone), "0" jest
        // dozwolone (wysyłka incl gratis) — błąd tylko przy jawnie wpisanej
        // wartości ujemnej, zamiast puszczać ją do serwera i wracać surowym 400.
        const inclRaw = (inclInput.value || '').trim();
        if (inclRaw !== '' && (isNaN(parseFloat(inclRaw)) || parseFloat(inclRaw) < 0)) {
            inclStawkaOk = false;
            inclInput.classList.add('input-error');
        } else {
            inclInput.classList.remove('input-error');
        }
    });

    if (!stawkiOk) {
        errors.push('Wpisz stawkę za cały album w produktach, gdzie ktoś bierze samo incl');
    }

    if (!inclStawkaOk) {
        errors.push('Stawka za samo incl nie może być ujemna');
    }

    if (errors.length > 0) {
        if (typeof window.showToast === 'function') {
            window.showToast(errors[0], 'error');
        }
        return;
    }

    const deadlineDateEl = document.getElementById('polandPaymentDeadlineDate');
    const deadlineTimeEl = document.getElementById('polandPaymentDeadlineTime');
    const deadlineDate = deadlineDateEl.value;
    const deadlineTime = deadlineTimeEl.value;

    if (!deadlineDate || !deadlineTime) {
        if (!deadlineDate) deadlineDateEl.classList.add('input-error');
        if (!deadlineTime) deadlineTimeEl.classList.add('input-error');
        if (typeof window.showToast === 'function') {
            window.showToast('Termin płatności za wysyłkę jest wymagany.', 'error');
        }
        return;
    }
    deadlineDateEl.classList.remove('input-error');
    deadlineTimeEl.classList.remove('input-error');

    // Pola to polski zegar ścienny — porównujemy chwile, nie strefę przeglądarki
    if (plWallToEpoch(`${deadlineDate}T${deadlineTime}`) <= Date.now()) {
        deadlineDateEl.classList.add('input-error');
        if (typeof window.showToast === 'function') {
            window.showToast('Termin płatności musi być w przyszłości.', 'error');
        }
        return;
    }
    const paymentDeadline = `${deadlineDate}T${deadlineTime}`;

    const trackingNumber = 'KB88900-RS' + trackingNum;
    const proxyOrderIds = polandOrderData.proxyOrders.map(o => o.id);

    const itemsPayload = polandOrderData.items.map((item, idx) => {
        const input = document.querySelector(`.shipping-value-input[data-item-index="${idx}"]`);
        const shippingCost = input ? (parseFloat(input.value) || 0) : 0;

        // incl_only_quantity dotyczy CAŁEGO zamówienia klienta i może przekraczać jego
        // sztuki w TEJ partii (rozjechany przypadek) — do liczenia album/incl w tej
        // partii bierzemy tylko część mieszczącą się w tej partii, inaczej album_qty
        // wyszedłby ujemny.
        const inclQty = item.clients.reduce(
            (s, c) => s + Math.min(c.incl_only_quantity || 0, c.quantity), 0);
        const payload = {
            proxy_order_item_id: item.proxy_order_item_id,
            shipping_cost: shippingCost,
            clients: item.clients.map(c => ({
                order_id: c.order_id,
                incl_only_quantity: c.incl_only_quantity || 0,
                // Ile z incl_only_quantity (pełnej wartości całego zamówienia) mieści się
                // w TEJ partii — to samo wyrażenie, którym liczymy inclQty do wyświetlenia,
                // żeby ekran i payload nigdy się nie rozjechały. Serwer używa tej liczby
                // do album_lacznie/incl_lacznie tej linijki, a incl_only_quantity dalej
                // zapisuje bez zmian na całym zamówieniu klienta.
                incl_w_partii: Math.min(c.incl_only_quantity || 0, c.quantity)
            }))
        };

        // Stawki wysyłamy tylko wtedy, gdy ktokolwiek bierze samo incl — inaczej
        // backend idzie starą ścieżką (jedna kwota dzielona po równo).
        if (inclQty > 0) {
            const box = document.querySelector(`.poland-rates[data-item-index="${idx}"]`);
            const albumInput = box.querySelector('[data-role="album-rate"]');
            const inclInput = box.querySelector('[data-role="incl-rate"]');
            payload.album_rate = parseValueOrPlaceholder(albumInput);
            payload.incl_rate = parseValueOrPlaceholder(inclInput);
        }
        return payload;
    });

    // Disable button
    const btn = document.getElementById('btnConfirmPolandOrder');
    btn.disabled = true;
    btn.textContent = 'Tworzenie zamówienia...';

    fetch('/admin/products/api/create-poland-order', {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': getCsrfToken()
        },
        body: JSON.stringify({
            proxy_order_ids: proxyOrderIds,
            shipping_cost_total: totalShipping,
            tracking_number: trackingNumber,
            items: itemsPayload,
            note: note,
            payment_deadline: paymentDeadline
        })
    })
    .then(handleFetchResponse)
    .then(data => {
        if (!data) return;
        if (data.success) {
            closePolandModal();
            if (typeof window.showToast === 'function') {
                window.showToast(`Zamówienie do Polski utworzone! Numer: ${data.order_number}`, 'success');
            }
            // Redirect to POLSKA tab
            setTimeout(() => {
                window.location.href = '/admin/products/stock-orders?tab=polska';
            }, 1000);
        } else {
            if (typeof window.showToast === 'function') {
                window.showToast('Błąd: ' + (data.error || 'Nieznany błąd'), 'error');
            }
            btn.disabled = false;
            btn.textContent = 'Potwierdz zamowienie';
        }
    })
    .catch(error => {
        console.error('Error creating Poland order:', error);
        if (typeof window.showToast === 'function') {
            window.showToast('Wystąpił błąd podczas tworzenia zamówienia', 'error');
        }
        btn.disabled = false;
        btn.textContent = 'Potwierdz zamowienie';
    });
}

/**
 * Initialize event listeners
 */
document.addEventListener('DOMContentLoaded', function() {
    console.log('DOMContentLoaded - Stock orders JS initialized');

    // Close Poland modal on overlay click
    const polandModal = document.getElementById('orderToPolandModal');
    if (polandModal) {
        polandModal.addEventListener('click', function(e) {
            if (e.target === polandModal) {
                closePolandModal();
            }
        });
    }

    // Clear validation error on input for tracking and total shipping
    ['polandTrackingNumber', 'totalShippingCost'].forEach(id => {
        const el = document.getElementById(id);
        if (el) {
            el.addEventListener('input', function() {
                this.classList.remove('input-error');
            });
        }
    });

    // Customs VAT modal - close on overlay click
    const customsVatModal = document.getElementById('customsVatModal');
    if (customsVatModal) {
        customsVatModal.addEventListener('click', function(e) {
            if (e.target === customsVatModal) {
                closeCustomsVatModal();
            }
        });
    }
});


// ==========================================
// Cło/VAT Modal Functions
// ==========================================

let customsVatData = {
    isBulk: false,
    orders: []
};

/**
 * Open Customs/VAT modal for a single Poland order
 */
function openCustomsVatModal(orderId) {
    customsVatData.isBulk = false;
    customsVatData.orders = [];

    const modal = document.getElementById('customsVatModal');
    const title = document.getElementById('customsVatModalTitle');
    const globalSection = document.getElementById('customsVatGlobalSection');
    const container = document.getElementById('customsVatItemsContainer');

    title.textContent = 'Edycja Cło/VAT';
    globalSection.style.display = 'flex';
    document.getElementById('customsVatGlobalGroup').style.display = '';   // paczka ma wiele pozycji
    container.innerHTML = '<div class="loading-spinner">Ładowanie danych...</div>';

    // Reset deadline fields
    const cdDate = document.getElementById('customsPaymentDeadlineDate');
    const cdTime = document.getElementById('customsPaymentDeadlineTime');
    if (cdDate) cdDate.value = '';
    if (cdTime) cdTime.value = '23:59';

    const hasCustomsToggle = document.getElementById('customsVatHasCustomsToggle');
    if (hasCustomsToggle) hasCustomsToggle.checked = true;   // domyślnie: z cłem
    toggleNoCustoms();

    modal.classList.add('active');
    document.body.style.overflow = 'hidden';

    fetch(`/admin/products/api/poland-order-customs/${orderId}`)
        .then(res => res.json())
        .then(data => {
            if (data.success) {
                customsVatData.orders = [{
                    order_id: data.order_id,
                    order_number: data.order_number,
                    items: data.items
                }];
                title.textContent = `Edycja Cło/VAT — ${data.order_number}`;
                renderCustomsVatItems();
            } else {
                container.innerHTML = `<div class="empty-state-small">Błąd: ${data.error}</div>`;
            }
        })
        .catch(err => {
            container.innerHTML = `<div class="empty-state-small">Błąd połączenia</div>`;
            console.error('Error fetching customs data:', err);
        });
}

/**
 * Open Customs/VAT modal for a single item within an order
 */
function openCustomsVatModalForItem(orderId, itemId) {
    customsVatData.isBulk = false;
    customsVatData.orders = [];

    const modal = document.getElementById('customsVatModal');
    const title = document.getElementById('customsVatModalTitle');
    const globalSection = document.getElementById('customsVatGlobalSection');
    const container = document.getElementById('customsVatItemsContainer');

    title.textContent = 'Edycja Cło/VAT';
    globalSection.style.display = 'flex';
    document.getElementById('customsVatGlobalGroup').style.display = 'none';  // jedna pozycja — "do wszystkich" bez sensu
    container.innerHTML = '<div class="loading-spinner">Ładowanie danych...</div>';

    const hasCustomsToggle = document.getElementById('customsVatHasCustomsToggle');
    if (hasCustomsToggle) hasCustomsToggle.checked = true;   // domyślnie: z cłem
    toggleNoCustoms();

    modal.classList.add('active');
    document.body.style.overflow = 'hidden';

    fetch(`/admin/products/api/poland-order-customs/${orderId}`)
        .then(res => res.json())
        .then(data => {
            if (data.success) {
                // Filter to only the target item
                const filteredItems = data.items.filter(item => item.id === itemId);
                customsVatData.orders = [{
                    order_id: data.order_id,
                    order_number: data.order_number,
                    items: filteredItems
                }];
                const itemName = filteredItems.length > 0 ? filteredItems[0].product_name : '';
                title.textContent = `Edycja Cło/VAT — ${itemName}`;
                renderCustomsVatItems();
            } else {
                container.innerHTML = `<div class="empty-state-small">Błąd: ${data.error}</div>`;
            }
        })
        .catch(err => {
            container.innerHTML = `<div class="empty-state-small">Błąd połączenia</div>`;
            console.error('Error fetching customs data:', err);
        });
}

/**
 * Open Customs/VAT modal for multiple selected Poland orders (bulk)
 */
function openBulkCustomsVatModal() {
    const checkedBoxes = document.querySelectorAll('.poland-checkbox:checked');
    if (checkedBoxes.length === 0) {
        if (typeof window.showToast === 'function') window.showToast('Zaznacz zamówienia Polska', 'warning');
        return;
    }

    customsVatData.isBulk = true;
    customsVatData.orders = [];

    const orderIds = Array.from(checkedBoxes).map(cb => parseInt(cb.value));

    const modal = document.getElementById('customsVatModal');
    const title = document.getElementById('customsVatModalTitle');
    const globalSection = document.getElementById('customsVatGlobalSection');
    const container = document.getElementById('customsVatItemsContainer');

    title.textContent = `Edycja Cło/VAT — ${orderIds.length} zamówień`;
    globalSection.style.display = 'flex';
    document.getElementById('customsVatGlobalGroup').style.display = '';
    document.getElementById('customsVatGlobalPercent').value = '';
    container.innerHTML = '<div class="loading-spinner">Ładowanie danych...</div>';

    const hasCustomsToggle = document.getElementById('customsVatHasCustomsToggle');
    if (hasCustomsToggle) hasCustomsToggle.checked = true;   // domyślnie: z cłem
    toggleNoCustoms();

    modal.classList.add('active');
    document.body.style.overflow = 'hidden';

    fetch('/admin/products/api/poland-orders-customs-bulk', {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': getCsrfToken()
        },
        body: JSON.stringify({ order_ids: orderIds })
    })
        .then(res => res.json())
        .then(data => {
            if (data.success) {
                customsVatData.orders = data.orders;
                renderCustomsVatItems();
            } else {
                container.innerHTML = `<div class="empty-state-small">Błąd: ${data.error}</div>`;
            }
        })
        .catch(err => {
            container.innerHTML = `<div class="empty-state-small">Błąd połączenia</div>`;
            console.error('Error fetching bulk customs data:', err);
        });
}

/**
 * Close Customs/VAT modal
 */
function closeCustomsVatModal() {
    const modal = document.getElementById('customsVatModal');
    if (modal && modal.classList.contains('active')) {
        modal.classList.add('closing');
        setTimeout(() => {
            modal.classList.remove('active', 'closing');
            document.body.style.overflow = '';
        }, 350);
    }
}

/**
 * Render items inside the Customs/VAT modal
 */
function renderCustomsVatItems() {
    const container = document.getElementById('customsVatItemsContainer');
    let html = '';

    customsVatData.orders.forEach((order, orderIdx) => {
        if (customsVatData.isBulk || customsVatData.orders.length > 1) {
            html += `<div class="customs-vat-order-header">
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                    <path d="M6 2L3 6v14a2 2 0 002 2h14a2 2 0 002-2V6l-3-4z"></path>
                    <line x1="3" y1="6" x2="21" y2="6"></line>
                    <path d="M16 10a4 4 0 01-8 0"></path>
                </svg>
                ${order.order_number}
            </div>`;
        }

        html += `<table class="customs-vat-table">
            <thead>
                <tr>
                    <th>Produkt</th>
                    <th class="text-right">Cena sprzedaży</th>
                    <th class="text-center">Ilość</th>
                    <th class="text-right">Wartość</th>
                    <th class="text-center">Cło/VAT %</th>
                    <th class="text-right">Kwota Cło/VAT</th>
                </tr>
            </thead>
            <tbody>`;

        order.items.forEach(item => {
            const productValue = item.product_value;
            const currentAmount = item.customs_vat_amount || 0;
            const currentPercent = item.customs_vat_percentage || 0;

            html += `<tr data-item-id="${item.id}" data-product-value="${productValue}">
                <td class="customs-vat-product-cell">
                    <div class="customs-vat-product">
                        ${item.product_image
                            ? `<img src="${item.product_image}" alt="${item.product_name}" class="product-thumb-compact">`
                            : `<div class="product-thumb-compact product-thumb-placeholder">
                                <svg width="14" height="14" viewBox="0 0 16 16" fill="currentColor">
                                    <path d="M6.002 5.5a1.5 1.5 0 11-3 0 1.5 1.5 0 013 0z"></path>
                                    <path d="M2.002 1a2 2 0 00-2 2v10a2 2 0 002 2h12a2 2 0 002-2V3a2 2 0 00-2-2h-12zm12 1a1 1 0 011 1v6.5l-3.777-1.947a.5.5 0 00-.577.093l-3.71 3.71-2.66-1.772a.5.5 0 00-.63.062L1.002 12V3a1 1 0 011-1h12z"></path>
                                </svg>
                              </div>`
                        }
                        <span class="customs-vat-product-name">${item.product_name}</span>
                    </div>
                </td>
                <td class="text-right text-nowrap">${item.unit_value.toFixed(2)} zł</td>
                <td class="text-center">${item.quantity}</td>
                <td class="text-right text-nowrap font-semibold">${productValue.toFixed(2)} zł</td>
                <td class="text-center">
                    <div class="customs-vat-percent-wrapper">
                        <input type="number" class="form-control customs-vat-percent-input"
                               data-item-id="${item.id}"
                               value="${currentPercent > 0 ? currentPercent : ''}"
                               min="0" max="100" step="0.01"
                               placeholder="0"
                               oninput="calculateCustomsAmount(this)">
                        <span class="input-suffix">%</span>
                    </div>
                </td>
                <td class="text-right text-nowrap customs-vat-amount-cell" data-item-id="${item.id}">
                    ${currentAmount.toFixed(2)} zł
                </td>
            </tr>`;
        });

        html += `</tbody></table>`;
    });

    container.innerHTML = html;
    updateCustomsVatTotal();

    // Pozycje powstają asynchronicznie (dopiero po odpowiedzi serwera), więc mogły
    // nie istnieć w momencie, gdy administratorka przełączała "z cłem" / "bez cła".
    // Wymuszamy tu ponowne zastosowanie aktualnego stanu przełącznika do świeżo
    // wyrenderowanych pól, żeby interfejs nie kłamał o swoim stanie.
    toggleNoCustoms();
}

/**
 * Calculate customs amount when % input changes
 */
function calculateCustomsAmount(input) {
    const row = input.closest('tr');
    const productValue = parseFloat(row.dataset.productValue) || 0;
    const percentage = parseFloat(input.value) || 0;
    const amount = (productValue * percentage / 100);
    const amountCell = row.querySelector('.customs-vat-amount-cell');

    amountCell.textContent = amount.toFixed(2) + ' zł';
    updateCustomsVatTotal();
}

/**
 * Update total customs/VAT sum in modal footer
 */
function updateCustomsVatTotal() {
    let total = 0;
    document.querySelectorAll('#customsVatItemsContainer .customs-vat-amount-cell').forEach(cell => {
        total += parseFloat(cell.textContent) || 0;
    });
    document.getElementById('customsVatTotalAmount').textContent = total.toFixed(2) + ' zł';
}

/**
 * Przełącznik "z cłem/VAT" ↔ "bez cła/VAT".
 * Zaznaczony = zamówienie ma cło (stan domyślny).
 * Odznaczony = bez cła: pola % zablokowane i wyzerowane, termin płatności zbędny.
 */
function toggleNoCustoms() {
    const toggle = document.getElementById('customsVatHasCustomsToggle');
    const hasCustoms = toggle ? toggle.checked : true;

    const label = document.getElementById('customsVatToggleLabel');
    if (label) {
        label.textContent = hasCustoms
            ? 'Zamówienie z cłem/VAT'
            : 'Bez cła/VAT — podatek nie będzie doliczany';
    }

    // Przy "bez cła" znika cały wiersz z polami — ani procent, ani termin
    // nie mają wtedy zastosowania, a wyszarzone pola tylko zajmowałyby miejsce.
    const fieldsRow = document.getElementById('customsVatFieldsRow');
    if (fieldsRow) fieldsRow.style.display = hasCustoms ? '' : 'none';

    const globalPercent = document.getElementById('customsVatGlobalPercent');
    if (globalPercent) {
        globalPercent.disabled = !hasCustoms;
        if (!hasCustoms) globalPercent.value = '';
    }

    document.querySelectorAll('#customsVatItemsContainer .customs-vat-percent-input').forEach(input => {
        input.disabled = !hasCustoms;
        if (!hasCustoms) {
            input.value = '';
            calculateCustomsAmount(input);
        }
    });
}

/**
 * Apply global % to all products in the modal
 */
function applyGlobalCustomsPercentage() {
    const globalPercent = parseFloat(document.getElementById('customsVatGlobalPercent').value);
    if (isNaN(globalPercent) || globalPercent < 0) {
        if (typeof window.showToast === 'function') window.showToast('Wpisz poprawny procent', 'warning');
        return;
    }

    document.querySelectorAll('#customsVatItemsContainer .customs-vat-percent-input').forEach(input => {
        input.value = globalPercent;
        calculateCustomsAmount(input);
    });
}

/**
 * Save customs/VAT data to backend
 */
function saveCustomsVat() {
    const items = [];
    document.querySelectorAll('#customsVatItemsContainer tr[data-item-id]').forEach(row => {
        const itemId = parseInt(row.dataset.itemId);
        const percentInput = row.querySelector('.customs-vat-percent-input');
        const raw = (percentInput.value || '').trim();
        // Puste pole % = BRAK DECYZJI, a nie "0% = bez podatku". Wysyłamy null,
        // a serwer (modules/products/routes.py, update_poland_customs_vat)
        // pomija taką pozycję — zachowuje jej dotychczasową stawkę.
        // Bez tego pusty wiersz w modalu zbiorczym zapisałby 0 i skasowałby
        // etap Cło/VAT na zamówieniach klientów z tym produktem.
        const parsed = parseFloat(raw);
        const percentage = (raw === '' || isNaN(parsed)) ? null : parsed;

        items.push({
            poland_order_item_id: itemId,
            customs_vat_percentage: percentage
        });
    });

    if (items.length === 0) {
        if (typeof window.showToast === 'function') window.showToast('Brak danych do zapisania', 'warning');
        return;
    }

    // Tryb "bez cła/VAT": termin płatności nie jest potrzebny
    const hasCustomsToggle = document.getElementById('customsVatHasCustomsToggle');
    const noCustoms = hasCustomsToggle ? !hasCustomsToggle.checked : false;

    const cdDateEl = document.getElementById('customsPaymentDeadlineDate');
    const cdTimeEl = document.getElementById('customsPaymentDeadlineTime');
    let customsPaymentDeadline = null;

    if (!noCustoms) {
        const cdDate = cdDateEl.value;
        const cdTime = cdTimeEl.value;

        if (!cdDate || !cdTime) {
            if (!cdDate) cdDateEl.classList.add('input-error');
            if (!cdTime) cdTimeEl.classList.add('input-error');
            if (typeof window.showToast === 'function') window.showToast('Termin płatności za Cło/VAT jest wymagany.', 'error');
            return;
        }
        cdDateEl.classList.remove('input-error');
        cdTimeEl.classList.remove('input-error');

        // Pola to polski zegar ścienny — porównujemy chwile, nie strefę przeglądarki
        if (plWallToEpoch(`${cdDate}T${cdTime}`) <= Date.now()) {
            cdDateEl.classList.add('input-error');
            if (typeof window.showToast === 'function') window.showToast('Termin płatności musi być w przyszłości.', 'error');
            return;
        }
        customsPaymentDeadline = `${cdDate}T${cdTime}`;
    } else {
        cdDateEl.classList.remove('input-error');
        cdTimeEl.classList.remove('input-error');
    }

    fetch('/admin/products/api/update-poland-customs-vat', {
        method: 'PUT',
        headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': getCsrfToken()
        },
        body: JSON.stringify({
            items: items,
            customs_payment_deadline: customsPaymentDeadline,
            no_customs: noCustoms
        })
    })
        .then(res => res.json())
        .then(data => {
            if (data.success) {
                // Update DOM - per-item amounts in main table
                if (data.updated_items) {
                    data.updated_items.forEach(item => {
                        const amountSpan = document.querySelector(`.poland-item-customs-amount[data-item-id="${item.id}"]`);
                        if (amountSpan) {
                            amountSpan.textContent = item.customs_vat_amount.toFixed(2) + ' zł';
                        }
                    });
                }

                // Update DOM - order totals in main table
                if (data.updated_orders) {
                    data.updated_orders.forEach(order => {
                        const customsCell = document.querySelector(`.poland-customs-cost-cell[data-order-id="${order.order_id}"]`);
                        const productValueCell = document.querySelector(`.poland-product-value-cell[data-order-id="${order.order_id}"]`);
                        const totalCell = document.querySelector(`.poland-total-amount-cell[data-order-id="${order.order_id}"]`);

                        if (customsCell) customsCell.textContent = order.customs_cost.toFixed(2) + ' PLN';
                        if (productValueCell) productValueCell.textContent = order.product_value.toFixed(2) + ' PLN';
                        if (totalCell) totalCell.textContent = order.total_amount.toFixed(2) + ' PLN';

                        // Update data-amount attribute for sorting
                        const row = document.querySelector(`#poland-order-row-${order.order_id}`);
                        if (row) row.dataset.amount = order.total_amount;
                    });
                }

                closeCustomsVatModal();
                if (typeof window.showToast === 'function') window.showToast('Cło/VAT zapisane pomyślnie', 'success');
            } else {
                // Komunikat o blokadzie wylicza numery zamówień — daj czas na przeczytanie
                if (typeof window.showToast === 'function') window.showToast('Błąd: ' + data.error, 'error', 12000);
            }
        })
        .catch(err => {
            console.error('Error saving customs/VAT:', err);
            if (typeof window.showToast === 'function') window.showToast('Błąd połączenia z serwerem', 'error');
        });
}

// ============================================
// Fetch helper with CSRF token and JSON handling
// ============================================

/**
 * Fetch helper with CSRF token and JSON handling
 */
async function apiFetch(url, { method = 'GET', body = null } = {}) {
    const headers = { 'Content-Type': 'application/json' };
    const csrfToken = getCsrfToken();
    if (csrfToken) headers['X-CSRFToken'] = csrfToken;
    const options = { method, headers };
    if (body) options.body = JSON.stringify(body);
    const response = await fetch(url, options);
    return handleFetchResponse(response);
}

// ============================================
// TAB_CONFIG — shared configuration for Proxy & Polska tabs
// ============================================

const TAB_CONFIG = {
    proxy: {
        tableId: 'proxyOrdersTable',
        checkboxClass: 'order-checkbox',
        selectAllId: 'selectAllOrders',
        statusDropdownId: 'statusMultiSelect',
        statusTextId: 'statusSelectText',
        filterIds: {
            orderNumber: 'filterOrderNumber',
            dateFrom: 'filterDateFrom',
            dateTo: 'filterDateTo',
            tracking: null
        },
        rowIdPrefix: 'order-row',
        statusEndpoint: id => `/admin/products/proxy-orders/${id}/status`,
        deleteEndpoint: id => `/admin/products/proxy-orders/${id}/delete`,
        statusLabels: {
            zamowiono: 'Zamówiono',
            dostarczone_do_proxy: 'Dostarczone do Proxy',
            anulowane: 'Anulowane'
        },
        statusDropdownPrefix: 'status-dropdown',
        dateUpdateSelector: null,
        dateUpdateCellIndex: 4
    },
    polska: {
        tableId: 'polandOrdersTable',
        checkboxClass: 'poland-checkbox',
        selectAllId: 'selectAllPolandOrders',
        statusDropdownId: 'statusMultiSelectPoland',
        statusTextId: 'statusSelectTextPoland',
        filterIds: {
            orderNumber: 'filterOrderNumberPoland',
            dateFrom: 'filterDateFromPoland',
            dateTo: 'filterDateToPoland',
            tracking: 'filterTrackingPoland'
        },
        rowIdPrefix: 'poland-order-row',
        statusEndpoint: id => `/admin/products/poland-orders/${id}/status`,
        deleteEndpoint: id => `/admin/products/poland-orders/${id}/delete`,
        statusLabels: {
            zamowione: 'Zamówione',
            urzad_celny: 'Urząd celny',
            dostarczone_gom: 'Dostarczone GOM',
            anulowane: 'Anulowane'
        },
        statusDropdownPrefix: 'poland-status-dropdown',
        dateUpdateSelector: '.poland-date-secondary',
        dateUpdateCellIndex: null
    },
    archiwum: {
        tableId: 'archiwumOrdersTable',
        checkboxClass: 'archiwum-checkbox',
        selectAllId: 'selectAllArchiwumOrders',
        statusDropdownId: 'statusMultiSelectArchiwum',
        statusTextId: 'statusSelectTextArchiwum',
        filterIds: {
            orderNumber: 'filterOrderNumberArchiwum',
            dateFrom: 'filterDateFromArchiwum',
            dateTo: 'filterDateToArchiwum',
            tracking: 'filterTrackingArchiwum'
        },
        rowIdPrefix: 'archiwum-order-row',
        statusEndpoint: null,
        deleteEndpoint: null,
        statusLabels: {
            zamowione: 'Zamówione',
            urzad_celny: 'Urząd celny',
            dostarczone_gom: 'Dostarczone GOM',
            anulowane: 'Anulowane'
        },
        statusDropdownPrefix: null,
        dateUpdateSelector: '.poland-date-secondary',
        dateUpdateCellIndex: null
    }
};

// Filtry zakładek obsługuje serwer — patrz js/components/server-filters.js
// oraz formularze GET w admin/warehouse/macros/stock_orders_macros.html.









// ============================================
// Unified Checkbox & Select All Functions
// ============================================

function _toggleSelectAll(tab, selectAllCheckbox) {
    const config = TAB_CONFIG[tab];
    const table = document.getElementById(config.tableId);
    if (!table) return;
    const visibleRows = table.querySelectorAll('tbody tr:not([style*="display: none"])');

    visibleRows.forEach(row => {
        const cb = row.querySelector(`.${config.checkboxClass}`);
        if (cb) {
            cb.checked = selectAllCheckbox.checked;
            row.classList.toggle('selected', selectAllCheckbox.checked);
        }
    });

    updateBulkActionsModal();
}

function toggleSelectAll(selectAllCheckbox) { _toggleSelectAll('proxy', selectAllCheckbox); }
function toggleSelectAllPoland(selectAllCheckbox) { _toggleSelectAll('polska', selectAllCheckbox); }

function _handleCheckboxChange(tab) {
    const checkbox = event.target;
    const row = checkbox.closest('tr');
    row.classList.toggle('selected', checkbox.checked);

    _updateSelectAllState(tab);
    updateBulkActionsModal();
}

function handleCheckboxChange() { _handleCheckboxChange('proxy'); }
function handleCheckboxChangePoland() { _handleCheckboxChange('polska'); }

function _updateSelectAllState(tab) {
    const config = TAB_CONFIG[tab];
    const selectAll = document.getElementById(config.selectAllId);
    if (!selectAll) return;

    const table = document.getElementById(config.tableId);
    if (!table) return;
    const visibleRows = table.querySelectorAll('tbody tr:not([style*="display: none"])');
    const checkboxes = Array.from(visibleRows).map(row => row.querySelector(`.${config.checkboxClass}`)).filter(cb => cb);

    const allChecked = checkboxes.length > 0 && checkboxes.every(cb => cb.checked);
    const someChecked = checkboxes.some(cb => cb.checked);

    selectAll.checked = allChecked;
    selectAll.indeterminate = someChecked && !allChecked;
}

function updateSelectAllState() { _updateSelectAllState('proxy'); }
function updateSelectAllStatePoland() { _updateSelectAllState('polska'); }

// ============================================
// Unified Status Dropdown Functions
// ============================================

function _toggleStatusDropdown(tab, orderId) {
    const config = TAB_CONFIG[tab];
    const prefix = config.statusDropdownPrefix;
    const dropdownId = `${prefix}-${orderId}`;

    const allDropdowns = document.querySelectorAll(`[id^="${prefix}-"]`);
    allDropdowns.forEach(d => {
        if (d.id !== dropdownId) d.style.display = 'none';
    });

    const dropdown = document.getElementById(dropdownId);
    if (!dropdown) return;

    const fnName = tab === 'proxy' ? 'toggleStatusDropdown' : 'togglePolandStatusDropdown';
    const button = document.querySelector(`[onclick="${fnName}(${orderId})"]`);
    if (!button) return;

    if (dropdown.style.display === 'none' || !dropdown.style.display) {
        if (dropdown.parentElement !== document.body) {
            document.body.appendChild(dropdown);
        }

        const rect = button.getBoundingClientRect();
        const dropdownHeight = 280;
        const viewportHeight = window.innerHeight;
        const viewportWidth = window.innerWidth;

        let top = (rect.bottom + dropdownHeight > viewportHeight) ? rect.top - dropdownHeight - 4 : rect.bottom + 4;
        let left = rect.left;
        if (left + 180 > viewportWidth) left = viewportWidth - 180 - 16;

        dropdown.style.position = 'fixed';
        dropdown.style.top = `${top}px`;
        dropdown.style.left = `${left}px`;
        dropdown.style.display = 'block';
    } else {
        dropdown.style.display = 'none';
    }
}

function toggleStatusDropdown(orderId) { _toggleStatusDropdown('proxy', orderId); }
function togglePolandStatusDropdown(orderId) { _toggleStatusDropdown('polska', orderId); }

// ============================================
// Unified Status Change Function
// ============================================

function _changeOrderStatus(tab, orderId, newStatus) {
    const config = TAB_CONFIG[tab];

    const dropdown = document.getElementById(`${config.statusDropdownPrefix}-${orderId}`);
    if (dropdown) dropdown.style.display = 'none';

    fetch(config.statusEndpoint(orderId), {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrfToken() },
        body: JSON.stringify({ status: newStatus })
    })
    .then(handleFetchResponse)
    .then(data => {
        if (!data) return;
        if (data.success) {
            const row = document.getElementById(`${config.rowIdPrefix}-${orderId}`);
            if (row) {
                const button = row.querySelector('.status-badge-button');
                if (button) {
                    button.className = `status-badge-button badge-${newStatus}`;
                    button.childNodes[0].textContent = (config.statusLabels[newStatus] || newStatus) + ' ';
                }
                row.dataset.status = newStatus;

                // Update date display
                const formattedDate = formatPlDateTime(new Date());

                if (config.dateUpdateSelector) {
                    const dateEl = row.querySelector(config.dateUpdateSelector);
                    if (dateEl) {
                        dateEl.textContent = formattedDate;
                        dateEl.style.transition = 'background-color 0.3s';
                        dateEl.style.backgroundColor = 'rgba(249, 115, 22, 0.15)';
                        setTimeout(() => { dateEl.style.backgroundColor = ''; }, 1000);
                    }
                } else if (config.dateUpdateCellIndex !== null) {
                    const cells = row.querySelectorAll('td');
                    const cell = cells[config.dateUpdateCellIndex];
                    if (cell) {
                        cell.textContent = formattedDate;
                        cell.className = 'text-muted';
                        cell.style.transition = 'background-color 0.3s';
                        cell.style.backgroundColor = 'rgba(90, 24, 154, 0.15)';
                        setTimeout(() => { cell.style.backgroundColor = ''; }, 1000);
                    }
                }

                row.dataset.statusChanged = Math.floor(now.getTime() / 1000);
            }

            if (typeof window.showToast === 'function') {
                window.showToast(data.message || 'Status zamówienia zmieniony', 'success');
            }

            // Powiadomienie o wysłanych emailach do klientów
            if (data.emails_sent > 0 && typeof window.showToast === 'function') {
                const emailMsg = data.emails_sent === 1
                    ? 'Wysłano email do klienta o zmianie statusu zamówienia'
                    : `Wysłano email do ${data.emails_sent} klientów o zmianie statusu zamówienia`;
                window.showToast(emailMsg, 'info');
            }
        } else {
            if (typeof window.showToast === 'function') window.showToast('Błąd: ' + data.error, 'error');
        }
    })
    .catch(error => {
        console.error('Status change error:', error);
        if (typeof window.showToast === 'function') window.showToast('Wystąpił błąd podczas zmiany statusu', 'error');
    });
}

function changeOrderStatus(orderId, newStatus) { _changeOrderStatus('proxy', orderId, newStatus); }
function changePolandOrderStatus(orderId, newStatus) { _changeOrderStatus('polska', orderId, newStatus); }

// ============================================
// Unified Delete Functions
// ============================================

function _deleteOrder(tab, orderId) {
    const config = TAB_CONFIG[tab];
    const label = tab === 'polska' ? 'POLSKA' : '';
    if (!confirm(`Czy na pewno chcesz usunąć to zamówienie${label ? ' ' + label : ''}?\n\nTa operacja jest nieodwracalna.`)) return;

    fetch(config.deleteEndpoint(orderId), {
        method: 'DELETE',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrfToken() }
    })
    .then(handleFetchResponse)
    .then(data => {
        if (!data) return;
        if (data.success) {
            if (typeof window.showToast === 'function') window.showToast(`Zamówienie${label ? ' ' + label : ''} zostało usunięte`, 'success');
            setTimeout(() => { window.location.reload(); }, 500);
        } else {
            if (typeof window.showToast === 'function') window.showToast('Błąd: ' + data.error, 'error');
        }
    })
    .catch(error => {
        console.error('Delete error:', error);
        if (typeof window.showToast === 'function') window.showToast('Wystąpił błąd podczas usuwania zamówienia', 'error');
    });
}

// ============================================
// Podział partii Polska
// ============================================

const splitState = {
    orderId: null,
    numer: '',
    pozycje: [],           // [{id, nazwa, rozmiar, ilosc, wartosc_zakupu}]
    zaznaczone: new Set(), // id pozycji idących do nowej partii
    wysylkaRazem: 0,
    cloRazem: 0,
    recznaEdycja: false,   // po ręcznej zmianie kwoty przestajemy nadpisywać propozycję
};

function openSplitPolandOrderModal(orderId) {
    const modal = document.getElementById('splitPolandOrderModal');
    const container = document.getElementById('splitItemsContainer');

    splitState.orderId = orderId;
    splitState.pozycje = [];
    splitState.zaznaczone = new Set();
    splitState.recznaEdycja = false;

    container.innerHTML = '<div class="loading-spinner">Ładowanie danych...</div>';
    document.getElementById('splitConfirmBtn').disabled = true;
    document.getElementById('splitSumaInfo').hidden = true;
    modal.classList.add('active');

    fetch(`/admin/products/api/poland-orders/${orderId}/split-preview`)
        .then(handleFetchResponse)
        .then(data => {
            if (!data || !data.success) return;
            splitState.numer = data.numer;
            splitState.pozycje = data.pozycje;
            splitState.wysylkaRazem = data.shipping_cost;
            splitState.cloRazem = data.customs_cost;
            document.getElementById('splitModalTitle').textContent = `Podział partii ${data.numer}`;
            renderSplitItems();
            splitAktualizujLicznik();
            splitPrzeliczPropozycje();
        })
        .catch(error => {
            console.error('Split preview error:', error);
            container.innerHTML = '<div class="split-hint">Nie udało się wczytać pozycji.</div>';
        });
}

function closeSplitPolandOrderModal() {
    const modal = document.getElementById('splitPolandOrderModal');
    if (modal && modal.classList.contains('active')) {
        modal.classList.add('closing');
        setTimeout(() => {
            modal.classList.remove('active', 'closing');
        }, 200);
    }
}

function renderSplitItems() {
    const container = document.getElementById('splitItemsContainer');
    if (!splitState.pozycje.length) {
        container.innerHTML = '<div class="split-hint">Ta partia nie ma pozycji.</div>';
        return;
    }

    container.innerHTML = splitState.pozycje.map(poz => {
        const rozmiar = poz.rozmiar ? ` (${escapeHtml(poz.rozmiar)})` : '';
        return `
            <label class="split-item-row">
                <input type="checkbox" value="${poz.id}" onchange="splitPrzelacz(${poz.id}, this.checked)">
                <span class="split-item-name">${escapeHtml(poz.nazwa)}${rozmiar}</span>
                <span class="split-item-qty">${poz.ilosc} szt.</span>
            </label>
        `;
    }).join('');
}

function splitPrzelacz(itemId, zaznaczony) {
    if (zaznaczony) {
        splitState.zaznaczone.add(itemId);
    } else {
        splitState.zaznaczone.delete(itemId);
    }
    splitAktualizujLicznik();
    splitPrzeliczPropozycje();
}

function splitAktualizujLicznik() {
    const idzie = splitState.pozycje.filter(p => splitState.zaznaczone.has(p.id));
    const zostaje = splitState.pozycje.filter(p => !splitState.zaznaczone.has(p.id));
    const sztuk = lista => lista.reduce((suma, p) => suma + p.ilosc, 0);

    document.getElementById('splitCounter').textContent =
        `Zostaje w ${splitState.numer}: ${zostaje.length} poz., ${sztuk(zostaje)} szt. · ` +
        `Do nowej partii: ${idzie.length} poz., ${sztuk(idzie)} szt.`;

    // Musi zostać przynajmniej jedna pozycja i przynajmniej jedna musi wyjść.
    document.getElementById('splitConfirmBtn').disabled =
        idzie.length === 0 || zostaje.length === 0;
}

function splitPrzeliczPropozycje() {
    if (splitState.recznaEdycja) {
        splitSprawdzSume();
        return;
    }

    const sztukRazem = splitState.pozycje.reduce((suma, p) => suma + p.ilosc, 0);
    const sztukNowa = splitState.pozycje
        .filter(p => splitState.zaznaczone.has(p.id))
        .reduce((suma, p) => suma + p.ilosc, 0);
    const udzial = sztukRazem > 0 ? sztukNowa / sztukRazem : 0;

    const podziel = (razem) => {
        const nowa = Math.round(razem * udzial * 100) / 100;
        return [Math.round((razem - nowa) * 100) / 100, nowa];
    };

    const [wysylkaStara, wysylkaNowa] = podziel(splitState.wysylkaRazem);
    const [cloStare, cloNowe] = podziel(splitState.cloRazem);

    document.getElementById('splitShippingStara').value = wysylkaStara.toFixed(2);
    document.getElementById('splitShippingNowa').value = wysylkaNowa.toFixed(2);
    document.getElementById('splitCustomsStara').value = cloStare.toFixed(2);
    document.getElementById('splitCustomsNowa').value = cloNowe.toFixed(2);

    splitSprawdzSume();
}

function splitOznaczRecznaEdycje() {
    splitState.recznaEdycja = true;
    splitSprawdzSume();
}

function splitSprawdzSume() {
    const licz = id => parseFloat(document.getElementById(id).value || '0') || 0;
    const info = document.getElementById('splitSumaInfo');

    const wysylkaPo = licz('splitShippingStara') + licz('splitShippingNowa');
    const cloPo = licz('splitCustomsStara') + licz('splitCustomsNowa');

    const komunikaty = [];
    if (Math.abs(wysylkaPo - splitState.wysylkaRazem) >= 0.01) {
        komunikaty.push(`Wysyłka: suma obu partii to ${wysylkaPo.toFixed(2)} zł, przed podziałem było ${splitState.wysylkaRazem.toFixed(2)} zł.`);
    }
    if (Math.abs(cloPo - splitState.cloRazem) >= 0.01) {
        komunikaty.push(`Cło/VAT: suma obu partii to ${cloPo.toFixed(2)} zł, przed podziałem było ${splitState.cloRazem.toFixed(2)} zł.`);
    }

    info.textContent = komunikaty.join(' ');
    info.hidden = komunikaty.length === 0;
}

function submitSplitPolandOrder() {
    const idzie = splitState.pozycje.filter(p => splitState.zaznaczone.has(p.id));
    if (!idzie.length) return;

    const sztuk = idzie.reduce((suma, p) => suma + p.ilosc, 0);
    const pytanie = `Wydzielić ${idzie.length} poz. (${sztuk} szt.) z ${splitState.numer} do nowej partii?\n\n`
        + 'Kwoty u klientów nie zmienią się i nie pójdą żadne maile.';
    if (!confirm(pytanie)) return;

    const przycisk = document.getElementById('splitConfirmBtn');
    przycisk.disabled = true;

    // Świadomie bez handleFetchResponse: on każdy status 400 zamienia na „sesja
    // wygasła" i przeładowuje stronę, więc komunikaty walidacyjne (400/409) nigdy
    // nie dotarłyby do użytkownika.
    fetch(`/admin/products/api/poland-orders/${splitState.orderId}/split`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrfToken() },
        body: JSON.stringify({
            item_ids: idzie.map(p => p.id),
            shipping_cost_stara: document.getElementById('splitShippingStara').value || '0',
            shipping_cost_nowa: document.getElementById('splitShippingNowa').value || '0',
            customs_cost_stara: document.getElementById('splitCustomsStara').value || '0',
            customs_cost_nowa: document.getElementById('splitCustomsNowa').value || '0',
        }),
    })
        .then(response => response.json().then(data => ({ ok: response.ok, data })))
        .then(({ ok, data }) => {
            if (ok && data.success) {
                if (typeof window.showToast === 'function') window.showToast(data.message, 'success');
                setTimeout(() => { window.location.reload(); }, 500);
                return;
            }
            przycisk.disabled = false;
            if (typeof window.showToast === 'function') {
                window.showToast(data.error || 'Nie udało się podzielić partii', 'error');
            }
        })
        .catch(error => {
            console.error('Split error:', error);
            przycisk.disabled = false;
            if (typeof window.showToast === 'function') {
                window.showToast('Wystąpił błąd podczas dzielenia partii', 'error');
            }
        });
}

// ============================================
// Terminy płatności partii Polska
// ============================================

const deadlinesState = { orderId: null, e2: '', e3: '', bezCla: false };

function openDeadlinesModal(orderId, btn) {
    deadlinesState.orderId = orderId;
    deadlinesState.e2 = btn.dataset.e2 || '';
    deadlinesState.e3 = btn.dataset.e3 || '';
    deadlinesState.bezCla = btn.dataset.bezCla === '1';

    document.getElementById('deadlinesModalTitle').textContent = `Terminy płatności ${btn.dataset.numer || ''}`.trim();
    document.getElementById('deadlinesE2').value = deadlinesState.e2;
    const e3 = document.getElementById('deadlinesE3');
    e3.value = deadlinesState.e3;
    e3.disabled = deadlinesState.bezCla;
    document.getElementById('deadlinesE3Note').hidden = !deadlinesState.bezCla;
    document.getElementById('deadlinesSaveBtn').disabled = false;
    document.getElementById('deadlinesModal').classList.add('active');
}

function closeDeadlinesModal() {
    const modal = document.getElementById('deadlinesModal');
    if (modal && modal.classList.contains('active')) {
        modal.classList.add('closing');
        setTimeout(() => { modal.classList.remove('active', 'closing'); }, 200);
    }
}

function submitDeadlines() {
    const e2 = document.getElementById('deadlinesE2').value;
    const e3 = document.getElementById('deadlinesE3').value;
    const body = {};
    if (e2 !== deadlinesState.e2) body.payment_deadline = e2;
    if (!deadlinesState.bezCla && e3 !== deadlinesState.e3) body.customs_payment_deadline = e3;

    if (!Object.keys(body).length) {
        closeDeadlinesModal();
        return;
    }

    const przycisk = document.getElementById('deadlinesSaveBtn');
    przycisk.disabled = true;

    // Bez handleFetchResponse (jak przy podziale) — inaczej 400 z walidacji
    // zostałby zamieniony na „sesja wygasła".
    fetch(`/admin/products/api/poland-orders/${deadlinesState.orderId}/deadlines`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrfToken() },
        body: JSON.stringify(body),
    })
        .then(response => response.json().then(data => ({ ok: response.ok, data })))
        .then(({ ok, data }) => {
            if (ok && data.success) {
                if (typeof window.showToast === 'function') {
                    window.showToast(`Zapisano. Maile do klientek: ${data.mails}`, 'success');
                }
                setTimeout(() => { window.location.reload(); }, 800);
                return;
            }
            przycisk.disabled = false;
            if (typeof window.showToast === 'function') {
                window.showToast(data.error || 'Nie udało się zapisać terminów', 'error');
            }
        })
        .catch(error => {
            console.error('Deadlines error:', error);
            przycisk.disabled = false;
            if (typeof window.showToast === 'function') {
                window.showToast('Wystąpił błąd podczas zapisu terminów', 'error');
            }
        });
}

function deleteOrder(orderId) { _deleteOrder('proxy', orderId); }
function deletePolandOrder(orderId) { _deleteOrder('polska', orderId); }

function _bulkDeleteOrders(tab) {
    const config = TAB_CONFIG[tab];
    const label = tab === 'polska' ? ' POLSKA' : '';
    const orderIds = getSelectedOrderIds();
    if (orderIds.length === 0) return;

    if (!confirm(`Czy na pewno chcesz usunąć ${orderIds.length} zamówień${label}?\n\nTa operacja jest nieodwracalna.`)) return;

    let completed = 0, errors = 0;

    orderIds.forEach(orderId => {
        fetch(config.deleteEndpoint(orderId), {
            method: 'DELETE',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrfToken() }
        })
        .then(handleFetchResponse)
        .then(data => {
            if (!data) return;
            completed++;
            if (!data.success) errors++;
            if (completed === orderIds.length) {
                if (errors === 0) {
                    if (typeof window.showToast === 'function') window.showToast(`Usunięto ${orderIds.length} zamówień`, 'success');
                } else {
                    if (typeof window.showToast === 'function') window.showToast(`Usunięto ${completed - errors} zamówień, ${errors} błędów`, 'warning');
                }
                setTimeout(() => { window.location.reload(); }, 500);
            }
        })
        .catch(error => {
            console.error('Bulk delete error:', error);
            errors++; completed++;
            if (completed === orderIds.length) setTimeout(() => { window.location.reload(); }, 500);
        });
    });
}

function bulkDeleteOrders() { _bulkDeleteOrders('proxy'); }
function bulkDeletePolandOrders() { _bulkDeleteOrders('polska'); }

// ============================================
// Unified Bulk Move Function
// ============================================

function _bulkMove(targetTab) {
    const orderIds = getSelectedOrderIds();
    if (orderIds.length === 0) return;

    const targetLabel = targetTab.toUpperCase();
    if (!confirm(`Czy na pewno chcesz przenieść ${orderIds.length} zamówień do zakładki ${targetLabel}?`)) return;

    let completed = 0, errors = 0;
    const successfulMoves = [];
    const direction = targetTab === 'polska' ? '50px' : '-50px';

    orderIds.forEach(orderId => {
        fetch(`/admin/products/proxy-orders/${orderId}/move`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrfToken() },
            body: JSON.stringify({ order_type: targetTab })
        })
        .then(handleFetchResponse)
        .then(data => {
            if (!data) return;
            completed++;
            if (data.success) {
                successfulMoves.push(orderId);
                const row = document.getElementById(`order-row-${orderId}`);
                if (row) {
                    row.style.transition = 'opacity 0.3s, transform 0.3s';
                    row.style.opacity = '0';
                    row.style.transform = `translateX(${direction})`;
                }
            } else {
                errors++;
            }

            if (completed === orderIds.length) {
                const modal = document.getElementById('bulkActionsModal');
                if (modal) modal.classList.remove('visible');

                const fromTab = targetTab === 'polska' ? 'proxy' : 'polska';
                updateTabBadges(fromTab, targetTab, successfulMoves.length);
                updateSelectAllState();

                if (errors === 0) {
                    if (typeof window.showToast === 'function') window.showToast(`Przeniesiono ${successfulMoves.length} zamówień do zakładki ${targetLabel}`, 'success');
                } else {
                    if (typeof window.showToast === 'function') window.showToast(`Przeniesiono ${completed - errors} zamówień, ${errors} błędów`, 'warning');
                }

                setTimeout(() => {
                    successfulMoves.forEach(id => {
                        const row = document.getElementById(`order-row-${id}`);
                        if (row) row.remove();
                    });
                    const tbody = document.querySelector('.data-table tbody');
                    if (tbody && tbody.children.length === 0) showEmptyState();
                }, 350);
            }
        })
        .catch(error => {
            console.error('Bulk move error:', error);
            errors++; completed++;
        });
    });
}

function bulkMoveToPolska() { _bulkMove('polska'); }
function bulkMoveToProxy() { _bulkMove('proxy'); }

/**
 * „Pokaż wszystkie" — dociąga pozostałe pozycje zamówienia.
 *
 * Lista renderuje tylko pierwsze trzy pozycje, bo zamówienia po 100+ produktów
 * rozdymały stronę i mnożyły zapytania do bazy. Resztę serwer zwraca gotowym
 * fragmentem HTML z tego samego szablonu, więc dociągnięty widok wygląda
 * identycznie jak wyrenderowany od razu.
 */
document.addEventListener('click', function (event) {
    const przycisk = event.target.closest('[data-show-all-items]');
    if (!przycisk || przycisk.disabled) return;

    const komorka = przycisk.closest('td');
    const lista = komorka ? komorka.querySelector('[data-items-list]') : null;
    if (!lista) return;

    const etykieta = przycisk.textContent;
    przycisk.disabled = true;
    przycisk.classList.add('is-loading');
    przycisk.textContent = 'Wczytywanie...';

    fetch(`/admin/products/stock-orders/items/${przycisk.dataset.kind}/${przycisk.dataset.orderId}`)
        .then(odp => {
            if (!odp.ok) throw new Error(`HTTP ${odp.status}`);
            return odp.text();
        })
        .then(html => {
            lista.innerHTML = html;
            przycisk.remove();
        })
        .catch(err => {
            console.error('Nie udało się wczytać pozycji:', err);
            przycisk.disabled = false;
            przycisk.classList.remove('is-loading');
            przycisk.textContent = etykieta;
            if (typeof window.showToast === 'function') {
                window.showToast('Nie udało się wczytać pozycji zamówienia.', 'error');
            }
        });
});

// Zamykanie rozwijanych list zmiany statusu przy kliknięciu obok.
// (Listę wielokrotnego wyboru w filtrach obsługuje js/components/server-filters.js.)
document.addEventListener('click', function(event) {
    if (!event.target.closest('.status-dropdown-wrapper') && !event.target.closest('.status-dropdown')) {
        document.querySelectorAll('.status-dropdown, [id^="poland-status-dropdown-"]').forEach(d => {
            d.style.display = 'none';
        });
    }
});

// ============================================
// Checkbox & Bulk Actions Functions
// ============================================

/**
 * Update bulk actions modal visibility
 */
function updateBulkActionsModal() {
    const activeTab = (window.STOCK_ORDERS_CONFIG && window.STOCK_ORDERS_CONFIG.activeTab) || 'proxy';
    const config = TAB_CONFIG[activeTab];
    const checkboxClass = config ? config.checkboxClass : 'order-checkbox';
    const checkedBoxes = document.querySelectorAll(`.${checkboxClass}:checked`);
    if (!paskAkcji) return;

    paskAkcji.update(checkedBoxes.length);
    if (checkedBoxes.length === 0) {
        hideBulkStatusDropdown();
    }
}

/**
 * Get selected order IDs
 */
function getSelectedOrderIds() {
    const activeTab = (window.STOCK_ORDERS_CONFIG && window.STOCK_ORDERS_CONFIG.activeTab) || 'proxy';
    const config = TAB_CONFIG[activeTab];
    const checkboxClass = config ? config.checkboxClass : 'order-checkbox';
    return Array.from(document.querySelectorAll(`.${checkboxClass}:checked`)).map(cb => cb.value);
}

/**
 * Open bulk status change dropdown
 */
function openBulkStatusChange() {
    const dropdown = document.getElementById('bulkStatusDropdown');
    if (dropdown.style.display === 'none') {
        dropdown.style.display = 'block';
    } else {
        dropdown.style.display = 'none';
    }
}

/**
 * Hide bulk status dropdown
 */
function hideBulkStatusDropdown() {
    const dropdown = document.getElementById('bulkStatusDropdown');
    if (dropdown) dropdown.style.display = 'none';
}

/**
 * Apply bulk status change
 */
function applyBulkStatus(newStatus) {
    const orderIds = getSelectedOrderIds();
    if (orderIds.length === 0) return;

    const activeTab = (window.STOCK_ORDERS_CONFIG && window.STOCK_ORDERS_CONFIG.activeTab) || 'proxy';

    const statusLabelsProxy = {
        'zamowiono': 'Zamówiono',
        'dostarczone_do_proxy': 'Dostarczone do Proxy',
        'anulowane': 'Anulowane'
    };
    const statusLabelsPoland = {
        'zamowione': 'Zamówione',
        'urzad_celny': 'Urząd celny',
        'dostarczone_gom': 'Dostarczone GOM',
        'anulowane': 'Anulowane'
    };
    const statusLabels = activeTab === 'polska' ? statusLabelsPoland : statusLabelsProxy;
    const rowPrefix = activeTab === 'polska' ? 'poland-order-row' : 'order-row';

    let completed = 0;
    let errors = 0;
    let totalEmailsSent = 0;

    orderIds.forEach(orderId => {
        const endpoint = activeTab === 'polska'
            ? `/admin/products/poland-orders/${orderId}/status`
            : `/admin/products/proxy-orders/${orderId}/status`;

        fetch(endpoint, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrfToken() },
            body: JSON.stringify({ status: newStatus })
        })
        .then(handleFetchResponse)
        .then(data => {
            if (!data) return;
            completed++;

            if (data.success) {
                totalEmailsSent += (data.emails_sent || 0);

                const row = document.getElementById(`${rowPrefix}-${orderId}`);

                if (row) {
                    const button = row.querySelector('.status-badge-button');
                    if (button) {
                        button.className = `status-badge-button badge-${newStatus}`;
                        button.childNodes[0].textContent = (statusLabels[newStatus] || newStatus) + ' ';
                    }
                    row.dataset.status = newStatus;

                    const checkbox = row.querySelector('.order-checkbox');
                    if (checkbox) {
                        checkbox.checked = false;
                        row.classList.remove('selected');
                    }
                }
            } else {
                errors++;
            }

            if (completed === orderIds.length) {
                hideBulkStatusDropdown();
                updateBulkActionsModal();
                _updateSelectAllState(activeTab);

                if (errors === 0) {
                    if (typeof window.showToast === 'function') {
                        window.showToast(`Status ${orderIds.length} zamówień został zmieniony`, 'success');
                    }
                } else {
                    if (typeof window.showToast === 'function') {
                        window.showToast(`Zmieniono status ${completed - errors} zamówień, ${errors} błędów`, 'warning');
                    }
                }

                // Powiadomienie o wysłanych emailach do klientów
                if (totalEmailsSent > 0 && typeof window.showToast === 'function') {
                    const emailMsg = totalEmailsSent === 1
                        ? 'Wysłano email do klienta o zmianie statusu zamówienia'
                        : `Wysłano email do ${totalEmailsSent} klientów o zmianie statusu zamówienia`;
                    window.showToast(emailMsg, 'info');
                }
            }
        })
        .catch(error => {
            console.error('Bulk status change error:', error);
            errors++;
            completed++;
        });
    });
}

/**
 * Update tab badges after moving orders
 */
function updateTabBadges(fromTab, toTab, count) {
    const proxyBadge = document.getElementById('proxyCountBadge');
    const polskaBadge = document.getElementById('polskaCountBadge');

    if (fromTab === 'proxy' && proxyBadge) {
        let currentCount = parseInt(proxyBadge.textContent) || 0;
        let newCount = Math.max(0, currentCount - count);
        proxyBadge.textContent = newCount;
        proxyBadge.style.display = newCount > 0 ? '' : 'none';
    }

    if (fromTab === 'polska' && polskaBadge) {
        let currentCount = parseInt(polskaBadge.textContent) || 0;
        let newCount = Math.max(0, currentCount - count);
        polskaBadge.textContent = newCount;
        polskaBadge.style.display = newCount > 0 ? '' : 'none';
    }

    if (toTab === 'proxy' && proxyBadge) {
        let currentCount = parseInt(proxyBadge.textContent) || 0;
        let newCount = currentCount + count;
        proxyBadge.textContent = newCount;
        proxyBadge.style.display = newCount > 0 ? '' : 'none';
    }

    if (toTab === 'polska' && polskaBadge) {
        let currentCount = parseInt(polskaBadge.textContent) || 0;
        let newCount = currentCount + count;
        polskaBadge.textContent = newCount;
        polskaBadge.style.display = newCount > 0 ? '' : 'none';
    }
}

// Close bulk status dropdown when clicking outside
document.addEventListener('click', function(event) {
    if (!event.target.closest('.bulk-action-status') && !event.target.closest('.bulk-status-dropdown')) {
        hideBulkStatusDropdown();
    }
});

/**
 * Re-position dropdowns on scroll (for fixed position)
 */
const tableResponsive = document.querySelector('.table-responsive');
if (tableResponsive) {
    tableResponsive.addEventListener('scroll', function() {
        // Close all dropdowns on scroll
        document.querySelectorAll('.status-dropdown, [id^="poland-status-dropdown-"]').forEach(d => {
            d.style.display = 'none';
        });
    });
}

/**
 * Toggle hidden products in Poland tab
 */
function togglePolandProducts(toggleEl) {
    const container = toggleEl.closest('.poland-products-cell') || toggleEl.closest('.products-cell');
    const hiddenItems = container.querySelectorAll('.poland-product-hidden');
    const isExpanded = toggleEl.dataset.expanded === 'true';

    hiddenItems.forEach(item => {
        item.style.display = isExpanded ? 'none' : '';
    });

    if (isExpanded) {
        toggleEl.textContent = `Pokaż więcej (${hiddenItems.length})`;
        toggleEl.dataset.expanded = 'false';
    } else {
        toggleEl.textContent = 'Pokaż mniej';
        toggleEl.dataset.expanded = 'true';
    }
}

/**
 * Show empty state when table becomes empty
 */
function showEmptyState() {
    // Hide the filters section
    const filtersSection = document.querySelector('.orders-filters');
    if (filtersSection) {
        filtersSection.style.display = 'none';
    }

    const tableResponsive = document.querySelector('.table-responsive');
    if (tableResponsive) {
        tableResponsive.remove();
    }

    const ordersList = document.querySelector('.orders-list');
    if (ordersList) {
        const activeTab = (window.STOCK_ORDERS_CONFIG && window.STOCK_ORDERS_CONFIG.activeTab) || 'proxy';
        let emptyStateHTML = `
            <div class="empty-state">
                <svg xmlns="http://www.w3.org/2000/svg" width="64" height="64" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1" stroke-linecap="round" stroke-linejoin="round">
                    <rect x="1" y="4" width="22" height="16" rx="2" ry="2"></rect>
                    <line x1="1" y1="10" x2="23" y2="10"></line>
                </svg>
                <h3>Brak zamówień</h3>
        `;

        if (activeTab === 'proxy') {
            emptyStateHTML += `
                <p>Nie znaleziono żadnych zamówień dla kategorii PROXY</p>
            `;
        } else {
            emptyStateHTML += `
                <p>Zamówienia pojawią się tutaj po zmianie statusu na "Dostarczone GOM" w zakładce PROXY</p>
                <a href="${(window.STOCK_ORDERS_CONFIG && window.STOCK_ORDERS_CONFIG.proxyTabUrl) || '/admin/products/stock-orders?tab=proxy'}" class="btn btn-primary">
                    Przejdź do PROXY
                </a>
            `;
        }

        emptyStateHTML += '</div>';
        ordersList.innerHTML = emptyStateHTML;
    }
}

// ============================================
// DO ZAMÓWIENIA Tab Functions
// ============================================

/**
 * Filter rows in DO ZAMÓWIENIA tab
 */

/**
 * Toggle select all products in DO ZAMÓWIENIA tab
 */
function toggleSelectAllToOrder(checkbox) {
    const checkboxes = document.querySelectorAll('.to-order-checkbox');
    checkboxes.forEach(cb => {
        const row = cb.closest('tr');
        const isVisible = row.style.display !== 'none';
        if (isVisible) {
            cb.checked = checkbox.checked;
            if (checkbox.checked) {
                row.classList.add('selected');
            } else {
                row.classList.remove('selected');
            }
        }
    });
    handleToOrderCheckboxChange();
}

/**
 * Handle checkbox change in DO ZAMÓWIENIA tab
 */
function handleToOrderCheckboxChange() {
    const allCheckboxes = document.querySelectorAll('.to-order-checkbox');
    const visibleCheckboxes = [...allCheckboxes].filter(cb => cb.closest('tr').style.display !== 'none');
    const visibleChecked = visibleCheckboxes.filter(cb => cb.checked);

    // Count all checked (visible + hidden) for toolbar
    const totalChecked = document.querySelectorAll('.to-order-checkbox:checked').length;
    if (paskToOrder) paskToOrder.update(totalChecked);

    // Update select all checkbox state based on visible rows only
    const selectAllCheckbox = document.getElementById('selectAllToOrder');
    if (selectAllCheckbox) {
        selectAllCheckbox.checked = visibleCheckboxes.length > 0 && visibleChecked.length === visibleCheckboxes.length;
        selectAllCheckbox.indeterminate = visibleChecked.length > 0 && visibleChecked.length < visibleCheckboxes.length;
    }
}

/**
 * Clear selection in DO ZAMÓWIENIA tab
 */
function clearToOrderSelection() {
    const checkboxes = document.querySelectorAll('.to-order-checkbox');
    checkboxes.forEach(cb => {
        cb.checked = false;
        cb.closest('tr').classList.remove('selected');
    });
    const selectAllCheckbox = document.getElementById('selectAllToOrder');
    if (selectAllCheckbox) {
        selectAllCheckbox.checked = false;
        selectAllCheckbox.indeterminate = false;
    }
    if (paskToOrder) paskToOrder.hide();
}

/**
 * Suppliers data for the modal dropdown
 */

// suppliersData is declared in the HTML template (Jinja2 data bridge)

// Zamknij modal grupowy po kliknięciu na overlay
(function() {
    const groupModal = document.getElementById('groupOrderModal');
    if (groupModal) {
        groupModal.addEventListener('click', function(e) {
            if (e.target === groupModal) {
                closeGroupOrderModal();
            }
        });
    }
})();

// Podświetlanie zaznaczonych wierszy w tabeli DO ZAMÓWIENIA
document.querySelectorAll('.to-order-checkbox').forEach(box => {
    box.addEventListener('change', function() {
        const row = this.closest('tr');
        if (this.checked) {
            row.classList.add('selected');
        } else {
            row.classList.remove('selected');
        }
    });
});

/**
 * Otwórz modal zamówienia grupowego z walidacją typów płatności
 */
function openOrderProductsModal() {
    const checkboxes = document.querySelectorAll('.to-order-checkbox:checked');
    if (checkboxes.length === 0) {
        if (typeof window.showToast === 'function') {
            window.showToast('Zaznacz produkty do zamówienia', 'warning');
        }
        return;
    }

    // Sprawdź typy płatności (Proxy vs Polska)
    const paymentTypes = new Set();
    checkboxes.forEach(box => {
        paymentTypes.add(box.dataset.paymentType);
    });

    // WALIDACJA: NIE można mieszać Proxy + Polska
    if (paymentTypes.size > 1) {
        if (typeof window.showToast === 'function') {
            window.showToast('Nie można złożyć zamówienia grupowego łączącego produkty Proxy i Polska. Zaznacz produkty tylko jednego typu.', 'error');
        } else {
            alert('Nie można złożyć zamówienia grupowego łączącego produkty Proxy i Polska. Zaznacz produkty tylko jednego typu.');
        }
        return;
    }

    const orderType = Array.from(paymentTypes)[0]; // 'proxy' lub 'polska'
    const orderTypeLabel = orderType === 'proxy' ? 'Proxy' : 'Polska';

    // Uzupełnij dane w modalu
    document.getElementById('groupOrderCount').textContent = checkboxes.length;
    document.getElementById('groupOrderType').textContent = orderTypeLabel;

    // Wypełnij tabelę produktów
    const tbody = document.getElementById('groupOrderTableBody');
    tbody.innerHTML = '';
    let total = 0;
    let totalOriginal = 0;
    let totalCurrency = null;

    checkboxes.forEach(checkbox => {
        const row = checkbox.closest('tr');
        const productName = row.dataset.productName;
        const toOrder = parseInt(row.dataset.toOrder);
        const purchasePrice = parseFloat(row.dataset.purchasePrice) || 0;
        const purchaseOriginal = parseFloat(row.dataset.purchaseOriginal) || 0;
        const purchaseCurrency = row.dataset.purchaseCurrency || 'PLN';

        const rowTotal = toOrder * purchasePrice;
        total += rowTotal;

        if (purchaseCurrency !== 'PLN' && purchaseOriginal > 0) {
            totalOriginal += toOrder * purchaseOriginal;
            totalCurrency = purchaseCurrency;
        }

        const unitCell = buildPriceCell(purchasePrice, purchaseOriginal, purchaseCurrency);
        const sumCell = buildPriceCell(rowTotal, toOrder * purchaseOriginal, purchaseCurrency);

        const tr = document.createElement('tr');
        tr.innerHTML = `
            <td>${escapeHtml(productName)}</td>
            <td class="text-center">${toOrder}</td>
            <td class="text-right">${unitCell}</td>
            <td class="text-right font-semibold">${sumCell}</td>
        `;
        tbody.appendChild(tr);
    });

    const totalCell = buildPriceCell(total, totalOriginal, totalCurrency);
    document.getElementById('groupOrderTotal').innerHTML = totalCell;

    // Pokaż modal
    document.getElementById('groupOrderModal').classList.add('active');
    document.body.style.overflow = 'hidden';
}

/**
 * Zamknij modal zamówienia grupowego
 */
function closeGroupOrderModal() {
    const modal = document.getElementById('groupOrderModal');
    if (modal) {
        modal.classList.add('closing');
        setTimeout(() => {
            modal.classList.remove('active');
            modal.classList.remove('closing');
            document.body.style.overflow = '';
            document.getElementById('groupOrderNote').value = '';
        }, 350);
    }
}

/**
 * Potwierdź i utwórz zamówienie grupowe
 */
function confirmGroupOrder() {
    const checkboxes = document.querySelectorAll('.to-order-checkbox:checked');
    if (checkboxes.length === 0) return;

    const note = document.getElementById('groupOrderNote').value.trim();
    const orderType = checkboxes[0].dataset.paymentType;

    // Zbierz dane produktów
    const products = [];
    checkboxes.forEach(checkbox => {
        const row = checkbox.closest('tr');
        products.push({
            product_id: parseInt(checkbox.value),
            supplier_id: row.dataset.supplierId ? parseInt(row.dataset.supplierId) : null,
            quantity: parseInt(row.dataset.toOrder),
            unit_price: parseFloat(row.dataset.purchasePrice) || 0
        });
    });

    // Wyłącz przycisk
    const btn = document.getElementById('btnConfirmGroupOrder');
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner-small"></span> Tworzenie...';

    // AJAX: Utwórz zamówienie grupowe
    fetch('/admin/products/api/create-group-proxy-order', {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': getCsrfToken()
        },
        body: JSON.stringify({
            products: products,
            order_type: orderType,
            note: note
        })
    })
    .then(handleFetchResponse)
    .then(data => {
        if (!data) return;
        if (data.success) {
            closeGroupOrderModal();
            if (typeof window.showToast === 'function') {
                window.showToast(`Zamówienie grupowe utworzone! Numer: ${data.order_number}`, 'success');
            }
            // Przekieruj do odpowiedniej zakładki
            setTimeout(() => {
                window.location.href = `/admin/products/stock-orders?tab=${orderType}`;
            }, 1000);
        } else {
            if (typeof window.showToast === 'function') {
                window.showToast('Błąd: ' + (data.error || 'Nieznany błąd'), 'error');
            }
            btn.disabled = false;
            btn.innerHTML = `
                <svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                    <path d="M6 2L3 6v14a2 2 0 002 2h14a2 2 0 002-2V6l-3-4z"></path>
                    <line x1="3" y1="6" x2="21" y2="6"></line>
                    <path d="M16 10a4 4 0 01-8 0"></path>
                </svg>
                Potwierdź zamówienie
            `;
        }
    })
    .catch(error => {
        console.error('Error:', error);
        if (typeof window.showToast === 'function') {
            window.showToast('Wystąpił błąd podczas tworzenia zamówienia', 'error');
        }
        btn.disabled = false;
        btn.innerHTML = `
            <svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                <path d="M6 2L3 6v14a2 2 0 002 2h14a2 2 0 002-2V6l-3-4z"></path>
                <line x1="3" y1="6" x2="21" y2="6"></line>
                <path d="M16 10a4 4 0 01-8 0"></path>
            </svg>
            Potwierdź zamówienie
        `;
    });
}

// ============================================
// ARCHIWUM — Archive / Unarchive Poland Orders
// ============================================

function toggleSelectAllArchiwum(selectAllCheckbox) {
    _toggleSelectAll('archiwum', selectAllCheckbox);
}

function handleCheckboxChangeArchiwum() {
    _updateSelectAllState('archiwum');
    updateArchiwumBulkToolbar();
}

function updateArchiwumBulkToolbar() {
    const checkedBoxes = document.querySelectorAll('.archiwum-checkbox:checked');
    if (!paskArchiwum) return;

    paskArchiwum.update(checkedBoxes.length);
}

function getSelectedArchiwumIds() {
    return Array.from(document.querySelectorAll('.archiwum-checkbox:checked')).map(cb => cb.value);
}

function bulkArchivePolandOrders() {
    const orderIds = getSelectedOrderIds();
    if (orderIds.length === 0) {
        if (typeof window.showToast === 'function') window.showToast('Zaznacz zamówienia do archiwizacji', 'warning');
        return;
    }

    if (!confirm(`Czy na pewno chcesz przenieść ${orderIds.length} zamówień do archiwum?`)) return;

    fetch('/admin/products/poland-orders/bulk-archive', {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': getCsrfToken()
        },
        body: JSON.stringify({ order_ids: orderIds.map(Number), archive: true })
    })
    .then(r => r.json())
    .then(data => {
        if (data.success) {
            if (typeof window.showToast === 'function') window.showToast(data.message, 'success');
            setTimeout(() => location.reload(), 500);
        } else {
            if (typeof window.showToast === 'function') window.showToast(data.error || 'Błąd archiwizacji', 'error');
        }
    })
    .catch(err => {
        console.error('Error:', err);
        if (typeof window.showToast === 'function') window.showToast('Wystąpił błąd', 'error');
    });
}

function bulkUnarchivePolandOrders() {
    const orderIds = getSelectedArchiwumIds();
    if (orderIds.length === 0) {
        if (typeof window.showToast === 'function') window.showToast('Zaznacz zamówienia do przywrócenia', 'warning');
        return;
    }

    if (!confirm(`Czy na pewno chcesz przywrócić ${orderIds.length} zamówień z archiwum?`)) return;

    fetch('/admin/products/poland-orders/bulk-archive', {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': getCsrfToken()
        },
        body: JSON.stringify({ order_ids: orderIds.map(Number), archive: false })
    })
    .then(r => r.json())
    .then(data => {
        if (data.success) {
            if (typeof window.showToast === 'function') window.showToast(data.message, 'success');
            setTimeout(() => location.reload(), 500);
        } else {
            if (typeof window.showToast === 'function') window.showToast(data.error || 'Błąd przywracania', 'error');
        }
    })
    .catch(err => {
        console.error('Error:', err);
        if (typeof window.showToast === 'function') window.showToast('Wystąpił błąd', 'error');
    });
}

// Archiwum filter wrapper functions

/**
 * Czyta liczbę z pola liczbowego: wpisana wartość (także jawne "0") ma zawsze
 * pierwszeństwo przed podpowiedzią (placeholder). Dopiero puste pole albo wartość,
 * której nie da się sparsować, sięga po podpowiedź (przecinek jako separator
 * dziesiętny, tak jak w placeholderach kaskady). Bez tego rozróżnienia zapis
 * `parseFloat(input.value) || podpowiedz` po cichu zamieniał wpisane zero na
 * podpowiedzianą stawkę, bo `parseFloat("0")` jest wartością fałszywą w JS.
 */
function parseValueOrPlaceholder(inputEl) {
    if (!inputEl) return 0;
    const raw = (inputEl.value || '').trim();
    if (raw !== '') {
        const parsed = parseFloat(raw);
        if (!isNaN(parsed)) return parsed;
    }
    const ph = (inputEl.placeholder || '0').replace(',', '.');
    const parsed = parseFloat(ph);
    return isNaN(parsed) ? 0 : parsed;
}

/**
 * Zlicza sztuki album/incl dla pozycji i odświeża wiersz stawek.
 * Gdy nikt nie bierze incl, wiersz stawek chowamy — okno wygląda jak wcześniej.
 */
function refreshRatesRow(itemIndex) {
    const item = polandOrderData.items[itemIndex];
    const box = document.querySelector(`.poland-rates[data-item-index="${itemIndex}"]`);
    if (!item || !box) return;

    // incl_only_quantity dotyczy CAŁEGO zamówienia klienta i może przekraczać jego
    // sztuki w TEJ partii (rozjechany przypadek) — do wiersza stawek liczymy tylko
    // część mieszczącą się w tej partii, inaczej albumQty wyszedłby ujemny.
    const inclQty = item.clients.reduce(
        (s, c) => s + Math.min(c.incl_only_quantity || 0, c.quantity), 0);
    const albumQty = (item.quantity || 0) - inclQty;

    box.style.display = inclQty > 0 ? '' : 'none';
    box.querySelector('[data-role="album-qty"]').textContent = `${albumQty} szt`;
    box.querySelector('[data-role="incl-qty"]').textContent = `${inclQty} szt`;

    const albumInput = box.querySelector('[data-role="album-rate"]');
    const inclInput = box.querySelector('[data-role="incl-rate"]');

    // Gdy w tej partii nikt nie bierze całego albumu, linijka stawki albumowej
    // znika — nie ma czego w niej wpisać. Czyścimy też pole, żeby nie została w nim
    // wartość, której admin już nie widzi, a która poleciałaby w payloadzie
    // (ujemna wywołałaby 400 z serwera o polu niewidocznym na ekranie).
    const albumLine = box.querySelector('[data-role="album-line"]');
    if (albumLine) {
        const pokazAlbum = albumQty > 0;
        albumLine.style.display = pokazAlbum ? '' : 'none';
        if (!pokazAlbum && albumInput.value !== '') {
            albumInput.value = '';
            albumInput.classList.remove('input-error');
        }
    }

    const albumRate = parseValueOrPlaceholder(albumInput);

    // Podpowiedź stawki incl: reszta z CELU linijki po opłaceniu albumów.
    //
    // Celem jest kwota, jaką ta pozycja ma osiągnąć wg rozdzielenia łącznej kwoty
    // paczki — czyli podpowiedź kaskady, siedząca w placeholderze pola "Wartość".
    // Przy wpisanych stawkach pole "Wartość" jest WYLICZANE z tych stawek (niżej),
    // więc czytanie jego wartości zapętliłoby rachunek: podpowiedź incl wychodziłaby
    // po prostu równa wpisanej stawce incl. Dlatego przy stawkach bierzemy wyłącznie
    // placeholder; bez stawek zachowanie zostaje jak dotąd.
    const wartoscInput = document.querySelector(`.shipping-value-input[data-item-index="${itemIndex}"]`);
    const cenaInput = document.querySelector(`.shipping-price-input[data-item-index="${itemIndex}"]`);
    const cel = inclQty > 0
        ? (parseFloat(((wartoscInput && wartoscInput.placeholder) || '0').replace(',', '.')) || 0)
        : parseValueOrPlaceholder(wartoscInput);
    const reszta = cel - albumRate * albumQty;
    const podpowiedz = inclQty > 0 && reszta > 0 ? (reszta / inclQty) : 0;
    inclInput.placeholder = podpowiedz > 0 ? podpowiedz.toFixed(2).replace('.', ',') : '0,00';

    const inclRate = parseValueOrPlaceholder(inclInput);
    box.querySelector('[data-role="album-sum"]').textContent =
        (albumRate * albumQty).toFixed(2).replace('.', ',') + ' zł';
    box.querySelector('[data-role="incl-sum"]').textContent =
        (inclRate * inclQty).toFixed(2).replace('.', ',') + ' zł';

    // Wartość linijki liczona ze stawek. Serwer przy podanych stawkach i tak liczy tę
    // kwotę sam i IGNORUJE pole "Wartość" z payloadu — dopóki pole było edytowalne,
    // mogło pokazywać co innego, niż faktycznie się zapisze. Teraz pokazuje dokładnie
    // to, co zapisze serwer, i jest tylko do odczytu. Razem z nim blokujemy "Cena/szt":
    // przy dwóch różnych stawkach jedna cena za sztukę nie ma znaczenia, a jej wpisanie
    // przeliczałoby "Wartość", czyli biłoby się ze stawkami o to samo pole.
    const zeStawek = inclQty > 0;
    if (wartoscInput) {
        if (zeStawek) {
            wartoscInput.value = (albumRate * albumQty + inclRate * inclQty).toFixed(2);
            wartoscInput.readOnly = true;
            wartoscInput.classList.add('input-wyliczone');
            wartoscInput.classList.remove('input-error');
        } else {
            wartoscInput.readOnly = false;
            wartoscInput.classList.remove('input-wyliczone');
        }
    }
    if (cenaInput) {
        cenaInput.readOnly = zeStawek;
        cenaInput.classList.toggle('input-wyliczone', zeStawek);
    }

    // Stawki z nagłówka paczki wypełniają pola przy produktach, ale pola zostają
    // EDYTOWALNE — sety psują założenie "jedna stawka na całą paczkę". Pozycja OT8
    // to osiem kart, więc jej incl kosztuje ośmiokrotność stawki pojedynczej
    // (w PRX/PL/14: 52,08 przy 6,51 u pozostałych). Bez możliwości nadpisania takiej
    // linijki nie dałoby się w ogóle wycenić.
    const pkg = stawkiPaczki(item.order_index);
    [[albumInput, 'album-rate-text'], [inclInput, 'incl-rate-text']].forEach(([pole, rola]) => {
        const tekst = box.querySelector(`[data-role="${rola}"]`);
        if (tekst) tekst.style.display = 'none';
        if (pole) {
            pole.style.display = '';
            // Linijka nadpisana ręcznie jest oznaczona, żeby było widać, która odstaje
            // od stawki paczki.
            pole.classList.toggle('poland-rate-nadpisana',
                pkg.aktywne && pole.dataset.manual === 'true');
        }
    });

    // Ostrzeżenie o odwróconych stawkach. Suma linijki wychodzi identyczna przy
    // 6,51 + 14,53 i przy 14,53 + 6,51, więc licznik "różnica" tego nie wyłapie —
    // to jedyne miejsce, w którym da się to zauważyć przed zatwierdzeniem.
    // Przy stawkach paczki ostrzega nagłówek — jedno zamiast kilkunastu identycznych.
    const ostrzezenie = pkg.aktywne ? null : box.querySelector('[data-role="rate-warning"]');
    const ostrzezenieProduktu = box.querySelector('[data-role="rate-warning"]');
    if (pkg.aktywne && ostrzezenieProduktu) {
        ostrzezenieProduktu.style.display = 'none';
        ostrzezenieProduktu.textContent = '';
    }
    if (ostrzezenie) {
        // Warunek "stawka albumu faktycznie wpisana" jest konieczny: zaraz po
        // zaznaczeniu pierwszego klienta na incl pole albumu jest jeszcze puste,
        // czyli stawka albumowa wychodzi 0, a podpowiedź incl bierze całą wartość
        // linijki — ostrzeżenie zapalałoby się zawsze, zanim admin cokolwiek wpisze,
        // i szybko nauczyłby się je ignorować.
        const albumWpisany = albumInput && albumInput.value.trim() !== '';
        const odwrocone = albumWpisany && albumQty > 0 && inclQty > 0 && inclRate > albumRate;
        ostrzezenie.style.display = odwrocone ? '' : 'none';
        ostrzezenie.textContent = odwrocone
            ? `Samo incl (${inclRate.toFixed(2).replace('.', ',')}) drożej niż cały album `
              + `(${albumRate.toFixed(2).replace('.', ',')}) — na pewno tak ma być?`
            : '';
    }
}

function handleInclQtyChange(itemIndex, clientIndex) {
    const item = polandOrderData.items[itemIndex];
    const input = document.querySelector(
        `.poland-incl-input[data-item-index="${itemIndex}"][data-client-index="${clientIndex}"]`);
    if (!item || !input) return;

    const klient = item.clients[clientIndex];
    let wartosc = parseInt(input.value, 10);
    if (isNaN(wartosc) || wartosc < 0) wartosc = 0;
    // Górny limit to CAŁE zamówienie klienta (może wykraczać poza tę partię, gdy
    // reszta sztuk jest w innej partii) — pole samo incl jest jedną liczbą na całe
    // zamówienie, nie per partia.
    if (wartosc > klient.order_total_quantity) wartosc = klient.order_total_quantity;
    input.value = wartosc;
    klient.incl_only_quantity = wartosc;

    // incl_only_quantity to JEDNA liczba na całe zamówienie klienta DLA DANEGO
    // PRODUKTU — gdy ten sam order_id i ten sam product_id występują w kilku
    // pozycjach tego okna (sztuki klienta rozjechane między kilka zamówień proxy
    // tego samego produktu), pola "samo incl" muszą pokazywać tę samą wartość.
    // Bez synchronizacji admin widzi dwie niezależne kontrolki dla jednej i tej
    // samej liczby, a rozjazd między nimi odtwarzałby po stronie serwera błąd
    // podwajania (patrz max() w create_poland_order). Synchronizacja musi być
    // ograniczona do tego samego produktu — ten sam klient może mieć w oknie
    // inny produkt z zupełnie inną (niezależną) wartością incl_only_quantity.
    polandOrderData.items.forEach((innyItem, innyIndex) => {
        if (innyIndex === itemIndex) return;
        if (innyItem.product_id !== item.product_id) return;
        innyItem.clients.forEach((innyKlient, innyClientIndex) => {
            if (innyKlient.order_id !== klient.order_id) return;
            let innyWartosc = wartosc;
            if (innyWartosc > innyKlient.order_total_quantity) innyWartosc = innyKlient.order_total_quantity;
            innyKlient.incl_only_quantity = innyWartosc;
            const innyInput = document.querySelector(
                `.poland-incl-input[data-item-index="${innyIndex}"][data-client-index="${innyClientIndex}"]`);
            if (innyInput) innyInput.value = innyWartosc;
            refreshRatesRow(innyIndex);
        });
    });

    refreshRatesRow(itemIndex);
    refreshPackageInclToggle(item.order_index);
    // Zmiana liczby sztuk incl zmienia podział album/incl w całej paczce, więc
    // podpowiedź stawki incl i stawki wpisane do produktów trzeba przeliczyć.
    handlePackageRateChange(item.order_index);
    // Zmiana liczby sztuk "samo incl" zmienia sumę linijki, a tę serwer liczy ze
    // stawek — licznik "różnica" musi to od razu pokazać, inaczej admin widzi
    // zbilansowane okno i zapisuje inną kwotę.
    updateShippingSummary();
}

function handleRateChange(itemIndex, pole) {
    // Wywoływane z oninput, czyli wyłącznie przy pisaniu przez człowieka —
    // wypełnianie ze stawek paczki ustawia .value bez zdarzenia, więc nie oznaczy
    // linijki jako nadpisanej.
    if (pole) {
        if ((pole.value || '').trim() === '') delete pole.dataset.manual;
        else pole.dataset.manual = 'true';
    }
    refreshRatesRow(itemIndex);
    // Jak wyżej: sama zmiana stawki zmienia sumę, która pójdzie do bazy.
    updateShippingSummary();
}

/**
 * Maksimum "samo incl" dla klienta: tyle sztuk, ile ma w CAŁYM zamówieniu —
 * bo taka jest semantyka incl_only_quantity (patrz kontrakt create_poland_order).
 */
function maksInclKlienta(klient) {
    return klient.order_total_quantity || klient.quantity || 0;
}

/**
 * Przełącznik "cała paczka na samo incl": ustawia maksimum u wszystkich klientów
 * wszystkich produktów tej paczki, a po wyłączeniu zeruje wszystkich.
 */
function handlePackageInclToggle(orderIndex) {
    const cb = document.querySelector(
        `.poland-package-incl-input[data-order-index="${orderIndex}"]`);
    if (!cb) return;

    const wlaczony = cb.checked;
    polandOrderData.items.forEach((item, idx) => {
        if (item.order_index !== orderIndex) return;
        item.clients.forEach((klient, clientIndex) => {
            if (!klient.incl_mozliwe) return;
            const wartosc = wlaczony ? maksInclKlienta(klient) : 0;
            klient.incl_only_quantity = wartosc;
            const input = document.querySelector(
                `.poland-incl-input[data-item-index="${idx}"][data-client-index="${clientIndex}"]`);
            if (input) input.value = wartosc;
        });
        refreshRatesRow(idx);
    });

    handlePackageRateChange(orderIndex);
    updateShippingSummary();
}

/**
 * Zapala przełącznik paczki, gdy wszyscy jej klienci są na maksimum, i gasi go,
 * gdy choć jeden nie jest — żeby nigdy nie pokazywał innego stanu niż faktyczny.
 */
function refreshPackageInclToggle(orderIndex) {
    const cb = document.querySelector(
        `.poland-package-incl-input[data-order-index="${orderIndex}"]`);
    if (!cb) return;

    let maKlientow = false;
    let wszyscyNaMaksie = true;
    polandOrderData.items.forEach((item) => {
        if (item.order_index !== orderIndex) return;
        item.clients.forEach((klient) => {
            if (!klient.incl_mozliwe) return;
            maKlientow = true;
            if ((klient.incl_only_quantity || 0) < maksInclKlienta(klient)) {
                wszyscyNaMaksie = false;
            }
        });
    });

    cb.checked = maKlientow && wszyscyNaMaksie;
}

window.handleInclQtyChange = handleInclQtyChange;
window.handleRateChange = handleRateChange;
window.handlePackageInclToggle = handlePackageInclToggle;

/**
 * Stawki wpisane w nagłówku paczki. `aktywne` = admin wpisał choć jedno z pól;
 * dopiero wtedy stawki paczki rządzą polami przy produktach.
 */
function stawkiPaczki(orderIndex) {
    const box = document.querySelector(`.poland-package-rates[data-order-index="${orderIndex}"]`);
    if (!box) return { aktywne: false, album: 0, incl: 0 };
    const albumInput = box.querySelector('[data-role="pkg-album-rate"]');
    const inclInput = box.querySelector('[data-role="pkg-incl-rate"]');
    const aktywne = albumInput.value.trim() !== '' || inclInput.value.trim() !== '';
    return {
        aktywne,
        album: parseValueOrPlaceholder(albumInput),
        incl: parseValueOrPlaceholder(inclInput),
    };
}

/**
 * Podpowiedź stawki incl i ostrzeżenie — liczone dla CAŁEJ paczki, nie per produkt.
 */
function refreshPackageRates(orderIndex) {
    const box = document.querySelector(`.poland-package-rates[data-order-index="${orderIndex}"]`);
    if (!box) return;
    const albumInput = box.querySelector('[data-role="pkg-album-rate"]');
    const inclInput = box.querySelector('[data-role="pkg-incl-rate"]');

    let sztAlbum = 0;
    let sztIncl = 0;
    polandOrderData.items.forEach((item) => {
        if (item.order_index !== orderIndex) return;
        const incl = item.clients.reduce(
            (s, c) => s + Math.min(c.incl_only_quantity || 0, c.quantity), 0);
        sztIncl += incl;
        sztAlbum += (item.quantity || 0) - incl;
    });

    // Cel: kwota tej paczki — wpisana ręcznie albo podpowiedziana kaskadą z góry.
    const pkgInput = document.querySelector(`.package-shipping-input[data-order-index="${orderIndex}"]`);
    const cel = parseValueOrPlaceholder(pkgInput);
    const albumRate = parseValueOrPlaceholder(albumInput);
    const reszta = cel - albumRate * sztAlbum;
    const podpowiedz = sztIncl > 0 && reszta > 0 ? (reszta / sztIncl) : 0;
    inclInput.placeholder = podpowiedz > 0 ? podpowiedz.toFixed(2).replace('.', ',') : '0,00';

    const inclRate = parseValueOrPlaceholder(inclInput);
    const ostrzezenie = box.querySelector('[data-role="pkg-rate-warning"]');
    if (ostrzezenie) {
        // Ten sam warunek co przy produktach: ostrzegamy dopiero, gdy stawka albumu
        // jest FAKTYCZNIE wpisana, żeby nie świeciło zaraz po zaznaczeniu klientów.
        const albumWpisany = albumInput.value.trim() !== '';
        const odwrocone = albumWpisany && sztAlbum > 0 && sztIncl > 0 && inclRate > albumRate;
        ostrzezenie.style.display = odwrocone ? '' : 'none';
        ostrzezenie.textContent = odwrocone
            ? `Samo incl (${inclRate.toFixed(2).replace('.', ',')}) drożej niż cały album `
              + `(${albumRate.toFixed(2).replace('.', ',')}) — na pewno tak ma być?`
            : '';
    }
}

/**
 * Zmiana stawki w nagłówku paczki: wpisuje ją do (ukrytych) pól przy każdym
 * produkcie tej paczki, dzięki czemu walidacja, payload i licznik różnicy czytają
 * dokładnie to samo co dotąd.
 */
function handlePackageRateChange(orderIndex) {
    refreshPackageRates(orderIndex);
    const pkg = stawkiPaczki(orderIndex);

    polandOrderData.items.forEach((item, idx) => {
        if (item.order_index !== orderIndex) return;
        const box = document.querySelector(`.poland-rates[data-item-index="${idx}"]`);
        if (box && pkg.aktywne) {
            // Ręcznie nadpisanej linijki nie ruszamy — inaczej poprawka dla setu
            // (np. OT8) znikałaby przy każdej zmianie stawki w nagłówku.
            const a = box.querySelector('[data-role="album-rate"]');
            const i = box.querySelector('[data-role="incl-rate"]');
            if (a.dataset.manual !== 'true') a.value = pkg.album.toFixed(2);
            if (i.dataset.manual !== 'true') i.value = pkg.incl.toFixed(2);
        } else if (box) {
            // Wyczyszczenie pól w nagłówku ma oznaczać czysto: bez tego w polach przy
            // produktach zostawałyby liczby wpisane przez paczkę, a przy odwróconych
            // stawkach zapalałoby się od razu tyle ostrzeżeń, ile jest produktów.
            box.querySelector('[data-role="album-rate"]').value = '';
            box.querySelector('[data-role="incl-rate"]').value = '';
        }
        refreshRatesRow(idx);
    });

    updateShippingSummary();
}

window.handlePackageRateChange = handlePackageRateChange;

