"""Товарный чек на чековую ленту 80/58 мм (ширина в настройках), QR на чеке и возврат по этому QR."""
from conftest import CASHIER, db_query, login
from core import config
from core.database import record_receipt
from test_miniapp_receipts import _h, _pid, _uid
from test_web import client  # noqa: F401  (фикстура client)
from utils.receipt_text import qr_text, token_from_code
from web import kassa, settings_form


def _receipt(article="A100", price=150000, user="admin"):
    ok, r = record_receipt([(_pid(article), price)], _uid(user), "Kaspi")
    return r['receipt_id'], db_query("SELECT public_token FROM receipts WHERE id=%s", (r['receipt_id'],))[0]['public_token']


def test_token_from_code(monkeypatch):
    monkeypatch.setattr(config, "WEB_URL", "http://192.168.1.10:8000")    # адрес в сети магазина — не в QR
    t = "0123456789abcdef0123456789abcdef"
    assert token_from_code(f"https://pos.example.kz/r/{t}") == t
    assert token_from_code(f"https://t.me/pos_bot?start=r_{t}") == t
    assert token_from_code(f"R-{t}") == t and token_from_code(f" R-{t}\n") == t
    assert token_from_code("A100") is None and token_from_code(f"X-{t}") is None
    assert token_from_code(f"/r/{t}0") is None                           # длиннее токена — не он
    assert token_from_code(f"HTTPS://POS.EXAMPLE.KZ/R/{t.upper()}") == t                  # CapsLock
    ru = str.maketrans("qwertyuiop[]asdfghjkl;'zxcvbnm,./", "йцукенгшщзхъфывапролджэячсмитьбю.")
    assert token_from_code(f"https://t.me/pos_bot?start=r_{t}".translate(ru)) == t        # русская раскладка
    assert token_from_code(f"R-{t}".lower().translate(ru)) == t
    receipt = {"public_token": t}
    assert qr_text(receipt, None) == f"R-{t}"
    assert qr_text(receipt, "pos_bot") == f"https://t.me/pos_bot?start=r_{t}"
    monkeypatch.setattr(config, "WEB_URL", "https://pos.example.kz")
    assert qr_text(receipt, "pos_bot") == f"https://pos.example.kz/r/{t}"
    assert qr_text(receipt, lambda: 1 / 0) == f"https://pos.example.kz/r/{t}"   # имя бота не спрашивается


def test_print_width_from_settings_and_switch(tg, monkeypatch):
    monkeypatch.setattr(kassa, "bot_username", lambda: "pos_test_bot")
    rid, token = _receipt()
    from fastapi.testclient import TestClient
    from web.app import app
    web = TestClient(app)
    monkeypatch.setattr(config, "RECEIPT_WIDTH_MM", 80)
    page = web.get(f"/r/{token}/print").text
    assert "width: 80mm" in page and 'class="tape"' in page and "<svg" in page
    assert "Электронный чек и быстрый возврат" in page and "150 000 ₸" in page
    assert "width: 58mm" in web.get(f"/r/{token}/print?w=58").text
    a4 = web.get(f"/r/{token}/print?w=a4").text
    assert "size: A4" in a4 and "<table>" in a4 and "<svg" in a4
    monkeypatch.setattr(config, "RECEIPT_WIDTH_MM", 0)
    assert "size: A4" in web.get(f"/r/{token}/print").text
    monkeypatch.setattr(config, "RECEIPT_WIDTH_MM", 500)                  # мусор в настройке — A4, без падения
    assert "size: A4" in web.get(f"/r/{token}/print").text


def test_width_setting_validation():
    _, errors = settings_form.collect({"RECEIPT_WIDTH_MM": "30"}, ("RECEIPT_WIDTH_MM",))
    assert errors and "0 (лист A4)" in errors[0]
    for ok in ("0", "58", "80"):
        changes, errors = settings_form.collect({"RECEIPT_WIDTH_MM": ok}, ("RECEIPT_WIDTH_MM",))
        assert not errors and changes["RECEIPT_WIDTH_MM"] == int(ok)


