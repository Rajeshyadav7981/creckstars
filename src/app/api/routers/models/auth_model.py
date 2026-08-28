from datetime import date
from pydantic import BaseModel, field_validator


class RegisterRequest(BaseModel):
    first_name: str
    last_name: str
    mobile: str
    email: str | None = None
    password: str
    profile: str | None = None
    username: str | None = None
    bio: str | None = None
    city: str | None = None
    state_province: str | None = None
    country: str | None = None
    date_of_birth: date | None = None
    batting_style: str | None = None
    bowling_style: str | None = None
    player_role: str | None = None

    @field_validator("password")
    @classmethod
    def validate_password(cls, v: str) -> str:
        if len(v) < 8 or len(v) > 50:
            raise ValueError("Password must be 8–50 characters")
        if not any(c.isalpha() for c in v):
            raise ValueError("Password must contain a letter")
        if not any(c.isdigit() for c in v):
            raise ValueError("Password must contain a number")
        return v


class LoginRequest(BaseModel):
    mobile: str
    password: str


class UserResponse(BaseModel):
    id: int
    username: str | None = None
    first_name: str
    last_name: str
    full_name: str
    mobile: str
    email: str | None = None
    profile: str | None = None
    bio: str | None = None
    city: str | None = None
    state_province: str | None = None
    country: str | None = None
    date_of_birth: date | None = None
    batting_style: str | None = None
    bowling_style: str | None = None
    player_role: str | None = None
    followers_count: int = 0
    following_count: int = 0
    points: int = 0

    model_config = {"from_attributes": True}


class UpdateProfileRequest(BaseModel):
    first_name: str | None = None
    last_name: str | None = None
    email: str | None = None
    profile: str | None = None
    bio: str | None = None
    city: str | None = None
    state_province: str | None = None
    country: str | None = None
    date_of_birth: date | None = None
    batting_style: str | None = None
    bowling_style: str | None = None
    player_role: str | None = None
