import os, time, json, hmac, hashlib
os.environ.setdefault('DATABASE_URL','sqlite:///./test_tomato.db')
os.environ.setdefault('JWT_SECRET','test-secret-long-enough')
os.environ.setdefault('ENABLE_EVAL_ACTORS','true')
from fastapi.testclient import TestClient
from app.main import app
from app.config import settings

client=TestClient(app)

def test_health_and_docs():
    assert client.get('/health').json()['status']=='ok'
    assert client.get('/openapi.json').status_code==200

def test_order_idempotency_and_payment():
    actors=client.post('/api/eval/actors',json={'riders':1,'restaurants':1,'customers':1,'near':{'lat':17.385,'lng':78.4867},'rider_capacity':2})
    assert actors.status_code==200, actors.text
    a=actors.json(); customer=a['customers'][0]; restaurant=a['restaurants'][0]
    headers={'Authorization':'Bearer '+customer['token'],'Idempotency-Key':'smoke-order-001'}
    payload={'restaurant_id':restaurant['id'],'total':199.50}
    first=client.post('/api/orders',json=payload,headers=headers); assert first.status_code==201, first.text
    second=client.post('/api/orders',json=payload,headers=headers); assert second.status_code==201, second.text
    assert first.json()['id']==second.json()['id']
    event={'id':'smoke-payment-001','type':'payment.succeeded','data':{'order_id':first.json()['id'],'amount':199.50}}
    raw=json.dumps(event,separators=(',',':')).encode(); ts=str(int(time.time()))
    sig=hmac.new(settings.payment_webhook_secret.encode(),ts.encode()+b'.'+raw,hashlib.sha256).hexdigest()
    resp=client.post('/api/payments/webhook',content=raw,headers={'Content-Type':'application/json','X-Signature':f't={ts},v1={sig}'})
    assert resp.status_code==200, resp.text
    dup=client.post('/api/payments/webhook',content=raw,headers={'Content-Type':'application/json','X-Signature':f't={ts},v1={sig}'})
    assert dup.status_code==200, dup.text
