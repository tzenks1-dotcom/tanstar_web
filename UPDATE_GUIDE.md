# Tanstar Rentals update

This edition retains the existing viewing calendar, negotiations, tenancy agreements, reviews, support and administration, mobile layouts, persistent-volume deployment and backup tools. It adds saved rental searches and in-app alerts for newly matching listings.

Open Explore → Saved searches & alerts. Choose an area, room type and maximum rent. Existing matches appear immediately without generating new alerts. New matches create one notification per saved search and listing. Alerts can be paused or deleted.

The hosted runner and Docker Compose run the search-alert worker hourly. To check once locally, run `python -m flask --app app search-alerts-once`. Opening Alerts also refreshes matches.

## Run locally

Extract the entire project, open PowerShell in its folder, then run

```powershell
python -m pip install -r requirements.txt
python app.py
```

Open http://127.0.0.1:5000. For local background alerts while the app is running under Gunicorn, run `python -m flask --app app search-alerts-worker` separately.

Run the local tests with `python test_search_alerts.py` and `python test_connected.py`.

## Hosting and limitations

The Render blueprint uses a paid starter service and persistent disk. Review the cost before deploying. No hosting changes have been made by this update. Existing free hosting may lose its database and uploads on restart. Back up the existing database and uploads before moving them using the documented `backup-rentals` command.

Renter profiles still use the current browser session. Cross-device renter sign-in and account recovery remain unfinished. Provider onboarding, live payments and SMS require separate setup. No real payments or messages are sent by the tests.
