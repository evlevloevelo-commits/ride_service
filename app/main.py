import asyncio
from contextlib import asynccontextmanager
from fastapi import FastAPI, Depends, HTTPException, status
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError
from .database import Base, engine, get_db
from .models import User, Order, Offer
from .schemas import RegisterIn, LoginIn, OrderIn, OfferIn, OrderOut, OfferOut
from .auth import hash_password, verify_password, create_access_token, get_current_user, require_role
from .events import hub

@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(bind=engine)
    yield

app = FastAPI(title="Ride Booking API", version="1.0.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory="static"), name="static")

@app.get("/", response_class=HTMLResponse)
def index():
    with open("static/index.html", encoding="utf-8") as f:
        return f.read()

@app.post("/auth/register", status_code=201)
def register(data: RegisterIn, db: Session = Depends(get_db)):
    if data.role not in ("passenger", "driver"):
        raise HTTPException(422, "Role must be passenger or driver")
    if db.query(User).filter_by(username=data.username).first():
        raise HTTPException(409, "Username already registered")
    user = User(username=data.username, password_hash=hash_password(data.password), role=data.role)
    db.add(user)
    db.commit()
    db.refresh(user)
    return {"id": user.id, "username": user.username, "role": user.role}

@app.post("/auth/login")
def login(data: LoginIn, db: Session = Depends(get_db)):
    user = db.query(User).filter_by(username=data.username).first()
    if not user or not verify_password(data.password, user.password_hash):
        raise HTTPException(401, "Incorrect username or password")
    return {"access_token": create_access_token(user), "token_type": "bearer"}

@app.get("/auth/me")
def me(user: User = Depends(get_current_user)):
    return {"id": user.id, "username": user.username, "role": user.role}

@app.post("/orders", response_model=OrderOut, status_code=201)
async def create_order(data: OrderIn, db: Session = Depends(get_db),
                       user: User = Depends(require_role("passenger"))):
    order = Order(passenger_id=user.id, origin=data.origin, destination=data.destination,
                  price=data.price)
    db.add(order)
    db.commit()
    db.refresh(order)
    await hub.publish("drivers", "new_order", {"order_id": order.id, "origin": order.origin,
        "destination": order.destination, "price": order.price})
    return order

@app.get("/orders/mine", response_model=list[OrderOut])
def my_orders(db: Session = Depends(get_db), user: User = Depends(require_role("passenger"))):
    return db.query(Order).filter_by(passenger_id=user.id).order_by(Order.id.desc()).all()

@app.get("/orders/open", response_model=list[OrderOut])
def open_orders(db: Session = Depends(get_db), user: User = Depends(require_role("driver"))):
    return db.query(Order).filter_by(status="open").order_by(Order.id.desc()).all()

@app.get("/orders/{order_id}", response_model=OrderOut)
def get_order(order_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    order = db.get(Order, order_id)
    if not order:
        raise HTTPException(404, "Order not found")
    if user.role == "passenger" and order.passenger_id != user.id:
        raise HTTPException(403, "This is not your order")
    return order

@app.post("/orders/{order_id}/offers", response_model=OfferOut, status_code=201)
async def create_offer(order_id: int, data: OfferIn, db: Session = Depends(get_db),
                       user: User = Depends(require_role("driver"))):
    order = db.get(Order, order_id)
    if not order:
        raise HTTPException(404, "Order not found")
    if order.status != "open":
        raise HTTPException(409, "Order is not open")
    offer = Offer(order_id=order_id, driver_id=user.id, price=data.price,
                  pickup_minutes=data.pickup_minutes)
    db.add(offer)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "You have already offered for this order")
    db.refresh(offer)
    await hub.publish(f"passenger:{order.passenger_id}", "new_offer",
        {"order_id": order_id, "offer_id": offer.id, "driver_id": user.id,
         "driver": user.username, "price": offer.price, "pickup_minutes": offer.pickup_minutes})
    return offer

@app.get("/orders/{order_id}/offers", response_model=list[OfferOut])
def list_offers(order_id: int, db: Session = Depends(get_db),
                user: User = Depends(require_role("passenger"))):
    order = db.get(Order, order_id)
    if not order:
        raise HTTPException(404, "Order not found")
    if order.passenger_id != user.id:
        raise HTTPException(403, "This is not your order")
    return db.query(Offer).filter_by(order_id=order_id).all()

@app.post("/orders/{order_id}/choose/{offer_id}")
async def choose_driver(order_id: int, offer_id: int, db: Session = Depends(get_db),
                        user: User = Depends(require_role("passenger"))):
    order = db.get(Order, order_id)
    if not order:
        raise HTTPException(404, "Order not found")
    if order.passenger_id != user.id:
        raise HTTPException(403, "This is not your order")
    if order.status != "open":
        raise HTTPException(409, "Order is not open")
    offer = db.get(Offer, offer_id)
    if not offer or offer.order_id != order_id:
        raise HTTPException(404, "Offer not found")
    order.status = "assigned"
    order.selected_driver_id = offer.driver_id
    db.commit()
    payload = {"order_id": order.id, "status": order.status, "selected_driver_id": offer.driver_id}
    await hub.publish(f"driver:{offer.driver_id}", "offer_accepted", payload)
    await hub.publish("drivers", "order_closed", payload)
    return payload

@app.post("/orders/{order_id}/cancel")
async def cancel_order(order_id: int, db: Session = Depends(get_db),
                       user: User = Depends(require_role("passenger"))):
    order = db.get(Order, order_id)
    if not order:
        raise HTTPException(404, "Order not found")
    if order.passenger_id != user.id:
        raise HTTPException(403, "This is not your order")
    if order.status != "open":
        raise HTTPException(409, "Only open orders can be cancelled")
    order.status = "cancelled"
    db.commit()
    await hub.publish("drivers", "order_closed", {"order_id": order.id, "status": "cancelled"})
    return {"order_id": order.id, "status": order.status}

@app.post("/orders/{order_id}/complete")
async def complete_order(order_id: int, db: Session = Depends(get_db),
                         user: User = Depends(require_role("driver"))):
    order = db.get(Order, order_id)
    if not order:
        raise HTTPException(404, "Order not found")
    if order.selected_driver_id != user.id:
        raise HTTPException(403, "This order is not assigned to you")
    if order.status != "assigned":
        raise HTTPException(409, "Order cannot be completed")
    order.status = "completed"
    db.commit()
    await hub.publish(f"passenger:{order.passenger_id}", "trip_completed",
                      {"order_id": order.id, "status": order.status})
    return {"order_id": order.id, "status": order.status}

async def stream(topic: str):
    async for event in hub.subscribe(topic):
        yield event

@app.get("/events/drivers")
async def driver_events(token: str, db: Session = Depends(get_db)):
    from jose import jwt, JWTError
    from .auth import SECRET_KEY, ALGORITHM
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        user = db.get(User, int(payload["sub"]))
    except Exception:
        user = None
    if not user or user.role != "driver":
        raise HTTPException(401, "Invalid driver token")
    return StreamingResponse(stream("drivers"), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

@app.get("/events/passenger/{order_id}")
async def passenger_events(order_id: int, token: str, db: Session = Depends(get_db)):
    from jose import jwt
    from .auth import SECRET_KEY, ALGORITHM
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        user = db.get(User, int(payload["sub"]))
    except Exception:
        user = None
    order = db.get(Order, order_id)
    if not user:
        raise HTTPException(401, "Invalid token")
    if user.role != "passenger" or not order or order.passenger_id != user.id:
        raise HTTPException(403, "Forbidden")
    return StreamingResponse(stream(f"passenger:{user.id}"), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

@app.get("/events/driver/{order_id}")
async def assigned_driver_events(order_id: int, token: str, db: Session = Depends(get_db)):
    from jose import jwt
    from .auth import SECRET_KEY, ALGORITHM
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        user = db.get(User, int(payload["sub"]))
    except Exception:
        user = None
    order = db.get(Order, order_id)
    if not user:
        raise HTTPException(401, "Invalid token")
    if user.role != "driver" or not order or order.selected_driver_id != user.id:
        raise HTTPException(403, "Forbidden")
    return StreamingResponse(stream(f"driver:{user.id}"), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
