from collections.abc import Iterator

from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from app.db import get_session
from app.main import app


def test_health_ok(client: TestClient) -> None:
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["components"]["database"] == {"ok": True, "detail": None}


def test_health_degraded_when_database_down(client: TestClient) -> None:
    class BrokenSession:
        def execute(self, *_a, **_k):
            raise OperationalError("SELECT 1", {}, Exception("password=hunter2 refused"))

    def _broken() -> Iterator[BrokenSession]:
        yield BrokenSession()

    app.dependency_overrides[get_session] = _broken
    r = client.get("/api/health")
    assert r.status_code == 503
    body = r.json()
    assert body["status"] == "degraded"
    assert body["components"]["database"] == {"ok": False, "detail": "OperationalError"}
    assert "hunter2" not in r.text


def test_database_outage_returns_503(client: TestClient) -> None:
    class BrokenSession:
        def scalar(self, *_a, **_k):
            raise OperationalError("SELECT", {}, Exception("connection refused"))

    def _broken() -> Iterator[BrokenSession]:
        yield BrokenSession()

    app.dependency_overrides[get_session] = _broken
    r = client.get("/api/instruments")
    assert r.status_code == 503
    assert r.json() == {"detail": "Database unavailable"}


def test_list_excludes_inactive_by_default(client: TestClient, seeded) -> None:
    r = client.get("/api/instruments")
    assert r.status_code == 200
    symbols = [i["symbol"] for i in r.json()["items"]]
    assert "OLD/USDT" not in symbols
    assert r.json()["total"] == 3
    assert client.get("/api/instruments?active_only=false").json()["total"] == 4


def test_same_symbol_on_two_venues_are_distinct(client: TestClient, seeded) -> None:
    items = client.get("/api/instruments?q=BTC").json()["items"]
    assert sorted(i["venue"]["code"] for i in items) == ["kraken", "okx"]
    assert len({i["id"] for i in items}) == 2


def test_search_case_insensitive_and_persian(client: TestClient, seeded) -> None:
    assert client.get("/api/instruments?q=btc").json()["total"] == 2
    items = client.get("/api/instruments", params={"q": "فولاد"}).json()["items"]
    assert [i["symbol"] for i in items] == ["FOOLAD"]
    assert items[0]["name_fa"] == "فولاد آزمایشی"


def test_filters_and_pagination(client: TestClient, seeded) -> None:
    assert client.get("/api/instruments?asset_class=equity").json()["total"] == 1
    assert client.get("/api/instruments?venue=okx").json()["total"] == 1
    page = client.get("/api/instruments?limit=1&offset=1").json()
    assert (page["total"], len(page["items"]), page["offset"]) == (3, 1, 1)


def test_input_validation(client: TestClient) -> None:
    assert client.get("/api/instruments?asset_class=stocks").status_code == 422
    assert client.get("/api/instruments?limit=1000").status_code == 422
    assert client.get("/api/instruments?q=" + "x" * 65).status_code == 422


def test_get_instrument(client: TestClient, seeded) -> None:
    inst_id = seeded["foolad"].id
    r = client.get(f"/api/instruments/{inst_id}")
    assert r.status_code == 200
    assert r.json()["quote_currency"] == "IRR"
    assert r.json()["venue"]["timezone"] == "Asia/Tehran"
    assert client.get("/api/instruments/999999").status_code == 404


def test_venues(client: TestClient, seeded) -> None:
    assert [v["code"] for v in client.get("/api/venues").json()] == ["TSE", "kraken", "okx"]
