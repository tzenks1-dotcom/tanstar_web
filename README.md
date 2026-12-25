# Tanstar Rental Connected

See [CONNECTED_SETUP.md](CONNECTED_SETUP.md) for Paynow, SMS, workers, deployment and current limitations.

# Tanstar Rentals

## Run on Windows

Extract the entire ZIP. Open the extracted TanstarRentalComplete folder in VS Code and open a new PowerShell terminal.

```powershell
& "C:\Users\HomePC\AppData\Local\Programs\Python\Python314\python.exe" -m pip install -r requirements.txt
& "C:\Users\HomePC\AppData\Local\Programs\Python\Python314\python.exe" app.py
```

Open http://127.0.0.1:5000/

## Updates

- Expanded Shona and Ndebele interface translations, including forms and common validation messages.
- Saved properties are stored in the database for existing marketplace identities. Guests retain browser-local favourites.
- Existing rental management, chat, photos, support, administration and discovery features remain included.
- Docker and Compose files provide a starting point for hosting with persistent data and a reminder worker.

## Existing data

Back up tanstar.db and uploads before upgrading. Copy them into the extracted project folder, then install requirements and start the app. New database tables are created on startup.

## Container hosting

On a machine with Docker and Compose installed, run

```powershell
docker compose up --build
```

Open http://localhost:8000/ on that machine. The named volume holds the database and uploads. This does not publish the site to the internet. Choose a hosting account and persistent storage before deploying publicly.

## Operations

Create a landlord account for the platform operator, then assign it with

```powershell
python -m flask --app app assign-platform-admin operator@example.com
```

Use Rental tools > Platform administration. The local app checks rent reminders hourly. Compose runs a separate reminder worker.

## Unfinished launch work

Renter registration, cross-device sign-in and account recovery are still missing. Database favourites can sync only when the app already recognises the same identity. Live EcoCash collection and SMS delivery are not connected. They require approved provider accounts and integration details. Payment records and receipts remain manual.

The translations are drafts and need review by fluent Shona and Ndebele speakers. Public hosting and production-readiness review are still required before accepting real customers.
