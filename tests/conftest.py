import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
_tmp = tempfile.mkdtemp(prefix="envital_test_")
# must be set before importing backend; set ENVITAL_TEST_DATABASE_URL to run the API tests against Postgres
os.environ["DATABASE_URL"] = os.environ.get("ENVITAL_TEST_DATABASE_URL") or f"sqlite:///{_tmp}/test.db"
os.environ.update({"ENV": "test", "SECRET_KEY": "test-secret-key-that-is-long-enough-0123456789",
                   "ADMIN_EMAIL": "admin@example.com", "ADMIN_PASSWORD": "admin-Pass-12345",
                   "RATE_LIMIT_ENABLED": "false", "ENABLE_DEMO_SEED": "true", "MIN_TILE_USERS": "2"})

import pytest

from envital_core import Config
from envital_core.pipeline import run_pipeline
from envital_core.simulator import generate_dataset


@pytest.fixture(scope="session")
def sim():
    raw, events, profiles = generate_dataset(3, 12, seed=11)
    return raw, events


@pytest.fixture(scope="session")
def result(sim):
    raw, _ = sim
    return run_pipeline(raw, Config(), with_association=True, with_recovery=True, seed=11)
