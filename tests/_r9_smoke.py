# -*- coding: utf-8 -*-
import sys
sys.path.insert(0, "backend")
from lingo import grammar_rules, close_rules

CASES = [
    "I go to school yesterday.",
    "She watch TV last night.",
    "We visit Beijing two days ago.",
    "He buy a car last week.",
    "I have already gone to school.",
    "Did you go to school yesterday?",
    "I want to go to school tomorrow.",
    "She goes to school by bike.",
    "Yesterday was Sunday.",
    "I have went to Beijing last year.",
    "She has ate lunch.",
    "They have took the bus.",
    "I have done my homework.",
    "She has had enough.",
    "I have got a car.",
    "I'm living here since 2020.",
    "He's working here since 2019.",
    "I'm interesting in art.",
    "The film was boring in the last act.",
    "I felt asleep after lunch.",
    "My doctor suggested me to rest more.",
    "She recommended him to see a specialist.",
    "If I will be free tomorrow, I will call you.",
    "Call me when you will arrive.",
    "This is most easiest way.",
    "It was most happy day.",
]
for s in CASES:
    d = grammar_rules(s)
    c, det, st = close_rules(s)
    print(f"{s!r}\n  hits={[(x['fragment'], x['fix']) for x in d]}  -> {c!r} stable={st}")