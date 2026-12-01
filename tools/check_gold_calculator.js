// Hermetic calculator checks. Run: node tools/check_gold_calculator.js
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const script = fs.readFileSync('templates/_gold_calculator.js.html', 'utf8');
const names = ['entry','sl','tp1','tp2','contract','lots','spread','slippage','commission','budget','side','result'];
const els = Object.fromEntries(names.map(n => ['gold-calc-'+n, {value:'', textContent:'', addEventListener(type, cb){this[type] = cb;}}]));
let store = {};
const sessionStorage = {getItem:k=>store[k] ?? null, setItem:(k,v)=>{store[k]=v;}};
vm.runInNewContext(script, {document:{getElementById:id=>els[id]}, Number, Math, sessionStorage});
const set = (key,val) => {els['gold-calc-'+key].value = String(val);};
const run = () => els['gold-calc-entry'].input();
const output = () => els['gold-calc-result'].textContent;
set('side','BUY'); set('entry',3000); set('sl',2990); set('tp1',3010); set('tp2',3020); set('contract',100); set('lots',0.1); set('spread',0.4); set('slippage',0.1); set('commission',6); set('budget',105);
run(); assert.match(output(), /−\$105\.60/); assert.match(output(), /TP1: \+\$94\.40/); assert.match(output(), /TP2: \+\$194\.40/); assert.match(output(), /0\.099431 lots/);
set('side','SELL'); set('sl',3010); set('tp1',2990); set('tp2',2980); run(); assert.match(output(), /−\$105\.60/); assert.match(output(), /TP1: \+\$94\.40/);
set('tp2',3001); run(); assert.match(output(), /Check the broker level order/);
set('tp2',2980); set('spread',''); run(); assert.match(output(), /Enter valid values/);
set('spread',0); set('slippage',0); set('commission',0); run(); assert.match(output(), /−\$100\.00/);
set('contract',-1); run(); assert.match(output(), /Enter valid values/);
set('contract',100); set('entry','1e308'); set('sl','1e-200'); set('tp1','1e308'); set('tp2','1e308'); run(); assert.match(output(), /Check the broker level order|outside the supported/);
// Inputs survive a full-screen auto-refresh: a fresh page load restores them.
set('side','BUY'); set('entry',3000); set('sl',2990); set('tp1',3010); set('tp2',3020); set('contract',100); set('lots',0.1); set('spread',0.4); set('slippage',0.1); set('commission',6); set('budget',105);
run(); assert.match(output(), /−\$105\.60/);
const els2 = Object.fromEntries(names.map(n => ['gold-calc-'+n, {value:'', textContent:'', addEventListener(type, cb){this[type] = cb;}}]));
vm.runInNewContext(script, {document:{getElementById:id=>els2[id]}, Number, Math, sessionStorage});
assert.equal(els2['gold-calc-entry'].value, '3000', 'entry restored after reload');
assert.equal(els2['gold-calc-side'].value, 'BUY', 'side restored after reload');
assert.match(els2['gold-calc-result'].textContent, /−\$105\.60/, 'result recomputed from restored inputs');
console.log('Gold calculator checks passed');
