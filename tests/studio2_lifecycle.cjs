const fs=require('node:fs');const vm=require('node:vm');const assert=require('node:assert/strict');
const html=fs.readFileSync(process.argv[2],'utf8');
const block=html.slice(html.indexOf('async function runTool('),html.indexOf('function render(){'));
const finish=html.includes('async function finishLocalJob()')?html.slice(html.indexOf('async function finishLocalJob()'),html.indexOf('async function runTool(')):'';
const job=html.slice(html.indexOf('async function job('),html.indexOf('function demo(){job('));
function deferred(){let resolve;const promise=new Promise(r=>resolve=r);return {promise,resolve};}
async function probe(kind){
  const load=deferred(),refresh=deferred(); let count=0,renders=[];
  const ctx=vm.createContext({submission:()=>({budget:'0'}),invalidateStatus:()=>{},ready:true,busy:false,catalog:{learn:{}},toolResults:{},curveSelections:{},formDraft:()=>({budget:'0'}),message:()=>{},render:()=>renders.push(ctx.busy),loadCatalog:()=>load.promise,refresh:()=>refresh.promise,setInterval:()=>1,clearInterval:()=>{},window:{pywebview:{api:{run_action:async()=>{count++;return {ok:true};},demo:async()=>{count++;return {ok:true};}}}},runs:[],autoQuote:false});
  vm.runInContext(finish+block+job,ctx);
  const start=kind==='tool'?()=>vm.runInContext('runTool("learn")',ctx):()=>vm.runInContext('job("demo", "CN_A")',ctx);
  const first=start();await new Promise(r=>setImmediate(r));
  assert.equal(ctx.busy,true,'must stay busy while catalog refresh is pending');
  await start();assert.equal(count,1,'must not submit duplicate during pending refresh');
  load.resolve();await new Promise(r=>setImmediate(r));assert.equal(ctx.busy,true,'must stay busy while state refresh is pending');
  refresh.resolve();await first;assert.equal(ctx.busy,false);assert.equal(renders.at(-1),false,'render enabled controls before returning');
  await start();assert.equal(count,2,'next action runs normally');
}
(async()=>{for(const kind of ['tool','job'])await probe(kind);console.log('STUDIO2_BUSY_LIFECYCLE_PASS')})().catch(err=>{console.error(err);process.exit(1)});
