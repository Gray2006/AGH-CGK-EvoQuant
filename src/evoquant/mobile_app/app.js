"use strict";
const $=id=>document.getElementById(id);
const TARGETS=["limit_touch","limit_close","intraday_ge5","close_ge5"];
const METHODS={cross_sectional_factor_rank:"固定因子排序",heldout_validated_model_rank:"历史模型排序"};
const STATUS={declared_full_roster_covered:"声明名单覆盖达标",sample_or_incomplete_roster:"样本 / 不完整名单"};
let report=null,target=TARGETS[0],generation=0;
const finite=x=>typeof x==="number"&&Number.isFinite(x);
const ratio=x=>finite(x)&&x>=0&&x<=1;
const count=x=>Number.isSafeInteger(x)&&x>=0&&x<=6500;
const own=(o,k)=>Object.prototype.hasOwnProperty.call(o,k);
const consistent=(v,n,d)=>ratio(v)&&Math.abs(v-(d?n/d:0))<=0.000000500001;
const obj=x=>x!==null&&typeof x==="object"&&!Array.isArray(x);
const date=x=>typeof x==="string"&&/^\d{4}-\d{2}-\d{2}$/.test(x)&&!isNaN(Date.parse(x))&&new Date(x).toISOString().slice(0,10)===x;
const txt=(tag,s,cls)=>{const n=document.createElement(tag);n.textContent=s;if(cls)n.className=cls;return n};
const pct=x=>finite(x)?(100*x).toFixed(2)+"%":"—";
const money=x=>new Intl.NumberFormat("zh-CN",{style:"currency",currency:"CNY",maximumFractionDigits:2}).format(x);
const fail=()=>{throw new Error("报告结构不受支持或数据不完整")};
function validate(r){
 if(!obj(r)||r.schema!=="evoquant.market-scan-report/1"||!date(r.session)||typeof r.as_of!=="string"||!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/.test(r.as_of)||isNaN(Date.parse(r.as_of))||new Date(r.as_of).toISOString().replace(".000Z","Z")!==r.as_of||r.session>r.as_of.slice(0,10)||!["mainboard","all"].includes(r.scope)||!["declared_full","sample","synthetic"].includes(r.dataset_kind)||!own(STATUS,r.coverage_status))fail();
 if(![r.manifest_sha256,r.roster_sha256,r.price_sha256].every(x=>typeof x==="string"&&/^[a-f0-9]{64}$/.test(x)))fail();
 if(!obj(r.coverage)||!own(r.coverage,r.session)||!obj(r.features)||!obj(r.rankings)||!obj(r.models)||!obj(r.sectors))fail();
 const c=r.coverage[r.session];
 if(!obj(c)||![c.expected,c.observed,c.feature_ready,c.missing].every(count)||c.feature_ready>c.observed||c.observed>c.expected||c.missing!==c.expected-c.observed||!consistent(c.coverage,c.observed,c.expected)||!consistent(c.feature_coverage,c.feature_ready,c.expected))fail();
 const full=r.dataset_kind==="declared_full"&&c.expected>=(r.scope==="mainboard"?1000:3000)&&c.coverage>=.95&&c.feature_coverage>=.8;
 if((r.coverage_status==="declared_full_roster_covered")!==full)fail();
 const features=Object.keys(r.features);
 if(features.length!==c.feature_ready)fail();
 const featureSectorCounts=new Map();
 for(const s of features){const f=r.features[s];if(!/^\d{6}$/.test(s)||r.scope==="mainboard"&&!/^(00|60)/.test(s)||!obj(f)||typeof f.sector!=="string"||f.sector.length>300||!obj(f.factors)||!finite(f.factors.day_return)||!finite(f.factors.momentum5)||!ratio(f.factors.sector_breadth)||!own(r.sectors,f.sector))fail();featureSectorCounts.set(f.sector,(featureSectorCounts.get(f.sector)||0)+1);}
 for(const t of TARGETS){
  const a=r.rankings[t],m=r.models[t];if(!Array.isArray(a)||a.length!==features.length||!obj(m)||m.target!==t||typeof m.status!=="string")fail();
  const seen=new Set();let prev=null;
  for(const x of a){
   if(!obj(x)||!own(r.features,x.symbol)||seen.has(x.symbol)||!finite(x.score)||x.score<0||x.score>100||!own(METHODS,x.method)||!(x.historical_calibrated_estimate===null||ratio(x.historical_calibrated_estimate)))fail();
   if(x.historical_calibrated_estimate!==null&&(x.method!=="heldout_validated_model_rank"||r.coverage_status!=="declared_full_roster_covered"||m.status!=="validated_on_declared_history"))fail();
   if(prev&&(prev.score<x.score||prev.score===x.score&&prev.symbol>x.symbol))fail();prev=x;seen.add(x.symbol);
  }
 }
 if(Object.keys(r.sectors).length>6500)fail();
 let sectorExpected=0,sectorObserved=0;
 for(const [s,v] of Object.entries(r.sectors)){if(!s||s.length>300||!obj(v)||!count(v.expected)||!count(v.return_members)||v.return_members>v.expected||!(v.mean_return===null||finite(v.mean_return))||!(v.up_breadth===null||ratio(v.up_breadth))||(featureSectorCounts.get(s)||0)>v.return_members)fail();sectorExpected+=v.expected;sectorObserved+=v.return_members;}
 if(sectorExpected>c.expected||sectorObserved>c.observed)fail();
 return r;
}
function notice(s,ready=false){$("notice").textContent=s;$("notice").dataset.ready=String(ready)}
function render(){
 if(!report)return;
 const c=report.coverage[report.session];
 $("coverage").textContent=pct(c.coverage);
 $("counts").textContent=c.observed+" / "+c.expected+" 只";
 $("ready").textContent=String(c.feature_ready);
 $("scope").textContent=report.scope==="mainboard"?"沪深主板":"全A声明名单";
 const kind={declared_full:"声明完整名单",sample:"样本",synthetic:"人工模拟"}[report.dataset_kind];
 notice("历史报告 · "+report.session+" · "+kind+" · 非实时",true);
 $("source").textContent="交易日 "+report.session+" | 报告截止 "+report.as_of+" | "+STATUS[report.coverage_status]+" | 输入哈希 "+report.price_sha256.slice(0,12)+"… | 文件仅在本机读取，手机端未重算验证。";
 renderRankings();renderSectors();
}
function renderRankings(){
 if(!report)return;
 const a=report.rankings[target],q=$("search").value.trim();
 $("method").textContent=a.length?METHODS[a[0].method]:"无候选";
 const result=a.map((x,i)=>[x,i+1]).filter(([x])=>!q||x.symbol.includes(q)).slice(0,q?30:5);
 const host=$("rankings");host.replaceChildren();
 if(!result.length){host.append(txt("article","无匹配候选","empty"));return}
 for(const [x,i] of result){
  const f=report.features[x.symbol],card=txt("article","","rank"),body=txt("div",""),score=txt("div",x.score.toFixed(2),"score");
  body.append(txt("strong",x.symbol),txt("small",f.sector));
  score.append(txt("small",x.historical_calibrated_estimate===null?"无校准值":"历史估计 "+pct(x.historical_calibrated_estimate)));
  card.append(txt("span",String(i).padStart(2,"0"),"number"),body,score,txt("div","当日 "+pct(f.factors.day_return)+" · 5日 "+pct(f.factors.momentum5)+" · 板块上涨 "+pct(f.factors.sector_breadth),"factors"));host.append(card)
 }
}
function renderSectors(){
 const host=$("sector-list");host.replaceChildren();
 const rows=Object.entries(report.sectors).filter(([,v])=>v.mean_return!==null).sort((a,b)=>b[1].mean_return-a[1].mean_return);
 if(!rows.length)host.append(txt("article","无板块观察","empty"));
 for(const [s,v] of rows){
  const row=txt("article","","sector-row"),left=txt("div",""),right=txt("div","");
  left.append(txt("strong",s),txt("small",v.return_members+"/"+v.expected+" 只有效"));
  right.append(txt("strong",pct(v.mean_return),v.mean_return>=0?"up":"down"),txt("small","上涨 "+pct(v.up_breadth)));
  row.append(left,right);host.append(row)
 }
}
$("file").addEventListener("change",async e=>{
 const file=e.target.files[0],id=++generation;if(!file)return;
 try{if(file.size>32*1024*1024)throw new Error("报告超过32MB");
  const parsed=validate(JSON.parse(await file.text()));if(id!==generation)return;
  report=parsed;render()
 }catch(err){if(id===generation)notice("导入失败："+err.message+(report?"；保留上一份报告":""))}
 finally{if(id===generation)e.target.value=""}
});
document.querySelectorAll("[data-target]").forEach(b=>b.addEventListener("click",()=>{target=b.dataset.target;document.querySelectorAll("[data-target]").forEach(x=>x.setAttribute("aria-pressed",String(x===b)));renderRankings()}));
$("search").addEventListener("input",renderRankings);
document.querySelectorAll("[data-view]").forEach(b=>b.addEventListener("click",()=>{
 document.querySelectorAll(".view").forEach(s=>s.hidden=s.id!==b.dataset.view);
 document.querySelectorAll("[data-view]").forEach(x=>x===b?x.setAttribute("aria-current","page"):x.removeAttribute("aria-current"));window.scrollTo(0,0)
}));
$("calculate").addEventListener("click",()=>{
 const host=$("risk-result");host.replaceChildren();
 const ids=["shares","cost","price","remain","stress"],values=ids.map(id=>$(id).value.trim());
 const [n,c,p,k,d]=values.map(Number);
 if(values.some(x=>x==="")||![n,c,p,k,d].every(finite)||!Number.isSafeInteger(n)||!Number.isSafeInteger(k)||n<=0||n>1e9||k<0||k>n||c<.01||c>1e6||p<.01||p>1e6||d<0||d>100){host.append(txt("article","请输入有效的股数、价格及跌幅。","empty"));return}
 const items=[["参考市值",money(n*p)],["当前浮动损益",money(n*(p-c))],["回到成本需涨幅",pct(c/p-1)],["假设卖出所得（未扣费用）",money((n-k)*p)],["满仓情景的额外损失",money(n*p*d/100)],["保留股数情景的额外损失",money(k*p*d/100)]];
 for(const [label,value] of items){const row=txt("article","","risk-result");row.append(txt("small",label),txt("strong",value,"risk-value"));host.append(row)}
});
if("serviceWorker" in navigator&&window.isSecureContext&&location.hostname!=="appassets.androidplatform.net")navigator.serviceWorker.register("sw.js").catch(()=>{});
