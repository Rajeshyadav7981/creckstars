from typing import Literal, Optional

from pydantic import BaseModel, Field


class CreateOrderRequest(BaseModel):
    kind: Literal["pack", "plan"]
    item_id: int = Field(gt=0)


class UpdateSettingsRequest(BaseModel):
    signup_bonus: Optional[int] = Field(None, ge=0, le=100000)
    cost_match: Optional[int] = Field(None, ge=0, le=100000)
    cost_tournament: Optional[int] = Field(None, ge=0, le=100000)
    cost_scheduled_match: Optional[int] = Field(None, ge=0, le=100000)
    ad_reward_points: Optional[int] = Field(None, ge=0, le=10000)
    ad_daily_limit: Optional[int] = Field(None, ge=0, le=1000)
    ad_cooldown_seconds: Optional[int] = Field(None, ge=0, le=86400)
    ad_min_watch_seconds: Optional[int] = Field(None, ge=0, le=120)
    ad_session_ttl_seconds: Optional[int] = Field(None, ge=60, le=86400)


class PackCreateRequest(BaseModel):
    code: str = Field(min_length=2, max_length=40, pattern=r"^[a-z0-9_]+$")
    name: str = Field(min_length=1, max_length=80)
    points: int = Field(gt=0, le=1000000)
    bonus_points: int = Field(0, ge=0, le=1000000)
    price_paise: int = Field(gt=0, le=100000000)
    tag: Optional[str] = Field(None, max_length=30)
    is_active: bool = True
    sort_order: int = 0


class PackUpdateRequest(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=80)
    points: Optional[int] = Field(None, gt=0, le=1000000)
    bonus_points: Optional[int] = Field(None, ge=0, le=1000000)
    price_paise: Optional[int] = Field(None, gt=0, le=100000000)
    tag: Optional[str] = Field(None, max_length=30)
    is_active: Optional[bool] = None
    sort_order: Optional[int] = None


class PlanCreateRequest(BaseModel):
    code: str = Field(min_length=2, max_length=40, pattern=r"^[a-z0-9_]+$")
    name: str = Field(min_length=1, max_length=80)
    period_days: int = Field(gt=0, le=3660)
    price_paise: int = Field(gt=0, le=100000000)
    bonus_points: int = Field(0, ge=0, le=1000000)
    waives_costs: bool = True
    tag: Optional[str] = Field(None, max_length=30)
    is_active: bool = True
    sort_order: int = 0


class PlanUpdateRequest(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=80)
    period_days: Optional[int] = Field(None, gt=0, le=3660)
    price_paise: Optional[int] = Field(None, gt=0, le=100000000)
    bonus_points: Optional[int] = Field(None, ge=0, le=1000000)
    waives_costs: Optional[bool] = None
    tag: Optional[str] = Field(None, max_length=30)
    is_active: Optional[bool] = None
    sort_order: Optional[int] = None


class AdjustPointsRequest(BaseModel):
    delta: int = Field(ge=-1000000, le=1000000)
    note: str = Field(min_length=3, max_length=200)
