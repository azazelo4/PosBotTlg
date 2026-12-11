"""Отчёт «Приход товара» за период: новые товары (по дате поступления), скупка и изделия, принятые по Trade-In."""
import io
from collections import defaultdict
from decimal import Decimal

import openpyxl
from openpyxl.styles import Font

from core.database import with_connection
from services.factory import fine_weight, KINDS as FACTORY_KINDS
from utils.common import day_bounds

D0 = Decimal(0)


def _d(v):
    return Decimal(str(v)) if v is not None else D0


@with_connection
def report(cursor, start, end, store_id=None):
    """start, end — даты включительно. None при ошибке БД."""
    flt = " AND p.store_id = %s" if store_id else ""
    cursor.execute(f"""SELECT p.id, p.article_number, p.model, p.product_type, p.metal_type, p.fineness, p.weight, p.size,
                              p.price, p.cost_price, p.quantity, p.arrival_date, p.factory_mark, p.factory_name,
                              st.name AS store
                       FROM products p LEFT JOIN stores st ON st.id = p.store_id
                       WHERE p.arrival_date BETWEEN %s AND %s{flt}
                       ORDER BY p.arrival_date, p.article_number""",
                   (start, end) + ((store_id,) if store_id else ()))
    items = cursor.fetchall()
    start_dt, end_dt = day_bounds(start, end)
    bflt = " AND b.store_id = %s" if store_id else ""
    cursor.execute(f"""SELECT b.id, b.buyback_date AS at, b.product_article, b.description, b.metal_type, b.weight,
                              b.buyback_price, b.payment_type, st.name AS store, u.name AS user_name
                       FROM buybacks b LEFT JOIN stores st ON st.id = b.store_id LEFT JOIN users u ON u.id = b.user_id
                       WHERE b.buyback_date >= %s AND b.buyback_date < %s{bflt} ORDER BY b.buyback_date""",
                   (start_dt, end_dt) + ((store_id,) if store_id else ()))
    buybacks = cursor.fetchall()
    tflt = " AND t.store_id = %s" if store_id else ""
    cursor.execute(f"""SELECT t.id, t.trade_in_date AS at, t.old_product_article, t.old_item_description, t.old_metal_type,
                              t.old_weight, t.old_item_value, t.new_product_article, st.name AS store, u.name AS user_name
                       FROM trade_ins t LEFT JOIN stores st ON st.id = t.store_id LEFT JOIN users u ON u.id = t.user_id
                       WHERE t.trade_in_date >= %s AND t.trade_in_date < %s{tflt} ORDER BY t.trade_in_date""",
                   (start_dt, end_dt) + ((store_id,) if store_id else ()))
    trade_ins = cursor.fetchall()

    by_type, by_metal, by_day = defaultdict(lambda: [0, D0, D0]), defaultdict(lambda: [0, D0, D0]), defaultdict(int)
    for p in items:
        p['fine'] = fine_weight(p['weight'], p['fineness'])
        for bucket, key in ((by_type, p['product_type'] or '—'), (by_metal, p['metal_type'] or '—')):
            bucket[key][0] += 1
            bucket[key][1] += _d(p['weight'])
            bucket[key][2] += _d(p['price'])
        by_day[p['arrival_date']] += 1
    return {
        "items": items, "buybacks": buybacks, "trade_ins": trade_ins,
        "count": len(items),
        "weight": sum((_d(p['weight']) for p in items), D0),
        "fine": sum((p['fine'] or D0 for p in items), D0),
        "price": sum((_d(p['price']) for p in items), D0),
        "cost": sum((_d(p['cost_price']) for p in items), D0),
        "with_cost": sum(1 for p in items if p['cost_price'] is not None),
        "in_stock": sum(1 for p in items if (p['quantity'] or 0) > 0),
        "from_factory": sum(1 for p in items if p['factory_mark'] == 'received'),
        "by_type": sorted(by_type.items(), key=lambda kv: -kv[1][0]),
        "by_metal": sorted(by_metal.items(), key=lambda kv: -kv[1][0]),
        "by_day": sorted(by_day.items()),
        "buybacks_weight": sum((_d(b['weight']) for b in buybacks), D0),
        "buybacks_total": sum((_d(b['buyback_price']) for b in buybacks), D0),
        "trade_ins_weight": sum((_d(t['old_weight']) for t in trade_ins), D0),
        "trade_ins_total": sum((_d(t['old_item_value']) for t in trade_ins), D0),
    }


