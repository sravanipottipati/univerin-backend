"""Smart search (founder, 25 Dec 2026): spelling mistakes, Telugu script and Telugu words typed in English.

"biriyani", "briyani", "బిర్యానీ" and "biryani" all find Chicken Biryani; "kodi" finds chicken; "chiken 65" finds
Chicken 65. Behind SMART_SEARCH_ENABLED (or SMART_SEARCH_TEST_PHONES for a signed-in buyer). When it is off,
search is exactly as before. Exact matches always come first; close matches follow, best first.
"""
import re
from difflib import SequenceMatcher

from django.conf import settings

# Telugu script and Telugu words in English letters -> the English menu word.
WORDS = {
    'బిర్యానీ': 'biryani', 'బిరియాని': 'biryani', 'బిర్యాని': 'biryani', 'చికెన్': 'chicken', 'కోడి': 'chicken', 'మటన్': 'mutton',
    'దోస': 'dosa', 'దోశ': 'dosa', 'ఇడ్లీ': 'idli', 'ఇడ్లి': 'idli', 'వడ': 'vada', 'పూరి': 'puri', 'ఉప్మా': 'upma', 'పెసరట్టు': 'pesarattu',
    'పెరుగు': 'curd', 'అన్నం': 'rice', 'భోజనం': 'meals', 'మీల్స్': 'meals', 'పప్పు': 'dal', 'కూర': 'curry', 'కర్రీ': 'curry',
    'కేక్': 'cake', 'కాఫీ': 'coffee', 'టీ': 'tea', 'చాయ్': 'tea', 'జ్యూస్': 'juice', 'పరోటా': 'parotta', 'నాన్': 'naan', 'రోటీ': 'roti',
    'చపాతీ': 'chapati', 'పనీర్': 'paneer', 'ఫ్రైడ్': 'fried', 'రైస్': 'rice', 'నూడుల్స్': 'noodles', 'బర్గర్': 'burger', 'పిజ్జా': 'pizza',
    'పులావ్': 'pulao', 'చేప': 'fish', 'ఫిష్': 'fish', 'రొయ్యలు': 'prawns', 'గుడ్డు': 'egg', 'ఎగ్': 'egg', 'వెజ్': 'veg',
    'ఐస్': 'ice', 'క్రీమ్': 'cream', 'లస్సీ': 'lassi', 'మిల్క్': 'milk', 'షేక్': 'shake', 'సమోసా': 'samosa', 'పకోడీ': 'pakoda',
    'పకోడా': 'pakoda', 'స్వీట్': 'sweet', 'స్వీట్స్': 'sweets', 'బ్రెడ్': 'bread', 'బన్': 'bun', 'పఫ్': 'puff', 'షవర్మా': 'shawarma',
    'మంచూరియా': 'manchurian', 'కబాబ్': 'kebab', 'తందూరి': 'tandoori', 'గోబీ': 'gobi', 'మష్రూమ్': 'mushroom',
    # Telugu typed in English letters
    'kodi': 'chicken', 'mamsam': 'mutton', 'chepa': 'fish', 'royyalu': 'prawns', 'guddu': 'egg', 'annam': 'rice', 'perugu': 'curd',
    'pappu': 'dal', 'kura': 'curry', 'bhojanam': 'meals', 'tiffin': 'tiffins', 'tiffins': 'tiffins',
}
# Common spellings of the same dish.
SAME = {
    'biriyani': 'biryani', 'biriani': 'biryani', 'briyani': 'biryani', 'beryani': 'biryani', 'biryanii': 'biryani', 'biriyan': 'biryani',
    'chiken': 'chicken', 'chikken': 'chicken', 'chicken': 'chicken', 'chkn': 'chicken', 'mutten': 'mutton', 'muttan': 'mutton',
    'dosai': 'dosa', 'dose': 'dosa', 'idly': 'idli', 'idlee': 'idli', 'parota': 'parotta', 'porotta': 'parotta', 'paratha': 'parotta',
    'nan': 'naan', 'panner': 'paneer', 'panir': 'paneer', 'manchuria': 'manchurian', 'gobhi': 'gobi', 'cofee': 'coffee', 'coffe': 'coffee',
    'juse': 'juice', 'jus': 'juice', 'shwarma': 'shawarma', 'shawarama': 'shawarma', 'kabab': 'kebab', 'pizaa': 'pizza', 'piza': 'pizza',
    'burgar': 'burger', 'noodels': 'noodles', 'nodles': 'noodles', 'pulav': 'pulao', 'pulav': 'pulao', 'chapathi': 'chapati', 'chapatti': 'chapati',
}
TELUGU = re.compile(r'[\u0C00-\u0C7F]+')


def enabled_for(user):
    if getattr(settings, 'SMART_SEARCH_ENABLED', False):
        return True
    phone = getattr(user, 'phone_number', '') or '' if getattr(user, 'is_authenticated', False) else ''
    return bool(phone) and any(phone[-10:] == p[-10:] for p in getattr(settings, 'SMART_SEARCH_TEST_PHONES', ()))


def sound(word):
    """A rough 'how it sounds' key, so small spelling differences meet."""
    w = SAME.get(word, word)
    w = w.replace('ph', 'f').replace('ck', 'k').replace('q', 'k').replace('ee', 'i').replace('oo', 'u').replace('w', 'v').replace('z', 'j')
    w = re.sub(r'([a-z])h', r'\1', w) if len(w) > 3 else w          # chiken / chicken, bhojanam / bojanam
    w = re.sub(r'(.)\1+', r'\1', w)                                  # double letters
    return w


def words(text):
    text = TELUGU.sub(lambda m: ' ' + WORDS.get(m.group(0), m.group(0)) + ' ', str(text or '').lower())
    out = []
    for w in re.findall(r'[a-z0-9\u0C00-\u0C7F]+', text):
        w = WORDS.get(w, w)
        out.extend(w.split())
    return [sound(w) for w in out]


def _close(a, b):
    if a == b:
        return 1.0
    if len(a) >= 3 and (b.startswith(a) or a.startswith(b)) and min(len(a), len(b)) >= 3:
        return 0.92
    if min(len(a), len(b)) < 4:
        return 0.0                                                   # "tea" must not match "pea"
    return SequenceMatcher(None, a, b).ratio()


def score(query, *fields):
    """0..1: how well every query word is found in the fields (best field word for each)."""
    q = words(query)
    if not q:
        return 0.0
    have = [w for f in fields for w in words(f)]
    if not have:
        return 0.0
    total = 0.0
    for qw in q:
        best = max(_close(qw, hw) for hw in have)
        if best < 0.8:
            return 0.0                                               # every word must be there
        total += best
    return total / len(q)


def rank(query, items, fields, limit=60, floor=0.8):
    """Items that match (score >= floor), best first."""
    scored = [(score(query, *fields(i)), n, i) for n, i in enumerate(items)]
    return [i for s, n, i in sorted((x for x in scored if x[0] >= floor), key=lambda x: (-x[0], x[1]))][:limit]
