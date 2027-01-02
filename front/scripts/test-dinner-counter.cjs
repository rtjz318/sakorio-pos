// Run from the repository root with the local Docker stack and a fresh dinnerqaNN database name.
// Copy the production-static browser build to tmp/dinner-public. No real printer or external requests.
// PLAYWRIGHT_MODULE and CHROME_PATH may point to existing local installations.
// node front/scripts/test-dinner-counter.cjs dinnerqa107 200
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'playwright'), assert=require('node:assert/strict'),{spawn}=require('child_process'),{createInterface}=require('readline');
const db=process.argv[2];
assert.match(db,/^dinnerqa\d+$/);
const proc=spawn('docker',['exec','-i','-e','PYTHONPATH=/app','-e','DB_NAME='+db,'pos-back','python','-u','tests/dinner_bridge.py'],{stdio:['pipe','pipe','inherit']});
const wait=new Map();let seq=0;
createInterface({input:proc.stdout}).on('line',l=>{if(l.startsWith('{"wake":'))return trigger(JSON.parse(l).wake);if(!l.startsWith('{"seq":'))return;let m=JSON.parse(l);wait.get(m.seq)?.(m);wait.delete(m.seq)});
function rpc(d){return new Promise((resolve,reject)=>{let ix=++seq;wait.set(ix,v=>v.error?reject(Error(v.error)):resolve(v.result));proc.stdin.write(JSON.stringify({...d,seq:ix})+'\n')})}

proc.on('exit',()=>{for(const go of wait.values())go({error:'bridge exited'})});
const base='https://phone.invalid';
const menus={
 R:['R3 Kotteri Collagen Ramen',1380,'Regular'],U:['R3 Kotteri Collagen Ramen',1380,'Free Upsize'],L:['R3 Kotteri Collagen Ramen',1480,'Large'],X:['R3 Kotteri Collagen Ramen',1580,'Extra Large'],
 T:['T2 Spicy Tsukemen',1480,'Free Upsize'],M:['M1 Mazesoba Dry Noodles',1280,'Free Upsize'],Y:['T2 Spicy Tsukemen',1580,'Large'],Z:['M1 Mazesoba Dry Noodles',1480,'Extra Large'],A:['Ayataka Green Tea',280],H:['Genmaicha (Hot)',280],C:['C1 Deep Fried Chicken',600,'2 pcs'],K:['C1 Deep Fried Chicken',1100,'4 pcs'],D:['D1 French Fries',500],S:['Coca-Cola',280],P:['Sprite',280],G:['D3 Cream Croquette',1000]};
const fs=require('node:fs'),path=require('node:path');
const n=Number(process.argv[3]||200),dir=path.resolve(process.env.QA_WEB_ROOT||'tmp/dinner-public');
menus.E=[menus.R[0],1680,'Regular','Boiled seasoned egg','Spring onion'];
menus.B=[menus.Y[0],1780,'Large','Kimchi'];
menus.N=[menus.Z[0],1580,'Extra Large','Spring onion'];
const baskets=['R','Y','K','AH','ZC','LSP','XGK','YHA','ZRCP','XZYKAS',
               'E','B','C','PS','NK','RHA','EGC','BSP','NEKS','XNBCAH'];
