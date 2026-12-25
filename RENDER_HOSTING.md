# Render hosting

This project includes a Render Blueprint in `render.yaml`. It describes a paid Starter web service with a 1 GB persistent disk. The service runs the web app and both background workers on the same instance because the SQLite database and uploaded photos share the disk.

To publish, put the contents of this folder in a Git repository and create a Blueprint from that repository in the Render dashboard. Review the displayed service and disk charges before applying. Render will provide a public service URL after a successful deployment. The configuration has not been deployed or tested on Render.

The Docker image stores the database and uploads under `/data`. Back up the disk regularly. The single-instance design is intended for an initial deployment. Larger deployments will need a shared database and file storage.

After a successful deployment, use the service URL as TANSTAR_PUBLIC_URL if enabling Paynow. Provider settings and test-mode steps are in CONNECTED_SETUP.md. Set provider values in the hosting dashboard. No provider accounts or live integrations are activated by this file.

See https://render.com/docs/blueprint-spec and https://render.com/docs/disks for the hosting format and disk limitations.
