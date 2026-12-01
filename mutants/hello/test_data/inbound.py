import random

from hello.models import Customer, InboundOrder, InboundStatus, Warehouse
from hello.test_data.common import make_codes


def build_inbound_orders(count, prefix, batch_id):
    customer = Customer.objects.order_by("id").first()
    warehouse = Warehouse.objects.order_by("id").first()
    if customer is None:
        raise ValueError("No Customer exists. Create a customer before seeding data.")
    if warehouse is None:
        raise ValueError("No Warehouse exists. Create a warehouse before seeding data.")

    codes = make_codes(prefix, batch_id, count)
    if InboundOrder.objects.filter(code__in=codes).exists():
        raise ValueError("A generated inbound order number already exists; no data was written.")

    valid_statuses = [value for value, _label in InboundStatus.choices]
    orders = [
        InboundOrder(
            code=code,
            customer=customer,
            warehouse=warehouse,
            status=random.choice(valid_statuses),
        )
        for code in codes
    ]
    return orders, codes
