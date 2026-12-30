"use strict";
const CACHE="evoquant-mobile-shell-3";
const ASSETS=["./index.html","./style.css","./app.js","./manifest.webmanifest","./icon-192.png","./icon-512.png"];
self.addEventListener("install",e=>e.waitUntil(caches.open(CACHE).then(c=>c.addAll(ASSETS.map(path=>new Request(new URL(path,self.registration.scope),{cache:"reload"}))))));
self.addEventListener("activate",e=>e.waitUntil(caches.keys().then(keys=>Promise.all(keys.filter(k=>k.startsWith("evoquant-mobile-shell-")&&k!==CACHE).map(k=>caches.delete(k)))).then(()=>self.clients.claim())));
self.addEventListener("fetch",e=>{
 if(e.request.method!=="GET")return;
 const u=new URL(e.request.url),scope=new URL(self.registration.scope);
 if(u.origin!==scope.origin||!u.href.startsWith(scope.href))return;
 const relative="./"+u.pathname.slice(scope.pathname.length);
 if(e.request.mode==="navigate"&&(relative==="./"||relative==="./index.html")){
  e.respondWith(caches.open(CACHE).then(c=>c.match("./index.html")).then(r=>r||fetch(e.request)));return;
 }
 if(!ASSETS.includes(relative)||u.search)return;
 e.respondWith(caches.open(CACHE).then(c=>c.match(relative)).then(r=>r||fetch(e.request)))
});
