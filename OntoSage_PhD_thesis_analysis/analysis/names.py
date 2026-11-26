import re

_RULES = [
    (r"Papers?(?:~|\s)+1(?:\s*(?:--|-|–|to|and)\s*~?)3\b", "the three papers"),
    (r"Papers?(?:~|\s)+1(?:\s*(?:--|-|–|and)\s*~?)2\b", "the review and the OntoSage paper"),
    (r"Papers?(?:~|\s)+2(?:\s*(?:--|-|–|and)\s*~?)3\b", "the OntoSage and OntoSage+ papers"),
    (r"Paper(?:~|\s)+1's", "the review's"),
    (r"Paper(?:~|\s)+2's", "the OntoSage paper's"),
    (r"Paper(?:~|\s)+3's", "the OntoSage+ paper's"),
    (r"Paper(?:~|\s)+1\b", "the review"),
    (r"Paper(?:~|\s)+2\b", "the OntoSage paper"),
    (r"Paper(?:~|\s)+3\b", "the OntoSage+ paper"),
]
LEFT = re.compile(r"Papers?(?:~|\s)+[1-4]\b")


def printed(text: str) -> str:
    for pat, repl in _RULES:
        text = re.sub(pat, repl, text)
    text = re.sub(r"(^|&\s*|\.\s+|\n\s*)the (review|OntoSage|three)",
                  lambda m: m.group(1) + "The " + m.group(2), text)
    return text


def check_none_left(text: str, where: str) -> None:
    m = LEFT.search(text)
    if m:
        raise SystemExit(f"{where}: a paper label would print: {text[max(0, m.start() - 40): m.end() + 20]!r}")
