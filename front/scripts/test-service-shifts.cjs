// node front/scripts/test-service-shifts.cjs <APK assets/public> <family 0..19> [variant 0..14 ...]
// Use QA_WEB_ROOT, QR_DECODER_PATH, CHROME_PATH and PLAYWRIGHT_MODULE with existing builds.
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const assert = require('node:assert/strict');
const { spawn, execFileSync } = require('node:child_process');
const { createInterface } = require('node:readline');
const path = require('node:path');

const db = 'dinnerqa' + Date.now() + process.pid;
assert.match(db, /^dinnerqa\d+$/);
const proc = spawn('docker', [
  'exec', '-i', '-e', 'PYTHONPATH=/app', '-e', 'DB_NAME=' + db,
  'pos-back', 'python', '-u', 'tests/shift_bridge.py',
], { stdio: ['pipe', 'pipe', 'inherit'] });
const wait = new Map();
let seq = 0;
let created = false;
createInterface({ input: proc.stdout }).on('line', line => {
  if (!line.startsWith('{"seq":')) return;
  const message = JSON.parse(line);
  wait.get(message.seq)?.(message);
  wait.delete(message.seq);
});
function rpc(data) {
  return new Promise((resolve, reject) => {
    const id = ++seq;
    wait.set(id, reply => reply.error ? reject(Error(reply.error)) : resolve(reply.result));
    proc.stdin.write(JSON.stringify({ ...data, seq: id }) + '\n');
  });
}
proc.on('exit', () => {
  for (const go of wait.values()) go({ error: 'bridge exited' });
  // Init only succeeds when the local bridge created a fresh database for this run.
  if (created) execFileSync('docker', ['exec', 'pos-postgres', 'sh', '-c',
    'dropdb -U "$POSTGRES_USER" "$1"', 'cleanup', db]);
});

const fs = require('node:fs');
const family = Number(process.argv[3]);
assert(Number.isInteger(family) && family >= 0 && family < 20);
const lunch = family < 10, flow = family % 10;
const phone = flow < 5, online = [0,1,5,8].includes(flow);
const auto = ![1,3,6,9].includes(flow);
const mode = auto ? 'auto' : lunch ? 'force_lunch' : 'force_dinner';
const clock = (lunch === auto) ? '12:15:00' : '19:15:00';
const stir = [2,4,7,9].includes(flow);
const variants = process.argv.slice(4).map(Number);
if (!variants.length) for(let i=0;i<15;i++) variants.push(i);
const staffRoot = path.resolve(process.argv[2]), web = path.resolve(process.env.QA_WEB_ROOT || 'front/dist/front/browser');
const pos = 'https://staff.sakorio.com/pos';
const fmt = c => (c/100).toFixed(2);
const q = lunch ? 'Free Upsize' : 'Large';
const menus = {
 R:['Ramen','R3 Kotteri Collagen Ramen',1380,'Regular'],
 L:['Ramen','R3 Kotteri Collagen Ramen',lunch?1480:1580,q,'Spring onion'],
 T:['Tsukumen & Mazesoba','T2 Spicy Tsukemen',lunch?1680:1880,lunch?q:'Extra Large','Boiled seasoned egg'],
 M:['Tsukumen & Mazesoba','M1 Mazesoba Dry Noodles',lunch?1480:1580,q,'Kimchi'],
 E:['Ramen','Ajitama Egg',200], F:['Tsukumen & Mazesoba','Ajitama Egg',200],
 C:[lunch?'Izakaya Menu':'Deep Fried Menu','C1 Deep Fried Chicken',600,'2 pcs'],
 K:[lunch?'Izakaya Menu':'Deep Fried Menu','C1 Deep Fried Chicken',1100,'4 pcs'],
 D:['Izakaya Menu','D1 French Fries',500], G:['Izakaya Menu','D3 Cream Croquette',1000],
 A:['Drinks','Ayataka Green Tea',lunch?200:280], H:['Drinks','Genmaicha (Hot)',lunch?200:280],
 P:['Drinks','Calpis Soda',lunch?200:380], S:['Drinks','Sprite',lunch?200:280],
 B:['Drinks','Asahi',lunch?780:900], W:['Drinks','Plum Wine',lunch?780:1100],
 Y:['Drinks','Premium Beer',1200], I:['Rice','Rice',300], J:['Rice','Half Rice',150],
 U:['Stir Fried Menu','B2 Mapo Tofu',1200], V:['Rice','Shrimp Fried Rice',1380],
 Q:['Quick Bites','A1 Kimchi',400], N:['Quick Bites','A9 Cold Tofu',500],
 O:['','Chef special',1580]
};
const mixes = ['R','LA','TH','MP','CS','KB','IW','JY','RE','TF','LGH',
  'MCA',stir||!lunch?'UJ':'GA',lunch?'KIP':'VQ',lunch?'TBJ':'MNW'];
