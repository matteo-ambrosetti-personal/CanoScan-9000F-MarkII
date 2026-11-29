import pytest
from fastapi.testclient import TestClient

from negascan.app import create_app
from negascan.scanner import make_backend


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("NEGASCAN_HOME", str(tmp_path / "home"))
    app = create_app(make_backend("mock", mock_delay=0))
    with TestClient(app) as c:
        yield c
