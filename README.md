
# PaySplit Backend

Backend API for **PaySplit**, a salary collection and splitting platform designed to help users distribute their income according to rules they define.

## Features

- User registration and email verification
- Secure password hashing using Argon2
- JWT-based authentication
- Access and refresh token management
- Password reset and password change
- User profile management
- Role-based access control
- Admin overview, user details, salary payments and KYC review
- Test salaries that an admin can start for a verified user
- Nigerian identity verification using Dojah
- BVN and selfie/liveness verification through Dojah-hosted pages
- KYC status tracking and verification attempts
- Signed Dojah webhook processing
- KYC audit events and email notifications
- Fake KYC provider for automated testing
- Double-entry ledger that records every movement of money
- A bank account number per verified user for receiving salary
- Signed Paystack webhook that records each salary once
- Fake payment provider for offline work and testing
- Wallets, and moving their money back to salary
- Beneficiaries, with the account name checked at the bank
- Split rules that say where salary should go
- Automatic splits when salary arrives, and Run Now
- Transfers to beneficiaries' banks that are safe to retry
- Dashboard, monthly chart and searchable transaction history
- PDF receipts, and CSV or PDF statements that match the ledger
- In-app notifications and emails about money, with preferences
- Payday reminders and monthly summaries
- Email queue: no request waits for the email server, and failed emails are tried again
- Rate limiting on sensitive endpoints

## Tech Stack

| Component | Technology |
|---|---|
| Language | Python 3.12 |
| Framework | FastAPI |
| Database | PostgreSQL 16 |
| ORM | SQLAlchemy 2 |
| Migrations | Alembic |
| Authentication | JWT |
| Password Hashing | Argon2 |
| KYC | Dojah |
| Testing | Pytest |
| Infrastructure | Docker and Docker Compose |
| Email Development | Mailpit |

## Integrations

| Integration | Purpose | Status |
|---|---|---|
| Dojah | BVN and selfie/liveness verification | Hosted flow and result fetch sandbox tested; webhook built from Dojah's docs (no webhook was received from the sandbox) |
| SMTP | Email delivery | Implemented |
| Resend | Email delivery | Available integration |
| Mailpit | Local email testing | Configured |
| Paystack | Salary accounts and pay-ins | Built from Paystack's published API spec and tested with canned answers. Not yet run against its sandbox |
| Paystack | Bank list | Works against the real, public endpoint |
| Paystack | Bank account name lookup | Built from the published API spec. Not yet run against its sandbox |
| Paystack | Transfers | Planned |

## Prerequisites

- Docker with Docker Compose
- Git
- Python 3.12 (optional for local development and editor support)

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

Copy the generated value into `SECRET_KEY` in `.env`.

The default `.env.example` uses:

- `APP_ENV=local`
- `KYC_PROVIDER=fake`
- `PAYMENT_PROVIDER=fake`
- PostgreSQL through the Docker `db` service
- SMTP through Mailpit

The fake KYC provider allows local development and automated testing without contacting Dojah.

Never commit `.env` or expose production credentials.

### 3. Start the Application

```bash
docker compose up -d --build
```

### 4. Database Migrations

Apply database migrations:

```bash
docker compose exec api alembic upgrade head
```

### 5. Test Database Setup

The automated tests use a separate PostgreSQL database named `paysplit_test`.

Create it once:

```bash
docker compose exec db createdb -U paysplit paysplit_test
```

Ensure `TEST_DATABASE_URL` in `.env` points to this database.

Never point your test database URL at your development or production database.

### 6. Access the Services

| Service | URL |
|---|---|
| Swagger API Documentation | http://localhost:8000/docs |
| ReDoc | http://localhost:8000/redoc |
| Health Check | http://localhost:8000/health |
| Mailpit Inbox | http://localhost:8025 |

## Identity Verification (KYC)

PaySplit uses Dojah for Nigerian BVN and selfie/liveness verification.

### Verification Flow

1. The user retrieves their KYC status.
2. The user submits their country and phone number through the profile endpoint.
3. The application requests a verification session.
4. PaySplit requests a session from Dojah and returns a verification URL.
5. The user completes BVN and selfie verification on Dojah's hosted pages.
6. When the hosted session closes, the application calls the verification endpoint with no request body.
7. PaySplit fetches the result directly from Dojah and processes it.
8. The backend updates the user's KYC status.

The selfie is captured on Dojah's hosted pages. It is not uploaded to PaySplit's API.

### Verification Statuses

