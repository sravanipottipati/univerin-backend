"""Chart of accounts (finance document section 9.1)."""
CHART = (
    ('1100', 'Bank - Main account', 'asset'),
    ('1110', 'Bank - Settlement account', 'asset'),
    ('1200', 'Payment gateway receivable', 'asset'),
    ('1210', 'Cash with delivery partners (COD)', 'asset'),
    ('1300', 'Customer refund receivable', 'asset'),
    ('1400', 'GST input tax credit', 'asset'),
    ('1900', 'Other receivables', 'asset'),
    ('2100', 'Restaurant payable', 'liability'),
    ('2200', 'Delivery partner payable', 'liability'),
    ('2300', 'Customer refund payable', 'liability'),
    ('2400', 'Output GST - Restaurant service (Section 9(5))', 'liability'),
    ('2410', 'Output GST - Delivery service', 'liability'),
    ('2420', 'Output GST - UNIVERIN own services', 'liability'),
    ('2500', 'Supplier payable', 'liability'),
    ('2900', 'Other statutory payables (TDS)', 'liability'),
    ('4100', 'Platform commercial revenue (markup / commission)', 'revenue'),
    ('4110', 'Platform fee revenue', 'revenue'),
    ('4200', 'Other platform service revenue', 'revenue'),
    ('4300', 'Delivery revenue (fees kept by UNIVERIN)', 'revenue'),
    ('4900', 'Rounding adjustment', 'revenue'),
    ('5100', 'Rider food allocation expense', 'expense'),
    ('5110', 'Rider delivery subsidy expense', 'expense'),
    ('5120', 'Rider incentive expense', 'expense'),
    ('5200', 'Marketing and promotion (UNIVERIN-funded discounts)', 'expense'),
    ('5300', 'Payment gateway charges', 'expense'),
    ('5310', 'Payment gateway GST expense', 'expense'),
    ('5400', 'Salaries', 'expense'),
    ('5410', 'Town operations', 'expense'),
    ('5420', 'Hosting and software', 'expense'),
    ('5430', 'Advertising', 'expense'),
    ('5440', 'Refund and compensation expense', 'expense'),
    ('5450', 'Bank charges', 'expense'),
    ('5900', 'Other administrative expenses', 'expense'),
    ('3100', 'Opening balance equity', 'equity'),
)


def ensure_chart():
    from .models import Account
    have = set(Account.objects.values_list('code', flat=True))
    Account.objects.bulk_create([Account(code=c, name=n, kind=k) for c, n, k in CHART if c not in have])
