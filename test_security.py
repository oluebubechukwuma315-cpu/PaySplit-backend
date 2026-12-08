from app.core.security import hash_password,verify_password

password = "hello world"

hashed = hash_password(password)
print(verify_password(password,hashed))
print(verify_password("hello worl",hashed))