| Status | Meaning |
|---|---|
| `not_started` | Verification has not started |
| `in_progress` | A verification session is active |
| `action_required` | The user needs to retry verification |
| `pending_review` | Manual review is required |
| `approved` | Identity verification succeeded |
| `rejected` | Verification was rejected |
| `reverification_required` | Verification must be repeated |

### KYC Security

- Verification references are generated by the backend.
- The backend fetches verification results directly from Dojah.
- A completed session is not automatically considered successful.
- The government record is used for identity checks.
- Full BVNs are not stored; a keyed hash and the last four digits are retained.
- Dojah webhook signatures are validated using HMAC-SHA256.
- Webhook bodies are not trusted as verification results.
- Verification results are processed through the same backend service for webhook and application requests.

### Dojah Sandbox Setup

To use the real Dojah sandbox instead of the fake provider:

1. Create and publish an EasyOnboard flow in the Dojah dashboard.
2. Configure government-data BVN verification and selfie/liveness verification.
3. Enable the required liveness and image-match fraud checks.
4. Obtain the published flow's widget ID.
5. Create a webhook subscription using the `kyc_widget` service.
6. Configure its endpoint as:

```text
https://YOUR_PUBLIC_ADDRESS/api/v1/webhooks/dojah
```

7. Copy the webhook subscription secret into `DOJAH_WEBHOOK_SECRET`.

Set these values in `.env`:

```env
KYC_PROVIDER=dojah

DOJAH_APP_ID=
DOJAH_SECRET_KEY=
DOJAH_BASE_URL=https://sandbox.dojah.io

DOJAH_WIDGET_ID=
DOJAH_WEBHOOK_SECRET=
DOJAH_HOSTED_URL=https://identity.dojah.io/verify/

KYC_TIMEOUT_SECONDS=30
KYC_MAX_ATTEMPTS=3
```

`DOJAH_WEBHOOK_SECRET` is the webhook subscription secret. It is different from `DOJAH_SECRET_KEY`.

The application validates required Dojah configuration at startup when `KYC_PROVIDER=dojah`.

The sandbox is configured for test verification. Production credentials and production deployment must be configured separately.

### Local Webhook Testing with Cloudflare Tunnel

Dojah needs a public HTTPS address to send webhook requests to your local API.

Start the optional tunnel service:

```bash
docker compose --profile tunnel up -d
```

Retrieve the generated address:

```bash
docker compose logs tunnel
```

Use the generated `trycloudflare.com` address in your Dojah webhook subscription:

```text
https://YOUR-TUNNEL-ADDRESS/api/v1/webhooks/dojah
```

Quick tunnel addresses can change after a restart or recreation. Update the webhook subscription whenever the address changes.

### Dojah Sandbox Notes

The sandbox used during development returned a government record with the name `IFEANYI OKERE` for its sample BVN.

Consequently, an account with a different name can enter `pending_review` even when the sandbox verification steps pass. This is useful for testing the manual review process.

The sandbox result should not be treated as a substitute for production verification testing.

## Ledger

Balances are never stored. Each account's balance is the sum of its ledger entries.

- Every movement is a journal whose debits equal its credits.
- Journals are written only by `post_journal` in `app/services/ledger.py`. The caller commits.
- The models refuse to change or delete journals and entries. A mistake is fixed with an opposite journal. Raw SQL and bulk updates skip this protection, so never use them on ledger tables.
- All amounts are whole kobo.
- Code that locks accounts must lock the salary account before a wallet.
- `check_ledger` returns a list of problems. An empty list means the ledger is healthy.

## Salary Account

1. A verified user calls `POST /collection-account` and gets a bank account number for their employer to pay.
2. When salary arrives, Paystack calls `POST /webhooks/paystack`.
3. The backend checks the signature, then asks Paystack about the payment. Only Paystack's own answer is trusted, never the webhook's amount.
4. `record_salary` in `app/services/salary.py` writes the transaction and its ledger entries. It is the only way salary enters the ledger, and calling it again changes nothing.

The user's payday is only used to show the next expected date. It never moves money. PaySplit pays Paystack's fee, so the user is credited the full amount.

| Account status | Meaning |
|---|---|
| `not_created` | The user hasn't asked for an account |
| `pending` | Paystack didn't answer. Call the endpoint again |
| `active` | Ready to receive salary |
| `failed` | Paystack refused. It can be tried again |

### Try It Without Paystack

With `APP_ENV=local` and `PAYMENT_PROVIDER=fake`, `POST /dev/pay-in` with `{"amount": 85000000}` pretends an employer paid the signed-in user. The fake provider forgets everything when the API restarts.

### Paystack Test Mode

