"""Buyer order customisation (Dec 2026, sir's Food & Beverage Category Master).

A seller defines option groups on a product, for example:

    [{"name": "Egg choice", "type": "single", "required": true,
      "options": [{"name": "With egg", "price": 0}, {"name": "Eggless", "price": 50}]},
     {"name": "Message on cake", "type": "text", "required": false, "max_length": 30},
     {"name": "Delivery date & time", "type": "schedule", "required": true}]

Group types: single (pick one), multi (pick any), text (buyer types),
schedule (buyer picks a delivery date and time, stored as text).

The buyer sends a selection, a list of {"group": name, "choices": [names]}
or {"group": name, "text": "..."}. The server checks it against the
product, works out the extra price, and stores a readable copy on the cart
line and the order item, so later edits to the product don't change orders.
"""
import hashlib
import json
from decimal import Decimal, InvalidOperation

GROUP_TYPES = ('single', 'multi', 'text', 'schedule')
MAX_GROUPS = 10
MAX_OPTIONS = 20
MAX_NAME = 40
MAX_TEXT = 100
MAX_OPTION_PRICE = Decimal('10000')


class CustomisationError(ValueError):
    pass


def _name(value, what):
    if not isinstance(value, str) or not value.strip():
        raise CustomisationError(f'{what} needs a name.')
    value = ' '.join(value.split())
    if len(value) > MAX_NAME:
        raise CustomisationError(f'{what} name is too long (max {MAX_NAME} letters).')
    return value


def _price(value):
    try:
        price = Decimal(str(value if value not in (None, '') else 0))
    except (InvalidOperation, ValueError, TypeError):
        raise CustomisationError('Option price must be a number.')
    if not price.is_finite() or price < 0 or price > MAX_OPTION_PRICE:
        raise CustomisationError('Option price must be between 0 and 10000.')
    return price.quantize(Decimal('0.01'))


def clean_definition(groups):
    """Validate a seller's option groups and return a cleaned copy."""
    if groups in (None, ''):
        return []
    if isinstance(groups, str):
        try:
            groups = json.loads(groups)
        except ValueError:
            raise CustomisationError('Customisation options are not valid.')
    if not isinstance(groups, list):
        raise CustomisationError('Customisation options are not valid.')
    if len(groups) > MAX_GROUPS:
        raise CustomisationError(f'At most {MAX_GROUPS} customisation groups.')

    cleaned, seen = [], set()
    for g in groups:
        if not isinstance(g, dict):
            raise CustomisationError('Customisation options are not valid.')
        name = _name(g.get('name'), 'Each customisation')
        if name.lower() in seen:
            raise CustomisationError(f'"{name}" is listed twice.')
        seen.add(name.lower())
        gtype = g.get('type', 'single')
        if gtype not in GROUP_TYPES:
            raise CustomisationError(f'"{name}" has an unknown type.')
        group = {'name': name, 'type': gtype, 'required': bool(g.get('required', False))}
        if gtype in ('single', 'multi'):
            options, opt_seen = [], set()
            for o in (g.get('options') or []):
                if not isinstance(o, dict):
                    raise CustomisationError(f'"{name}" has an invalid choice.')
                oname = _name(o.get('name'), f'A choice in "{name}"')
                if oname.lower() in opt_seen:
                    continue
                opt_seen.add(oname.lower())
                options.append({'name': oname, 'price': str(_price(o.get('price')))})
            if not options:
                raise CustomisationError(f'"{name}" needs at least one choice.')
            if len(options) > MAX_OPTIONS:
                raise CustomisationError(f'"{name}" can have at most {MAX_OPTIONS} choices.')
            group['options'] = options
        elif gtype == 'text':
            try:
                max_length = int(g.get('max_length') or 30)
            except (TypeError, ValueError):
                max_length = 30
            group['max_length'] = max(1, min(max_length, MAX_TEXT))
        cleaned.append(group)
    return cleaned


def resolve_selection(definition, selection):
    """Check a buyer's selection against the product.

    Returns (lines, extra_price, key): `lines` is the readable copy stored on
    the cart line and order item, `extra_price` is added to the unit price,
    and `key` tells two cart lines of the same item apart.
    """
    definition = definition or []
    if selection in (None, '', []):
        selection = []
    if isinstance(selection, str):
        try:
            selection = json.loads(selection)
        except ValueError:
            raise CustomisationError('Customisation is not valid.')
    if not isinstance(selection, list):
        raise CustomisationError('Customisation is not valid.')

    picked = {}
    for s in selection:
        if not isinstance(s, dict) or not isinstance(s.get('group'), str):
            raise CustomisationError('Customisation is not valid.')
        picked[' '.join(s['group'].split()).lower()] = s

    known = {g['name'].lower() for g in definition}
    for group_name in picked:
        if group_name not in known:
            raise CustomisationError('This item\'s options have changed. Please choose them again.')

    lines, extra = [], Decimal('0.00')
    for g in definition:
        s = picked.get(g['name'].lower())
        if g['type'] in ('single', 'multi'):
            prices = {o['name'].lower(): (o['name'], Decimal(o['price'])) for o in g['options']}
            raw = (s or {}).get('choices') or []
            if isinstance(raw, str):
                raw = [raw]
            if not isinstance(raw, list):
                raise CustomisationError(f'Please choose {g["name"]} again.')
            chosen, seen = [], set()
            for c in raw:
                key = ' '.join(str(c).split()).lower()
                if key not in prices:
                    raise CustomisationError(f'"{c}" is no longer offered for {g["name"]}.')
                if key not in seen:
                    seen.add(key)
                    chosen.append(prices[key])
            if g['type'] == 'single' and len(chosen) > 1:
                raise CustomisationError(f'Choose only one {g["name"]}.')
            if g['required'] and not chosen:
                raise CustomisationError(f'Please choose {g["name"]}.')
            if chosen:
                price = sum((p for _, p in chosen), Decimal('0.00'))
                extra += price
                lines.append({'group': g['name'], 'value': ', '.join(n for n, _ in chosen),
                              'choices': [n for n, _ in chosen], 'price': str(price)})
        else:
            text = ' '.join(str((s or {}).get('text') or '').split())
            limit = g.get('max_length', MAX_TEXT) if g['type'] == 'text' else 60
            if len(text) > limit:
                raise CustomisationError(f'{g["name"]} is too long (max {limit} letters).')
            if g['required'] and not text:
                raise CustomisationError(f'Please fill in {g["name"]}.')
            if text:
                lines.append({'group': g['name'], 'value': text, 'text': text, 'price': '0.00'})

    key = ''
    if lines:
        key = hashlib.sha256(json.dumps(
            [[l['group'], l['value']] for l in lines], ensure_ascii=False
        ).encode('utf-8')).hexdigest()[:32]
    return lines, extra.quantize(Decimal('0.01')), key


def selection_from_lines(lines):
    """Turn a stored readable copy back into a selection the server accepts."""
    out = []
    for l in lines or []:
        if 'choices' in l:
            out.append({'group': l['group'], 'choices': l['choices']})
        else:
            out.append({'group': l['group'], 'text': l.get('text', l.get('value', ''))})
    return out
