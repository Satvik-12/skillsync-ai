"""PII / sensitive-data detection and masking (DPDP-aligned data minimisation).

CONTACT  data (email, phone, DOB)  -> masked, record continues (WARN).
SENSITIVE identifiers (Aadhaar, PAN, bank a/c, SSN) have no legitimate L&D use -> masked AND the record
is quarantined for privacy-officer review (ERROR). Only masked text is ever persisted outside Bronze.
"""
from __future__ import annotations

import re

PATTERNS = [
    ("AADHAAR", re.compile(r"\b\d{4}[\s-]\d{4}[\s-]\d{4}\b"), "SENSITIVE"),
    ("PAN", re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b"), "SENSITIVE"),
    ("BANK_ACCOUNT", re.compile(r"\b(?:a/c|acct|account)(?:\s*(?:no\.?|number))?[:\s#]*\d{9,18}\b", re.I), "SENSITIVE"),
    ("SSN", re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), "SENSITIVE"),
    ("EMAIL", re.compile(r"[\w.+\-]+@[\w\-]+\.[\w.\-]+"), "CONTACT"),
    ("PHONE", re.compile(r"(?<!\d)(?:\+91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}(?!\d)"), "CONTACT"),
    ("DOB", re.compile(r"\b(?:dob|date of birth)[:\s]*\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\b", re.I), "CONTACT"),
]


def scan_text(text: str) -> list[dict]:
    out = []
    taken: list[tuple[int, int]] = []
    for name, rx, cls in PATTERNS:
        for m in rx.finditer(text):
            if any(m.start() < e and s < m.end() for s, e in taken):
                continue
            taken.append((m.start(), m.end()))
            out.append({"type": name, "class": cls, "start": m.start(), "end": m.end()})
    return sorted(out, key=lambda f: f["start"])


def mask_text(text: str) -> tuple[str, list[dict]]:
    findings = scan_text(text)
    masked = text
    for f in sorted(findings, key=lambda f: -f["start"]):
        masked = masked[: f["start"]] + f"[REDACTED:{f['type']}]" + masked[f["end"]:]
    return masked, [{"type": f["type"], "class": f["class"]} for f in findings]


def mask_obj(obj, path: str = ""):
    """Recursively mask all strings; returns (masked_obj, findings-with-path)."""
    findings: list[dict] = []
    if isinstance(obj, str):
        m, f = mask_text(obj)
        for x in f:
            x["path"] = path
        return m, f
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            mv, f = mask_obj(v, f"{path}.{k}" if path else k)
            out[k] = mv
            findings += f
        return out, findings
    if isinstance(obj, list):
        out = []
        for i, v in enumerate(obj):
            mv, f = mask_obj(v, f"{path}[{i}]")
            out.append(mv)
            findings += f
        return out, findings
    return obj, findings
