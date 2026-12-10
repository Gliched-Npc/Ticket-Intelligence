from __future__ import annotations

import glob
import os

import pytest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def pytest_collection_modifyitems(config, items):
    run_slow = os.environ["RUN_SLOW"] == "1" if "RUN_SLOW" in os.environ else False
    run_clamd = os.environ["CLAMD_TESTS"] == "1" if "CLAMD_TESTS" in os.environ else False
    for item in items:
        if "slow" in item.keywords and not run_slow:
            item.add_marker(pytest.mark.skip(reason="slow: set RUN_SLOW=1"))
        if "clamd" in item.keywords and not run_clamd:
            item.add_marker(pytest.mark.skip(reason="needs clamd: set CLAMD_TESTS=1"))


@pytest.fixture(scope="session")
def real_emails() -> list[str]:
    """Every .eml in TEST_EML_DIR (default test_email/). Read-only use."""
    folder = os.environ["TEST_EML_DIR"] if "TEST_EML_DIR" in os.environ \
        else os.path.join(PROJECT_ROOT, "test_email")
    found = sorted(glob.glob(os.path.join(folder, "*.eml")))
    if not found:
        pytest.skip(f"no .eml files in {folder}")
    return found
