from ipaddress import ip_address

from pydantic import BaseModel, field_validator


class SessionRead(BaseModel):
    id: int
    user_id: int
    last_login: int
    ip: str | None
    user_agent: str | None
    time_zone: str | None
    language: str | None
    added_at: int
    updated_at: int

    @field_validator("ip", mode="before")
    @classmethod
    def format_ip(cls, value: bytes | str | None) -> str | None:
        return str(ip_address(value)) if value is not None else None