const flows=['Standard','Remove extra side','Add quantity','Reduce quantity','Return to menu','Double tap','Lost request','Lost reply','Replay save','Stalled GPS'];
const money=c=>(c/100).toFixed(2);
function cents(list){
 const sum=list.reduce((s,k)=>s+menus[k][1],0),svc=Math.round(sum/10);
 return sum+svc+Math.round(svc*0.09)+[...new Set(list)].reduce((s,k)=>s+Math.round(menus[k][1]*list.filter(v=>v===k).length*9/100),0);
}
const sleep=ms=>new Promise(ok=>setTimeout(ok,ms));
let trigger=()=>{},tabs,workers=[],stop=false,failure;
const prints=[],failed=new Set(),events=[];
async function printer(page,lane){
 const src=require('node:module').stripTypeScriptTypes(fs.readFileSync('front/src/app/services/morinaga-receipt.ts','utf8')).replaceAll('export async function','async function');
 await page.addScriptTag({content:src});
 let pending=false,running=false;
 async function pump(){
  pending=true;if(running||stop)return;
  running=true;
  try{
   while(pending&&!stop){
    pending=false;
    const jobs=await rpc({lane});
    for(const j of jobs){
     const slip=j.payload,prep=j.job_type!=='customer_receipt';
     const fail=prep&&j.order_id%17===0&&!failed.has(j.id);
     if(fail)failed.add(j.id);
     else{
      assert(!prints.some(p=>p.id===j.id));
      const bytes=await page.evaluate(async p=>{const b=await renderMorinagaReceipt(p);return [b.length,...b.slice(-3)]},slip);
      assert(bytes[0]>1000);assert.deepEqual(bytes.slice(1),[29,86,0]);
      prints.push({lane,id:j.id,order:j.order_id,kind:slip.receipt_type,station:slip.station_name,total:slip.total_cents,items:slip.items.map(x=>[x.name,x.quantity]),options:slip.items.map(x=>[x.name,x.customization||'']),bytes:bytes[0]});
     }
     await rpc({lane,finish:j.id,token:j.lease_token,fail});
    }
    if(jobs.length)pending=true;
   }
  }catch(e){failure=e;console.error(e);stop=true}finally{running=false}
 }
 workers.push(pump);
}
async function scenario(browser,id){
 const f=Math.floor((id-1)/10)%10,b=(id-1)%10+(id>100?10:0);
 const table=id<=100?1+(id-1)%20:1+(Math.floor((id-101)/2)%20);
 const info=tabs[table-1],list=[...baskets[b]],final=f===2?[...list,list[0]]:list,total=cents(final);
 const p=await browser.newPage({viewport:{width:[360,375,390,412,430][(id+f)%5],height:844},serviceWorkers:'block'});
 let stage='menu',posts=0,order,started,reply,errors=[];
 p.setDefaultTimeout(12000);
 p.on('dialog',d=>d.accept());p.on('pageerror',e=>errors.push(e.message.slice(0,80)));
 await p.routeWebSocket(/.*/,()=>{});
 await p.addInitScript(()=>{window.__geo=0;Object.defineProperty(navigator,'geolocation',{value:{getCurrentPosition(){window.__geo++}}})});
 await p.route('**/*',async r=>{
  try{
   const req=r.request(),u=new URL(req.url()),method=req.method();
   if(u.origin!==base&&u.hostname!=='api.sakorio.com')return r.abort();
   if(!u.pathname.startsWith('/api/')&&u.hostname!=='api.sakorio.com'){
    const file=path.join(dir,u.pathname.startsWith('/menu/')?'index.html':u.pathname);
    if(!file.startsWith(dir+path.sep)||!fs.existsSync(file))return r.fulfill({status:404,body:''});
    return r.fulfill({path:file});
   }
   const endpoint=u.pathname.replace(/^\/api\//,'/')+u.search;
   if(endpoint.startsWith('/ws-token'))return r.fulfill({json:{}});
   const save=method==='POST'&&/\/menu\/[^/]+\/order$/.test(u.pathname);
   if(save&&++posts===1&&f===6)return r.abort('connectionreset');
   if(/request-payment|hitpay/i.test(endpoint))throw Error('unexpected second checkout');
   const d={method,path:endpoint,body:req.postData(),ip:1+Math.floor((id-1)/50)};
   const ans=await rpc(d);
   if(ans.status>=400)errors.push([method,ans.status,ans.body.slice(0,90)]);
   if(save&&ans.status===200){
    const value=JSON.parse(ans.body);
    assert(value.counter_checkout);
    if(order)assert.equal(order,value.order_id);
    order=value.order_id;
    if(f===7&&posts===1)return r.abort('connectionreset');
    if(f===8){const again=JSON.parse((await rpc(d)).body);assert(again.duplicate&&again.counter_checkout);assert.equal(again.order_id,order)}
    reply=Date.now();
   }
   return r.fulfill({status:ans.status,body:ans.body,contentType:ans.type});
  }catch(e){errors.push(e.message);await r.abort().catch(()=>{})}
 });
 try{
  await p.goto(base+'/menu/'+info.token+'?qr_access='+info.qr);
  const add=async k=>{
   let [name,,choice]=menus[k];
   await p.getByRole('button',{name:'Add '+name+' to cart',exact:true}).first().click();
   if(choice){
    const opts=p.locator('dialog.modifier-dialog');
    for(const option of menus[k].slice(2))await opts.getByText(option,{exact:true}).click();
    await opts.locator('.modifier-add').click();await opts.waitFor({state:'detached'});
   }
  };
  const box=p.locator('.cart-expanded-content'),review=async()=>{await p.getByRole('button',{name:'Review current cart'}).click();await box.waitFor()};
  for(const k of list)await add(k);
  if(f===1)await add('D');
  stage='cart';await review();assert.equal(await box.getByRole('textbox').count(),0);
  const row=k=>box.locator('.cart-item-card').filter({hasText:menus[k][0]}).first();
  if(f===1){await row('D').locator('.minus').click();await row('D').waitFor({state:'detached'})}
  if(f===2||f===3){
   await row(list[0]).locator('.plus').click();
   await row(list[0]).getByText('2',{exact:true}).waitFor();
  }
  if(f===3)await row(list[0]).locator('.minus').click();
  if(f===4){await p.locator('.cart-back-button').click();await review()}
  assert.equal(await box.getByRole('button',{name:/Pay with HitPay/i}).count(),0);
  await box.getByText(new RegExp(money(total).replace('.','[.]'))).first().waitFor();
  assert((await box.innerText()).includes(money(total)),'wrong cart total '+total);
  const button=box.getByRole('button',{name:'Pay at counter',exact:true}).first();
  stage='checkout';await button.waitFor();started=Date.now();
  if(f===5)await button.evaluate(e=>{e.click();e.click()});else await button.click();
  await p.getByText(/Your order has been sent to the kitchen/).waitFor();
  const elapsed=Date.now()-started;
  assert.equal(await p.evaluate(()=>window.__geo),0);
  assert.equal(posts,[6,7].includes(f)?2:1);assert(order);assert.deepEqual(errors,[]);
  return {id,table,order,flow:flows[f],basket:final.join(''),total,posts,replyMs:reply-started,confirmMs:elapsed};
 }catch(e){console.error(id,stage,errors.slice(0,3),e.message.slice(0,160),(await p.locator('body').innerText()).slice(-270));throw e}
 finally{await p.close()}
}
async function main(){
 const browser=await chromium.launch({executablePath:process.env.CHROME_PATH,headless:true});
 let timer;
 try{
  tabs=await rpc({init:true});
  for(let i=0;i<2;i++)await printer(await browser.newPage(),i);
  trigger=id=>{events.push(id);if(id%13!==0)workers.forEach(w=>w())};
  timer=setInterval(()=>workers.forEach(w=>w()),1000);
  const results=[];
  for(let i=0;i<n;i+=10){
   const wave=await Promise.allSettled(Array.from({length:Math.min(n-i,10)},(_,k)=>scenario(browser,i+k+1)));
   for(const v of wave){if(v.status==='rejected')throw v.reason;results.push(v.value)}
   if(failure)throw failure;
   console.log('Confirmed',results.length,'rendered',prints.length);
  }
  const drain=async()=>{
   for(let i=0;i<180;i++){if(failure)throw failure;const a=await rpc({audit:true});if(a.jobs.every(j=>j.done))return a;await sleep(300)}
   throw Error('undelivered tickets');
  };
  const before=await drain();
  console.log('unpaid audit',before.orders.length,before.jobs.length,before.count,before.cents);
  fs.writeFileSync('tmp/'+db+'.json',JSON.stringify({results,prints,events,failed:[...failed],before}));
  assert.equal(before.orders.length,n);assert.equal(before.cents,0);assert.equal(new Set(results.map(v=>v.order)).size,n);
  for(const v of results){
   const o=before.orders.find(x=>x.id===v.order);assert(o.released&&!o.paid&&o.requested&&o.table===v.table);
   const js=before.jobs.filter(x=>x.order===v.order),bill=js.find(j=>j.kind==='UNPAID BILL');
   const prep=js.filter(j=>j!==bill);
   assert(bill&&prep.length);assert(prep.every(j=>j.done<=bill.pickup));
   v.firstPickupMs=Math.min(...prep.map(j=>j.pickup-j.created));v.kitchenMs=Math.max(...prep.map(j=>j.done-j.created));v.billMs=bill.done-bill.created;
   v.retry=prep.some(j=>j.attempts>1);
   const tickets=prints.filter(x=>x.order===v.order),due=tickets.find(x=>x.id===bill.id);
   assert.equal(due.lane,0);assert.equal(due.total,v.total);
   assert.equal(tickets.at(-1),due);
   for(const k of new Set(v.basket)){
    const [name,,...choices]=menus[k];
    const options=tickets.flatMap(t=>t.options).filter(([label])=>label===name);
    assert.equal(options.length,2);
    for(const [,opts] of options)for(const choice of choices)assert(opts.includes(choice),name+' '+opts+' missing '+choice);
   }
   const expected=[...new Set(v.basket)].map(k=>[menus[k][0],[...v.basket].filter(z=>z===k).length]);
   assert.deepEqual(due.items.sort(),expected.slice().sort());
   const groups=[
    [0,'P2 Xprinter - Ramen & Dry Ramen','RULXTMYZEBN'],
    [1,'FRIED FOOD','CKDG'],
    [1,'DRINKS','AHSP'],
   ];
   const prepSlips=tickets.filter(j=>j!==due);
   assert.equal(prepSlips.length,groups.filter(([, ,keys])=>[...v.basket].some(k=>keys.includes(k))).length);
   for(const [lane,station,keys] of groups){
    const items=expected.filter(([name])=>[...keys].some(k=>menus[k][0]===name));
    const slips=prepSlips.filter(j=>j.lane===lane&&j.station===station);
    assert.equal(slips.length,Number(items.length>0));
    if(items.length){
     assert.equal(slips[0].kind,'KITCHEN');
     assert.deepEqual(slips[0].items.sort(),items.sort());
    }
   }
  }
  assert.equal(events.length,n);assert.equal(new Set(events).size,n);
  assert.equal(prints.length,before.jobs.length);
  const summary={results,prints,events,failed:[...failed],before};
  fs.writeFileSync('tmp/'+db+'.json',JSON.stringify(summary));
  const settled=process.argv.includes('--settle-all')?results:results.filter((v,i)=>i%8===0);
  for(const [i,v] of settled.entries()){
   const pay=amount=>rpc({staff:true,method:'PUT',path:'/orders/'+v.order+'/mark-paid',body:JSON.stringify({payment_method:i%2?'card_terminal':'cash',expected_total_cents:amount})});
   assert.equal((await pay(v.total+1)).status,409);
   const ok=await pay(v.total);assert.equal(ok.status,200,ok.body.slice(0,100));
   assert((await pay(v.total)).status>=400);
   workers.forEach(w=>w());
  }
  const after=await drain();
  assert.equal(after.cents,settled.reduce((t,v)=>t+v.total,0));
  assert.equal(after.count,settled.length);
  assert.equal(after.jobs.length,before.jobs.length+2*settled.length);
  for(const v of settled){
   const copies=prints.filter(j=>j.order===v.order&&j.kind==='CUSTOMER RECEIPT');
   assert.deepEqual(copies.map(j=>j.station).sort(),['Customer Copy','Restaurant Copy']);
   assert(copies.every(j=>j.lane===0&&j.total===v.total));
  }
  summary.settlement={orders:settled.map(v=>v.order),count:after.count,cents:after.cents,jobs:after.jobs.length};
  fs.writeFileSync('tmp/'+db+'.json',JSON.stringify(summary,null,1));
  console.log('PASS',n,'checkouts',prints.length,'renders',failed.size,'recovered',after.count,'settlements');
 }finally{stop=true;clearInterval(timer);await browser.close()}
}
main().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>proc.stdin.end());
