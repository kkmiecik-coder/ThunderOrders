// Atrapa DOM: sprawdza, co trafia do innerHTML, a co do textContent powiadomienia.
const path = require('path');
const tresc = { textContent: '' };
const toast = { innerHTML: '', style: {}, addEventListener() {}, remove() {}, querySelector: () => tresc };
global.window = {};
global.setTimeout = () => 0;
global.document = { getElementById: () => ({ appendChild() {} }), createElement: () => toast };
require(path.join(__dirname, '../../static/js/components/toast.js'));
window.showToast('<img src=x onerror=alert(1)>', 'info');
console.log(JSON.stringify({ html: toast.innerHTML, tekst: tresc.textContent }));
