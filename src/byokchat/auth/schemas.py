from pydantic import BaseModel, EmailStr, Field, SecretStr


class Login(BaseModel):
    email: EmailStr
    password: SecretStr = Field(min_length=1, max_length=1024)


class Credentials(Login):
    password: SecretStr = Field(min_length=8, max_length=1024)


class PasswordChange(BaseModel):
    old_password: SecretStr = Field(min_length=1, max_length=1024)
    new_password: SecretStr = Field(min_length=8, max_length=1024)


class RefreshTokenData(BaseModel):
    refresh_token: str = Field(description="JWT accepted by the refresh endpoint.")


class AccessTokenData(BaseModel):
    access_token: str = Field(description="Bearer JWT valid for 3600 seconds.")


class LoginTokenData(RefreshTokenData, AccessTokenData):
    pass
