# PaySplit Backend

Backend API for **PaySplit**, a salary collection and splitting platform that helps automate salary distribution based on rules defined by users.

## Features

- User registration and email verification
- Secure password hashing using Argon2
- JWT-based authentication
- Access and refresh token management
- Password reset and password change
- User profile endpoint
- Role-based access control
- Admin dashboard endpoint
- Rate limiting on sensitive authentication endpoints
- Audit event and authentication session models

## Tech Stack

| Component | Technology |
|---|---|
| Language | Python |
| Framework | FastAPI |
| Database | PostgreSQL |
| ORM | SQLAlchemy |
| Migrations | Alembic |
| Authentication | JWT |
| Password Hashing | Argon2 |
| Testing | Pytest |
| Infrastructure | Docker & Docker Compose |
| Email Development | Mailpit |

### Planned / External Integrations

- Paystack — Dedicated Virtual Accounts and Transfers
- Dojah — KYC and Liveness Verification
- Resend — Email delivery

## Prerequisites

- Docker with Docker Compose
- Git
- Python 3.12 (for local development and editor support)

**Windows users:** Use WSL2 and keep the project inside your Linux home directory.

## Getting Started

### 1. Clone the Repository

```bash
git clone <repository-url>
cd PaySplit-backend
```

### 2. Environment Setup

Create your local environment file:

```bash
cp .env.example .env
```

Generate a secure secret key:

```bash
python -c "import secrets; print(secrets.token_hex(32))"
```

Add the generated key and your required database and application settings to `.env`.

Never commit your `.env` file or expose your production credentials.

### 3. Start the Application

Build and start the services:

```bash
docker compose up -d --build
```

### 4. Database Migrations

Apply database migrations:

```bash
docker compose exec api alembic upgrade head
```

### 5. Access the Services

Once the containers are running:

| Service | URL |
|---|---|
| Swagger API Documentation | http://localhost:8000/docs |
| ReDoc | http://localhost:8000/redoc |
| Health Check | http://localhost:8000/health |
| Mailpit Inbox | http://localhost:8025 |

## API Endpoints

Base URL: `/api/v1`

### Authentication

| Method | Endpoint | Description |
|---|---|---|
| POST | `/auth/register` | Register a new user |
| POST | `/auth/verifyemail` | Verify email address |
| POST | `/auth/verifyemail/resend` | Resend verification code |
| POST | `/auth/login` | Authenticate user |
| POST | `/auth/refresh` | Refresh authentication tokens |
| POST | `/auth/logout` | Log out |
| POST | `/auth/password/forgot` | Request password reset |
| POST | `/auth/password/reset` | Reset password |
| POST | `/auth/password/change` | Change password |
| GET | `/auth/me` | Get current user profile |

### Admin

| Method | Endpoint | Description |
|---|---|---|
| GET | `/admin/dashboard` | Access admin dashboard |

Admin endpoints require appropriate authorization.

## Running Tests

Run the automated test suite:

```bash
docker compose exec api pytest -q
```

The current automated test suite contains 35 passing tests.

Run linting:

```bash
docker compose exec api ruff check app tests
```

## Creating an Admin User

Use the admin creation script:

```bash
docker compose exec api python scripts/create_admin.py
```

Follow the prompts to create an admin account.

## Project Structure

```text
PaySplit-backend/
├── alembic/
│   └── versions/
├── app/
│   ├── api/
│   │   └── routes/
│   ├── core/
│   ├── db/
│   ├── integrations/
│   ├── models/
│   ├── schemas/
│   └── services/
├── scripts/
├── tests/
├── .env.example
├── docker-compose.yml
├── requirements.txt
└── README.md
```

## Security

- Passwords are hashed using Argon2.
- Access tokens use JWT.
- Sensitive authentication endpoints have rate limits.
- Environment secrets should be stored in `.env`.
- Role-based authorization protects admin endpoints.


