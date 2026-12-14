# Spec — /health endpoint

The API must expose GET /health returning HTTP 200 and JSON
{"status": "ok"}. The endpoint must not require authentication and must
not touch the database.
