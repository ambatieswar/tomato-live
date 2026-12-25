from __future__ import annotations
import asyncio, hashlib, hmac, json, math, time, uuid
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Literal
from fastapi import FastAPI, Depends, Header, HTTPException, Request, Response
from fastapi.responses import StreamingResponse, JSONResponse, FileResponse
from fastapi.exceptions import RequestValidationError
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, EmailStr, ConfigDict
from sqlalchemy import select, update, and_, or_, desc, case
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from .config import settings
from .db import Base, engine, get_db, SessionLocal
from .models import User, Restaurant, Rider, Order, Offer, PaymentEvent, LocationPing, SupportLog, now_utc
from .security import hash_password, verify_password, create_token, current_user, require_roles
from .location_store import write_location, nearby_rider_ids
from .dispatch_queue import set_loop, enqueue

app = FastAPI(title="Tomato Live API", version="1.0.0", description="Race-safe food dispatch, tracking, payment verification, and grounded support.")
Base.metadata.create_all(bind=engine)
STATIC_DIR = Path(__file__).parent / "static"
app.mount("/assets", StaticFiles(directory=str(STATIC_DIR)), name="assets")

class RegisterIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    role: Literal['customer','restaurant','rider'] = 'customer'
class LoginIn(BaseModel): email: EmailStr; password: str
class OrderIn(BaseModel): restaurant_id: str; total: float = Field(gt=0, le=100000)
class StatusIn(BaseModel): status: Literal['ACCEPTED','READY','PICKED_UP','DELIVERED','CANCELLED']
class LocationIn(BaseModel): lat: float = Field(ge=-90, le=90); lng: float = Field(ge=-180, le=180)
class SupportIn(BaseModel): question: str = Field(min_length=3, max_length=1000); order_id: str | None = None
class EvalIn(BaseModel): riders: int = Field(ge=0, le=500); restaurants: int = Field(ge=0, le=100); customers: int = Field(ge=0, le=1000); near: dict[str,float]; rider_capacity: int = Field(default=2, ge=1, le=20)

TRANSITIONS = {'PLACED': {'ACCEPTED','CANCELLED'}, 'ACCEPTED': {'READY','CANCELLED'}, 'READY': {'PICKED_UP','CANCELLED'}, 'PICKED_UP': {'DELIVERED'}, 'DELIVERED': set(), 'CANCELLED': set()}

def fail(status: int, code: str, message: str): raise HTTPException(status, detail={'code':code,'message':message})
def normalize_utc(value: datetime):
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)
def require_uuid(value: str, resource: str):
    try:
        return str(uuid.UUID(value))
    except (ValueError, AttributeError, TypeError):
        fail(422,'invalid_uuid',f'{resource} must be a valid UUID')
def user_for(db, role, email=None):
    uid = str(uuid.uuid4()); email = email or f'{uid}@tomato.local'
    user = User(id=uid,email=email,password_hash=hash_password('EvalPass!234'),role=role); db.add(user); return user

def order_json(o: Order): return {'id':o.id,'status':o.status,'total':o.total,'restaurant_id':o.restaurant_id,'customer_id':o.customer_id,'rider_id':o.rider_id,'payment_succeeded':o.payment_succeeded,'created_at':o.created_at.isoformat() if o.created_at else None}
def distance_km(a_lat,a_lng,b_lat,b_lng):
    r=6371.0; p1,p2=math.radians(a_lat),math.radians(b_lat); dp=math.radians(b_lat-a_lat); dl=math.radians(b_lng-a_lng)
    x=math.sin(dp/2)**2+math.cos(p1)*math.cos(p2)*math.sin(dl/2)**2
    return 2*r*math.asin(min(1,math.sqrt(x)))
def rider_online(r: Rider):
    seen = r.last_seen
    if seen.tzinfo is None: seen=seen.replace(tzinfo=timezone.utc)
    return (now_utc()-seen).total_seconds() < settings.rider_silence_seconds

def release_offer_reservations(db: Session, offers: list[Offer]):
    counts={}
    for offer in offers:
        counts[offer.rider_id]=counts.get(offer.rider_id,0)+1
        offer.status='EXPIRED' if normalize_utc(offer.expires_at)<=now_utc() else 'LOST'
    for rider_id,count in counts.items():
        db.execute(update(Rider).where(
            Rider.id==rider_id,
            Rider.reserved_load>=count,
        ).values(
            reserved_load=Rider.reserved_load-count,
            available=Rider.active_load+Rider.reserved_load-count<Rider.capacity,
        ))

