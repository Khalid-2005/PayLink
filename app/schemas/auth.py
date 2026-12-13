
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr


class RegisterRequest(BaseModel):
    full_name: str = Field(min_length=2, max_length=255)
    email: str = Field(min_length=5, max_length=255)
    national_id: str = Field(min_length=1, max_length=30)
    phone_number: str = Field(min_length=5, max_length=30)
    password: SecretStr = Field(min_length=8, max_length=128)


class RegisterResponse(BaseModel):
    user_id: UUID
    message: str


class VerifyOtpRequest(BaseModel):
    user_id: UUID
    otp: str = Field(pattern=r"^\d{6}$")


class VerifyOtpResponse(BaseModel):
    user_id: UUID
    message: str
    is_active: bool


class ResendOtpRequest(BaseModel):
    user_id: UUID


class AuthUserRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    full_name: str
    email: str
    phone_number: str
    is_active: bool


class NationalIdVerificationRequest(BaseModel):
    user_id: UUID
    national_id: str = Field(min_length=1, max_length=30)


class NationalIdVerificationResponse(BaseModel):
    user_id: UUID
    verification_level: str
    message: str


# Login schemas

class LoginRequest(BaseModel):
    phone_number: str = Field(min_length=5, max_length=30)
    password: SecretStr = Field(min_length=8, max_length=128)


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
