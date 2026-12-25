# Tanstar Rental Plus

This edition includes the previous rental marketplace and connected-service files.

## New rental centre

Open Rental tools, then Rental centre.

- Landlords can see listing views, offers and occupancy, publish vacancy date ranges, and record external settlements.
- Renters and landlords can browse scheduled viewings in a monthly calendar and open the negotiation to manage a viewing.
- Property pages link to planned availability and comparable asking rents.
- Confirmed tenancy terms can be downloaded as an HTML document from Manage rental. Open it in a browser to print or save as PDF.
- Renters can choose which confirmed tenancies to include in their personal history.
- Platform administrators have a filtered support queue. Existing property review and dispute tools remain available to the assigned operators.

Viewing requests are still proposed and confirmed through the existing negotiation page. Availability ranges are planned dates, not automatic bookings. Listing views count page loads, including repeat visits. Settlement records are manual records of external payouts. No payout is initiated by this form.

## Backups

From the project folder, create a new archive with

```powershell
python -m flask --app app backup-rentals --output tanstar-backup.zip
```

Use a new filename for each backup. The archive contains a SQLite snapshot and uploaded files. Keep a copy on separate storage. Photos may change while the archive is being created, so pause uploads during a full backup if a matching snapshot is required. Restore the database and uploads into a stopped copy of the app, then verify the records and photos before switching over.

## Services and hosting

See CONNECTED_SETUP.md for Paynow and SMS setup and RENDER_HOSTING.md for the Render Blueprint. Hosting and provider onboarding have not been completed. Cross-device renter accounts and account recovery remain unavailable. Existing renter activity uses the browser session.

## Local verification

The new calendar, availability, history, document, settlement, support and backup workflows were tested with a temporary local database. Provider payments and SMS were not sent.
