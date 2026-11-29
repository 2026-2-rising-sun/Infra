import json,urllib.request,urllib.error,os,uuid
base=os.environ.get('TOSS_MOCK_URL','http://127.0.0.1:59080').rstrip('/')
key='pk-smoke-'+uuid.uuid4().hex
def req(method,path,data=None,key=None):
 headers={'Content-Type':'application/json'}
 if key:headers['Idempotency-Key']=key
 r=urllib.request.Request(base+path,json.dumps(data).encode() if data is not None else None,headers,method=method)
 try:
  with urllib.request.urlopen(r) as x: return x.status,x.read().decode()
 except urllib.error.HTTPError as e:return e.code,e.read().decode()
def call(method,path,data=None,idempotency_key=None):
 path=path.replace('{key}',key)
 if data and data.get('paymentKey')=='{key}':data['paymentKey']=key
 s,b=req(method,path,data,idempotency_key);print(s,b[:600]);return s,json.loads(b),b
s,a,_=call('POST','/v1/payments/confirm',{'paymentKey':'{key}','orderId':'od-test','amount':10000});assert s==200 and a['status']=='DONE'
s,a,first=call('POST','/v1/payments/{key}/cancel',{'cancelReason':'part','cancelAmount':3000},'one');assert s==200 and a['status']=='PARTIAL_CANCELED' and a['balanceAmount']==7000 and len(a['cancels'])==1
s,a,_=call('POST','/v1/payments/{key}/cancel',{'cancelReason':'full'},'two');assert s==200 and a['status']=='CANCELED' and a['cancels'][1]['cancelAmount']==7000
s,a,_=call('GET','/v1/payments/{key}');assert a['orderId']=='od-test' and a['totalAmount']==10000 and len(a['cancels'])==2
s,a,_=call('POST','/v1/payments/{key}/cancel',{'cancelReason':'again'},'three');assert s==400 and a['code']=='ALREADY_CANCELED_PAYMENT'
s,a,replay=call('POST','/v1/payments/{key}/cancel',{'cancelReason':'part','cancelAmount':3000},'one');assert first==replay
s,a,_=call('GET','/v1/payments/{key}');assert a['balanceAmount']==0 and len(a['cancels'])==2
s,a,_=call('GET','/v1/payments/missing');assert s==404 and a['code']=='NOT_FOUND_PAYMENT'
s,a,_=call('POST','/v1/payments/confirm',{'paymentKey':'pk-5xx','orderId':'x','amount':10000});assert s==500 and a['code']=='FAILED_INTERNAL_SYSTEM_PROCESSING'
print('PASS')
