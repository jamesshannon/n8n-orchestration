"""Shared test configuration for server tests."""

import logging


# Ensure root logger is at DEBUG so test loggers can emit INFO+ records.
# In production, the FastAPI lifespan does this, but pytest may configure
# the root logger before the TestClient triggers the lifespan.
logging.basicConfig(level=logging.DEBUG, force=True)
