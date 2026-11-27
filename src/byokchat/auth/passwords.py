from anyio import CapacityLimiter, to_thread
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError


_hasher = PasswordHasher()
_limiter = CapacityLimiter(4)
_dummy_hash = (
    "$argon2id$v=19$m=65536,t=3,p=4$RG9Ob3RVc2VUaGlzRm9yTG9naW4"
    "$hO09Z6yTI4/ndCPwDbJtawzrvAoAjnqymTG/yHYm0bI"
)


async def hash_password(password: str) -> str:
    return await to_thread.run_sync(_hasher.hash, password, limiter=_limiter)


async def verify_password(password: str, encoded: str | None) -> bool:
    try:
        result = await to_thread.run_sync(
            _hasher.verify, encoded or _dummy_hash, password, limiter=_limiter,
        )
    except (VerificationError, InvalidHashError):
        return False
    return bool(encoded) and result
