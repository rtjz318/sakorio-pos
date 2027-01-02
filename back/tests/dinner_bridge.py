import os,secrets
os.environ.update(PRODUCTION='true',RATE_LIMIT_ENABLED='true',RATE_LIMIT_REDIS_URL='memory://',SECRET_KEY=secrets.token_hex(32),REFRESH_SECRET_KEY=secrets.token_hex(32),CORS_ORIGINS='https://staff.sakorio.com,https://order.sakorio.com')
"""Local browser bridge for test-dinner-counter.cjs. Never open a network listener."""
import json, logging, datetime, hashlib, sys
from concurrent.futures import ThreadPoolExecutor
from fastapi.testclient import TestClient
from sqlmodel import Session,select
from app import main as a,models as m,security,db
from sqlalchemy import text
logging.disable(logging.CRITICAL)
import re,traceback,threading
from app.reports_routes import _build_report_payload
from sqlalchemy import create_engine
name=db.engine.url.database
if db.engine.url.host!='db' or not re.fullmatch('dinnerqa[0-9]+',name): raise RuntimeError('Local QA database required')
with create_engine(db.engine.url.set(database='postgres'),isolation_level='AUTOCOMMIT').connect() as conn:
    conn.exec_driver_sql('CREATE DATABASE '+name)
db.create_db_and_tables()
now=lambda:datetime.datetime.now(datetime.timezone.utc)
with Session(db.engine,expire_on_commit=False) as s:
    assert not s.exec(select(m.Tenant)).first()
    t=m.Tenant(id=3,name='Morinaga Ramen Izakaya',currency_code='SGD',timezone='Asia/Singapore',is_demo=False,lunch_specials_enabled=False,force_lunch=False,customer_online_payment_enabled=False,hitpay_mode='sandbox',hitpay_api_key='fixture',hitpay_webhook_salt='stub-salt',print_restaurant_receipt_copy=True,service_charge_percent=10,prices_include_tax=False)
    s.add(t);s.flush()
    def add(cls,**kw):
        obj=cls(tenant_id=3,**kw);s.add(obj);s.flush();return obj
    t.default_tax_id=add(m.Tax,name='GST',rate_percent=9,valid_from=datetime.date(2025,1,1)).id
    f=add(m.Floor,name='Main')
    tabs=[add(m.Table,name='C'+str(i+1),floor_id=f.id,is_active=False,seat_count=4) for i in range(20)]
    users=[add(m.User,email=f'wave{i}@localhost',hashed_password='unused',full_name='TEST',role=m.UserRole.owner) for i in range(4)]
    st=[add(m.KitchenStation,name=n,display_route='kitchen') for n in ['P2 Xprinter - Ramen & Dry Ramen','P1 Epson - Other Food & Drinks']]
    keys=['local-noodles','local-other']
    for i in range(2):add(m.PrinterAgent,name=st[i].name,kitchen_station_id=st[i].id,receives_customer_receipts=i==0,token_hash=hashlib.sha256(keys[i].encode()).hexdigest())
    for i,(cat,name,price) in enumerate([('Ramen','R3 Kotteri Collagen Ramen',1380),('Dry Noodle Menu','T2 Spicy Tsukemen',1480),('Deep Fried Menu','C1 Deep Fried Chicken',600),('Drinks','Coca-Cola',280)]):
        p=add(m.Product,category=cat,name=name,price_cents=price,kitchen_station_id=st[int(i>1)].id,subcategory='Soft Drinks' if i==3 else None,tax_id=t.default_tax_id)
        if i in (0,2):
            prices={'Regular':0,'Large':100,'Extra Large':200} if i==0 else {'2 pcs':0,'4 pcs':500}
            add(m.ProductQuestion,product_id=p.id,type=m.ProductQuestionType.choice,label='Noodle size' if i==0 else 'Portion',required=True,options={'choices':list(prices),'prices_cents':prices})
    add(m.Product,category="Izakaya Menu",name="D1 French Fries",price_cents=500,tax_id=t.default_tax_id,kitchen_station_id=st[1].id)
    add(m.Product,category='Drinks',name='Sprite',price_cents=280,kitchen_station_id=st[1].id,subcategory='Soft Drinks',tax_id=t.default_tax_id)
    add(m.Product,category='Izakaya Menu',name='D3 Cream Croquette',price_cents=1000,kitchen_station_id=st[1].id,tax_id=t.default_tax_id)
    add(m.Product,category='Dry Noodle Menu',name='M1 Mazesoba Dry Noodles',price_cents=1280,kitchen_station_id=st[0].id,tax_id=t.default_tax_id)
    tea=add(m.Product,category='Drinks',name='Ayataka Green Tea',price_cents=280,kitchen_station_id=st[1].id,subcategory='Soft Drinks',tax_id=t.default_tax_id)
    add(m.ProductQuestion,product_id=tea.id,type=m.ProductQuestionType.choice,label='Temperature',required=True,options={'choices':['Hot','Cold']})
    from app.migrate import MigrationRunner
    from pathlib import Path
    root=Path('/app/migrations')
    for query in MigrationRunner(root)._split_sql_statements((root/'20261217205000_morinaga_tea_sizes_and_paid_copies.sql').read_text()):
        s.execute(text(query))
    bowl=s.exec(select(m.Product).where(m.Product.category=='Ramen')).one()
    add(m.ProductQuestion,product_id=bowl.id,type=m.ProductQuestionType.choice,label='Additional toppings',required=False,options={'choices':['Boiled seasoned egg','Spring onion','Kimchi'],'multi':True,'prices_cents':{'Boiled seasoned egg':200,'Spring onion':100,'Kimchi':200}},sort_order=1)
    for query in MigrationRunner(root)._split_sql_statements((root/'20261218070000_morinaga_dry_toppings.sql').read_text()):
        s.execute(text(query))
    add(m.Product,category='Ready Quick Bites',name='A1 Kimchi',price_cents=400,kitchen_station_id=st[1].id)
    add(m.Product,category='Quick Bites',name='A9 Cold Tofu',price_cents=500,kitchen_station_id=st[1].id)
    for dish in ('Pork Chashu Fried Rice', 'R3 Kimchi Fried Rice', 'Shrimp Fried Rice'):
        add(m.Product,category='Noodle & Rice Menu',name=dish,price_cents=1380,kitchen_station_id=st[1].id)
    for dish in ('B1 Stir-Fried Bean Sprouts', 'B2 Mapo Tofu', 'B3 Stir-Fried Shrimp', 'B4 Pork Hearts',
                 'B5 Pork Liver', 'B6 Pan-Fried Gyoza'):
        add(m.Product,category='Stir Fried Menu',name=dish,price_cents=1200,kitchen_station_id=st[1].id)
    for migration in ('20270102150000_morinaga_menu_categories.sql', '20270102153000_morinaga_ajitama_rice_photos.sql',
                      '20270102160000_morinaga_ramen_ajitama.sql', '20270102163000_morinaga_merge_rice.sql'):
        for query in MigrationRunner(root)._split_sql_statements((root/migration).read_text()):
            s.execute(text(query))
    s.commit()
