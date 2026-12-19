import pytest

from test_server.web_build import ensure_web_build


@pytest.fixture(scope="session")
def station_web():
    # TestClient without a lifespan skips normal startup to avoid device I/O.
    ensure_web_build()
