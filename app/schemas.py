from pydantic import BaseModel, Field, ConfigDict

class RegisterIn(BaseModel):
    username: str = Field(min_length=3, max_length=80)
    password: str = Field(min_length=6)
    role: str

class LoginIn(BaseModel):
    username: str
    password: str

class OrderIn(BaseModel):
    origin: str
    destination: str
    price: float = Field(gt=0)

class OfferIn(BaseModel):
    price: float = Field(gt=0)
    pickup_minutes: int = Field(ge=0)

class OrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    passenger_id: int
    origin: str
    destination: str
    price: float
    status: str
    selected_driver_id: int | None

class OfferOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    order_id: int
    driver_id: int
    price: float
    pickup_minutes: int
