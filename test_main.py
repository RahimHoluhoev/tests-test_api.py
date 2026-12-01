import json
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from main import Base, app, get_db

TEST_DB_URL = "sqlite:///./test_taxi.db"
engine = create_engine(TEST_DB_URL, connect_args={"check_same_thread": False})
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def override_get_db():
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


app.dependency_overrides[get_db] = override_get_db


@pytest.fixture(scope="module", autouse=True)
def setup_db():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield
    Base.metadata.drop_all(bind=engine)


client = TestClient(app)
state = {}


def test_01_register_users():
    r_pass = client.post("/api/register", json={"username": "pass1", "password": "123", "role": "passenger"})
    assert r_pass.status_code == 200
    assert r_pass.json()["role"] == "passenger"

    r_drv1 = client.post("/api/register", json={"username": "drv1", "password": "123", "role": "driver"})
    assert r_drv1.status_code == 200
    assert r_drv1.json()["role"] == "driver"

    r_drv2 = client.post("/api/register", json={"username": "drv2", "password": "123", "role": "driver"})
    assert r_drv2.status_code == 200


def test_02_login():
    bad = client.post("/api/login", json={"username": "pass1", "password": "wrong"})
    assert bad.status_code == 401

    ok_pass = client.post("/api/login", json={"username": "pass1", "password": "123"})
    assert ok_pass.status_code == 200
    assert "token" in ok_pass.json()
    state["pass_token"] = ok_pass.json()["token"]

    ok_drv1 = client.post("/api/login", json={"username": "drv1", "password": "123"})
    state["drv1_token"] = ok_drv1.json()["token"]

    ok_drv2 = client.post("/api/login", json={"username": "drv2", "password": "123"})
    state["drv2_token"] = ok_drv2.json()["token"]


def test_03_create_order_by_passenger():
    headers = {"Authorization": f"Bearer {state['pass_token']}"}
    res = client.post("/api/orders", json={"origin": "Центр", "destination": "Вокзал", "price": 300}, headers=headers)
    assert res.status_code == 200
    state["order_id"] = res.json()["id"]


def test_04_create_order_by_driver_forbidden():
    headers = {"Authorization": f"Bearer {state['drv1_token']}"}
    res = client.post("/api/orders", json={"origin": "А", "destination": "Б", "price": 100}, headers=headers)
    assert res.status_code == 403


def test_05_send_offer_by_driver():
    headers = {"Authorization": f"Bearer {state['drv1_token']}"}
    res = client.post(
        f"/api/orders/{state['order_id']}/offers",
        json={"price": 280, "eta_minutes": 5},
        headers=headers,
    )
    assert res.status_code == 200


def test_06_duplicate_offer_forbidden():
    headers = {"Authorization": f"Bearer {state['drv1_token']}"}
    res = client.post(
        f"/api/orders/{state['order_id']}/offers",
        json={"price": 250, "eta_minutes": 4},
        headers=headers,
    )
    assert res.status_code == 400


def test_07_send_offer_by_passenger_forbidden():
    headers = {"Authorization": f"Bearer {state['pass_token']}"}
    res = client.post(
        f"/api/orders/{state['order_id']}/offers",
        json={"price": 200, "eta_minutes": 3},
        headers=headers,
    )
    assert res.status_code == 403
def test_08_sse_new_order():
    pass_headers = {"Authorization": f"Bearer {state['pass_token']}"}
    with client.stream("GET", f"/api/events?token={state['drv1_token']}") as stream:
        r = client.post("/api/orders", json={"origin": "Парк", "destination": "Аэропорт", "price": 800}, headers=pass_headers)
        new_order_id = r.json()["id"]
        state["second_order_id"] = new_order_id

        lines = []
        for line in stream.iter_lines():
            if line:
                lines.append(line)
            if len(lines) >= 2:
                break

        assert lines[0] == "event: order_created"
        data = json.loads(lines[1].replace("data: ", ""))
        assert data["id"] == new_order_id


def test_09_10_accept_offer_and_sse_notify_others():
    pass_headers = {"Authorization": f"Bearer {state['pass_token']}"}
    my_orders = client.get("/api/orders/my", headers=pass_headers).json()
    target_order = next(o for o in my_orders if o["id"] == state["order_id"])
    offer_id = target_order["offers"][0]["id"]

    with client.stream("GET", f"/api/events?token={state['drv2_token']}") as stream:
        res = client.post(f"/api/orders/{state['order_id']}/accept/{offer_id}", headers=pass_headers)
        assert res.status_code == 200

        lines = []
        for line in stream.iter_lines():
            if line:
                lines.append(line)
            if len(lines) >= 2:
                break

        assert lines[0] == "event: order_closed"
        data = json.loads(lines[1].replace("data: ", ""))
        assert data["order_id"] == state["order_id"]


def test_11_cancel_order():
    pass_headers = {"Authorization": f"Bearer {state['pass_token']}"}
    drv_headers = {"Authorization": f"Bearer {state['drv1_token']}"}
    order_id = state["second_order_id"]

    cancel_res = client.post(f"/api/orders/{order_id}/cancel", headers=pass_headers)
    assert cancel_res.status_code == 200

    my_orders = client.get("/api/orders/my", headers=pass_headers).json()
    cancelled_order = next(o for o in my_orders if o["id"] == order_id)
    assert cancelled_order["status"] == "cancelled"

    offer_res = client.post(
        f"/api/orders/{order_id}/offers",
        json={"price": 750, "eta_minutes": 6},
        headers=drv_headers,
    )
    assert offer_res.status_code == 400
