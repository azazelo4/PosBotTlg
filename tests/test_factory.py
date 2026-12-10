"""Работа с заводом: возврат и обмен — отметка у товара, остаток снимается, журнал; получено по обмену."""
from conftest import MANAGER, db_query
from services import factory
from test_stores import _web, _csrf


def _pid(article):
    return db_query("SELECT id FROM products WHERE article_number=%s", (article,))[0]['id']


def _uid(role):
    return db_query("SELECT id FROM users WHERE role=%s", (role,))[0]['id']


def test_send_restore_and_journal(tg):
    admin = _uid('admin')
    ok, r = factory.send([_pid("A100"), _pid("A300")], "returned", " Завод  Алтын ", "брак застёжки", admin)
    assert ok and r == {"done": 1, "skipped": ["A300"]}                     # у A300 нет остатка
    p = db_query("SELECT quantity, factory_mark, factory_name, factory_note FROM products WHERE article_number='A100'")[0]
    assert p == {"quantity": 0, "factory_mark": "returned", "factory_name": "Завод Алтын", "factory_note": "брак застёжки"}
    assert factory.factories() == ["Завод Алтын"]
    assert not factory.send([_pid("A300")], "returned", "Завод Алтын", "", admin)[0]   # нечего сдавать
    assert not factory.send([_pid("A200")], "returned", "", "", admin)[0]               # без завода
    ok, qty = factory.restore(_pid("A100"), admin)
    assert ok and qty == 3
    p = db_query("SELECT quantity, factory_mark FROM products WHERE article_number='A100'")[0]
    assert p == {"quantity": 3, "factory_mark": None}
    assert not factory.restore(_pid("A100"), admin)[0]
    kinds = [r['kind'] for r in factory.journal()]
    assert kinds == ["restored", "returned"]
    assert factory.fine_weight(2.05, "585") == __import__("decimal").Decimal("1.20")


def test_factory_web_flow(tg):
    client = _web(tg, MANAGER)
    a100, a200 = _pid("A100"), _pid("A200")
    page = client.get(f"/factory?ids={a100},{a200}").text
    assert "Сдать на завод: 2 изд." in page and "Чистый металл" in page
    csrf = _csrf(client, f"/factory?ids={a100},{a200}")
    r = client.post("/factory", data={"csrf": csrf, "ids": f"{a100},{a200}", "kind": "exchanged",
                                      "factory": "Завод Алтын", "note": "на новую коллекцию"})
    assert "Сдано на завод по обмену: 2 изд." in r.text
    assert db_query("SELECT SUM(quantity) AS q FROM products WHERE id IN (%s, %s)", (a100, a200))[0]['q'] == 0
    card = client.get(f"/products/{a100}").text
    assert "сдано на завод по обмену" in card and "↩ Вернуть на остаток" in card
    assert "A100" in client.get("/products", params={"fmark": "exchanged"}).text
    assert "A100" not in client.get("/products", params={"fmark": "returned"}).text
    r = client.post(f"/products/{a100}/factory-restore", data={"csrf": csrf})
    assert "остаток возвращён: 3 шт." in r.text
    # ошибка в форме нового товара — отметка «получено с завода» не теряется
    bad = {"csrf": csrf, "article_number": "", "factory_received": "on", "factory_name": "Завод Алтын"}
    page = client.post("/products/new", data=bad).text
    assert 'value="Завод Алтын"' in page and "checked" in page.split('name="factory_received"')[1][:40]
    # новое изделие, полученное по обмену
    form = {"csrf": csrf, "article_number": "N1", "model": "Кольцо новое", "product_type": "кольцо",
            "metal_type": "золото", "price": "100000", "min_price": "90000", "weight": "2.1", "quantity": "1",
            "store_id": "1", "factory_received": "on", "factory_name": "Завод Алтын", "factory_note": "накл. 15"}
    client.post("/products/new", data=form)
    n1 = db_query("SELECT factory_mark, factory_name, quantity FROM products WHERE article_number='N1'")[0]
    assert n1 == {"factory_mark": "received", "factory_name": "Завод Алтын", "quantity": 1}
    journal = client.get("/factory").text
    assert "получено с завода по обмену" in journal and "на новую коллекцию" in journal
    x = client.get("/factory.xlsx")
    assert x.status_code == 200 and x.content[:2] == b"PK"
    # без CSRF — нельзя
    assert client.post("/factory", data={"ids": f"{a200}", "kind": "returned", "factory": "X"}).status_code in (400, 403)


def test_quantity_returned_other_ways_clears_mark(tg):
    from services import inventory
    admin = _uid('admin')
    a100 = _pid("A100")
    factory.send([a100], "returned", "Завод", "", admin)
    db_query("UPDATE products SET quantity=1 WHERE id=%s", (a100,))           # остаток вернули вручную в базе
    assert factory.restore(a100, admin) == (True, 3)
    assert db_query("SELECT quantity FROM products WHERE id=%s", (a100,))[0]['quantity'] == 3   # не 1 + 3
    # найдено при инвентаризации — отметка снимается
    factory.send([a100], "exchanged", "Завод", "", admin)
    ok, inv = inventory.start(1, admin)
    inventory.scan(inv, "A100", admin)
    assert inventory.apply(inv, admin)[0]
    p = db_query("SELECT quantity, factory_mark FROM products WHERE id=%s", (a100,))[0]
    assert p == {"quantity": 1, "factory_mark": None}
    assert "найдено при инвентаризации" in factory.journal()[0]['note']
