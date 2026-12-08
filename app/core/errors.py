
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from slowapi.errors import RateLimitExceeded


class AppError(Exception):
    def __init__(self, status: int, code: str, message: str):
        self.status = status
        self.code = code
        self.message = message
        super().__init__(message)


def error_response(
    status: int,
    code: str,
    message: str,
    fields: list | None = None,
):
    error = {
        "code": code,
        "message": message,
    }

    if fields is not None:
        error["fields"] = fields

    return JSONResponse(
        status_code=status,
        content={"error": error},
    )


def register_error_handlers(app: FastAPI):

    @app.exception_handler(AppError)
    async def app_error_handler(request: Request, exc: AppError):
        return error_response(
            exc.status,
            exc.code,
            exc.message,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(
        request: Request,
        exc: RequestValidationError,
    ):
        fields = []

        for error in exc.errors():
            location = error.get("loc", ())
            field = str(location[-1]) if location else ""

            message = error.get("msg", "Invalid value.")
            message = message.removeprefix("Value error, ")

            fields.append({
                "field": field,
                "message": message,
            })

        return error_response(
            422,
            "validation_error",
            "Request validation failed.",
            fields,
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_error_handler(
        request: Request,
        exc: StarletteHTTPException,
    ):
        if exc.status_code == 404:
            code = "not_found"
            message = "Resource not found."
        elif exc.status_code == 401:
            code = "unauthorized"
            message = "Authentication required."
        elif exc.status_code == 403:
            code = "forbidden"
            message = "You do not have permission."
        else:
            code = "http_error"
            message = "Request failed."

        return error_response(
            exc.status_code,
            code,
            message,
        )

    @app.exception_handler(RateLimitExceeded)
    async def rate_limit_error_handler(
        request: Request,
        exc: RateLimitExceeded,
    ):
        return error_response(
            429,
            "rate_limited",
            "Too many requests. Please try again later.",
        )
