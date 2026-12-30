// Run with Node >= 18, using a local deterministic service-worker mock.
// This checks lifecycle behavior, not an installed browser or Android launcher.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const scope = 'https://example.invalid/evoquant/';
const handlers = {}, deleted = [], fetched = [];
let requests = [], claimed = false;
const caches = {
  open: async name => {
    assert.equal(name, 'evoquant-mobile-shell-3');
    return {addAll: async items => { requests = items; }, match: async key => 'cached:'+key};
  },
  keys: async () => ['other-site','evoquant-mobile-shell-1','evoquant-mobile-shell-2','evoquant-mobile-shell-3'],
  delete: async key => { deleted.push(key); return true; },
};
const self = {registration: {scope}, clients: {claim: async () => {claimed = true;}}, addEventListener: (k,v) => {handlers[k]=v;}};
vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../src/evoquant/mobile_app/sw.js'),'utf8'), {self,caches,URL,Request,fetch: req => {fetched.push(req);}});
async function run(){
  let p;
  handlers.install({waitUntil: v => {p=v;}}); await p;
  assert.equal(requests.length,6);
  assert.ok(requests.every(r => r.cache==='reload'));
  for(const n of [192,512]) assert.ok(requests.some(r=>r.url===scope+`icon-${n}.png`));
  handlers.activate({waitUntil: v=>{p=v;}}); await p;
  assert.deepEqual(deleted,['evoquant-mobile-shell-1','evoquant-mobile-shell-2']); assert.ok(claimed);
  handlers.fetch({request:new Request(scope+'icon-192.png'),respondWith:v=>{p=v;}});
  assert.equal(await p,'cached:./icon-192.png');
  const prev=p;
  handlers.fetch({request:new Request('https://outside.invalid/icon-192.png'),respondWith:v=>{p=v;}});
  assert.equal(prev,p); assert.equal(fetched.length,0);
  console.log('Mobile shell cache v1/v2→v3 mocked lifecycle PASS');
}
run().catch(e=>{console.error(e);process.exitCode=1;});
