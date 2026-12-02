# Alloggiati Archive worker

Python worker for the official Alloggiati Web Service, vault access, PDF archival, manifests, hashes, retries, resume and encrypted mounted-folder backup.

The worker rejects dates outside the official 30-day window, never bypasses portal controls and communicates job state through the backend contract. Synthetic fixtures are required for tests; live credentials never belong in the repository.

Planned stack: Python 3.13 with an explicit SOAP client, PostgreSQL client and Redis client.
