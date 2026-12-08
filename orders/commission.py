"""Platform commission charged to sellers on each order."""
from decimal import Decimal

# 20% for every seller category (founder decision, 7 Dec 2026).
PLATFORM_COMMISSION_RATE = Decimal('20.0')