```env
PAYMENT_PROVIDER=paystack
PAYSTACK_SECRET_KEY=
PAYSTACK_ACCOUNT_BANK=test-bank
```

Use a key that starts with `sk_test_`. The app won't start with a live key while `APP_ENV=local`. Start the tunnel as described above and set the webhook URL in the Paystack dashboard to:

```text
https://YOUR-TUNNEL-ADDRESS/api/v1/webhooks/paystack
```

`PAYSTACK_WEBHOOK_SECRET` is only for Paystack's newer `Paystack-Signature` header. Leave it empty to use the older one, which is signed with the secret key.

## Wallets and Beneficiaries

A **wallet** is a pot inside PaySplit with its own balance. A **beneficiary** is someone else's bank account. Creating either moves no money, so it doesn't need KYC. Moving money from a wallet back to salary does.

- **Moving money** needs an `Idempotency-Key` header, such as a random UUID. Sending the same key again returns the first result and moves nothing more.
- **Deleting** only archives, because old transactions still point at the wallet or beneficiary. A wallet with money in it can't be deleted, nor can a beneficiary with a transfer on its way.
- **Account names** always come from the bank, never from the app.
- **Lookups** are limited to 30 an hour for each user. Saving a beneficiary counts as one.
- **Changing a beneficiary's bank or number** checks the account again and clears `provider_recipient_code`. Otherwise money would still go to the old account.
- **Account numbers** are masked in lists and never logged.

## Split Rules

A rule sends one amount, fixed or a percentage of the salary, to one wallet or beneficiary. The next section says how they run.

| Status | Meaning |
|---|---|
| `draft` | Written, not turned on. Needs no KYC |
| `active` | Will run on the next salary. Turning it on needs approved KYC |
| `paused` | Turned off for now |

- Each wallet or beneficiary can have only one rule. It can't be deleted until its rule is.
- Active percentages can't add up to more than 100%. The user's row is locked while this is checked, so two rules can't slip through together.
- Fixed amounts aren't limited, because the next salary isn't known. The summary warns with `exceeds_salary`.
- Percentages are stored as whole hundredths of a percent, so 12.5% is 1250. The API sends them as text, such as `"12.5"`.
- To change how much a rule sends, `PATCH` needs `method` together with its `amount` or `percentage`.
- Rules run by priority, 1 first. With equal priority, the older one runs first.

## Splits

A confirmed salary is split by the user's active rules, in priority order. The calendar never starts a split.

- Each rule gets its **full** amount or is skipped. Never part of it. What's left stays in the salary account.
- Percentages are of the original payment, rounded down to a whole kobo.
- Wallet money moves at once. Beneficiary money is set aside as `pending`, and the worker sends it to the bank. The split is `pending` until every transfer has finished.
- `TIER1_SINGLE_TRANSFER_LIMIT` and `TIER1_DAILY_OUTGOING_LIMIT` apply to beneficiaries only. A day is a day in Lagos.
- A salary can be split **once**. `split_executions.payin_id` is unique, so the database refuses a second split.
- A split is one database transaction. If anything fails, nothing happened, and the worker tries again.

| Situation | What happens |
|---|---|
| Verified user with an active rule when salary arrives | Split at once |
| No active rule, or not verified, when salary arrives | Nothing. The user can use Run Now later |
| The server stops before the split | The worker splits it about a minute later |

The app calls `GET /splits/preview`, shows the plan, then sends its `payin_id` to `POST /splits/run`. A double tap returns the same split with 200 instead of 201.

## Payouts

The worker sends the money that a split set aside. Nothing else does: no endpoint and no webhook.

**Not checked against Paystack yet.** It's built from their published spec and tested with the fake provider. Before real use, check in the sandbox that sending the same reference twice doesn't pay twice. The rest depends on it.

- A transfer keeps the same reference forever.
- We save that we're about to send **before** we send. If the server dies halfway, the next try asks Paystack first.
- A timeout isn't a failure. The transfer becomes `retrying`, and we ask again after 1, 5, 15 and then every 60 minutes.
- Only Paystack's answer to `GET /transfer/verify` decides if it was paid. Webhooks only tell us to ask.
- PaySplit pays Paystack's transfer fee.

| What happened | Transaction | The money |
|---|---|---|
| On its way | `pending` | Set aside |
| We don't know yet | `retrying` | Set aside |
| Paid | `success` | Gone to the bank |
| Not paid | `failed` | Back in the salary account |
| Paid, then sent back by the bank | `reversed` | Back in the salary account |

We give up only if 24 hours have passed **and** Paystack says it has never seen the transfer.

These errors in the worker's log need a person:

