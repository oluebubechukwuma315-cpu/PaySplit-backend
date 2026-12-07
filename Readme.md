# PaySplit Backend
- Backend Api for "paysplit"- paysplit helps automate salary collection and salary spliting base on rules you define

- Tech Stack
    Framework: FastAPI (Python 3.12)
    Database: PostgreSQL 16 + SQLAlchemy + Alembic
    Integrations: Paystack (Dedicated Virtual Accounts & Transfers), Dojah (KYC & Liveness), Mailpit / Resend (Email)
    Infrastructure: Docker & Docker Compose

### Prerequisites
- [Docker Desktop](https://docker.com) (with Docker Compose)
- Git
-  Python 3.12 (for the local .venv and your editor), and      "Windows: use WSL2 and keep the project in your Linux home folder"

### 1. Environment Setup
Copy the example environment file and fill in your local secrets and sandbox API keys:

```bash
cp .env.example .env
```

Generate a secure `SECRET_KEY` and add it to `.env`:

```bash
python -c "import secrets; print(secrets.token_hex(32))"
```

*(Fill in your `PAYSTACK_SECRET_KEY`, `PAYSTACK_PUBLIC_KEY`, `DOJAH_APP_ID`, and `DOJAH_SECRET_KEY` in `.env`.)*

### 2. Start the Application
Build and start the FastAPI server, PostgreSQL database, and Mailpit email server:

```bash
docker compose up -d --build
```


### 3. Local Service URLs
Once the containers are healthy, access the services at:
- **Interactive API Docs (Swagger UI):** http://localhost:8000/docs
- **Alternative API Docs (ReDoc):** http://localhost:8000/redoc
- **Health Check:** http://localhost:8000/health
- **Local Email Inbox (Mailpit):** http://localhost:8025

### 4. Running Tests & Linting
Run the automated test suite inside the API container:

```bash
docker compose exec api pytest -q
```

Run code linting and formatting checks:

```bash
docker compose exec api ruff check app tests
```