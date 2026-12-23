// Uruchamia _changeOrderStatus ze static/js/pages/admin/stock-orders.js w sztucznym DOM
// i wypisuje JSON z pokazanymi toastami. Używane przez tests/test_stock_orders_status_js.py.
const fs = require('fs');
const vm = require('vm');
const path = require('path');

function el() {
    const e = {
        style: {}, dataset: {}, className: '', textContent: '', value: '',
        classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
        childNodes: [{ textContent: '' }],
        querySelector() { return el(); },
        querySelectorAll() { return []; },
        addEventListener() {}, appendChild() {}, setAttribute() {}, getAttribute() { return ''; },
        getBoundingClientRect() { return { top: 0, bottom: 0, left: 0, right: 0 }; },
    };
    return e;
}

const toasts = [];
const ctx = {
    console, setTimeout, clearTimeout, Promise, Date, Math, JSON, Number, String, Object, Array,
    document: {
        addEventListener() {}, getElementById() { return el(); },
        querySelector() { return el(); }, querySelectorAll() { return []; },
    },
    getCsrfToken: () => 'x',
    formatPlDateTime: () => '23.12.2026 12:00',
    fetch: () => Promise.resolve({
        ok: true, status: 200,
        json: () => Promise.resolve({ success: true, message: 'Status zmieniony', emails_sent: 0 }),
    }),
};
ctx.window = ctx;
ctx.window.showToast = (msg, type) => toasts.push({ msg, type });
ctx.window.location = { reload() {} };
ctx.window.innerHeight = 800;
ctx.window.innerWidth = 1200;
vm.createContext(ctx);

const src = fs.readFileSync(path.join(__dirname, '../../static/js/pages/admin/stock-orders.js'), 'utf8');
vm.runInContext(src, ctx);
vm.runInContext(`_changeOrderStatus(${JSON.stringify(process.argv[2] || 'proxy')}, 5, 'zamowione')`, ctx);
setTimeout(() => process.stdout.write(JSON.stringify(toasts)), 50);
