// Hermetic client-side checks. Run: node tools/check_gold_alerts.js
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const source = fs.readFileSync('templates/_gold_alerts.js.html', 'utf8');
const stamp = () => new Date().toISOString().slice(0, 16).replace('T', ' ');
const guide = (price = 3000) => ({available: true, last_bar_time: stamp(), source: 'test', atr14: 10, risk_distance: 15,
  buy: {entry: price, sl: price - 15, tp1: price + 22.5, tp2: price + 37.5},
  sell: {entry: price, sl: price + 15, tp1: price - 22.5, tp2: price - 37.5},
  playbook: {available:true, status:'WAIT FOR TRIGGER / RECLAIM', headline:'Waiting', last_bar_time:stamp(), recommended_key:'pullback', confluence_passed:2, confluence_total:5, confluence:[],
    radar:{available:true,level:'CALM',score:10},
    recommended:{label:'Pullback',entry:price,zone_low:price-1,zone_high:price+1,sl:price-15,tp1:price+22.5,tp2:price+37.5},
    alternate:{label:'Breakout',entry:price+1,zone_low:price,zone_high:price+2,sl:price-14,tp1:price+23.5,tp2:price+38.5},
    sell_reference:{active:true,label:'Short',entry:price,zone_low:price-1,zone_high:price+1,sl:price+15,tp1:price-22.5,tp2:price-37.5}}});
const ids = ['gold-pattern-status','gold-pattern-confluence','gold-confluence-list','gold-pattern-primary-title','gold-primary-entry','gold-primary-zone','gold-primary-sl','gold-primary-tp1','gold-primary-tp2','gold-primary-trigger','gold-primary-stop-basis','gold-primary-ladder-wrap','gold-copy-primary','gold-copy-status', ...['sl','entry','tp1','tp2','spot'].map(k => 'gold-ladder-'+k),'gold-pattern-alternate','gold-pattern-short','gold-pattern-radar','gold-trigger-buy','gold-trigger-bear','gold-trigger-radar','gold-trigger-entry','gold-trigger-tp1','gold-trigger-sl','gold-alert-data','gold-alert-test','gold-alert-toggle','gold-alert-mute','gold-alert-volume','gold-alert-notify','gold-pin-buy','gold-pin-sell','gold-clear-pin','gold-check-now','gold-alert-status','gold-alert-pin','gold-alert-last','gold-guide-unavailable','gold-guide-levels','gold-guide-reason','gold-guide-meta','refresh-status','refreshed-at','gold-spot-price', ...['buy','sell'].flatMap(s => ['entry','sl','tp1','tp2'].map(f => `gold-${s}-${f}`))];
const els = Object.fromEntries(ids.map(id => [id, {textContent:'', value:'', hidden:false, disabled:false, style:{}, setAttribute(){}}]));
els['gold-alert-data'].textContent = JSON.stringify({tf:'1h', symbol:'GOLD', source_label:'MT5 broker OHLC (GOLD)', manual_5m:guide()});
let data = {}, response = guide(), fail = false, fetches = 0, tones = 0, copied = "", pauses = 0, resumes = 0;
class Audio { constructor(){this.state='running'; this.currentTime=0; this.destination={};} createOscillator(){tones++; return {frequency:{},connect(){},start(){},stop(){}};} createGain(){return {gain:{setValueAtTime(){},exponentialRampToValueAtTime(){}},connect(){}};} }
const context = {document:{getElementById:id=>els[id]}, navigator:{clipboard:{writeText:async text => {copied = text;}}}, window:{AudioContext:Audio, __goldRefreshCtrl:{pause(){pauses++;}, resume(){resumes++;}, isPaused:()=>false}}, localStorage:{getItem:k=>data[k], setItem:(k,v)=>{data[k]=v;}}, location:{assign(){}},
  fetch:async()=>{fetches++; if(fail) throw Error('offline'); return {ok:true,json:async()=>({manual_5m:response, generated_at:'2026-11-30 03:15:00 UTC',
        // `spot` is the separate public proxy quote (always the 5m row) and must
        // never replace the focused candle close in the header.
        focus:{tf:'1h', candle_close:3733.5, price:3697.4}, spot:{price:3697.4}})};},
  AbortController, setTimeout:()=>1, clearTimeout(){}, setInterval:()=>2, clearInterval(){}, Date, Math, Number, JSON, String, encodeURIComponent, isFinite};