@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    errors=[{"loc":item["loc"],"msg":item["msg"],"type":item["type"]} for item in exc.errors()]
    return JSONResponse(
        status_code=422,
        content={"detail":{"code":"invalid_request","message":"Malformed or invalid request","errors":errors}},
    )

def dispatch_ready_order(db: Session, order_id: str | None = None):
    expired = db.scalars(select(Offer).where(Offer.status=='PENDING')).all()
    expired = [offer for offer in expired if normalize_utc(offer.expires_at)<=now_utc()]
    release_offer_reservations(db,expired)
    db.commit()

    query=select(Order).where(Order.status=='READY', Order.rider_id.is_(None)).order_by(Order.created_at).limit(100)
    if order_id:
        query=select(Order).where(Order.id==order_id,Order.status=='READY',Order.rider_id.is_(None))
    ready=db.scalars(query).all()
    for order in ready:
        pending=db.scalar(select(Offer).where(Offer.order_id==order.id,Offer.status=='PENDING'))
        if pending:
            continue
        offered_ids=set(db.scalars(select(Offer.rider_id).where(Offer.order_id==order.id)).all())
        restaurant=db.get(Restaurant,order.restaurant_id)
        if not restaurant:
            continue
        nearby_ids=nearby_rider_ids(restaurant.lng,restaurant.lat,settings.dispatch_radius_km)
        rider_query=select(Rider).where(
            Rider.available.is_(True),
            Rider.active_load+Rider.reserved_load<Rider.capacity,
        )
        if nearby_ids is not None:
            if not nearby_ids:
                continue
            rider_query=rider_query.where(Rider.id.in_(nearby_ids))
        riders=db.scalars(rider_query).all()
        candidates=[
            rider for rider in riders
            if rider.id not in offered_ids
            and rider_online(rider)
            and distance_km(rider.lat,rider.lng,restaurant.lat,restaurant.lng)<=settings.dispatch_radius_km
        ]
        candidates.sort(key=lambda rider: distance_km(rider.lat,rider.lng,restaurant.lat,restaurant.lng))
        for rider in candidates:
            reserved=db.execute(update(Rider).where(
                Rider.id==rider.id,
                Rider.available.is_(True),
                Rider.active_load+Rider.reserved_load<Rider.capacity,
            ).values(
                reserved_load=Rider.reserved_load+1,
                available=(Rider.active_load+Rider.reserved_load+1<Rider.capacity),
            ))
            if reserved.rowcount!=1:
                continue
            db.add(Offer(
                id=str(uuid.uuid4()),
                order_id=order.id,
                rider_id=rider.id,
                status='PENDING',
                expires_at=now_utc()+timedelta(seconds=settings.offer_timeout_seconds),
            ))
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
            break

@app.on_event('startup')
async def startup_worker():
    set_loop(asyncio.get_running_loop())
    app.state.dispatch_task = None
    app.state.queue_task = None
    if not settings.redis_url:
        app.state.dispatch_task = asyncio.create_task(dispatch_loop())
        app.state.queue_task = asyncio.create_task(queue_dispatch_loop())
@app.on_event('shutdown')
async def stop_worker():
    for name in ('dispatch_task','queue_task'):
        task=getattr(app.state,name,None)
        if task: task.cancel()

