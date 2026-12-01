from sqlalchemy import text

from . import schemas as s
from .security import missing

ORDER_COLLECTIONS = {
    "tracking": ("shipments", "shipment_id", s.Shipment),
    "items": ("order_items", "order_item_id", s.Item),
    "payment": ("payments", "payment_id", s.Payment),
    "history": ("order_status_history", "history_id", s.History),
    "refunds": ("refunds", "refund_id", s.Refund),
    "returns": ("returns", "return_id", s.Return),
}


def columns(schema):
    return ", ".join(schema.model_fields)


class CommerceRepository:
    def __init__(self, engine):
        self.engine = engine

    async def rows(self, query, **params):
        async with self.engine.connect() as connection:
            result = await connection.execute(text(query), params)
            return [dict(row) for row in result.mappings()]

    async def one(self, query, **params):
        rows = await self.rows(query, **params)
        if not rows:
            raise missing()
        return rows[0]

    async def customer(self, customer_id):
        return await self.one(
            f"SELECT {columns(s.Customer)} FROM customers WHERE customer_id=:owner",
            owner=customer_id,
        )

    async def addresses(self, owner, offset, limit):
        await self.customer(owner)
        return await self.rows(
            f"SELECT {columns(s.Address)} FROM addresses WHERE customer_id=:owner "
            "ORDER BY address_id LIMIT :limit OFFSET :offset",
            owner=owner, offset=offset, limit=limit,
        )

    async def orders(self, owner, offset, limit, status, sort):
        await self.customer(owner)
        direction = "ASC" if sort == "oldest" else "DESC"
        status_filter = "AND status=:status" if status else ""
        return await self.rows(
            f"SELECT {columns(s.Order)} FROM orders WHERE customer_id=:owner {status_filter} "
            f"ORDER BY placed_at {direction}, order_id {direction} LIMIT :limit OFFSET :offset",
            owner=owner, offset=offset, limit=limit, status=status,
        )

    async def order(self, owner, identifier):
        key = "order_number" if identifier.startswith("ORD-") else "order_id"
        value = identifier if key == "order_number" else int(identifier)
        if key == "order_id" and value > 2147483647:
            raise missing()
        return await self.one(
            f"SELECT {columns(s.Order)} FROM orders WHERE customer_id=:owner AND {key}=:value",
            owner=owner, value=value,
        )

    async def order_rows(self, order, section, offset=0, limit=None):
        table, key, schema = ORDER_COLLECTIONS[section]
        ownership = "AND customer_id=(SELECT customer_id FROM orders WHERE order_id=:order)" \
            if section in ("refunds", "returns") else ""
        page = " LIMIT :limit OFFSET :offset" if limit is not None else ""
        return await self.rows(
            f"SELECT {columns(schema)} FROM {table} WHERE order_id=:order {ownership} "
            f"ORDER BY {key}{page}", order=order["order_id"], limit=limit, offset=offset,
        )

    async def policy_items(self, order):
        return await self.rows(
            "SELECT p.is_returnable, p.is_final_sale, p.is_perishable, p.hygiene_restricted, "
            "p.requires_data_wipe, p.is_bulky, p.is_hazmat, c.return_policy_class, c.default_returnable "
            "FROM order_items i JOIN products p ON p.product_id=i.product_id "
            "JOIN categories c ON c.category_id=p.category_id WHERE i.order_id=:order",
            order=order["order_id"],
        )

    async def product(self, product_id):
        return await self.one(
            f"SELECT {columns(s.Product)} FROM products "
            "WHERE product_id=:id AND lifecycle_status='active'", id=product_id,
        )

    async def products(self, offset, limit, query):
        search = query.strip().lower() if query else ""
        pattern = "%" + search.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
        return await self.rows(
            f"SELECT {columns(s.Product)} FROM products WHERE lifecycle_status='active' "
            "AND (LOWER(title) LIKE :pattern ESCAPE '!' OR LOWER(sku) LIKE :pattern ESCAPE '!') "
            "ORDER BY title, product_id LIMIT :limit OFFSET :offset",
            pattern=pattern, limit=limit, offset=offset,
        )

    async def ticket(self, owner, ticket_id):
        return await self.one(
            "SELECT t.ticket_number AS ticket_id, t.subject, t.status, "
            "o.order_number FROM support_tickets t LEFT JOIN orders o "
            "ON o.order_id=t.order_id AND o.customer_id=t.customer_id "
            "WHERE t.customer_id=:owner AND t.ticket_number=:id", owner=owner, id=ticket_id,
        )

    async def healthy(self):
        await self.rows("SELECT customer_id FROM customers LIMIT 1")
        return True
