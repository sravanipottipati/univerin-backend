"""Permission keys and the built-in roles (from the founder's admin document).

Phase A uses the first group; later phases add their screens behind the keys
already listed here, so roles do not need to change.
"""
PERMISSIONS = {
    'dashboard.view': 'See the dashboard',
    'admins.view': 'See admin accounts and invitations',
    'admins.invite': 'Invite admins (lower roles, own area only)',
    'admins.manage': 'Suspend and reactivate admins, sign them out',
    'audit.view': 'See the audit log',
    # Later phases
    'geography.manage': 'Manage regions, towns and zones',
    'restaurants.view': 'See restaurants', 'restaurants.manage': 'Manage restaurants',
    'buyers.view': 'See buyers', 'buyers.manage': 'Manage buyers',
    'orders.view': 'See orders', 'orders.manage': 'Manage orders',
    'refunds.approve': 'Approve refunds',
    'partners.view': 'See delivery partners', 'partners.manage': 'Manage delivery partners',
    'catalog.manage': 'Manage categories and menus',
    'compliance.manage': 'Document and FSSAI checks',
    'promotions.manage': 'Manage promotions and coupons',
    'commercial.manage': 'Propose commercial rule changes',
    'finance.view': 'See money reports', 'finance.manage': 'Settlements and payouts',
    'feedback.view': 'See and answer feedback from the app',
    'reports.view': 'See reports', 'reports.export': 'Export data',
}

AREA_VIEW = ['dashboard.view', 'reports.view']

ROLES = [
    ('super_admin', 'Super Admin', 0, ['*'], 'The founder. Everything.'),
    ('regional_admin', 'Regional Admin', 10,
     AREA_VIEW + ['admins.view', 'admins.invite', 'restaurants.view', 'restaurants.manage', 'buyers.view',
                  'orders.view', 'orders.manage', 'partners.view', 'partners.manage', 'promotions.manage',
                  'catalog.manage', 'commercial.manage', 'finance.view', 'feedback.view', 'reports.export'],
     'Runs the towns in assigned regions.'),
    ('town_admin', 'Town Admin', 20,
     AREA_VIEW + ['admins.view', 'admins.invite', 'restaurants.view', 'restaurants.manage', 'buyers.view',
                  'orders.view', 'orders.manage', 'partners.view', 'partners.manage', 'promotions.manage',
                  'catalog.manage', 'finance.view', 'feedback.view'],
     'Runs assigned towns.'),
    ('restaurant_manager', 'Restaurant Manager', 30, AREA_VIEW + ['restaurants.view', 'restaurants.manage', 'orders.view'], ''),
    ('delivery_ops', 'Delivery Operations Manager', 30, AREA_VIEW + ['partners.view', 'partners.manage', 'orders.view', 'orders.manage'], ''),
    ('fleet_supervisor', 'Fleet Supervisor', 30, AREA_VIEW + ['partners.view', 'partners.manage', 'orders.view'], ''),
    # Founder, 24 Dec 2026: only the restaurants of their towns and their menus; no orders, sales or bank details.
    ('catalog_manager', 'Catalog Manager', 30, ['catalog.manage', 'restaurants.view'], 'Adds and edits menus of restaurants in assigned towns.'),
    ('support', 'Customer Support Executive', 30, AREA_VIEW + ['orders.view', 'buyers.view', 'restaurants.view'], ''),
    ('finance_admin', 'Finance Administrator', 30, AREA_VIEW + ['finance.view', 'finance.manage', 'orders.view', 'reports.export'], ''),
    ('marketing_admin', 'Marketing Administrator', 30, AREA_VIEW + ['promotions.manage', 'restaurants.view'], ''),
    ('refunds_manager', 'Refund and Dispute Manager', 30, AREA_VIEW + ['orders.view', 'refunds.approve', 'buyers.view'], ''),
    ('compliance_manager', 'Quality and Compliance Manager', 30, AREA_VIEW + ['compliance.manage', 'restaurants.view', 'partners.view'], ''),
    ('analytics_viewer', 'Analytics Viewer', 40, AREA_VIEW, 'Read-only reports.'),
]