| Log | What to do |
|---|---|
| `Transfer is unclear`, again and again | Look at the error next to it. A low Paystack balance shows up here |
| `Paystack wants a code typed in` | Turn off OTP for transfers on the Paystack account |
| `Paystack lost a transfer` | Look the reference up in the Paystack dashboard. It's never sent again by itself |
| `Transfer finished differently at Paystack` | Compare the two. The ledger isn't changed |
| `Paystack's balance is wrong` | Find out why. The ledger isn't changed |

With the fake provider every transfer succeeds, except to account number `0000000001`, which always fails.

### Daily check

Once a day after 01:00 in Lagos, the worker looks for salaries whose webhook never arrived, and compares Paystack's balance with the ledger. It doesn't run with the fake provider.

The balance comparison can raise false alarms until we've seen how Paystack behaves: when it takes the money and the fee, and what happens when PaySplit adds its own money to the balance.

## Admin

Create an admin with `docker compose exec api python -m scripts.create_admin`, then verify the email as any user does (`POST /auth/verifyemail/resend` sends the code). No endpoint can create one.

Admins look at everything and change almost nothing: they decide KYC reviews and start test pay-ins. The user tabs call the same service functions as the user's own pages, so both show the same numbers.

- Every user is `verified`, `pending_review` or `unverified`. The three add up to the total, and each number on the overview matches the user list with that filter.
- Account numbers are masked. The one exception is a pay-in that waits for its money, because the admin has to pay into that account.
- Opening a user's page writes `admin_viewed_user` to the audit log, with the user's id in `details`. So do KYC reviews and test pay-ins.

### Test Pay-ins

`POST /admin/pay-ins` only writes down what we expect. It never touches the ledger. Any salary, test or not, is recorded by `record_salary` once the provider confirms it. If a waiting pay-in has the same user and amount, the two are linked.

| Status | Meaning |
|---|---|
| `submitted` | Waiting for the money. The answer says where to send it |
| `confirmed` | The salary arrived. The answer shows it and its split |
| `expired` | Nothing arrived within 24 hours |

With the fake provider the money arrives at once. With Paystack it needs a key that starts with `sk_test_`. **Paying from Paystack's demo bank hasn't been tried yet.**

## Emails

Requests never talk to the email server. `queue_email` in `app/services/email_queue.py` saves the email in `queued_emails`, in the same database transaction as whatever caused it. If that is undone, so is the email. A moment later the worker's mailer sends it and deletes the row.

- **New emails** always go through `queue_email`, before the commit. Emails with a code go through `queue_code`: a newer code replaces the older email, and an expired one is dropped.
- **Codes go first**, so a thousand monthly summaries can't hold up a sign-in.
- **If it fails**, it's tried again after 10 seconds, then 1, 5 and 15 minutes, and 1, 3, 6 and 12 hours.
- **An email can arrive twice** if the worker dies between sending it and deleting the row. With Resend it can't, because each email has its own `Idempotency-Key`.
- **The table holds codes in plain text**, but only until they're sent, and never longer than `OTP_TTL_MINUTES`.

| Log | What to do |
|---|---|
| `Email not sent`, again and again | Is the email server up? |
| `Email given up` | Look at `last_error` in `queued_emails`. The text is wiped. Delete the row when you're done |
| `Codes not sent in time` | People couldn't sign up or reset a password. Check the email server |

**Without a running worker no email goes out.** If the host has no background workers, set `SEND_EMAILS_IN_API=true`. The API then runs the same mailer. Both at once is safe.

### Worker

`docker compose up` also starts `worker`, which runs its jobs every 10 seconds and looks for emails every second. To run them once and stop:

```bash
docker compose exec api python -m app.worker --once
```

A deployment needs the worker too: either as its own process or as a scheduled `--once`.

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
| GET | `/auth/me` | Get current authenticated user |

### Profile

| Method | Endpoint | Description |
|---|---|---|
| GET | `/profile` | Get user profile |
| PUT | `/profile` | Update country and phone number |

### KYC

| Method | Endpoint | Description |
|---|---|---|
| GET | `/kyc` | Get KYC status |
| POST | `/kyc/session` | Start a verification session |
| POST | `/kyc/verify` | Fetch and process verification result |
| POST | `/webhooks/dojah` | Receive Dojah webhook |

### Balances

| Method | Endpoint | Description |
|---|---|---|
| GET | `/balances` | Get salary, wallet and in-transit totals in kobo |

### Salary

