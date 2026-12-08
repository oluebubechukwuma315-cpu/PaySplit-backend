#generate jwt
from datetime import datetime,timedelta,timezone
import jwt

#password hashing
from pwdlib import PasswordHash

from app.core.config import settings # load .env

#generating and hashing a one-time(OTP)
import hashlib
import hmac
import secrets

password_hash = PasswordHash.recommended()
DUMMY_PASSWORD_HASH = password_hash.hash("not-a-real-user-password")

def hash_password(password: str) -> str:
    return password_hash.hash(password)

def verify_password(password:str, hashed_password:str)-> tuple[bool,str|None]:
    return password_hash.verify_and_update(password,hashed_password)

def create_access_token(user_id:str,session_id:str,role:str) -> str:
    now = datetime.now(timezone.utc)

    payload = {
        "sub": str(user_id),
        "sid": str(session_id),
        "role": role,
        "type": "access",
        "iat": now,
        "exp": now + timedelta(minutes=settings.access_token_minutes),
    }
    return jwt.encode(
        payload,
        settings.secret_key,
        algorithm="HS256",
    )
def decode_access_token(token:str) -> str:
    return jwt.decode(
        token,
        settings.secret_key,
        algorithms=["HS256"],
    )
def generate_otp() -> str:
    return f"{secrets.randbelow(10**settings.otp_length):0{settings.otp_length}d}"

def hash_otp(code:str) -> str:
    return hmac.new(
        settings.secret_key.encode(),
        code.encode(),
        hashlib.sha256,
    ).hexdigest()

def hash_token(token:str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()