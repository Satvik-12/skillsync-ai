"""Light-weight, deterministic text understanding (no external model needed):
skill lexicon matching, resume parsing, unsaid-expectation extraction, brief parsing, feedback cues."""
from __future__ import annotations

import re


class Lexicon:
    def __init__(self, skills: list[dict]):
        self.skills = {s["name"]: s for s in skills}
        pats = []
        for s in skills:
            for a in set([x.lower() for x in s["aliases"]] + [s["name"].lower()]):
                pats.append((a, s["name"]))
        pats.sort(key=lambda x: (-len(x[0]), x[0]))
        self._pats = [(re.compile(r"(?<![\w/])" + re.escape(a) + r"(?:s|es)?(?![\w/])", re.I), name) for a, name in pats]

    def find(self, text: str) -> list[tuple[str, int, int]]:
        taken: list[tuple[int, int]] = []
        out = []
        for rx, name in self._pats:
            for m in rx.finditer(text):
                if any(m.start() < e and s < m.end() for s, e in taken):
                    continue
                taken.append((m.start(), m.end()))
                out.append((name, m.start(), m.end()))
        return sorted(out, key=lambda x: x[1])

    def names(self, text: str) -> list[str]:
        seen, res = set(), []
        for n, _, _ in self.find(text):
            if n not in seen:
                seen.add(n)
                res.append(n)
        return res


def years_to_level(y: float) -> int:
    if y < 1:
        return 1
    if y < 2:
        return 2
    if y < 4:
        return 3
    if y < 6:
        return 4
    return 5


_RESUME_RX = re.compile(r"([A-Za-z][A-Za-z0-9+#./ \-]*?)\s*\((\d+(?:\.\d+)?)\s*(?:yrs?|years?)\)")


def extract_resume_skills(text: str, lex: Lexicon) -> dict[str, int]:
    found: dict[str, int] = {}
    for m in _RESUME_RX.finditer(text):
        names = lex.names(m.group(1))
        if names:
            found[names[-1]] = max(found.get(names[-1], 0), years_to_level(float(m.group(2))))
    for n in lex.names(text):           # mention without years -> awareness level
        found.setdefault(n, 1)
    return found


_SENT_RX = re.compile(r"[^.!?\n]+[.!?]?")


def sentences(text: str) -> list[tuple[int, str]]:
    return [(m.start(), m.group().strip()) for m in _SENT_RX.finditer(text) if m.group().strip()]


CUE = re.compile(r"nobody documented|not documented|never mentions|also expect|expected to|informally expect|"
                 r"unwritten|nobody told|have to|has to|need to|must be|everyone is expected", re.I)


def extract_expectations(text: str, lex: Lexicon) -> list[dict]:
    out = []
    for off, s in sentences(text):
        if CUE.search(s):
            out.append({"sentence": s, "offset": off, "skills": lex.names(s)})
    return out


IMPROVE = re.compile(r"needs? (?:to improve|more)|should (?:improve|step up|lead)|could (?:mentor|improve)|limited|lacks?|"
                     r"struggles?|delegate more|improve|step up", re.I)
NEG = re.compile(r"below expectations|unsatisfactory|poor performance|needs significant improvement|failed", re.I)
POS = re.compile(r"exceeds expectations|outstanding|excellent performance|exceptional", re.I)


def improvement_severity(sentence: str) -> str | None:
    if not IMPROVE.search(sentence):
        return None
    if re.search(r"significant|critical|major", sentence, re.I):
        return "high"
    if re.search(r"\bcould\b", sentence, re.I):
        return "low"
    return "med"


def feedback_signals(text: str, lex: Lexicon) -> list[dict]:
    """Per-sentence strength/improvement signals mapped to skills."""
    out = []
    for off, s in sentences(text):
        sev = improvement_severity(s)
        for sk in lex.names(s):
            out.append({"skill": sk, "polarity": "improve" if sev else "strength", "severity": sev, "sentence": s})
    return out


def _items(seg: str, lex: Lexicon, default=3) -> dict[str, int]:
    out = {}
    for part in seg.split(","):
        names = lex.names(part)
        if names:
            m = re.search(r"\(L(\d)\)", part)
            out[names[0]] = int(m.group(1)) if m else default
    return out


def parse_brief(text: str, lex: Lexicon) -> dict:
    must = re.search(r"must-have:\s*([^.]*)\.", text, re.I)
    nice = re.search(r"nice-to-have:\s*([^.]*)\.", text, re.I)
    return {"must": _items(must.group(1), lex) if must else {}, "nice": _items(nice.group(1), lex) if nice else {}}


_UNKNOWN_RX = re.compile(r"\b(?i:evaluate|adopt|explore|using|migrate to|build on)\s+((?:Apache\s+)?[A-Z][\w.\-]+)")


def unknown_terms(text: str, lex: Lexicon) -> list[str]:
    out = []
    for m in _UNKNOWN_RX.finditer(text):
        term = m.group(1)
        if not lex.names(term) and term not in out:
            out.append(term)
    return out
