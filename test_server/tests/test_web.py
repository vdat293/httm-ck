import re

import pytest
from fastapi.testclient import TestClient

from test_server import server


@pytest.mark.parametrize("path, element", [
    ("/", "shipment"),
    ("/console", "armHome"),
    ("/teach", "library"),
    ("/train-tay", "reviewDialog"),
    ("/detach", "overlayCanvas"),
    ("/detach-train", "burstStartBtn"),
])
def test_react_pages_and_vite_assets(station_web, path, element):
    client = TestClient(server._station)
    response = client.get(path)
    assert response.is_success
    html = response.text
    assert f'id="{element}"' in html
    assert html.count('aria-current="page"') == 1
    assert f'href="{path}" aria-current="page"' in html
    assert '<script type="module"' in html
    assets = set(re.findall(r'(?:src|href)="(/assets/[^"]+)"', html))
    assert sum(asset.endswith(".js") for asset in assets) >= 2
    assert any(asset.endswith(".css") for asset in assets)
    for asset in assets:
        result = client.get(asset)
        assert result.is_success and result.content
        assert ("javascript" if asset.endswith(".js") else "text/css") in result.headers["content-type"]
