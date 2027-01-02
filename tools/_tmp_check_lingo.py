# v0.7.21 A1-A6 探针（临时，验证完可留作手动走查）
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'backend'))
from lingo import score_pronunciation as s

cases = [
    ('$1,000 dollars', 'one thousand dollars'),
    ('It costs $1,000.', 'It costs one thousand dollars.'),
    ('It costs $15.50.', 'It costs fifteen dollars and fifty cents.'),
    ('a apple a day', 'a apple a day'),
]
for t, h in cases:
    r = s(t, h)
    print(round(r['score'], 1), r['exact'], '|', t, '<-', h)