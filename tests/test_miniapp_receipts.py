"""Mini App: смешанная оплата, Trade-In, просмотр чеков и отправка клиенту; товарный чек по ссылке чека."""
from conftest import ADMIN, CASHIER, MANAGER, db_query, login
from core.database import record_receipt, search_receipts
from test_web import client, init_data  # noqa: F401  (фикстура client)
from web import kassa
from web.app import money_plain


def _h(chat_id):
    return {"X-Telegram-Init-Data": init_data(chat_id)}


def _uid(role):
    return db_query("SELECT id FROM users WHERE role=%s", (role,))[0]['id']


def _pid(article):
    return db_query("SELECT id FROM products WHERE article_number=%s", (article,))[0]['id']


def test_mixed_payment_sale_and_receipt_card(tg, client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(kassa, "bot_username", lambda: "pos_test_bot")
    login(tg, CASHIER)
    h = _h(CASHIER)
    r = client.post("/api/app/sale", json={"article": "A100", "price": 150000,
                                           "payments": [{"type": "Наличные", "amount": 100000},
                                                        {"type": "Kaspi", "amount": 40000}]}, headers=h)
    assert r.status_code == 400 and "не равны итогу" in r.json()["error"]
    r = client.post("/api/app/sale", json={"article": "A100", "price": 150000,
                                           "payments": [{"type": "Наличные", "amount": 100000},
                                                        {"type": "Kaspi", "amount": 50000}]}, headers=h)
    assert r.status_code == 200, r.text
    data = r.json()
    rid = data["receipt_id"]
    assert data["receipt"]["print"].endswith("/print") and "Kaspi" in data["payment"]
    pays = db_query("SELECT payment_type, amount FROM receipt_payments WHERE receipt_id=%s ORDER BY amount DESC", (rid,))
    assert [(p['payment_type'], int(p['amount'])) for p in pays] == [("Наличные", 100000), ("Kaspi", 50000)]

    today = client.get("/api/app/me", headers=h).json()["today"]
    assert today[0]["id"] == rid and today[0]["total"] == 150000
    card = client.get(f"/api/app/receipts/{rid}", headers=h).json()
    assert card["items"][0]["article"] == "A100" and card["total"] == 150000
    assert "Наличные" in card["payment"] and "Kaspi" in card["payment"]
    d = card["delivery"]
    assert d["telegram"] and d["qr"].startswith("<svg") and "150 000" in d["whatsapp_text"]
    # товарный чек по ссылке чека открывается без входа (Mini App открывает его во внешнем браузере)
    db_query("INSERT INTO customers (phone, name, consent_at, consent_source, created_at, updated_at) "
             "VALUES ('+77011112233', 'Айгерим', NOW(), 'kassa', NOW(), NOW())")
    db_query("UPDATE receipts SET customer_id=(SELECT id FROM customers LIMIT 1) WHERE id=%s", (rid,))
    doc = client.get(d["print"]).text
    assert f"ТОВАРНЫЙ ЧЕК № {rid}" in doc and "Сто пятьдесят тысяч тенге 00 тиын" in doc
    assert "Айгерим" not in doc and "77011112233" not in doc          # по публичной ссылке — без данных покупателя
    assert client.get("/r/" + "0" * 32 + "/print").status_code == 404


def test_receipts_visibility(tg, client):  # noqa: F811
    login(tg, CASHIER)
    login(tg, MANAGER)
    ok, own = record_receipt([(_pid("A100"), 150000)], _uid("cashier"), "Kaspi")
    ok, other = record_receipt([(_pid("A100"), 140000)], _uid("admin"), "Наличные")      # ЦУМ, чужой продавец
    db_query("UPDATE users SET store_id=NULL WHERE role='manager'")
    ok, foreign = record_receipt([(_pid("A200"), 20000)], _uid("manager"), "Наличные")   # Отау Сауда
    db_query("UPDATE users SET store_id=1 WHERE role='manager'")

    ids = lambda chat, **p: [r["id"] for r in client.get("/api/app/receipts", params=p, headers=_h(chat)).json()["receipts"]]
    # кассир — только свои чеки; чужой чек — как несуществующий
    assert ids(CASHIER) == [own['receipt_id']]
    assert client.get(f"/api/app/receipts/{other['receipt_id']}", headers=_h(CASHIER)).status_code == 404
    assert client.get("/api/app/receipts/999999", headers=_h(CASHIER)).status_code == 404
    # менеджер ЦУМа — чеки своего магазина, не Отау Сауда
    assert set(ids(MANAGER)) == {own['receipt_id'], other['receipt_id']}
    assert client.get(f"/api/app/receipts/{foreign['receipt_id']}", headers=_h(MANAGER)).status_code == 404
    # поиск по номеру и артикулу
    assert ids(MANAGER, q=f"№{other['receipt_id']}") == [other['receipt_id']]
    login(tg, ADMIN)
    assert foreign['receipt_id'] in ids(ADMIN, q="A200")


def test_tradein(tg, client):  # noqa: F811
    login(tg, CASHIER)
    h = _h(CASHIER)
    # стороннее изделие в зачёт кольца, доплата Kaspi
    r = client.post("/api/app/tradein", json={"item": {"metal": "золото", "weight": "2.1", "description": "Кольцо"},
                                              "old_value": 60000, "new_article": "A100", "new_price": 150000,
                                              "payment": "Kaspi"}, headers=h)
    assert r.status_code == 200, r.text
    assert "доплата клиента 90 000" in r.json()["text"].replace("\xa0", " ")
    t = db_query("SELECT * FROM trade_ins")[0]
    assert int(t['price_difference']) == 90000 and t['payment_type_difference'] == "Kaspi" and t['store_id'] == 1
    assert float(t['old_weight']) == 2.1 and t['old_metal_type'] == "золото"
    assert db_query("SELECT quantity FROM products WHERE article_number='A100'")[0]['quantity'] == 2
    # без доплаты способ оплаты не нужен; сдаваемый и новый — не один товар
    r = client.post("/api/app/tradein", json={"item": {"article": "A100"}, "old_value": 150000, "new_article": "A100",
                                              "new_price": 150000}, headers=h)
    assert r.status_code == 400 and "совпадать" in r.json()["error"]
    r = client.post("/api/app/tradein", json={"item": {"metal": "золото", "weight": "3"}, "old_value": 150000,
                                              "new_article": "A100", "new_price": 150000}, headers=h)
    assert r.status_code == 200 and "без доплаты" in r.json()["text"]
    # доплата без способа, товар другого магазина, ниже минимальной цены под запретом
    r = client.post("/api/app/tradein", json={"item": {"metal": "золото", "weight": "3"}, "old_value": 10000,
                                              "new_article": "A100", "new_price": 150000}, headers=h)
    assert r.status_code == 400 and "Выберите способ" in r.json()["error"]
    r = client.post("/api/app/tradein", json={"item": {"metal": "серебро", "weight": "3"}, "old_value": 1000,
                                              "new_article": "A200", "new_price": 20000, "payment": "Kaspi"}, headers=h)
    assert r.status_code == 400
    db_query("UPDATE products SET min_price_lock=1 WHERE article_number='A100'")
    r = client.post("/api/app/tradein", json={"item": {"metal": "золото", "weight": "3"}, "old_value": 10000,
                                              "new_article": "A100", "new_price": 100000, "payment": "Kaspi"}, headers=h)
    assert r.status_code == 400 and "ниже минимальной" in r.json()["error"]
    page = client.get("/app").text
    assert "Trade-In" in page and "Смешанная оплата" in page and "Товарный чек" in page


def test_search_receipts_input_edge_cases(tg):
    ok, r = record_receipt([(_pid("A100"), 150000)], _uid("admin"), "Kaspi")
    assert search_receipts("²") == []                         # не цифра для int() — без ошибки
    db_query("INSERT INTO customers (phone, name, consent_at, consent_source, created_at, updated_at) VALUES ('+77011112233', 'Айгерим', NOW(), 'kassa', NOW(), NOW())")
    db_query("UPDATE receipts SET customer_id=(SELECT id FROM customers LIMIT 1) WHERE id=%s", (r['receipt_id'],))
    assert [x['id'] for x in search_receipts("Айгер")] == [r['receipt_id']]
    assert search_receipts("%") == [] and search_receipts("_") == []    # LIKE-шаблоны экранированы
    assert search_receipts(None, user_id=_uid("cashier")) == []
    # длинный список изделий в чеке не обрезается на 1024 байтах
    db_query("UPDATE products SET quantity=60, model=REPEAT('Кольцо ', 5) WHERE article_number='A100'")
    ok, big = record_receipt([(_pid("A100"), 1000)] * 50, _uid("admin"), "Kaspi")
    row = next(x for x in search_receipts(f"№{big['receipt_id']}"))
    assert row['items'].count(",") == 49


def test_money_plain():
    assert money_plain(151000) == "151 000"
    assert money_plain("1234.50") == "1 234,50"
    assert money_plain(None) == "0"


def test_return(tg, client):  # noqa: F811
    login(tg, CASHIER)
    h = _h(CASHIER)
    r = client.post("/api/app/sale", json={"article": "A100", "price": 150000, "payment": "Kaspi"}, headers=h).json()
    sale_id, rid = r["sale_id"], r["receipt_id"]
    # из карточки чека: у позиции есть id продажи для возврата
    assert client.get(f"/api/app/receipts/{rid}", headers=h).json()["items"][0]["sale_id"] == sale_id
    sales = client.get("/api/app/sales-for-return", params={"article": "A100"}, headers=h).json()
    assert [s["sale_id"] for s in sales] == [sale_id] and not sales[0]["returned"]
    bad = client.post("/api/app/return", json={"sale_id": sale_id, "price": 160000, "payment": "Kaspi"}, headers=h)
    assert bad.status_code == 400 and "больше суммы продажи" in bad.json()["error"]
    ok = client.post("/api/app/return", json={"sale_id": sale_id, "price": 150000, "payment": "Kaspi"}, headers=h)
    assert ok.status_code == 200 and "Возврат №" in ok.json()["text"]
    assert db_query("SELECT quantity FROM products WHERE article_number='A100'")[0]['quantity'] == 3
    ret = db_query("SELECT * FROM returns")[0]
    assert ret['original_sale_id'] == sale_id and int(ret['return_price']) == 150000 and ret['store_id'] == 1
    again = client.post("/api/app/return", json={"sale_id": sale_id, "price": 1000, "payment": "Kaspi"}, headers=h)
    assert again.status_code == 400
    assert client.get("/api/app/sales-for-return", params={"article": "A100"}, headers=h).json()[0]["returned"]
    card = client.get(f"/api/app/receipts/{rid}", headers=h).json()
    assert card["items"][0]["returned"]
    # продажа другого магазина: кассир ЦУМа её не видит и не возвращает
    ok_, other = record_receipt([(_pid("A200"), 20000)], _uid("admin"), "Наличные")
    r = client.get("/api/app/sales-for-return", params={"article": "A200"}, headers=h)
    assert r.status_code == 400 and "Отау Сауда" in r.json()["error"]
    r = client.post("/api/app/return", json={"sale_id": other['sale_ids'][0], "price": 20000, "payment": "Наличные"},
                    headers=h)
    assert r.status_code == 400
    assert "Возврат" in client.get("/app").text


def test_tradein_old_item_of_other_store_rejected(tg, client):  # noqa: F811
    login(tg, CASHIER)
    r = client.post("/api/app/tradein", json={"item": {"article": "A200"}, "old_value": 10000, "new_article": "A100",
                                              "new_price": 150000, "payment": "Kaspi"}, headers=_h(CASHIER))
    assert r.status_code == 400 and "Отау Сауда" in r.json()["error"]
    assert db_query("SELECT quantity FROM products WHERE article_number='A200'")[0]['quantity'] == 1
    assert db_query("SELECT COUNT(*) n FROM trade_ins")[0]['n'] == 0


def test_sale_survives_delivery_error(tg, client, monkeypatch):  # noqa: F811
    login(tg, CASHIER)

    def boom(*a, **k):
        raise RuntimeError("нет связи")
    monkeypatch.setattr(kassa, "receipt_delivery", boom)
    r = client.post("/api/app/sale", json={"article": "A100", "price": 150000, "payment": "Kaspi"}, headers=_h(CASHIER))
    assert r.status_code == 200 and r.json()["receipt"] is None and r.json()["receipt_id"]


def test_tradein_old_item_store_checked_in_db(tg):
    """Проверка в транзакции: обойти её через бот или другой путь нельзя."""
    from core.database import create_trade_in_record
    ok, msg = create_trade_in_record(new_product_article="A100", new_sale_price=150000, old_item_value=10000,
                                     price_difference=140000, payment_type_difference="Kaspi",
                                     user_id=_uid("cashier"), store_id=1, old_product_article="A200")
    assert not ok and "Отау Сауда" in msg
    assert db_query("SELECT quantity FROM products WHERE article_number='A200'")[0]['quantity'] == 1
    assert db_query("SELECT quantity FROM products WHERE article_number='A100'")[0]['quantity'] == 3