def test_return_by_receipt_qr(tg, client):  # noqa: F811
    login(tg, CASHIER)
    h = _h(CASHIER)
    rid, token = _receipt()
    db_query("UPDATE sales SET sale_date = NOW() - INTERVAL 40 DAY WHERE receipt_id=%s", (rid,))   # по артикулу (60 дн.) нашлось бы тоже
    for code in (f"R-{token}", f"https://t.me/pos_bot?start=r_{token}", f"https://pos.example.kz/r/{token}"):
        sales = client.get("/api/app/sales-for-return", params={"article": code}, headers=h).json()
        assert [(s["receipt"], s["article"], s["price"], s["payment"], s["returned"]) for s in sales] == \
            [(rid, "A100", 150000, "Kaspi", False)]
    sale_id = sales[0]["sale_id"]
    r = client.post("/api/app/return", json={"sale_id": sale_id, "price": 150000, "payment": "Kaspi"}, headers=h)
    assert r.status_code == 200, r.text
    assert client.get("/api/app/sales-for-return", params={"article": f"R-{token}"}, headers=h).json()[0]["returned"]
    # QR чужого магазина и несуществующего чека
    _, foreign = _receipt("A200", 20000)
    r = client.get("/api/app/sales-for-return", params={"article": f"R-{foreign}"}, headers=h)
    assert r.status_code == 400 and "Отау Сауда" in r.json()["error"]
    r = client.get("/api/app/sales-for-return", params={"article": "R-" + "0" * 32}, headers=h)
    assert r.status_code == 400 and "не найден" in r.json()["error"]
    page = client.get("/app").text
    assert "QR с товарного чека" in page


def test_return_period_setting(tg, client, monkeypatch):  # noqa: F811
    login(tg, CASHIER)
    h = _h(CASHIER)
    rid, token = _receipt()
    sale_id = db_query("SELECT id FROM sales WHERE receipt_id=%s", (rid,))[0]['id']
    db_query("UPDATE sales SET sale_date = NOW() - INTERVAL 20 DAY WHERE id=%s", (sale_id,))
    db_query("UPDATE receipts SET created_at = NOW() - INTERVAL 20 DAY WHERE id=%s", (rid,))
    monkeypatch.setattr(config, "RETURN_DAYS", 14)
    assert client.get("/api/app/me", headers=h).json()["return_days"] == 14
    # по артикулу продажа не находится, по QR — отказ с понятной причиной, оформить напрямую — тоже нельзя
    assert client.get("/api/app/sales-for-return", params={"article": "A100"}, headers=h).json() == []
    r = client.get("/api/app/sales-for-return", params={"article": f"R-{token}"}, headers=h)
    assert r.status_code == 400 and "Срок возврата — 14 дн." in r.json()["error"] and f"Чек №{rid}" in r.json()["error"]
    r = client.post("/api/app/return", json={"sale_id": sale_id, "price": 150000, "payment": "Kaspi"}, headers=h)
    assert r.status_code == 400 and "Срок возврата — 14 дн." in r.json()["error"]
    # 30 дней — в сроке; 0 — без ограничения
    monkeypatch.setattr(config, "RETURN_DAYS", 30)
    assert [s["sale_id"] for s in client.get("/api/app/sales-for-return", params={"article": "A100"}, headers=h).json()] == [sale_id]
    monkeypatch.setattr(config, "RETURN_DAYS", 0)
    db_query("UPDATE sales SET sale_date = NOW() - INTERVAL 400 DAY WHERE id=%s", (sale_id,))
    assert client.get("/api/app/sales-for-return", params={"article": f"R-{token}"}, headers=h).status_code == 200
    r = client.post("/api/app/return", json={"sale_id": sale_id, "price": 150000, "payment": "Kaspi"}, headers=h)
    assert r.status_code == 200, r.text
    _, errors = settings_form.collect({"RETURN_DAYS": "-1"}, ("RETURN_DAYS",))
    assert errors
    changes, errors = settings_form.collect({"RETURN_DAYS": "14"}, ("RETURN_DAYS",))
    assert not errors and changes["RETURN_DAYS"] == 14