def _txt(v):
    """Текст, начинающийся с = + - @, Excel счёл бы формулой."""
    return "'" + v if isinstance(v, str) and v and v[0] in "=+-@" else v


def _num(v):
    return float(v) if v is not None else None


def excel(r, start, end, store_name=None):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Сводка"
    period = start.strftime('%d.%m.%Y') if start == end else f"{start:%d.%m.%Y} — {end:%d.%m.%Y}"
    rows = [("Приход товара", period), ("Магазин", store_name or "Все магазины"), (),
            ("Новых товаров", r['count']), ("Из них сейчас в наличии", r['in_stock']),
            ("Получено с завода по обмену", r['from_factory']), ("Вес, г", _num(r['weight'])),
            ("Чистый металл, г", _num(r['fine'])), ("Сумма по цене продажи", _num(r['price'])),
            ("Себестоимость (где указана)", _num(r['cost'])), (),
            ("Скупка, шт.", len(r['buybacks'])), ("Скупка, вес, г", _num(r['buybacks_weight'])),
            ("Скупка, сумма", _num(r['buybacks_total'])), ("Trade-In: принято изделий", len(r['trade_ins'])),
            ("Trade-In: вес, г", _num(r['trade_ins_weight'])), ("Trade-In: оценка", _num(r['trade_ins_total'])), (),
            ("По типам", "шт.", "вес, г", "сумма")]
    rows += [(k, v[0], _num(v[1]), _num(v[2])) for k, v in r['by_type']]
    rows += [(), ("По металлу", "шт.", "вес, г", "сумма")] + [(k, v[0], _num(v[1]), _num(v[2])) for k, v in r['by_metal']]
    for row in rows:
        ws.append(list(row))
    ws["A1"].font = Font(bold=True, size=13)
    ws.column_dimensions["A"].width = 32

    def sheet(title, head, data):
        s = wb.create_sheet(title)
        s.append(head)
        for c in s[1]:
            c.font = Font(bold=True)
        for row in data:
            s.append([_txt(v) for v in row])
        s.freeze_panes = "A2"

    sheet("Новые товары", ["Дата поступления", "Артикул", "Модель", "Тип", "Металл", "Проба", "Вес, г", "Чистый, г",
                           "Размер", "Цена", "Себестоимость", "Остаток сейчас", "Магазин", "Завод"],
          [(p['arrival_date'], p['article_number'], p['model'], p['product_type'], p['metal_type'], p['fineness'],
            _num(p['weight']), _num(p['fine']), p['size'], _num(p['price']), _num(p['cost_price']), p['quantity'],
            p['store'], (f"{FACTORY_KINDS.get(p['factory_mark'], '')} {p['factory_name'] or ''}".strip()
                         if p['factory_mark'] else "")) for p in r['items']])
    sheet("Скупка", ["Дата", "Артикул", "Описание", "Металл", "Вес, г", "Сумма", "Оплата", "Магазин", "Сотрудник"],
          [(b['at'], b['product_article'], b['description'], b['metal_type'], _num(b['weight']),
            _num(b['buyback_price']), b['payment_type'], b['store'], b['user_name']) for b in r['buybacks']])
    sheet("Trade-In принято", ["Дата", "Артикул (если был)", "Описание", "Металл", "Вес, г", "Оценка",
                               "Выдан взамен", "Магазин", "Сотрудник"],
          [(t['at'], t['old_product_article'], t['old_item_description'], t['old_metal_type'], _num(t['old_weight']),
            _num(t['old_item_value']), t['new_product_article'], t['store'], t['user_name']) for t in r['trade_ins']])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf
