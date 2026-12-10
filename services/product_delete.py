"""Удаление ошибочно заведённого товара (менеджер, администратор).

Удалить можно только товар без истории: ни продаж, ни Trade-In (выдан как новый), ни проданных кодов маркировки.
Товар с историей не удаляется — его обнуляют (остаток 0), иначе пропадут отчёты и возвраты. Вместе с товаром
удаляются его фото, непроданные коды маркировки, сканы инвентаризаций и записи журнала завода; что было в карточке,
сохраняется в product_deletions (кто и когда удалил).
"""
import json
import logging
import shutil

from core.database import with_transaction, BusinessError
from services import photos
from utils.common import now

logger = logging.getLogger(__name__)
MAX_BATCH = 500


def _history(cursor, p):
    """Почему товар нельзя удалить, или None."""
    cursor.execute("SELECT COUNT(*) AS n FROM sales WHERE product_id = %s", (p['id'],))
    if cursor.fetchone()['n']:
        return "есть продажи"
    # Trade-In и скупка ссылаются на артикул; при дублях артикула операции идут по товару с меньшим id
    cursor.execute("SELECT MIN(id) AS id FROM products WHERE article_number = %s", (p['article_number'],))
    if cursor.fetchone()['id'] == p['id']:
        cursor.execute("""SELECT (SELECT COUNT(*) FROM trade_ins WHERE new_product_article = %s
                                    OR old_product_article = %s)
                               + (SELECT COUNT(*) FROM buybacks WHERE product_article = %s) AS n""",
                       (p['article_number'],) * 3)
        if cursor.fetchone()['n']:
            return "есть Trade-In или скупка по этому артикулу"
    cursor.execute("SELECT COUNT(*) AS n FROM product_codes WHERE product_id = %s AND status <> 'in_stock'", (p['id'],))
    if cursor.fetchone()['n']:
        return "есть проданные или выбывшие коды маркировки"
    return None


@with_transaction
def _delete_rows(cursor, product_ids, user_id):
    ids = sorted({int(i) for i in product_ids})
    if not ids:
        raise BusinessError("Не выбрано ни одного товара.")
    if len(ids) > MAX_BATCH:
        raise BusinessError(f"За один раз — не больше {MAX_BATCH} товаров.")
    cursor.execute(f"SELECT * FROM products WHERE id IN ({','.join(['%s'] * len(ids))}) ORDER BY id FOR UPDATE", ids)
    deleted, kept = [], []
    for p in cursor.fetchall():
        why = _history(cursor, p)
        if why:
            kept.append((p['article_number'], why))
            continue
        data = {k: (str(v) if v is not None and not isinstance(v, (int, str)) else v) for k, v in p.items()}
        cursor.execute("INSERT INTO product_deletions (product_id, article_number, data, user_id, deleted_at) "
                       "VALUES (%s, %s, %s, %s, %s)",
                       (p['id'], p['article_number'], json.dumps(data, ensure_ascii=False), user_id, now()))
        for table in ("product_photos", "product_codes", "inventory_scans", "factory_moves"):
            cursor.execute(f"DELETE FROM {table} WHERE product_id = %s", (p['id'],))
        cursor.execute("DELETE FROM products WHERE id = %s", (p['id'],))
        deleted.append((p['id'], p['article_number']))
    if not deleted and not kept:
        raise BusinessError("Товары не найдены — возможно, уже удалены.")
    if not deleted:
        raise BusinessError("Не удалено: " + "; ".join(f"{a} — {w}" for a, w in kept[:20])
                            + ". Товар с историей удалить нельзя — поставьте остаток 0.")
    logger.info("Товары удалены пользователем %s: %s", user_id, [a for _, a in deleted])
    return True, {"deleted": [a for _, a in deleted], "kept": kept, "ids": [i for i, _ in deleted]}


def delete(product_ids, user_id):
    """(True, {deleted: [артикулы], kept: [(артикул, причина)]}) или (False, сообщение)."""
    ok, result = _delete_rows(product_ids, user_id)
    if ok:
        for pid in result['ids']:                                   # файлы фото — после фиксации в БД
            try:
                shutil.rmtree(photos._dir(pid), ignore_errors=True)
            except Exception:
                logger.warning("Не удалось удалить папку фото товара %s", pid)
    return ok, result