async def queue_dispatch_loop():
    from .dispatch_queue import queue
    while True:
        order_id=await queue.get()
        try:
            with SessionLocal() as db:
                dispatch_ready_order(db,order_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            import logging
            logging.getLogger(__name__).exception("Local queue dispatch failed")
        finally:
            queue.task_done()

async def dispatch_loop():
    while True:
        try:
            with SessionLocal() as db:
                dispatch_ready_order(db)
        except asyncio.CancelledError: raise
        except Exception:
            # A transient worker error must not crash the API process; next poll retries.
            import logging
            logging.getLogger(__name__).exception("Dispatch recovery poll failed")
        await asyncio.sleep(1)

@app.get('/health')
def health(): return {'status':'ok','service':'tomato-live'}

@app.get('/', include_in_schema=False)
def demo_home():
    return FileResponse(STATIC_DIR / "index.html")

@app.post('/api/auth/register', status_code=201)
def register(body:RegisterIn, db:Session=Depends(get_db)):
    if db.scalar(select(User).where(User.email==body.email)): fail(409,'email_exists','Email already registered')
    u=User(id=str(uuid.uuid4()),email=str(body.email),password_hash=hash_password(body.password),role=body.role); db.add(u); db.commit(); db.refresh(u)
    if body.role=='restaurant': db.add(Restaurant(id=str(uuid.uuid4()),name='My Restaurant',user_id=u.id))
    if body.role=='rider':
        rider=Rider(id=str(uuid.uuid4()),user_id=u.id)
        db.add(rider)
    db.commit()
    if body.role=='rider':
        db.refresh(rider)
        write_location(rider.id,rider.lat,rider.lng)
    return {'access_token':create_token(u),'token_type':'bearer','user':{'id':u.id,'email':u.email,'role':u.role}}

@app.post('/api/auth/login')
def login(body:LoginIn,db:Session=Depends(get_db)):
    u=db.scalar(select(User).where(User.email==str(body.email)))
    if not u or not verify_password(body.password,u.password_hash): fail(401,'invalid_credentials','Email or password is incorrect')
    return {'access_token':create_token(u),'token_type':'bearer','user':{'id':u.id,'email':u.email,'role':u.role}}

@app.post('/api/orders',status_code=201)
def create_order(body:OrderIn, request:Request, db:Session=Depends(get_db), user:User=Depends(require_roles('customer'))):
    key=request.headers.get('Idempotency-Key')
    if not key or len(key)>255: fail(400,'idempotency_key_required','Provide a valid Idempotency-Key header')
    existing=db.scalar(select(Order).where(Order.customer_id==user.id,Order.idempotency_key==key))
    if existing:
        if existing.restaurant_id!=body.restaurant_id or round(existing.total,2)!=round(body.total,2):
            fail(409,'idempotency_key_conflict','Idempotency key was already used with a different payload')
        return order_json(existing)
    restaurant=db.get(Restaurant,body.restaurant_id)
    if not restaurant: fail(404,'restaurant_not_found','Restaurant not found')
    order=Order(id=str(uuid.uuid4()),customer_id=user.id,restaurant_id=restaurant.id,total=round(body.total,2),idempotency_key=key,status='PLACED',payment_succeeded=False)
    db.add(order)
    try: db.commit()
    except IntegrityError:
        db.rollback(); existing=db.scalar(select(Order).where(Order.customer_id==user.id,Order.idempotency_key==key))
        if existing:
            if existing.restaurant_id!=body.restaurant_id or round(existing.total,2)!=round(body.total,2):
                fail(409,'idempotency_key_conflict','Idempotency key was already used with a different payload')
            return order_json(existing)
        fail(409,'order_conflict','Could not create order; retry with the same idempotency key')
    db.refresh(order); return order_json(order)

@app.post('/api/orders/{order_id}/status')
def update_order_status(order_id:str, body:StatusIn, db:Session=Depends(get_db), user:User=Depends(current_user)):
    require_uuid(order_id,'order_id')
    order=db.get(Order,order_id)
    if not order: fail(404,'order_not_found','Order not found')
    if user.role=='customer' and order.customer_id!=user.id: fail(403,'forbidden','You do not own this order')
    if user.role=='restaurant':
        rest=db.scalar(select(Restaurant).where(Restaurant.user_id==user.id,Restaurant.id==order.restaurant_id))
        if not rest: fail(403,'forbidden','You do not own this restaurant')
    elif user.role=='rider' and (not order.rider_id or not db.scalar(select(Rider).where(Rider.user_id==user.id,Rider.id==order.rider_id))): fail(403,'forbidden','Order is not assigned to you')
    elif user.role not in ('customer','restaurant','rider','admin'): fail(403,'forbidden','Role is not allowed')
    target=body.status
    if target not in TRANSITIONS.get(order.status,set()): fail(409,'illegal_transition',f'Cannot transition from {order.status} to {target}')
    if target=='ACCEPTED' and not order.payment_succeeded: fail(409,'payment_required','Order cannot be accepted before payment succeeds')
    if target=='ACCEPTED' and user.role not in ('restaurant','admin'): fail(403,'forbidden','Only the restaurant or admin can accept an order')
    if target=='READY' and user.role not in ('restaurant','admin'): fail(403,'forbidden','Only the restaurant or admin can mark an order ready')
    if target in ('PICKED_UP','DELIVERED') and order.rider_id is None: fail(409,'rider_assignment_required','Order must be assigned to a rider before delivery status changes')
    if target in ('PICKED_UP','DELIVERED') and user.role not in ('rider','admin'): fail(403,'forbidden','Only the assigned rider or admin can update delivery status')
    if target=='CANCELLED' and user.role not in ('customer','restaurant','admin'): fail(403,'forbidden','Cancellation is not allowed for this role')
    if target=='CANCELLED' and order.status in ('PICKED_UP','DELIVERED'): fail(409,'cannot_cancel','Order can no longer be cancelled')
    order.status=target; order.updated_at=now_utc()
    if target in ('CANCELLED','DELIVERED') and order.rider_id:
        rider=db.get(Rider,order.rider_id); rider.active_load=max(0,rider.active_load-1); rider.available=rider.active_load+rider.reserved_load<rider.capacity
        if target=='CANCELLED': order.rider_id=None
    if target=='CANCELLED':
        pending=db.scalars(select(Offer).where(Offer.order_id==order.id,Offer.status=='PENDING')).all()
        release_offer_reservations(db,pending)
    db.commit(); db.refresh(order)
    if target=='READY':
        enqueue(order.id)
    return order_json(order)

@app.post('/api/riders/{rider_id}/location')
def update_location(rider_id:str,body:LocationIn,db:Session=Depends(get_db),user:User=Depends(current_user)):
    require_uuid(rider_id,'rider_id')
    rider=db.get(Rider,rider_id)
    if not rider: fail(404,'rider_not_found','Rider not found')
    if user.role!='admin' and not (user.role=='rider' and rider.user_id==user.id): fail(403,'forbidden','Only this rider or admin can send location')
    rider.lat=body.lat; rider.lng=body.lng; rider.last_seen=now_utc()
    db.add(LocationPing(rider_id=rider.id,lat=body.lat,lng=body.lng))
    write_location(rider.id,body.lat,body.lng)
    # Keep bounded history: current coordinates live on Rider; pings are diagnostic history.
    old=db.scalars(select(LocationPing).where(LocationPing.rider_id==rider.id).order_by(desc(LocationPing.recorded_at)).offset(settings.location_history_limit)).all()
    for ping in old: db.delete(ping)
    db.commit()
    return {'rider_id':rider.id,'lat':rider.lat,'lng':rider.lng,'online':True,'recorded_at':rider.last_seen.isoformat()}

@app.get('/api/riders/{rider_id}/offers')
def rider_offers(rider_id:str,db:Session=Depends(get_db),user:User=Depends(current_user)):
    require_uuid(rider_id,'rider_id')
    rider=db.get(Rider,rider_id)
    if not rider: fail(404,'rider_not_found','Rider not found')
    if user.role!='admin' and not (user.role=='rider' and rider.user_id==user.id): fail(403,'forbidden','Only this rider or admin can view offers')
    offers=db.scalars(select(Offer).where(Offer.rider_id==rider_id,Offer.status=='PENDING').order_by(Offer.created_at)).all()
    offers=[offer for offer in offers if normalize_utc(offer.expires_at)>now_utc()]
    return {'offers':[{'offer_id':o.id,'order_id':o.order_id} for o in offers]}

@app.post('/api/riders/{rider_id}/offers/{offer_id}/accept')
def accept_offer(rider_id:str,offer_id:str,db:Session=Depends(get_db),user:User=Depends(current_user)):
    require_uuid(rider_id,'rider_id')
    require_uuid(offer_id,'offer_id')
    rider=db.scalar(select(Rider).where(Rider.id==rider_id).with_for_update())
    if not rider: fail(404,'rider_not_found','Rider not found')
    if user.role!='admin' and not (user.role=='rider' and rider.user_id==user.id): fail(403,'forbidden','Only this rider or admin can accept')
    # Conditional update is the compare-and-set guard; only one request can win on PostgreSQL.
    offer=db.scalar(select(Offer).where(Offer.id==offer_id,Offer.rider_id==rider_id).with_for_update())
    if not offer: fail(404,'offer_not_found','Offer not found')
    if offer.status!='PENDING' or normalize_utc(offer.expires_at)<=now_utc():
        if offer.status=='PENDING':
            release_offer_reservations(db,[offer])
            db.commit()
        fail(409,'offer_expired','Offer is no longer active')
    order=db.scalar(select(Order).where(Order.id==offer.order_id).with_for_update())
    if not order or order.status!='READY' or order.rider_id is not None:
        release_offer_reservations(db,[offer])
        db.commit()
        fail(409,'order_already_assigned','Order has already been assigned')
    if rider.active_load+rider.reserved_load>rider.capacity or not rider_online(rider): fail(409,'rider_unavailable','Rider is offline or at capacity')
    # Atomically claim order, then mark every competing offer lost.
    rider_claim=db.execute(update(Rider).where(
        Rider.id==rider.id,
        Rider.active_load+Rider.reserved_load<=Rider.capacity,
    ).values(
        active_load=Rider.active_load+1,
        reserved_load=case((Rider.reserved_load>0,Rider.reserved_load-1),else_=Rider.reserved_load),
        available=(
            Rider.active_load+1
            +case((Rider.reserved_load>0,Rider.reserved_load-1),else_=Rider.reserved_load)
            <Rider.capacity
        ),
    ))
    if rider_claim.rowcount!=1:
        db.rollback()
        fail(409,'rider_unavailable','Rider became unavailable or reached capacity')
    result=db.execute(update(Order).where(Order.id==order.id,Order.rider_id.is_(None),Order.status=='READY').values(rider_id=rider.id))
    if result.rowcount!=1: db.rollback(); fail(409,'order_already_assigned','Another rider won the assignment race')
    offer.status='ACCEPTED'
    competing_riders=db.scalars(select(Offer).where(
        Offer.order_id==order.id,Offer.id!=offer.id,Offer.status=='PENDING'
    )).all()
    release_offer_reservations(db,competing_riders)
    db.commit(); db.refresh(order)
    return {'accepted':True,'order':order_json(order)}

@app.get('/api/orders/{order_id}')
def get_order(order_id:str,db:Session=Depends(get_db),user:User=Depends(current_user)):
    require_uuid(order_id,'order_id')
    o=db.get(Order,order_id)
    if not o: fail(404,'order_not_found','Order not found')
    if user.role!='admin' and o.customer_id!=user.id:
        allowed=user.role=='rider' and bool(o.rider_id and db.scalar(select(Rider).where(Rider.id==o.rider_id,Rider.user_id==user.id)))
        allowed=allowed or (user.role=='restaurant' and bool(db.scalar(select(Restaurant).where(Restaurant.id==o.restaurant_id,Restaurant.user_id==user.id))))
        if not allowed: fail(403,'forbidden','You cannot view this order')
    return order_json(o)

@app.get('/api/orders/{order_id}/track')
async def track_order(order_id:str,request:Request,db:Session=Depends(get_db),user:User=Depends(current_user)):
    require_uuid(order_id,'order_id')
    o=db.get(Order,order_id)
    if not o: fail(404,'order_not_found','Order not found')
    if user.role!='admin':
        allowed=o.customer_id==user.id
        allowed=allowed or (user.role=='rider' and bool(o.rider_id and db.scalar(select(Rider).where(Rider.id==o.rider_id,Rider.user_id==user.id))))
        allowed=allowed or (user.role=='restaurant' and bool(db.scalar(select(Restaurant).where(Restaurant.id==o.restaurant_id,Restaurant.user_id==user.id))))
        if not allowed: fail(403,'forbidden','You cannot track this order')
    async def events():
        last=None
        for _ in range(600):
            if await request.is_disconnected(): break
            with SessionLocal() as s:
                order=s.get(Order,order_id)
                if not order: break
                rider=s.get(Rider,order.rider_id) if order.rider_id else None
                payload={'order_id':order.id,'status':order.status,'rider':({'id':rider.id,'lat':rider.lat,'lng':rider.lng,'online':rider_online(rider)} if rider else None),'eta_minutes':(max(1,round(distance_km(rider.lat,rider.lng,s.get(Restaurant,order.restaurant_id).lat,s.get(Restaurant,order.restaurant_id).lng)/0.35)) if rider and s.get(Restaurant,order.restaurant_id) else None),'updated_at':order.updated_at.isoformat() if order.updated_at else None}
                encoded=json.dumps(payload,separators=(',',':'))
                if encoded!=last: yield f'data: {encoded}\n\n'; last=encoded
                if order.status in ('DELIVERED','CANCELLED'): break
            await asyncio.sleep(settings.tracking_poll_seconds)
    return StreamingResponse(events(),media_type='text/event-stream',headers={'Cache-Control':'no-cache','X-Accel-Buffering':'no'})

@app.post('/api/payments/webhook')
async def payment_webhook(request:Request,x_signature:str=Header(default=''),db:Session=Depends(get_db)):
    raw=await request.body()
    try:
        parts=dict(part.strip().split('=',1) for part in x_signature.split(',') if '=' in part)
        if 't' not in parts or 'v1' not in parts: fail(401,'invalid_signature','Webhook signature is invalid')
        ts=parts['t']; supplied=parts['v1']
        if abs(int(time.time())-int(ts))>300: fail(401,'stale_webhook','Webhook timestamp outside tolerance')
        expected=hmac.new(settings.payment_webhook_secret.encode(),ts.encode()+b'.'+raw,hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected,supplied): fail(401,'invalid_signature','Webhook signature is invalid')
        payload=json.loads(raw)
    except HTTPException: raise
    except Exception: fail(400,'invalid_webhook','Malformed webhook signature or JSON')
    if payload.get('type')!='payment.succeeded': return {'received':True,'ignored':True}
    data=payload.get('data') or {}; oid=data.get('order_id')
    if not oid: fail(400,'order_id_required','Webhook data.order_id is required')
    require_uuid(str(oid),'order_id')
    order=db.scalar(select(Order).where(Order.id==oid).with_for_update())
    if not order: fail(404,'order_not_found','Order not found')
    event_id=payload.get('id')
    if not isinstance(event_id,str) or not event_id.strip(): fail(400,'event_id_required','Webhook event id is required')
    try:
        amount=round(float(data.get('amount')),2)
    except (TypeError,ValueError,OverflowError):
        fail(400,'invalid_amount','Payment amount is required and must be numeric')
    if amount!=round(order.total,2): fail(400,'amount_mismatch','Payment amount does not match order total')
    existing=db.get(PaymentEvent,event_id)
    if existing:
        if existing.order_id!=order.id: fail(409,'payment_event_conflict','Webhook event id was already used for another order')
        return {'received':True,'duplicate':True}
    try:
        db.add(PaymentEvent(id=event_id,order_id=order.id,event_type=payload['type']))
        order.payment_succeeded=True
        db.commit()
    except IntegrityError:
        db.rollback()
        # A replay of a previously verified event is an idempotent success.
        existing=db.get(PaymentEvent,event_id)
        if existing and existing.order_id==order.id: return {'received':True,'duplicate':True}
        fail(409,'payment_event_conflict','Payment event could not be processed')
    return {'received':True,'payment_succeeded':True,'order_id':order.id}

@app.post('/api/eval/orders/{order_id}/pay')
def eval_demo_payment(order_id:str,db:Session=Depends(get_db),user:User=Depends(require_roles('customer'))):
    if not settings.enable_eval_actors:
        fail(404,'not_found','Endpoint is disabled')
    require_uuid(order_id,'order_id')
    order=db.scalar(select(Order).where(Order.id==order_id).with_for_update())
    if not order: fail(404,'order_not_found','Order not found')
    if order.customer_id!=user.id: fail(403,'forbidden','You do not own this order')
    if order.payment_succeeded:
        return {'received':True,'duplicate':True,'order_id':order.id}
    event_id=f'eval-{uuid.uuid4()}'
    db.add(PaymentEvent(id=event_id,order_id=order.id,event_type='payment.succeeded'))
    order.payment_succeeded=True
    db.commit()
    return {'received':True,'payment_succeeded':True,'order_id':order.id,'demo':True}

@app.post('/api/support/ask')
def support_ask(body:SupportIn,db:Session=Depends(get_db),user:User=Depends(current_user)):
    q=body.question.lower(); order=None
    if body.order_id:
        require_uuid(body.order_id,'order_id')
        order=db.get(Order,body.order_id)
        if order and user.role!='admin':
            allowed=order.customer_id==user.id
            allowed=allowed or (user.role=='rider' and bool(order.rider_id and db.scalar(select(Rider).where(Rider.id==order.rider_id,Rider.user_id==user.id))))
            allowed=allowed or (user.role=='restaurant' and bool(db.scalar(select(Restaurant).where(Restaurant.id==order.restaurant_id,Restaurant.user_id==user.id))))
            if not allowed: fail(403,'forbidden','You cannot ask about this order')
    else:
        order=db.scalar(select(Order).where(Order.customer_id==user.id).order_by(desc(Order.created_at)))
    if not order: return {'answer':'I could not find an order associated with your account. Please provide a valid order ID.','grounded':True,'order_id':None,'delay_reason':'unknown'}
    restaurant=db.get(Restaurant,order.restaurant_id); rider=db.get(Rider,order.rider_id) if order.rider_id else None
    if 'late' in q or 'delay' in q:
        if order.status in ('PLACED',): reason='payment_pending' if not order.payment_succeeded else 'awaiting_restaurant_acceptance'
        elif order.status=='ACCEPTED': reason='restaurant_preparation'
        elif order.status=='READY' and not rider: reason='rider_assignment'
        elif rider and not rider_online(rider): reason='rider_location_stale'
        elif order.status=='PICKED_UP': reason='in_transit'
        else: reason='no_detected_delay'
        answer=f"Order {order.id} is {order.status}. Current operational delay classification: {reason.replace('_',' ')}. This is based on the order and rider records available now."
    else:
        reason='unknown'
        answer=f"Your order {order.id} is currently {order.status}. "+(f"A rider is assigned ({'online' if rider_online(rider) else 'location stale'}); latest location is {rider.lat:.5f}, {rider.lng:.5f}." if rider else 'No rider is assigned yet.')
    db.add(SupportLog(id=str(uuid.uuid4()),order_id=order.id,question=body.question,delay_reason=reason)); db.commit()
    return {'answer':answer,'grounded':True,'order':order_json(order),'delay_reason':reason,'tools_used':['get_order','get_rider_location'] if rider else ['get_order']}

@app.post('/api/eval/actors')
def eval_actors(body:EvalIn,db:Session=Depends(get_db)):
    if not settings.enable_eval_actors: fail(404,'not_found','Endpoint is disabled')
    near_lat=body.near.get('lat'); near_lng=body.near.get('lng')
    if near_lat is None or near_lng is None or not math.isfinite(near_lat) or not math.isfinite(near_lng) or not -90<=near_lat<=90 or not -180<=near_lng<=180: fail(422,'invalid_near','near must contain valid lat and lng')
    riders=[]; restaurants=[]; customers=[]
    for i in range(body.riders):
        u=user_for(db,'rider'); db.flush(); rid=str(uuid.uuid4()); r=Rider(id=rid,user_id=u.id,lat=near_lat+(i%5)*0.0005,lng=near_lng+(i%7)*0.0005,capacity=body.rider_capacity,active_load=0,available=True,last_seen=now_utc()); db.add(r); riders.append({'id':rid,'token':create_token(u),'capacity':r.capacity})
    for i in range(body.restaurants):
        u=user_for(db,'restaurant'); db.flush(); rid=str(uuid.uuid4()); db.add(Restaurant(id=rid,user_id=u.id,name=f'Eval Restaurant {i+1}',lat=near_lat,lng=near_lng)); restaurants.append({'id':rid,'token':create_token(u)})
    for i in range(body.customers):
        u=user_for(db,'customer'); db.add(u); customers.append({'id':u.id,'token':create_token(u)})
    db.commit()
    for rider in db.scalars(select(Rider).where(Rider.id.in_([item['id'] for item in riders]))).all():
        write_location(rider.id,rider.lat,rider.lng)
    return {'riders':riders,'restaurants':restaurants,'customers':customers}
