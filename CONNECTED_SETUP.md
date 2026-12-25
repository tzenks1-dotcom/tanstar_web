# Connected services setup

This edition adds an optional Paynow EcoCash rent checkout and Twilio SMS outbox delivery. The app still starts without provider accounts. No real payments or messages were sent during local tests.

## Start locally

Extract the entire ZIP. Open PowerShell in the extracted TanstarRentalConnected folder. Use your installed Python command, or replace `python` with the full path to your Python executable.

```powershell
python -m pip install -r requirements.txt
python app.py
```

Open http://127.0.0.1:5000. The photo and database files are stored locally by default. Back up your existing database and uploads before moving an existing installation. Keep the original project until the new one works.

## Paynow

Obtain a Paynow Zimbabwe merchant integration and confirm that EcoCash and your intended settlement currency are enabled. Configure these environment variables for both the web app and worker.

- TANSTAR_PUBLIC_URL — the externally reachable base URL of this app
- PAYNOW_INTEGRATION_ID — your integration ID
- PAYNOW_INTEGRATION_KEY — your integration key

With these configured, a renter viewing an outstanding bill can request an EcoCash payment. The worker polls Paynow. A confirmed matching payment is recorded against the bill and appears in receipts. The renter can also check its status from the rent schedule. Paynow statuses requiring manual handling are marked Review. The app does not transfer money to landlords or issue refunds automatically. Confirm merchant settlement and any landlord payout arrangements separately.

Use Paynow test mode first. Paynow may require delivery confirmation or merchant actions for some transactions. The callback endpoint acknowledges notifications and the worker polls for status. A local-only URL is not reachable by Paynow.

Provider documentation: https://developers.paynow.co.zw/docs/paynow/status_update/
Python SDK: https://github.com/paynow/Paynow-Python-SDK

## SMS

Configure a Twilio account and an approved sender for Zimbabwe. Set TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN and TWILIO_FROM_NUMBER in the worker environment. Users must opt in to SMS and provide a Zimbabwe mobile number in Preferences. The worker rechecks opt-in before sending queued messages.

Twilio describes sender registration and network limitations for Zimbabwe at https://www.twilio.com/en-us/guidelines/zw/sms . Confirm eligibility and costs with your provider. Sent in the outbox means accepted by Twilio, not guaranteed handset delivery.

## Run background jobs

Keep the web app running. In another PowerShell window in the same folder, run

```powershell
python -m flask --app app connected-worker
python -m flask --app app reminder-worker
```

These are separate long-running commands. Use a third window for the second command. To run one delivery and reconciliation cycle instead, use `python -m flask --app app connected-once`. Use `python -m flask --app app connected-review` to list items needing review. Compare them with provider records before taking further action. An interrupted or uncertain request is not automatically resent.

## Container deployment

The included compose.yaml runs the web app, reminder worker and connected worker with a shared persistent volume. Supply the provider environment variables to Compose when available. From the project folder run `docker compose up --build -d`. The web app is exposed on port 8000. The included files have not been deployed to a hosting provider. Arrange hosting and a public domain with your operator before enabling live services.

## Current limitations

Renter profiles still use the existing browser session. Cross-device renter sign-in and account recovery are not included in this edition. Do not treat a browser profile as a verified renter account. The checkout should remain in test mode until account ownership and the full payment and settlement process have been reviewed for live operation. Public hosting, provider onboarding, live SMS delivery and live payments have not been completed.

## Local tests

Run `python test_connected.py` after installing requirements. These tests use simulated provider responses and do not send SMS or payment requests.
