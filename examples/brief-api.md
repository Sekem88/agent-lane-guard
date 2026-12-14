# Lane brief — API

ROLE: worker
WRITE: [src/api.py, tests/test_api.py]

TASK: Add a /health endpoint returning {"status": "ok"}.
DELIVERABLE: src/api.py change + passing test in tests/test_api.py.
VERIFY: python3 -m pytest tests/test_api.py -q
STOP WHEN: test passes or 30 minutes elapsed.