| Method | Endpoint | Description |
|---|---|---|
| POST | `/collection-account` | Create the user's salary account. Needs approved KYC. Safe to repeat |
| GET | `/collection-account` | Get the salary account |
| PUT | `/salary-profile` | Save employer, monthly salary and payday |
| GET | `/salary-profile` | Get them with the next expected date |
| POST | `/webhooks/paystack` | Receive Paystack webhook |
| POST | `/dev/pay-in` | Local only: pretend salary arrived |

### Wallets

| Method | Endpoint | Description |
|---|---|---|
| POST | `/wallets` | Create a wallet |
| GET | `/wallets` | List wallets with their balances |
| GET | `/wallets/{id}` | Get one with its totals |
| PATCH | `/wallets/{id}` | Edit it |
| DELETE | `/wallets/{id}` | Archive an empty wallet |
| POST | `/wallets/{id}/move` | Move money back to salary. Needs approved KYC |

### Beneficiaries

| Method | Endpoint | Description |
|---|---|---|
| GET | `/banks` | List banks we can pay |
| POST | `/beneficiaries/lookup` | Get the name on a bank account |
| POST | `/beneficiaries` | Save a beneficiary |
| GET | `/beneficiaries` | List them, 20 a page, with `?q=`, `?rule_status=` and `?page=` |
| GET | `/beneficiaries/{id}` | Get one with the full account number |
| PATCH | `/beneficiaries/{id}` | Edit it |
| DELETE | `/beneficiaries/{id}` | Archive it |

### Split Rules

| Method | Endpoint | Description |
|---|---|---|
| POST | `/split-rules` | Write a draft rule |
| GET | `/split-rules` | List rules, 20 a page, with `?status=`, `?q=` and `?page=` |
| GET | `/split-rules/summary` | Estimate what the active rules would use |
| GET | `/split-rules/{id}` | Get one |
| PATCH | `/split-rules/{id}` | Edit it. The destination can't change |
| POST | `/split-rules/{id}/activate` | Turn a draft on. Needs approved KYC |
| POST | `/split-rules/{id}/pause` | Turn it off for now |
| POST | `/split-rules/{id}/resume` | Turn it back on. Needs approved KYC |
| DELETE | `/split-rules/{id}` | Delete it |

### Splits

| Method | Endpoint | Description |
|---|---|---|
| GET | `/splits/preview` | What Run Now would do with the oldest unsplit salary. Needs approved KYC |
| POST | `/splits/run` | Split that salary. Needs approved KYC |
| GET | `/splits` | Past splits, 20 a page, with `?page=` |
| GET | `/splits/{id}` | One split, with what each rule did |

### Administration

| Method | Endpoint | Description |
|---|---|---|
| GET | `/admin/dashboard` | Admin dashboard |
| POST | `/admin/kyc/{user_id}/review` | Approve or reject pending KYC |

Authenticated endpoints require a valid access token, except the Dojah and Paystack webhooks, which use signature validation.

## Running Tests

The automated test suite uses the separate `paysplit_test` database.

Run all tests:

```bash
docker compose exec api pytest -q
```

Run linting:

```bash
docker compose exec api ruff check .
```

KYC tests use the fake provider to test successful verification, failed verification, attempts, identity conflicts, provider outages, webhook signatures and admin review without making real Dojah requests.

## Creating an Admin User

Use the admin creation script:

```bash
docker compose exec api python -m scripts.create_admin
```

Follow the prompts to create an admin account.

New admin accounts must complete the normal email verification process before signing in.

Existing verified accounts require confirmation before being promoted to admin.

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
│   │   ├── email/
│   │   ├── kyc/
│   │   └── payments/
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
- Access and refresh tokens are managed by the authentication service.
- Sensitive authentication and KYC endpoints have rate limits.
- Environment secrets are stored outside source control.
- Role-based authorization protects administrative endpoints.
- Dojah verification data is fetched server-side.
- BVN values are stored as keyed hashes rather than plaintext.
- Webhook signatures are checked before processing.
- Provider response bodies and sensitive identity details must not be logged.
- Forwarded IP headers should only be trusted from known proxy networks.
- Never configure `FORWARDED_ALLOW_IPS=*` in production.

## Current Scope and Limitations

- Nigerian KYC verification through Dojah is implemented.
- The fake KYC provider supports offline development and automated testing.
- Every payment into a salary account counts as salary.
- Transfers haven't been checked against the Paystack sandbox yet.
- A failed transfer's money goes back to the salary account. There's no way to send it again until the next salary.
- The `VerifiedUser` dependency is available for protecting future money-moving endpoints.
- Tier 1 transfer limits are configurable in kobo. Their final business values must be confirmed before enforcement.