a.settings.paid_first_tenant_id=3
a.get_redis=lambda:None
auth={'Authorization':'Bearer '+security.create_access_token({'sub':users[0].email,'tenant_id':3,'token_version':users[0].token_version},expires_delta=datetime.timedelta(hours=2))}
lock=threading.Lock()
def send(**kw):
    with lock: print(json.dumps(kw),flush=True)
def notify(tenant,event,**kw):
    if event['type']=='payment_requested': send(wake=event['order_id'])
a.publish_order_update=notify
def unexpected(**kw): raise AssertionError("Unexpected online transaction")
a._hitpay_create_payment_request=unexpected
def rpc(d):
    if d.get('init'):return [dict(token=t.token,qr=a._sign_public_table_qr_access(t.token)) for t in tabs]
    if d.get('audit'):
        with Session(db.engine) as s:
            day=now().astimezone(datetime.timezone(datetime.timedelta(hours=8))).date()
            r=_build_report_payload(3,s,day,day)['summary']
            def ms(t):return round(t.timestamp()*1000) if t else None
            return dict(count=r['total_orders'],cents=r['total_collected_cents'],orders=[dict(id=o.id,table=o.table_id,paid=bool(o.paid_at),released=bool(o.prep_released_at),requested=bool(o.bill_requested_at)) for o in s.exec(select(m.Order))],jobs=[dict(id=j.id,order=j.order_id,kind=j.payload['receipt_type'],station=j.payload['station_name'],attempts=j.attempts,created=ms(j.created_at),pickup=ms(j.leased_at),done=ms(j.completed_at)) for j in s.exec(select(m.PrintJob).order_by(m.PrintJob.id))])
    c=TestClient(a.app,client=('192.0.2.'+str(d.get('ip',222)),10000))
    if 'lane' in d:
        h={'X-Printer-Agent-Token':keys[d['lane']]}
        if 'finish' in d:
            body={'lease_token':d['token']}
            if d.get('fail'):body['error']='simulated printer disconnect'
            r=c.post('/printer-agent/jobs/'+str(d['finish'])+('/fail' if d.get('fail') else '/complete'),headers=h,json=body)
        else:r=c.post('/printer-agent/jobs/lease?limit=5',headers=h)
        assert r.status_code==200,(r.status_code,r.text[:160])
        return r.json()
    path=d['path']
    assert path.startswith('/') and not path.startswith('//')
    r=c.request(d['method'],path,content=d.get('body') or None,headers={**(auth if d.get('staff') else {}),'Content-Type':'application/json','X-Forwarded-For':'192.0.2.'+str(d.get('ip',222))})
    return dict(status=r.status_code,body=r.text,type=r.headers.get('content-type','application/json'))
def handle(d):
    try: send(seq=d['seq'],result=rpc(d))
    except Exception as e:
        traceback.print_exc(limit=5)
        send(seq=d['seq'],error=type(e).__name__)
if __name__ == "__main__":
    with ThreadPoolExecutor(max_workers=12) as pool:
        for line in sys.stdin:pool.submit(handle,json.loads(line))