const sum = list => {
 const vals = [...new Set(list)].map(k=>menus[k][2]*list.filter(x=>x===k).length);
 const sub = vals.reduce((a,b)=>a+b,0), service=Math.round(sub/10);
 return sub+service+[...vals,service].reduce((a,x)=>a+Math.round(x*9/100),0);
};
const call = async (method,path,body,staff=true) => {
 const out=await rpc({method,path,staff,body:body?JSON.stringify(body):undefined});
 assert.equal(out.status,200,out.body.slice(0,150));return JSON.parse(out.body);
};
async function screen(browser, staff, ctx) {
 const root=staff?staffRoot:web;
 const p=await browser.newPage({viewport:staff?{width:1024,height:768}:{width:[360,375,390,412,430][ctx.v%5],height:844},hasTouch:true,serviceWorkers:'block'});
 ctx.pages.push(p);
 p.setDefaultTimeout(9000);
 p.on('pageerror',err=>ctx.errors.push(err.message));
 p.on('dialog',dialog=>dialog.accept());
 if(staff)await p.addInitScript(()=>{window.Capacitor={isNativePlatform:()=>true,getPlatform:()=>'android',isPluginAvailable:()=>false}});
 await p.routeWebSocket(/.*/,()=>{});
 await p.route('**/*',async r=>{
  const req=r.request(),u=new URL(req.url());
  if(u.hostname==='checkout.sandbox.hit-pay.com')
   return r.fulfill({contentType:'text/html',body:'<button>Approve simulated payment</button>'});
  if(!['api.sakorio.com',staff?'staff.sakorio.com':'order.sakorio.com'].includes(u.hostname))return r.abort();
  if(u.hostname!=='api.sakorio.com'&&!u.pathname.startsWith('/api/')){
   const file=path.resolve(root,path.extname(u.pathname)?u.pathname.slice(1):'index.html');
   return file.startsWith(root+path.sep)&&fs.existsSync(file)?r.fulfill({path:file}):r.fulfill({status:404,body:''});
  }
  const endpoint=u.pathname.replace(/^\/api\//,'/')+u.search;
  if(endpoint.startsWith('/ws-token'))return r.fulfill({json:{}});
  const method=req.method(),d={staff,method,path:endpoint,body:req.postData(),ip:ctx.v+1};
  const out=await rpc(d);
  if(out.status>=400&&method!=='GET')ctx.errors.push([out.status,out.body.slice(0,90)]);
  if(method==='POST'&&/\/menu\/[^/]+\/order$/.test(u.pathname)&&out.status===200){
   ctx.saved=JSON.parse(out.body).order_id;
   if(flow===3&&!ctx.dropped){ctx.dropped=true;return r.abort('connectionreset')}
  }
  if(endpoint.endsWith('/orders/staff/hold')&&out.status===200&&flow===9&&!ctx.dropped){
    ctx.dropped=true;return r.abort('connectionreset');
  }
  return r.fulfill({status:out.status,body:out.body,contentType:out.type});
 });
 return p;
}
async function scan(p,tab,png) {
 await p.addScriptTag({path:process.env.QR_DECODER_PATH});
 const decoded=await p.evaluate(async images=>{
  const reader=document.createElement('div');reader.id='qr';document.body.append(reader);
  for(const [index,url] of images.entries()){
   const file=new File([await (await fetch(url)).blob()],'table.png',{type:'image/png'});
   try{return [await new Html5Qrcode('qr').scanFile(file,false),index]}catch(e){if(index===images.length-1)throw e}
  }
 },png);
 assert.equal(decoded[0],tab.url);
 await p.goto(decoded[0]);
 return decoded[1];
}
async function add(p,k,staff){
 const [cat,name,,...opts]=menus[k];
 if(staff){
  if(k==='O'){
   await p.getByRole('button',{name:'Open Item',exact:true}).click();
   const dialog=p.locator('dialog[open]');
   await dialog.getByLabel('Menu Item').fill(name);
   await dialog.getByLabel('Price').fill('15.80');
   await dialog.getByRole('button',{name:'Add to cart'}).click();return;
  }
  const chips=p.locator('.pos-service-categories button');
  await chips.filter({hasText:cat}).first().click();
  await p.locator('.pos-service-product-card').filter({has:p.locator('strong').and(p.getByText(name,{exact:true}))}).first().click();
 }else{
  const menu='EF'.includes(k)?p.getByRole('region',{name:cat,exact:true}):p;
  await menu.getByRole('button',{name:'Add '+name+' to cart',exact:true}).first().click();
 }
 if(!opts.length)return;
 const dialog=staff?p.getByRole('dialog',{name:'Product options'}):p.locator('dialog.modifier-dialog');
 await dialog.waitFor();
 if('RLTM'.includes(k)){
   const text=await dialog.innerText();
   assert.equal(text.includes('Free Upsize'),lunch);
   assert.equal(text.includes('Extra Large'),!lunch);
 }
 for(const opt of opts) {
  if(staff)await dialog.locator('.product-question-choice, .product-question-check').filter({hasText:new RegExp('^\\s*'+opt)}).first().click();
  else await dialog.getByText(opt,{exact:true}).click();
 }
 await dialog.locator(staff?'.modal-actions-buttons .btn-primary':'.modifier-add').click();
 await dialog.waitFor({state:'detached'});
}

async function journey(browser,tabs,png,v){
 const ctx={v,pages:[],errors:[]},tab=tabs[v],id=family*15+v+1;
 const staff=await screen(browser,true,ctx);
 const list=[...mixes[v]];
 const hosted=flow<=1, combined=flow===4, held=!lunch&&flow===9;
 if([7,9].includes(flow))list.push('O');
 if(flow===6)list.push(list[0]);
 const total=sum(list)+(combined?sum(['D']):0);
 const method=hosted?'hitpay':([2,5,7].includes(flow)||([4,9].includes(flow)&&v%2===0))?'cash':'terminal';
 const button=(p,name)=>p.getByRole('button',{name,exact:typeof name==='string'}).first();
 const open=async(reload=true)=>{
  if(reload)await staff.goto(pos);
  await staff.locator('.table-card-main').filter({has:staff.getByText('C'+(v+1),{exact:true})}).first().click();
 };
 const cart=()=>staff.locator('.pos-service-tabs').getByRole('button',{name:/^Cart/}).click();
 let stage='start',scans=0,qrRetries=0;
 try{
  if(phone){
   for(const basket of combined?[list,['D']]:[list]){
    const p=await screen(browser,false,ctx);
    stage='decode QR';qrRetries+=await scan(p,tab,png[v]);scans++;
    for(const k of basket){stage='phone '+k;await add(p,k,false)}
    if([1,2].includes(flow))await add(p,'D',false);
    stage='cart';
    const review=()=>button(p,'Review current cart').click();
    await review();
    const box=p.locator('.cart-expanded-content');
    if(flow===2){
     await box.locator('.cart-item-card').filter({hasText:menus.D[1]}).locator('.minus').click();
     await p.locator('.cart-back-button').click();await review();
    }
    await box.getByText(new RegExp(fmt(sum(flow===1?[...basket,'D']:basket)).replace('.','[.]'))).first().waitFor();
    assert.equal(await box.getByRole('button',{name:hosted?/Pay at counter/:/Pay with HitPay/}).count(),0);
    if(hosted){
     stage='online handoff';
     const hostedButton=button(p,'Approve simulated payment');
     await button(box,'Pay with HitPay').click();await hostedButton.waitFor();
     assert(!(await rpc({audit:true})).jobs.some(j=>j.order===ctx.saved));
     if(flow===1){
      stage='revised checkout';
      const old=p.url();await p.goBack();
      const tracker=p.getByRole('region',{name:'Your orders'});
      const fries=tracker.locator('.order-item-row').filter({hasText:menus.D[1]});
      await button(fries,'Remove item').click();await fries.waitFor({state:'detached'});
      await button(tracker,'Pay with HitPay').click();await hostedButton.waitFor();
      assert.notEqual(p.url(),old);
     }
     stage='payment return';const key=new URL(p.url()).pathname.split('/')[2];
     await hostedButton.click();
     const ref=await rpc({approve:key,total,times:flow===0?2:1});
     await p.goto('https://order.sakorio.com/menu/'+tab.token+'/payment-success?order_id='+ctx.saved+'&checkout='+encodeURIComponent(ref)+'&status=completed');
     await p.getByRole('heading',{name:'Payment successful'}).waitFor();
    }else{
     stage='counter checkout';await button(box,'Pay at counter').click();
     await p.getByText(/Your order has been sent to the kitchen/).waitFor();
     if(flow===3)assert(ctx.dropped);
    }
    await p.close();
   }
   if(!hosted){
    stage='counter POS';await open();
    if(combined){
     await button(staff,/^Bill \/ Pay/).click();
     await button(staff,/Pay together/).click();
     if(method==='cash')await button(staff,'Cash').click();
     const pay=staff.locator('#combined-submit');await pay.waitFor();
     assert((await pay.innerText()).includes(fmt(total)));
     await pay.click();
     await staff.getByRole('status').filter({hasText:'recorded by '+method}).waitFor();
    }else await button(staff,/^Bill \/ Pay/).click();
   }
  }else{
   stage='open table';await open();
   for(const k of list.slice(0,(held||flow===6)?-1:undefined)){stage='tablet '+k;await add(staff,k,true)}
   if(flow===8)await add(staff,'D',true);
   stage='tablet cart';await cart();
   const actions=staff.locator('.pos-service-cart-actions');
   assert.equal(await actions.getByText('Hold Bill',{exact:true}).count(),lunch?0:1);
   if(flow===6)await button(staff,'Add one '+menus[list[0]][1]).click();
   if(flow===8)await button(staff,'Remove one '+menus.D[1]).click();
   if(held){
    stage='hold/reopen';await actions.getByText('Hold Bill',{exact:true}).click();
    await staff.locator('.service-status').filter({hasText:'Held bill'}).waitFor();
    assert(ctx.dropped);await open();await staff.locator('.service-status').filter({hasText:'Held bill'}).waitFor();
    await add(staff,'O',true);await cart();
   } else if(flow===9){
    await button(staff,'Back to tables').click();await open(false);await cart();
    await staff.locator('.pos-service-cart-line').filter({hasText:'Chef special'}).waitFor();
   }
   await actions.getByText(held?'Send & review bill':'Pay bill',{exact:true}).click();
  }
  if(!hosted&&!combined){
   stage='tender';await staff.locator('.mode-card').filter({hasText:method==='cash'?'Counter cash':'Use terminal'}).first().click();
   const pay=staff.locator('#pos-drawer-settlement-submit');await pay.waitFor();
   assert((await pay.innerText()).includes(fmt(total)),await pay.innerText());
   await pay.click();
   await staff.getByText(method==='cash'?/Cash collected/:/Terminal settled/).first().waitFor();
  }
  stage='staff receipt';
  const sales=(await rpc({sales:true})).filter(s=>s.table===v+1&&s.paid);
  assert.equal(sales.length,combined?2:1);
  assert(sales.every(s=>s.released&&s.method===method));
  if(phone)assert(sales.some(s=>s.id===ctx.saved));
  const all=combined?[...list,'D']:list;
  const lines=sales.flatMap(s=>s.lines);
  assert.deepEqual(lines.flatMap(([n,qty,c])=>Array(qty).fill(n+':'+c)).sort(),all.map(k=>menus[k][1]+':'+menus[k][2]).sort());
  for(const k of all)for(const option of menus[k].slice(3))assert(lines.some(([n,,,desc])=>n===menus[k][1]&&desc.includes(option)),option);
  await staff.goto('https://staff.sakorio.com/staff/receipts');
  for(const sale of sales){
   const row=staff.locator('.receipt-row').filter({hasText:String(sale.id).padStart(6,'0')});
   await row.locator('[data-status="paid"]').waitFor();
   assert.equal((await row.locator('.table-name').innerText()).trim(),'C'+(v+1));
   if(!combined)assert((await row.innerText()).includes(fmt(total)));
  }
  assert.deepEqual(ctx.errors,[]);
  return {id,flow,mode,clock,stir,online,scans,qrRetries,table:v+1,service:lunch?'lunch':'dinner',method,total,
   orders:sales.map(s=>s.id),lines,items:all.join(''),dropped:!!ctx.dropped};
 }catch(e){
  console.error('FAIL',id,stage,ctx.errors,e.message.slice(0,290));
  for(const p of ctx.pages)if(!p.isClosed())console.error((await p.locator('body').innerText().catch(()=>'' )).slice(-430));
  throw e;
 }finally{await Promise.all(ctx.pages.map(p=>p.close().catch(()=>{})))}
}

async function boundaries(tab) {
 const route='/tenant/service-settings/lunch-specials';
 const cases=[
  ['10:29:59','auto',false],['10:30:00',null,true],['16:00:00',null,true],
  ['17:29:59',null,true],['17:30:00',null,false],['23:59:59',null,false],
  ['00:00:00',null,false],['12:00:00','force_dinner',false],['12:16:00',null,false],
  ['12:16:00','auto',true],['19:00:00','force_lunch',true],['19:16:00',null,true],
  ['19:16:00','auto',false]
 ];
 let active;
 for(const [time,next,day] of cases){
  await rpc({clock:time});
  if(next){await call('PUT',route,{mode:next});active=next}
  for(const flag of [false,true]){
   await call('PUT',route,{stir_fry:flag});
   const state=await call('GET','/tenant/service-settings');
   assert.equal(state.lunch_active,day);assert.equal(state.lunch_mode,active);
   assert.equal(state.lunch_stir_fry_enabled,flag);
   const qr=(await call('GET','/menu/'+tab.token+'?qr_access='+tab.qr,null,false)).products;
   const pos=(await call('GET','/products')).filter(x=>x.ordering_category!==null);
   const names=xs=>xs.map(x=>x.name).sort();
   assert.deepEqual(names(qr),names(pos));
   for(const rows of [qr,pos]){
    const get=k=>rows.find(r=>r.name===menus[k][1]);
    for(const k of ['R','M','T']){
     const size=get(k).questions.find(q=>q.label==='Noodle size');
     assert.deepEqual(size.options.prices_cents,day?{Regular:0,'Free Upsize':0}:{Regular:0,Large:100,'Extra Large':200});
     assert(get(k).questions.some(q=>q.label==='Additional toppings'));
    }
    for(const [k,base,off] of [['A',280,200],['H',280,200],['P',380,200],['B',900,780],['W',1100,780],['Y',1200,1200]]){
     const r=get(k);assert.equal(r.effective_price_cents??r.price_cents,day?off:base);
    }
    assert.equal(!!get('U'),!day||flag);
    assert.equal(!!get('V'),!day);assert.equal(!!get('Q'),!day);
    assert(get('I')&&get('J')&&get('C')&&get('G'));
    assert.equal(rows.filter(x=>x.name==='Ajitama Egg').length,2);
   }
   const tables=await call('GET','/tables/with-status');
   assert(tables.every(t=>t.staff_dinner_holds===!day));
   console.log('CLOCK',time,active,day?'lunch':'dinner',flag,qr.length);
  }
 }
}
async function testSwitches(tab){
 const browser=await chromium.launch({executablePath:process.env.CHROME_PATH});
 const ctx={v:0,pages:[],errors:[]};
 try{
  const p=await screen(browser,true,ctx);
  const choose=label=>p.getByRole('button',{name:label,exact:true});
  const saved=label=>p.locator('.meal-options button[aria-pressed=true]:enabled').filter({hasText:label}).waitFor();
  const pay=flag=>p.locator('.customer-payment-control [role=switch][aria-checked="'+flag+'"]:enabled');
  const stir=flag=>p.locator('.meal-panel [role=switch][aria-checked="'+flag+'"]:enabled');
  await rpc({clock:'12:15:00'});
  await p.goto(pos);
  for(const [label,time,isLunch] of [['Auto','12:15:00',true],['Force Dinner','12:15:00',false],
    ['Force Lunch','19:00:00',true],['Auto','19:00:00',false]]){
   await rpc({clock:time});await choose(label).click();await saved(label);
   for(const flag of [true,false]){
    await pay(!flag).click();await pay(flag).waitFor();
    if(isLunch){await stir(!flag).click();await stir(flag).waitFor()}
    await p.reload();await saved(label);await pay(flag).waitFor();
    if(isLunch)await stir(flag).waitFor();
    const state=await call('GET','/tenant/service-settings');
    assert.equal(state.lunch_active,isLunch);assert.equal(state.customer_online_payment_enabled,flag);
    const guest=await screen(browser,false,ctx);
    await guest.goto('https://order.sakorio.com/menu/'+tab.token+'?qr_access='+tab.qr);
    await add(guest,'S',false);
    await guest.getByRole('button',{name:'Review current cart'}).click();
    const cart=guest.locator('.cart-expanded-content');
    await cart.getByRole('button',{name:flag?'Pay with HitPay':'Pay at counter',exact:true}).first().waitFor();
    assert.equal(await cart.getByRole('button',{name:flag?'Pay at counter':'Pay with HitPay',exact:true}).count(),0);
    assert((await cart.innerText()).includes(isLunch?'2.00':'2.80'));
    await guest.close();
    console.log('SWITCH',label,time,isLunch?'lunch':'dinner',flag);
   }
  }
  assert.deepEqual(ctx.errors,[]);
 }finally{await browser.close()}
}
async function crossBoundary(tab){
 const browser=await chromium.launch({executablePath:process.env.CHROME_PATH});
 await call('PUT','/tenant/service-settings/lunch-specials',{mode:'auto'});
 try{
  for(const [start,end,before,after] of [['10:29:55','10:30:00',336,240],['17:29:55','17:30:00',240,336]]){
   const ctx={v:0,pages:[],errors:[]};
   await rpc({clock:start});
   const [staff,p]=await Promise.all([screen(browser,true,ctx),screen(browser,false,ctx)]);
   await Promise.all([staff.goto(pos),p.goto('https://order.sakorio.com/menu/'+tab.token+'?qr_access='+tab.qr)]);
   await staff.locator('.table-card-main').filter({has:staff.getByText('C1',{exact:true})}).first().click();
   await Promise.all([add(p,'S',false),add(staff,'S',true)]);
   await p.getByRole('button',{name:'Review current cart'}).click();
   await staff.locator('.pos-service-tabs').getByRole('button',{name:/^Cart/}).click();
   const price=async value=>{
    const re=new RegExp(fmt(value).replace('.','[.]'));
    await Promise.all([p.locator('.cart-expanded-content').getByText(re).first().waitFor(),
      staff.locator('.pos-service-cart-actions').locator('..').getByText(re).first().waitFor()]);
   };
   try{
    await price(before);await rpc({clock:end});await price(after);
    assert.equal(await staff.locator('.pos-service-cart-actions').getByText('Hold Bill',{exact:true}).count(),Number(after===336));
    assert.deepEqual(ctx.errors,[]);
    console.log('CROSS',start,end,before,after);
   }catch(e){
    console.error((await p.locator('body').innerText()).slice(-360),(await staff.locator('body').innerText()).slice(-360));throw e;
   }
   await Promise.all(ctx.pages.map(x=>x.close()));
  }
 }finally{await browser.close()}
}
async function main(){
 const tabs=await rpc({init:true});created=true;
 if(process.env.CHECK_CROSSING==='1')return crossBoundary(tabs[0]);
 if(process.env.CHECK_SWITCHES==='1')return testSwitches(tabs[0]);
 if(process.env.CHECK_BOUNDARIES==='1')return boundaries(tabs[0]);
 await rpc({clock});
 const settings='/tenant/service-settings/';
 await call('PUT',settings+'lunch-specials',{mode});
 await call('PUT',settings+'lunch-specials',{stir_fry:stir});
 await call('PUT',settings+'customer-online-payment',{enabled:online});
 const current=await call('GET',settings.slice(0,-1));
 assert.equal(current.lunch_active,lunch);assert.equal(current.lunch_mode,mode);
 assert.equal(current.lunch_stir_fry_enabled,stir);
 assert.equal(current.customer_online_payment_enabled,online);
 for(const t of tabs)t.url='https://order.sakorio.com/menu/'+t.token+'?qr_access='+t.qr;
 const png=phone?JSON.parse(execFileSync('docker',['exec','-i','pos-front','node','-e',
  "const q=require('qrcode');Promise.all(JSON.parse(require('fs').readFileSync(0,'utf8')).map(u=>Promise.all([undefined,1,3,5,7].map(maskPattern=>q.toDataURL(u,{scale:8,margin:6,maskPattern}))))).then(a=>console.log(JSON.stringify(a)))"],
  {input:JSON.stringify(tabs.map(t=>t.url)),maxBuffer:4000000})):null;
 const browser=await chromium.launch({executablePath:process.env.CHROME_PATH});
 const results=[];
 try{
  for(let i=0;i<variants.length;i+=3){
   const wave=await Promise.allSettled(variants.slice(i,i+3).map(v=>journey(browser,tabs,png,v)));
   for(const r of wave){if(r.status==='rejected')throw r.reason;results.push(r.value)}
  }
  const prints=[];
  for(const lane of [1,0,1,0]){
   for(;;){
    const jobs=await rpc({lane});if(!jobs.length)break;
    for(const j of jobs){
     prints.push({...j.payload,lane,order:j.order_id});
     await rpc({lane,finish:j.id,token:j.lease_token});
    }
   }
  }
  const audit=await rpc({audit:true});
  assert.equal(audit.count,results.flatMap(r=>r.orders).length);
  assert.equal(audit.cents,results.reduce((a,r)=>a+r.total,0));
  assert.equal(audit.jobs.length,prints.length);assert(audit.jobs.every(j=>j.done));
  for(const r of results){
   const own=prints.filter(j=>r.orders.includes(j.order));
   const copies=own.filter(j=>j.receipt_type==='CUSTOMER RECEIPT');
   assert.deepEqual(copies.map(j=>j.station_name).sort(),['Customer Copy','Restaurant Copy']);
   assert(copies.every(j=>!j.lane&&j.total_cents===r.total));
   const due=own.filter(j=>j.receipt_type==='UNPAID BILL');
   assert.equal(due.length,flow===4?2:[2,3].includes(flow)?1:0);
   assert(due.every(j=>!j.lane));
   if(due.length)assert.equal(due.reduce((x,j)=>x+j.total_cents,0),r.total);
   const chef=own.filter(j=>j.receipt_type==='KITCHEN');
   const actual=chef.flatMap(j=>j.items.flatMap(x=>Array(x.quantity).fill([j.lane,j.lane?j.station_name:'X',x.name].join(':'))));
   const expected=[...r.items].map(k=>('RLTMEFQO'.includes(k)?'0:X:':menus[k][0]==='Drinks'?'1:DRINKS:':'1:FRIED FOOD:')+menus[k][1]);
   assert.deepEqual(actual.sort(),expected.sort());
   r.jobs=own.map(j=>j.station_name);
   console.log('RESULT '+JSON.stringify(r));
  }
  console.log('PASS',family,results.length,audit.count,audit.cents,prints.length);
 }finally{await browser.close()}
}
main().catch(e=>{console.error(e.stack.slice(0,480));process.exitCode=1}).finally(()=>proc.stdin.end());