vm.runInNewContext(source, context);
const flush = () => new Promise(resolve => setImmediate(resolve));
const click = id => els[id].onclick();
(async () => {
  assert.equal(els['gold-alert-toggle'].textContent, 'Alerts: OFF');
  assert.equal(resumes, 1, 'Alerts OFF resumes the full-screen auto-refresh');
  assert.equal(pauses, 0, 'Alerts OFF does not pause the full-screen auto-refresh');
  assert.equal(els['refresh-status'].textContent, 'Auto-refresh every 60s');
  await click('gold-copy-primary'); assert.match(copied, /MT5 broker OHLC \(GOLD\) CANDLE REFERENCE ONLY, NOT AN ORDER QUOTE/); assert.match(copied, /TP2/);
  click('gold-pin-buy'); assert.match(els['gold-alert-pin'].textContent, /Pinned BUY/);
  click('gold-alert-toggle'); await flush(); assert.equal(fetches, 1); assert.equal(tones, 0);
  assert.equal(pauses, 1, 'Alerts ON pauses the full-screen auto-refresh');
  assert.match(els['refresh-status'].textContent, /full-screen refresh paused/);
  assert.equal(els['refreshed-at'].textContent, '2026-11-30 03:15:00 UTC', 'poll updates the header timestamp while alerts are ON');
  assert.match(els['gold-spot-price'].textContent, /3,733\.50/, 'poll writes the focused 1h candle close, matching the rendered header');
  assert.doesNotMatch(els['gold-spot-price'].textContent, /3,697\.40/, 'the public proxy quote never overwrites the header price');
  response = guide(3023); click('gold-check-now'); await flush(); assert.match(els['gold-alert-last'].textContent, /TP1/); assert.equal(tones, 3);
  click('gold-check-now'); await flush(); assert.equal(tones, 3, 'TP1 fires once per pin');
  response = guide(3000); click('gold-check-now'); await flush(); assert.match(els['gold-alert-last'].textContent, /ENTRY zone/); assert.equal(tones, 5);
  response = guide(2980); click('gold-check-now'); await flush(); assert.match(els['gold-alert-last'].textContent, /SL/); assert.equal(tones, 7, 'entry zone plus SL');
  click('gold-pin-sell'); response = guide(2950); click('gold-check-now'); await flush(); assert.match(els['gold-alert-last'].textContent, /TP1/);
  let count = tones; fail = true; click('gold-check-now'); await flush(); assert.match(els['gold-alert-status'].textContent, /paused/); assert(els['gold-pin-buy'].disabled);
  fail = false; response = {...guide(2800), last_bar_time:'2020-01-01 00:00'}; click('gold-check-now'); await flush(); assert.equal(tones,count); assert(els['gold-guide-levels'].hidden);
  response = guide(3000); click('gold-check-now'); await flush(); assert(!els['gold-guide-levels'].hidden); assert(!els['gold-pin-buy'].disabled);
  click('gold-clear-pin'); assert.match(els['gold-alert-pin'].textContent, /No levels/);
  response = guide(3000); response.playbook.status = 'BUY READY'; click('gold-check-now'); await flush(); assert.match(els['gold-alert-last'].textContent, /BUY READY/); const buyCount = tones;
  click('gold-check-now'); await flush(); assert.equal(tones,buyCount, 'BUY READY deduplicated');
  response = guide(3000); response.playbook.radar.level = 'HIGH'; click('gold-check-now'); await flush(); assert.match(els['gold-alert-last'].textContent, /radar HIGH/);
  response = guide(3000); response.playbook = {available:false,reason:'stale higher timeframe'}; click('gold-check-now'); await flush(); assert(els['gold-pin-buy'].disabled); assert.match(els['gold-pattern-status'].textContent,/unavailable/);
  click('gold-alert-toggle'); count = fetches; click('gold-check-now'); await flush(); assert.equal(fetches,count);
  assert.equal(resumes, 2, 'Turning Alerts OFF resumes the full-screen auto-refresh');
  console.log('Gold browser alert checks passed');
})().catch(e => {console.error(e); process.exitCode=1;});
