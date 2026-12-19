"""Environment required by app.main, which builds the app at import time."""

import os

os.environ.setdefault("DATABASE_URL", "postgres://test/test")
os.environ.setdefault("JWT_SECRET", "test-secret")
os.environ.setdefault("SERVICE_API_KEY", "svc")
