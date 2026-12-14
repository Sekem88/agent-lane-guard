# Lane brief — docs page

ROLE: worker
WRITE: [docs-src/health.md]

TASK: Document the /health endpoint with a curl example.
DELIVERABLE: docs-src/health.md.
VERIFY: grep -q "curl" docs-src/health.md
STOP WHEN: file exists with the example, or 15 minutes elapsed.
