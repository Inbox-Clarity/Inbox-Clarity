# app.py
# Inbox-Clarity — Master (UI + Logic) v6.0
# Upgrades added:
# - Better context classification (property / SaaS-subscription / billing-payment / compliance-legal / general commercial)
# - Stronger risk weighting + stacking logic
# - Better deadline handling for:
#   * no later than X days prior to <DATE>
#   * at least X days prior to <DATE>
#   * before <DATE>
#   * relative dates like "prior to the expiry date" where expiry/renewal date exists elsewhere
# - Added detection for:
#   * unilateral change clauses ("we reserve the right", "at our discretion")
#   * passive acceptance ("by continuing to use", "no action required")
#   * recurring billing / subscription traps
#   * legal obligation / non-compliance / fines / enforcement
#   * control risk / proceed without approval / without consent
#   * collections / debt recovery
#   * payment terms reduction / late interest / admin fees
#   * payment redirection fraud signals
# - Keeps your existing UI and address extraction improvements intact

from flask import Flask, request
import re
from datetime import datetime, timedelta
from typing import List, Dict, Any, Optional, Tuple

# PDF parsing (pip install pypdf)
try:
    from pypdf import PdfReader
except Exception:
    PdfReader = None

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 30 * 1024 * 1024  # 30MB


# -----------------------------
# Helpers
# -----------------------------

def escape_html(s: str) -> str:
    if s is None:
        return ""
    return (
        s.replace("&", "&amp;")
         .replace("<", "&lt;")
         .replace(">", "&gt;")
         .replace('"', "&quot;")
         .replace("'", "&#39;")
    )

MONTHS = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}

def to_uk_date(dt: datetime) -> str:
    return dt.strftime("%d/%m/%Y")

def parse_date_any(text: str) -> Optional[datetime]:
    """
    Supports:
    - 01/04/2026, 1/4/2026, 01-04-2026
    - 1 April 2026, 01 Apr 2026
    """
    if not text:
        return None

    t = text.strip()

    # dd/mm/yyyy or dd-mm-yyyy
    m = re.search(r"\b(\d{1,2})[\/\-](\d{1,2})[\/\-](\d{4})\b", t)
    if m:
        d = int(m.group(1))
        mo = int(m.group(2))
        y = int(m.group(3))
        try:
            return datetime(y, mo, d)
        except Exception:
            return None

    # 1 April 2026 / 01 Apr 2026
    m = re.search(r"\b(\d{1,2})\s+([A-Za-z]{3,9})\s+(\d{4})\b", t)
    if m:
        d = int(m.group(1))
        mon_str = m.group(2).lower()
        y = int(m.group(3))
        mon = MONTHS.get(mon_str[:3], MONTHS.get(mon_str))
        if mon:
            try:
                return datetime(y, mon, d)
            except Exception:
                return None

    return None

def extract_pdf_text(file_storage) -> Tuple[str, Optional[str]]:
    if PdfReader is None:
        return "", "PDF parsing not available. Install pypdf: pip install pypdf"
    try:
        reader = PdfReader(file_storage)
        out = []
        for p in reader.pages:
            try:
                out.append(p.extract_text() or "")
            except Exception:
                pass
        text = "\n".join(out).strip()
        if not text:
            return "", "Could not read text from this PDF (it may be scanned). Try pasting text instead."
        return text, None
    except Exception as e:
        return "", f"PDF read error: {e}"


# -----------------------------
# Property address extraction (full address + town + postcode) + POLISH
# -----------------------------

def normalize_ligatures(s: str) -> str:
    """Fix common PDF ligatures so regex matches (e.g., Kingﬁsher -> Kingfisher)."""
    if not s:
        return ""
    return (s.replace("ﬁ", "fi")
             .replace("ﬂ", "fl")
             .replace("ﬀ", "ff")
             .replace("ﬃ", "ffi")
             .replace("ﬄ", "ffl"))

UK_POSTCODE_RE = re.compile(
    r"\b([A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2})\b", re.IGNORECASE
)

def _truncate_addr_at_noise(line: str) -> str:
    """
    Cuts address text if the PDF keeps going into non-address wording on the same line.
    """
    if not line:
        return ""
    parts = re.split(
        r"\b(effective\s+from|dated|date|agreement|ref:|reference:|following a review|we are writing)\b",
        line,
        flags=re.IGNORECASE
    )
    return parts[0].strip()

def _clean_addr_piece(s: str) -> str:
    s = (s or "").strip()
    s = s.replace("\u00a0", " ")  # non-breaking space
    s = re.sub(r"\s{2,}", " ", s).strip()
    s = s.rstrip(" .,:;")

    # Fix common PDF punctuation weirdness: "Kingfisher, Close," -> "Kingfisher Close"
    street_types = r"(Close|Road|Street|Avenue|Lane|Drive|Court|Gardens|Way|Place|Crescent|Terrace|Grove|Mews|Square|Park|View)"
    s = re.sub(rf"\s*,\s*{street_types}\b", r" \1", s, flags=re.IGNORECASE)

    # Remove duplicate commas/spaces
    s = re.sub(r"\s*,\s*,+", ", ", s)
    s = re.sub(r"\s{2,}", " ", s).strip()
    s = s.strip(",")
    return s

def _looks_like_address_line(line: str) -> bool:
    """
    Heuristic: decide if a line is likely part of an address.
    """
    if not line:
        return False

    l = line.strip()
    if not l:
        return False

    # Stop-words / common non-address starts
    if re.match(r"^(dear|following|we are writing|regards|yours|signed|date|dated)\b", l, re.IGNORECASE):
        return False

    # Contains a UK postcode
    if UK_POSTCODE_RE.search(l):
        return True

    # Contains a street-type word
    if re.search(r"\b(road|street|avenue|lane|drive|court|close|gardens|way|place|crescent|terrace|grove|mews|square|park|view)\b", l, re.IGNORECASE):
        return True

    # Looks like a building number + words
    if re.search(r"\b\d{1,5}\b", l) and re.search(r"[A-Za-z]{3,}", l):
        return True

    # Town/city-ish line (letters/spaces only) — allow as continuation once we started capturing
    if re.fullmatch(r"[A-Za-z][A-Za-z\s\-\']{2,}", l):
        return True

    return False

def extract_property_address(text: str) -> Optional[str]:
    """
    Extract full property address (including town + postcode if present).
    """
    if not text:
        return None

    t = normalize_ligatures(text)

    anchors = [
        r"\bin\s+respect\s+of\s+",
        r"\bproperty\s+(?:at|located\s+at)\s+",
        r"\bfor\s+the\s+property\s+at\s+",
        r"\bin\s+respect\s+to\s+",
        r"\bthe\s+property\s+at\s+",
        r"\brelating\s+to\s+",
    ]

    anchor_pos = None
    for a in anchors:
        m = re.search(a, t, flags=re.IGNORECASE)
        if m:
            anchor_pos = m.end()
            break

    if anchor_pos is not None:
        window = t[anchor_pos:anchor_pos + 320]
        raw_lines = re.split(r"\n+", window)

        collected: List[str] = []
        started = False

        for raw in raw_lines:
            line = _clean_addr_piece(raw)
            if not line:
                if started:
                    break
                continue

            line = _truncate_addr_at_noise(line)
            line = re.split(r"[\.]\s+", line)[0].strip()
            line = _clean_addr_piece(line)

            if not line:
                if started:
                    break
                continue

            if not started:
                line = re.split(r"\bdated\b|\bdate\b|\bagreement\b", line, flags=re.IGNORECASE)[0].strip()
                line = _clean_addr_piece(line)

                if not _looks_like_address_line(line):
                    continue

                started = True
                collected.append(line)
            else:
                if not _looks_like_address_line(line):
                    break
                collected.append(line)

            if len(collected) >= 5:
                break

            if UK_POSTCODE_RE.search(line):
                break

        if collected:
            joined = ", ".join([_clean_addr_piece(x) for x in collected if x.strip()])
            joined = re.sub(r"\s{2,}", " ", joined).strip().strip(",")
            return joined or None

    m = re.search(
        r"\b(\d{1,5}\s+[A-Za-z][A-Za-z\s\-\']+\s+"
        r"(Close|Road|Street|Avenue|Lane|Drive|Court|Gardens|Way|Place|Crescent|Terrace|Grove|Mews|Square|Park|View))\b",
        t,
        flags=re.IGNORECASE
    )
    if not m:
        return None

    base = _clean_addr_piece(m.group(1))
    after = t[m.end():m.end() + 260]
    raw_lines = re.split(r"\n+", after)

    collected2: List[str] = [base]
    for raw in raw_lines[:4]:
        line = _clean_addr_piece(raw)
        if not line:
            break

        line = _truncate_addr_at_noise(line)
        line = _clean_addr_piece(line)
        if not line:
            break

        if not _looks_like_address_line(line):
            break
        if line.lower() == base.lower():
            continue

        collected2.append(line)
        if UK_POSTCODE_RE.search(line):
            break

    joined = ", ".join([_clean_addr_piece(x) for x in collected2 if x.strip()])
    joined = re.sub(r"\s{2,}", " ", joined).strip().strip(",")
    return joined or None


# -----------------------------
# Detection helpers
# -----------------------------

def sentenceish_chunks(text: str) -> List[str]:
    if not text:
        return []
    chunks = re.split(r"(?<=[\.\!\?])\s+|\n+", text)
    out = []
    for c in chunks:
        c = c.strip()
        if c:
            out.append(c)
    return out

def first_matching_snippets(text: str, patterns: List[str], limit: int = 4) -> List[str]:
    out = []
    seen = set()
    for chunk in sentenceish_chunks(text):
        for pat in patterns:
            if re.search(pat, chunk, flags=re.IGNORECASE):
                short = chunk if len(chunk) <= 220 else chunk[:220] + "…"
                if short not in seen:
                    seen.add(short)
                    out.append(short)
                break
        if len(out) >= limit:
            break
    return out

def find_reference_dates(text: str) -> Dict[str, datetime]:
    """
    Pulls useful anchor dates like expiry / renewal / billing / effective dates.
    """
    refs: Dict[str, datetime] = {}
    patterns = {
        "expiry": [
            r"(?:expire|expires|expiry date|tenancy expiry date|due to expire)\s+(?:on\s+)?(.{0,40})",
        ],
        "renewal": [
            r"(?:renewal date|renew(?:s|ed)? on|next billing cycle on)\s+(.{0,40})",
        ],
        "effective": [
            r"(?:effective from|take effect from|take effect on|from)\s+(.{0,40})",
        ],
        "billing": [
            r"(?:before|prior to)\s+(?:your\s+next\s+billing\s+date)",
        ],
    }

    for key, pats in patterns.items():
        for pat in pats:
            for m in re.finditer(pat, text, flags=re.IGNORECASE):
                if key == "billing":
                    continue
                tail = m.group(1)
                date = parse_date_any(tail)
                if not date:
                    window = text[m.start():m.start()+120]
                    date = parse_date_any(window)
                if date:
                    refs[key] = date
                    break
            if key in refs:
                break
    return refs

def compute_deadline_logic(text: str) -> Optional[Dict[str, Any]]:
    """
    Detects:
    - "no later than X days prior to <DATE>"
    - "at least X days prior to <DATE>"
    - "before <DATE>"
    - relative forms like "prior to the expiry date" when expiry/renewal date appears elsewhere
    """
    if not text:
        return None

    refs = find_reference_dates(text)
    best = None

    # Pattern A: explicit X days prior to explicit date text
    patterns = [
        r"(no later than)\s+(\d{1,3})\s+days?\s+prior\s+to\s+(.{0,50})",
        r"(at least)\s+(\d{1,3})\s+days?\s+prior\s+to\s+(.{0,50})",
        r"(?:must\s+be\s+received|must\s+be\s+provided|must\s+provide|must\s+cancel|must\s+confirm).{0,40}?(no later than)\s+(\d{1,3})\s+days?\s+prior\s+to\s+(.{0,50})",
    ]

    for pat in patterns:
        for m in re.finditer(pat, text, flags=re.IGNORECASE):
            groups = m.groups()
            if len(groups) == 3:
                kind, days_s, tail = groups
            else:
                kind, days_s, tail = groups[-3], groups[-2], groups[-1]

            days = int(days_s)
            date = parse_date_any(tail)
            if not date:
                window = text[m.start():m.start()+180]
                date = parse_date_any(window)
            if not date:
                # relative refs
                tail_l = tail.lower()
                if "expiry" in tail_l and "expiry" in refs:
                    date = refs["expiry"]
                elif "renewal" in tail_l and "renewal" in refs:
                    date = refs["renewal"]
                elif "billing" in tail_l and "billing" in refs:
                    date = refs["billing"]

            if not date:
                continue

            deadline = date - timedelta(days=days)
            cand = {
                "kind": kind.lower(),
                "days": days,
                "event_date": date,
                "deadline": deadline,
                "snippet": text[m.start():m.start()+180].strip()
            }
            if best is None:
                best = cand

    # Pattern B: before explicit date
    if best is None:
        for m in re.finditer(r"(?:must\s+cancel|must\s+cease\s+use|must\s+confirm|must\s+provide\s+written\s+notice|must\s+give\s+notice|before)\s+(?:your\s+)?(?:next\s+)?(?:billing\s+date|renewal\s+date|expiry\s+date|(.{0,35}))", text, flags=re.IGNORECASE):
            tail = m.group(1) or ""
            event_date = None
            if "billing date" in m.group(0).lower() and "billing" in refs:
                event_date = refs["billing"]
            elif "renewal date" in m.group(0).lower() and "renewal" in refs:
                event_date = refs["renewal"]
            elif "expiry date" in m.group(0).lower() and "expiry" in refs:
                event_date = refs["expiry"]
            else:
                event_date = parse_date_any(tail)
                if not event_date:
                    window = text[m.start():m.start()+120]
                    event_date = parse_date_any(window)

            if event_date:
                best = {
                    "kind": "before",
                    "days": None,
                    "event_date": event_date,
                    "deadline": event_date,
                    "snippet": text[m.start():m.start()+140].strip()
                }
                break

    return best

def extract_amount_lines(text: str) -> List[str]:
    """
    Pull lines (or sentence-ish chunks) that include money/percent signals.
    """
    if not text:
        return []
    lines = []
    for raw in re.split(r"\n+", text):
        line = raw.strip()
        if not line:
            continue
        if re.search(r"(£\s?\d|GBP\s?\d|\b\d+(\.\d+)?\s?%)", line):
            if len(line) > 260:
                line = line[:260] + "…"
            lines.append(line)
    return lines[:15]

def infer_amount_context(line: str) -> Optional[str]:
    l = line.lower()

    if "renewal fee" in l or "tenancy renewal" in l or ("renew" in l and "fee" in l):
        return "Tenancy renewal fee (cost added when the agreement renews)."

    if ("management fee" in l or "management commission" in l) and "%" in l:
        return "Management fee percentage (ongoing % taken from rent or management)."

    if ("contractor" in l or "coordination fee" in l or "project coordination" in l) and "%" in l:
        return "Contractor/coordination fee percentage (extra % charged on works or management)."

    if "compliance" in l or "administration fee" in l or "admin fee" in l:
        return "Compliance/administration fee (annual or periodic admin charge)."

    if "exceed" in l or "exceeding" in l or "over" in l or "up to" in l:
        return "Threshold amount (rule triggers when costs go above or up to this figure)."

    if "vat" in l and "£" in l:
        return "VAT-related amount (VAT applies on top of the base fee/cost)."

    if "termination" in l or "early termination" in l or "remaining contract value" in l:
        return "Termination/exit cost (fee triggered if you end early or outstanding term remains)."

    if "interest" in l or "late fee" in l:
        return "Late payment/interest charge (extra cost if payment is late)."

    if "subscription" in l or "monthly fee" in l or "monthly subscription" in l:
        return "Subscription charge (ongoing recurring payment under the service plan)."

    if re.search(r"£\s?\d", line) or re.search(r"\b\d+(\.\d+)?\s?%", line):
        return "Payment/fee mentioned (confirm what triggers it and when it applies)."

    return None

def detect_context(text: str) -> str:
    tl = (text or "").lower()

    property_score = sum(1 for k in ["property", "letting", "tenancy", "landlord", "rent", "property manager", "tenant"] if k in tl)
    saas_score = sum(1 for k in ["subscription", "plan", "billing cycle", "dashboard", "platform", "service plan", "account registered", "terms of service"] if k in tl)
    billing_score = sum(1 for k in ["invoice", "payment terms", "late payment", "base rate", "accounts team", "billed", "billing", "non-refundable"] if k in tl)
    compliance_score = sum(1 for k in ["legal requirement", "regulations", "non-compliant", "compliance", "enforcement", "fines", "certificate", "gas safety", "inspection"] if k in tl)

    scores = {
        "Property / Lettings": property_score,
        "SaaS / Subscription": saas_score,
        "Billing / Payment": billing_score,
        "Compliance / Legal": compliance_score,
    }

    best_label = max(scores, key=scores.get)
    if scores[best_label] <= 0:
        return "General Commercial"
    return best_label


# -----------------------------
# Main detector
# -----------------------------

def detect_signals(text: str) -> Dict[str, Any]:
    t = normalize_ligatures(text or "")
    tl = t.lower()

    # Core classes
    has_contract = any(k in tl for k in [
        "agreement", "contract", "terms", "notice of", "variation",
        "terms of service", "clause", "termination", "renew"
    ])
    has_property = any(k in tl for k in ["property", "letting", "tenancy", "landlord", "rent", "tenant"])
    has_subscription = any(k in tl for k in ["subscription", "monthly plan", "service plan", "billing cycle", "account dashboard"])
    has_recurring_billing = any(k in tl for k in [
        "recurring monthly basis", "billed on a recurring basis", "billed monthly in advance",
        "recurring basis", "rolling monthly basis", "monthly subscription", "auto charge", "automatically on a recurring"
    ])
    has_auto_renew = any(k in tl for k in [
        "auto-renew", "automatic renewal", "automatically renew", "automatically continue",
        "roll over", "continuation", "renewed", "renewal", "rolling monthly basis"
    ])
    has_liability_cap = any(k in tl for k in [
        "liability", "shall not exceed", "cap", "limit of liability", "total liability under this agreement shall not exceed"
    ])
    has_termination = any(k in tl for k in [
        "termination", "early termination", "terminate", "remaining contract value",
        "remaining balance", "remaining period", "minimum fixed term"
    ])
    has_urgency = any(k in tl for k in [
        "urgent", "immediately", "final notice", "avoid interruption", "within 24", "today",
        "with immediate effect", "please treat this matter as urgent"
    ])
    has_bank_change = any(k in tl for k in [
        "bank details", "account number", "sort code", "payment to new", "change of bank",
        "updated bank details", "previous bank details", "new bank details"
    ])

    # New signal groups
    has_unilateral_change = any(k in tl for k in [
        "we reserve the right to", "at our discretion", "may modify", "may suspend", "may discontinue",
        "we may adjust pricing", "we may make further changes", "without liability"
    ])
    has_passive_acceptance = any(k in tl for k in [
        "by continuing to use", "no action is required", "if you wish to remain", "will continue uninterrupted",
        "apply automatically", "unless cancelled", "unless otherwise agreed in writing"
    ])
    has_control_risk = any(k in tl for k in [
        "without prior approval", "without prior consent", "without consent", "proceed immediately",
        "we reserve the right to proceed", "we will proceed without prior approval", "at our discretion"
    ])
    has_legal_obligation = any(k in tl for k in [
        "legal requirement", "regulations", "non-compliant", "compliance", "enforcement action",
        "fines", "statutory", "restrictions on your ability", "certificate is due to expire"
    ])
    has_collections = any(k in tl for k in [
        "collections agency", "third-party collections", "debt collection", "recovery action"
    ])
    has_non_refundable = any(k in tl for k in [
        "non-refundable", "non refundable", "once charged", "charges once processed are non-refundable"
    ])
    has_payment_terms_change = bool(re.search(r"\b30\s+days?\b.{0,40}\b14\s+days?\b", tl)) or "payment terms will change" in tl
    has_late_interest = any(k in tl for k in [
        "late payment interest", "base rate", "calculated daily", "interest at a rate of"
    ])
    has_admin_fee_open = any(k in tl for k in [
        "administration fees may be applied", "admin fees may be applied", "additional follow-up", "fall into arrears"
    ])
    has_service_suspension = any(k in tl for k in [
        "suspension of maintenance services", "suspension of services", "service availability", "disruption to your account or services"
    ])
    has_payment_redirection = any(k in tl for k in [
        "disregard any previous bank details", "update your records immediately", "new bank details provided below",
        "old account", "payments are made using the new bank details"
    ])
    has_penalty_threat = any(k in tl for k in [
        "penalties", "may result in delays or potential penalties", "further action", "immediate payment", "payable immediately"
    ])
    has_soft_deadline_language = any(k in tl for k in [
        "before the next billing date", "prior to the next billing date", "prior to the expiry date",
        "prior to the renewal date", "before 01", "before 15", "before 30"
    ])

    deadline_info = compute_deadline_logic(t)
    context_label = detect_context(t)

    amount_lines = extract_amount_lines(t)
    amount_items = []
    evidence_lines = []
    for line in amount_lines:
        ctx = infer_amount_context(line)
        if ctx:
            amount_items.append((ctx, line))
            evidence_lines.append(line)

    evidence_lines.extend(first_matching_snippets(t, [
        r"we reserve the right to",
        r"at our discretion",
        r"by continuing to use",
        r"no action is required",
        r"without prior approval",
        r"without prior consent",
        r"collections agency",
        r"updated bank details",
        r"legal requirement",
        r"enforcement action",
        r"non-refundable",
        r"4%\s+above\s+the\s+bank\s+of\s+england\s+base\s+rate",
    ], limit=6))

    # -----------------------------
    # Snapshot
    # -----------------------------
    snapshot = []

    if has_contract or has_subscription or has_legal_obligation:
        snapshot.append("1) WHAT THIS DOCUMENT IS")
        if "notice of variation" in tl:
            snapshot.append("• This reads like a renewal/change notice (Notice of Variation).")
        elif context_label == "Compliance / Legal":
            snapshot.append("• This reads like a compliance / legal notice with action required.")
        elif context_label == "SaaS / Subscription":
            snapshot.append("• This reads like a SaaS / subscription terms or pricing update.")
        elif context_label == "Billing / Payment":
            snapshot.append("• This reads like a billing / payment terms update.")
        else:
            snapshot.append("• This reads like contractual terms / an agreement extract.")

    snapshot.append("2) CONTEXT")
    snapshot.append(f"• Context identified: {context_label}.")

    if deadline_info:
        snapshot.append("3) TIME PRESSURE / DEADLINE")
        if deadline_info.get("days") is not None:
            snapshot.append(
                f"• Notice deadline: {to_uk_date(deadline_info['deadline'])} "
                f"({deadline_info['days']} days {deadline_info['kind']} {to_uk_date(deadline_info['event_date'])})."
            )
        else:
            snapshot.append(
                f"• Action/deadline tied to: {to_uk_date(deadline_info['event_date'])} "
                f"(wording indicates action must happen before this date)."
            )

    if has_auto_renew or has_recurring_billing or has_passive_acceptance:
        snapshot.append("4) RENEWAL / LOCK-IN")
        snapshot.append("• Renewal / continuation / passive acceptance wording present — doing nothing may keep the arrangement running or bind you to new terms.")

    if has_termination or has_collections:
        snapshot.append("5) EXIT COSTS / ENFORCEMENT")
        snapshot.append("• Termination / debt recovery language present — leaving early or failing to pay may trigger additional costs or recovery action.")

    if has_liability_cap or has_unilateral_change:
        snapshot.append("6) LIABILITY / CONTROL")
        snapshot.append("• Liability limitation and/or unilateral change wording present — remedies may be restricted and control may shift away from you.")

    if has_legal_obligation:
        snapshot.append("7) LEGAL CONSEQUENCES")
        snapshot.append("• Legal / compliance wording present — failure to act may create regulatory or enforcement risk.")

    # -----------------------------
    # Weighted scoring + stacking
    # -----------------------------
    signal_tags = []
    signals_score = 0
    spike = 0

    def add_signal(tag: str, weight: int):
        nonlocal signals_score
        signal_tags.append(tag)
        signals_score += weight

    if has_contract: add_signal("contract", 8)
    if has_property: add_signal("property", 4)
    if has_subscription: add_signal("subscription", 6)
    if has_recurring_billing: add_signal("recurring_billing", 10)
    if has_auto_renew: add_signal("auto_renew", 16)
    if has_liability_cap: add_signal("liability_cap", 12)
    if has_termination: add_signal("termination", 14)
    if deadline_info: add_signal("deadline", 16)
    if has_urgency: add_signal("urgency", 10)
    if has_bank_change: add_signal("bank_change", 18)
    if has_unilateral_change: add_signal("unilateral_change", 14)
    if has_passive_acceptance: add_signal("passive_acceptance", 14)
    if has_control_risk: add_signal("control_risk", 16)
    if has_legal_obligation: add_signal("legal_obligation", 18)
    if has_collections: add_signal("collections", 16)
    if has_non_refundable: add_signal("non_refundable", 8)
    if has_payment_terms_change: add_signal("payment_terms_change", 14)
    if has_late_interest: add_signal("late_interest", 10)
    if has_admin_fee_open: add_signal("admin_fee_open", 8)
    if has_service_suspension: add_signal("service_suspension", 8)
    if has_payment_redirection: add_signal("payment_redirection", 20)
    if has_penalty_threat: add_signal("penalty_threat", 12)
    if len(amount_items) >= 1: add_signal("money_signals", 6)
    if len(amount_items) >= 3: add_signal("stacked_money_signals", 8)

    # Stacking logic
    if has_auto_renew and deadline_info:
        spike += 14
    if has_auto_renew and has_termination:
        spike += 10
    if has_termination and has_collections:
        spike += 10
    if has_bank_change and has_urgency:
        spike += 16
    if has_bank_change and has_payment_redirection:
        spike += 16
    if has_legal_obligation and deadline_info:
        spike += 14
    if has_legal_obligation and has_penalty_threat:
        spike += 10
    if has_payment_terms_change and (has_late_interest or has_admin_fee_open):
        spike += 12
    if has_unilateral_change and has_passive_acceptance:
        spike += 12
    if has_recurring_billing and has_passive_acceptance:
        spike += 10
    if has_control_risk and len(amount_items) >= 1:
        spike += 8
    if has_liability_cap and has_unilateral_change:
        spike += 8
    if context_label == "Compliance / Legal" and has_legal_obligation:
        spike += 8
    if context_label == "SaaS / Subscription" and (has_auto_renew or has_recurring_billing):
        spike += 8

    risk_score = min(100, int(signals_score + spike))
    if risk_score >= 75:
        risk_label = "High"
    elif risk_score >= 45:
        risk_label = "Medium"
    else:
        risk_label = "Low"

    # -----------------------------
    # Summary
    # -----------------------------
    property_addr = extract_property_address(t)
    property_line = f"Property: {property_addr}" if property_addr else "Property: Not detected"

    if "notice of variation" in tl:
        doc_type = "Notice of Variation – Property Management Agreement"
    elif context_label == "SaaS / Subscription":
        doc_type = "SaaS / Subscription Terms Update"
    elif context_label == "Billing / Payment":
        doc_type = "Billing / Payment Terms Notice"
    elif context_label == "Compliance / Legal":
        doc_type = "Compliance / Legal Notice"
    elif has_contract:
        doc_type = "Contract / Terms Document"
    else:
        doc_type = "Document Analysis"

    summary = "\n".join([
        property_line,
        f"Document: {doc_type}",
        f"Risk Rating: {risk_label} ({risk_score}/100)"
    ])

    # -----------------------------
    # Key points
    # -----------------------------
    key_points = []
    key_points.append(f"Document type/topic: {doc_type}.")
    key_points.append(f"Context identified: {context_label}.")

    if deadline_info:
        if deadline_info.get("days") is not None:
            key_points.append(
                f"Notice/action deadline: {to_uk_date(deadline_info['deadline'])} "
                f"({deadline_info['days']} days {deadline_info['kind']} {to_uk_date(deadline_info['event_date'])}). "
                f"Missing this can trigger renewal, lock-in, charges, or loss of control."
            )
        else:
            key_points.append(
                f"Action must happen before {to_uk_date(deadline_info['event_date'])}. "
                f"This is still a real deadline even though the wording is softer."
            )

    if amount_items:
        key_points.append("Amounts (with extracted meaning + evidence):")
        for ctx, ev in amount_items[:6]:
            key_points.append(f"• {ctx} Evidence: “{ev}”")

    if has_auto_renew or has_recurring_billing:
        key_points.append("Renewal/recurring billing: doing nothing may keep the arrangement running and continue charges automatically.")
    if has_passive_acceptance:
        key_points.append("Passive acceptance wording detected: silence / continued use may count as acceptance of the new terms.")
    if has_unilateral_change:
        key_points.append("Unilateral change wording detected: the other side may be able to change pricing, features, or service terms without your active agreement.")
    if has_control_risk:
        key_points.append("Control-risk wording detected: the other side may act, spend, or instruct work without prior approval in some situations.")
    if has_legal_obligation:
        key_points.append("Legal/compliance wording detected: this may create enforcement, fines, or regulatory exposure if ignored.")
    if has_collections:
        key_points.append("Collections/recovery wording detected: unpaid balances may be escalated to third-party debt recovery.")
    if has_non_refundable:
        key_points.append("Non-refundable charge wording detected: once charged, recovery options may be limited.")
    if has_liability_cap:
        key_points.append("Liability cap detected: if something goes wrong, your ability to recover losses may be restricted.")
    if has_payment_terms_change:
        key_points.append("Payment terms are tightening: shorter payment windows increase cashflow pressure and make penalties more likely.")
    if has_bank_change or has_payment_redirection:
        key_points.append("Payment redirection risk detected: bank detail changes should be verified independently before any payment is made.")

    key_points.append(f"Scoring: Signals {signals_score} + Pattern spike {spike} (display {risk_score}/100).")

    pattern_hint = []
    if has_auto_renew and deadline_info:
        pattern_hint.append("Commercial trap: auto-renew + notice window combination.")
    if has_unilateral_change and has_passive_acceptance:
        pattern_hint.append("Commercial trap: they can change terms and your continued use may count as acceptance.")
    if has_payment_terms_change and (has_late_interest or has_admin_fee_open):
        pattern_hint.append("Commercial trap: shortened payment terms + interest/admin fees can silently increase cost pressure.")
    if has_bank_change and has_urgency:
        pattern_hint.append("Potential manipulation pattern: urgency + bank detail change.")
    if has_legal_obligation and deadline_info:
        pattern_hint.append("Compliance trap: legal obligation + date-bound action + consequences for missing it.")
    for p in pattern_hint:
        key_points.append(f"Pattern detected: {p}")

    # -----------------------------
    # Category sections
    # -----------------------------
    commercial_risks = []
    if has_auto_renew:
        commercial_risks.append("Auto-renew / continuation language — agreement may roll over unless cancelled in time.")
    if has_passive_acceptance:
        commercial_risks.append("Passive acceptance language — silence / continued use may bind you to new terms.")
    if has_unilateral_change:
        commercial_risks.append("Unilateral amendment wording — the other side may change pricing, features, or terms at their discretion.")
    if has_control_risk:
        commercial_risks.append("Control-risk wording — work or action may proceed without prior approval in some scenarios.")
    if deadline_info:
        commercial_risks.append("Strict notice/action window — missing it can lock you into renewal, charges, or changed terms.")
    if has_liability_cap:
        commercial_risks.append("Liability limitation/cap — remedies may be restricted and risk shifted to you.")
    if not commercial_risks:
        commercial_risks.append("No strong commercial risk clauses detected from the wording provided.")

    financial_exposure = []
    if has_termination:
        financial_exposure.append("Termination penalty language — early exit may trigger significant fees or remaining contract value.")
    if has_payment_terms_change:
        financial_exposure.append("Shorter payment terms — reduced time to pay increases cashflow pressure and late-payment risk.")
    if has_late_interest:
        financial_exposure.append("Late payment interest introduced — delayed payment can increase cost daily.")
    if has_admin_fee_open:
        financial_exposure.append("Open-ended administration fees — extra follow-up costs may be added if payments fall behind.")
    if has_non_refundable:
        financial_exposure.append("Non-refundable charges — once billed/processed, recovery options may be limited.")
    if amount_items:
        financial_exposure.append("Material payment amounts present — treat changes, thresholds, VAT, and recurring costs with extra caution.")
    if not financial_exposure:
        financial_exposure.append("No clear termination/fee exposure detected in the wording provided.")

    impact = []
    if has_auto_renew or has_recurring_billing:
        impact.append("You may stay locked into ongoing charges if notice is missed or no action is taken.")
    if has_termination:
        impact.append("Early termination may trigger large immediate charges or the remaining contract value.")
    if has_liability_cap:
        impact.append("Liability caps can reduce what you can recover if the service fails or something goes wrong.")
    if has_control_risk:
        impact.append("You may lose control over when work is instructed or costs are incurred.")
    if has_legal_obligation:
        impact.append("Ignoring this could create legal/compliance exposure, including fines, restrictions, or enforcement action.")
    if has_bank_change or has_payment_redirection:
        impact.append("If unverified bank details are used, funds could be redirected to the wrong account.")
    if has_collections:
        impact.append("Unpaid balances may be escalated to debt recovery, increasing pressure and possible extra costs.")
    if not impact:
        impact.append("No obvious operational/financial impact clauses detected from the wording provided.")

    fraud = []
    if has_bank_change:
        fraud.append("Bank detail change language detected — verify bank details via a trusted channel before paying.")
    if has_payment_redirection:
        fraud.append("Payment redirection indicators detected — old details are being overridden and records must be updated.")
    if has_urgency:
        fraud.append("Urgency/pressure wording detected — slow down and verify independently.")
    if has_penalty_threat and (has_bank_change or has_payment_redirection):
        fraud.append("Penalty/disruption threat used alongside payment change — this raises manipulation risk.")
    if not fraud:
        fraud.append("No strong fraud/manipulation indicators detected in the wording.")

    # -----------------------------
    # Evidence
    # -----------------------------
    evidence = []
    if deadline_info:
        if deadline_info.get("days") is not None:
            evidence.append(
                f"Notice wording suggests: {deadline_info['kind']} {deadline_info['days']} days prior to "
                f"{to_uk_date(deadline_info['event_date'])} → deadline {to_uk_date(deadline_info['deadline'])}."
            )
        else:
            evidence.append(
                f"Wording indicates action must occur before {to_uk_date(deadline_info['event_date'])}."
            )

    for ev in evidence_lines[:8]:
        if ev not in evidence:
            evidence.append(ev)

    if has_liability_cap:
        evidence.append("Liability cap/limitation phrasing detected (e.g., “shall not exceed…”).")
    if has_unilateral_change:
        evidence.append("Unilateral change phrasing detected (e.g., “we reserve the right…” / “at our discretion”).")
    if has_passive_acceptance:
        evidence.append("Passive acceptance phrasing detected (e.g., “by continuing to use…” / “no action is required”).")

    # -----------------------------
    # Next steps
    # -----------------------------
    next_steps = []
    if deadline_info:
        next_steps.append("Set a reminder before the deadline/action date and confirm exactly what must be done before then.")
    if has_bank_change or has_payment_redirection:
        next_steps.append("Do NOT rely on the email alone — verify bank details using a trusted phone number or known contact.")
    if has_auto_renew or has_recurring_billing:
        next_steps.append("Check the cancellation method and timing now; if you do not want renewal/continuation, send notice exactly as required and keep proof.")
    if has_unilateral_change or has_passive_acceptance:
        next_steps.append("Confirm whether continued use, silence, or automatic application counts as acceptance of the new terms.")
    if has_control_risk:
        next_steps.append("Clarify approval thresholds and whether the other side can spend/instruct work without your consent.")
    if has_legal_obligation:
        next_steps.append("Treat this as a compliance action item — confirm who is responsible, what deadline applies, and what happens if it is missed.")
    if amount_items or has_termination or has_payment_terms_change:
        next_steps.append("Quantify worst-case cost: fees/VAT/admin/interest/termination charges and how quickly they could apply.")
    if has_collections:
        next_steps.append("If there is any dispute or termination issue, get a written breakdown immediately before balances escalate.")

    if not next_steps:
        next_steps.append("Request written confirmation of the exact obligations, dates, and fees before acting.")

    # -----------------------------
    # Ignore
    # -----------------------------
    ignore = []
    ignore.append("Polite filler and general marketing language — focus on dates, fees, rights, obligations, and what happens if you do nothing.")
    if has_bank_change:
        ignore.append("Do not trust in-message bank details until verified independently.")
    if has_urgency:
        ignore.append("Pressure wording designed to rush action — slow down and verify the key facts first.")

    # -----------------------------
    # Why this matters
    # -----------------------------
    why = []
    if deadline_info:
        why.append("Deadlines and notice rules can quietly lock you into renewal, charges, or legal exposure if missed.")
    if has_passive_acceptance:
        why.append("Some documents treat silence or continued use as acceptance, which can bind you without a signature.")
    if has_unilateral_change:
        why.append("If the other side can change pricing or features at its discretion, your future cost/control risk rises.")
    if has_legal_obligation:
        why.append("Compliance notices matter because ignoring them can create fines, restrictions, or enforcement action.")
    if has_bank_change or has_payment_redirection:
        why.append("Bank detail changes plus urgency are a classic fraud pattern and should always be verified outside the email.")
    if has_liability_cap:
        why.append("Liability caps can reduce your ability to recover losses if the relationship turns costly or contentious.")
    if not why:
        why.append("Key risks are usually hidden in deadlines, fees, control clauses, and limitation wording.")

    return {
        "risk_score": risk_score,
        "risk_label": risk_label,
        "signals_score": signals_score,
        "pattern_spike": spike,
        "summary": summary,
        "key_points": key_points,
        "fraud": fraud,
        "commercial": commercial_risks,
        "financial": financial_exposure,
        "impact": impact,
        "snapshot": snapshot,
        "why": why,
        "evidence": evidence,
        "next_steps": next_steps,
        "ignore": ignore,
    }


# -----------------------------
# HTML (single-file app)
# -----------------------------

def page_shell(body_html: str) -> str:
    css = """
    :root{
      --bg:#f2f3f5;
      --card:#ffffff;
      --border:#d9dde3;
      --text:#111827;
      --muted:#6b7280;
      --blue:#2563eb;
      --green:#16a34a;
      --amber:#f59e0b;
      --red:#ef4444;
      --shadow: 0 8px 18px rgba(0,0,0,.06);
      --radius:14px;
    }
    html,body{height:100%;}
    body{
      margin:0;
      font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Inter,Arial;
      background:var(--bg);
      color:var(--text);
    }
    .wrap{max-width:980px;margin:28px auto;padding:0 16px;}
    .hero{
      background:var(--card);
      border:1px solid var(--border);
      border-radius:var(--radius);
      box-shadow:var(--shadow);
      padding:20px 20px 14px 20px;
    }
    .h1{font-size:22px;font-weight:800;margin:0 0 4px 0;}
    .sub{color:var(--muted);font-size:13px;margin:0 0 14px 0;line-height:1.35;}
    textarea{
      width:100%;
      min-height:120px;
      border-radius:12px;
      border:1px solid var(--border);
      padding:12px;
      font-size:13px;
      outline:none;
      background:#fff;
      resize:vertical;
      box-sizing:border-box;
    }
    .row{
      display:flex;
      gap:10px;
      align-items:center;
      flex-wrap:wrap;
      margin:10px 0 6px;
    }
    .btn{
      background:var(--blue);
      color:#fff;
      border:none;
      padding:10px 14px;
      border-radius:12px;
      font-weight:700;
      cursor:pointer;
    }
    .tiny{font-size:12px;color:var(--muted);margin:2px 0;}
    .disclaimer{font-size:12px;color:var(--muted);margin-top:10px;}
    .footerline{font-size:11.5px;color:#374151;margin-top:6px;text-align:center;}
    .danger{background:#fff5f5;border:1px solid #fecaca;color:#991b1b;padding:10px 12px;border-radius:12px;margin-top:10px;}
    .reportTitle{
      margin:18px 0 6px;
      font-weight:800;
      font-size:16px;
      color:#111827;
    }
    .pillbar{
      display:flex; gap:10px; flex-wrap:wrap;
      margin-top:10px;
      align-items:center;
    }
    .pill{
      background:#eef2ff;
      border:1px solid #dbeafe;
      color:#1f2937;
      padding:6px 10px;
      border-radius:999px;
      font-size:12px;
      font-weight:700;
    }
    .grid{
      display:grid;
      grid-template-columns: repeat(3, 1fr);
      gap:12px;
      margin-top:14px;
    }
    .card{
      background:var(--card);
      border:1px solid var(--border);
      border-radius:var(--radius);
      box-shadow:var(--shadow);
      padding:12px 12px;
      min-height:92px;
    }
    .card h3{
      margin:0 0 6px 0;
      font-size:13px;
      font-weight:800;
      display:flex;
      align-items:center;
      gap:8px;
    }
    .dot{
      width:10px;height:10px;border-radius:999px;display:inline-block;
    }
    .list{margin:0;padding-left:16px;font-size:12px;color:#111827;line-height:1.35;}
    .muted{color:var(--muted);}
    .twoCol{
      display:grid;
      grid-template-columns: 2fr 1fr;
      gap:12px;
      margin-top:12px;
    }
    .prebox{
      white-space:pre-wrap;
      font-size:12px;
      line-height:1.35;
      color:#111827;
    }
    .label{font-size:12px;color:#111827;font-weight:800;margin:0 0 6px 0;}
    .boxedText{
      border:1px dashed #cbd5e1;
      background:#f8fafc;
      border-radius:12px;
      padding:10px 10px;
      font-size:12px;
      line-height:1.35;
      white-space:pre-wrap;
    }
    .hr{height:1px;background:var(--border);margin:10px 0;}
    @media(max-width:860px){
      .grid{grid-template-columns:1fr;}
      .twoCol{grid-template-columns:1fr;}
    }
    """
    return f"""<!doctype html>
    <html>
      <head>
        <meta charset="utf-8">
        <meta name="viewport" content="width=device-width,initial-scale=1">
        <title>Inbox-Clarity</title>
        <style>{css}</style>
      </head>
      <body>
        <div class="wrap">{body_html}</div>
      </body>
    </html>"""

def box(icon_color: str, title: str, items: List[str], is_ul: bool = True) -> str:
    dot = f'<span class="dot" style="background:{icon_color}"></span>'
    if is_ul:
        lis = "".join([f"<li>{escape_html(x)}</li>" for x in items])
        content = f'<ul class="list">{lis}</ul>'
    else:
        content = f'<div class="prebox">{escape_html("\n".join(items))}</div>'
    return f"""
    <div class="card">
      <h3>{dot}{escape_html(title)}</h3>
      {content}
    </div>
    """

def render_report(report: Dict[str, Any], used_text: str) -> str:
    risk = report["risk_label"]
    risk_score = report["risk_score"]
    signals = report["signals_score"]
    spike = report["pattern_spike"]

    if risk == "High":
        risk_color = "#fee2e2"
        risk_border = "#fecaca"
    elif risk == "Medium":
        risk_color = "#fff7ed"
        risk_border = "#fed7aa"
    else:
        risk_color = "#ecfdf5"
        risk_border = "#bbf7d0"

    summary_lines = report["summary"].split("\n")

    grid_top = f"""
    <div class="pillbar">
      <div class="pill">Risk Rating: {escape_html(risk)} (Score: {risk_score}/100)</div>
      <div class="pill">Signals: {signals}</div>
      <div class="pill">Pattern spike: {spike}</div>
    </div>

    <div class="grid">
      {box("#22c55e","Summary",summary_lines,is_ul=False)}
      {box("#9ca3af","Key points",report["key_points"])}
      {box("#ef4444","Fraud / Manipulation Signals",report["fraud"])}
      {box("#f59e0b","Commercial / Contract Risks",report["commercial"])}
      {box("#a16207","Financial Exposure",report["financial"])}
      {box("#fbbf24","Financial & Operational Impact If Overlooked",report["impact"])}
    </div>
    """

    snapshot_lines = report.get("snapshot", [])
    why_lines = report.get("why", [])

    snapshot_html = f"""
      <div class="card">
        <h3><span class="dot" style="background:#64748b"></span>Contract Snapshot ({len([x for x in snapshot_lines if x.strip()])})</h3>
        <div class="boxedText">{escape_html("\n".join(snapshot_lines))}</div>
      </div>
    """
    why_html = f"""
      <div class="card">
        <h3><span class="dot" style="background:#ec4899"></span>Why this matters</h3>
        <ul class="list">{"".join([f"<li>{escape_html(x)}</li>" for x in why_lines])}</ul>
      </div>
    """

    bottom_three = f"""
    <div class="grid" style="margin-top:12px;">
      {box("#94a3b8","Evidence (why this was flagged)",report["evidence"])}
      {box("#16a34a","Recommended next steps",report["next_steps"])}
      {box("#f97316","What you can ignore",report["ignore"])}
    </div>
    """

    original_html = f"""
    <div class="card" style="margin-top:12px;">
      <div class="label">Original text used</div>
      <div class="boxedText">{escape_html(used_text[:12000])}{("… (trimmed)" if len(used_text) > 12000 else "")}</div>
    </div>
    """

    return f"""
    <div class="hero" style="border-color:{risk_border}; background:{risk_color}">
      <div class="reportTitle">Inbox-Clarity Report</div>
      {grid_top}
      <div class="twoCol">
        {snapshot_html}
        {why_html}
      </div>
      {bottom_three}
      {original_html}
    </div>
    """

def landing_boxes_placeholder() -> str:
    return """
    <div class="grid" style="margin-top:14px;">
      <div class="card">
        <h3><span class="dot" style="background:#22c55e"></span>Summary</h3>
        <div class="muted" style="font-size:12px;">Executive-level one-liner of what this is and the risk rating.</div>
      </div>
      <div class="card">
        <h3><span class="dot" style="background:#9ca3af"></span>Key points</h3>
        <div class="muted" style="font-size:12px;">Deadlines, amounts, cancellation windows, bank details found.</div>
      </div>
      <div class="card">
        <h3><span class="dot" style="background:#ef4444"></span>Fraud / Manipulation Signals</h3>
        <div class="muted" style="font-size:12px;">Bank detail changes, urgency pressure, suspension threats.</div>
      </div>
      <div class="card">
        <h3><span class="dot" style="background:#f59e0b"></span>Commercial / Contract Risks</h3>
        <div class="muted" style="font-size:12px;">Auto-renew, pricing change rights, unilateral amendments, liability caps.</div>
      </div>
      <div class="card">
        <h3><span class="dot" style="background:#a16207"></span>Financial Exposure</h3>
        <div class="muted" style="font-size:12px;">Net terms, late fees/interest, termination fees, remaining contract value.</div>
      </div>
      <div class="card">
        <h3><span class="dot" style="background:#fbbf24"></span>Financial & Operational Impact If Overlooked</h3>
        <div class="muted" style="font-size:12px;">Business impact, cost escalation and operational disruption outcomes.</div>
      </div>
    </div>
    """


# -----------------------------
# Routes
# -----------------------------

@app.route("/", methods=["GET", "POST"])
def index():
    pdf_error = None
    report_html = ""

    used_text = ""

    if request.method == "POST":
        text = (request.form.get("text") or "").strip()
        used_text = text

        if "pdf" in request.files and request.files["pdf"] and request.files["pdf"].filename:
            pdf_text, err = extract_pdf_text(request.files["pdf"])
            if err:
                pdf_error = err
            else:
                if not used_text:
                    used_text = pdf_text
                else:
                    used_text = used_text + "\n\n" + pdf_text

        if used_text:
            report = detect_signals(used_text)
            report_html = render_report(report, used_text)

    content = f"""
    <div class="hero">
      <div class="h1">Get instant clarity on lengthy emails, invoices, contracts, and PDFs.</div>
      <div class="sub">Calm, professional risk signals for small business owners, freelancers, consultants, and landlords — focused on fraud patterns, hidden clauses, and contract cost exposure.</div>

      <form method="POST" enctype="multipart/form-data">
        <textarea name="text" placeholder="Paste your email, invoice text, or contract excerpt here...">{escape_html(request.form.get("text","") if request.method=="POST" else "")}</textarea>

        <div class="row">
          <div style="font-size:12px;color:#111827;font-weight:700;">PDF upload:</div>
          <input type="file" name="pdf" accept="application/pdf">
          <button class="btn" type="submit">Make this clear</button>
        </div>

        <div class="tiny">Private • Secure • Nothing stored (local demo)</div>
        <div class="disclaimer"><b>Disclaimer:</b> Informational only — not legal/financial advice. Always verify independently before acting.</div>
        <div class="footerline">1 free document check • Unlimited use is £34.99 / 12 months • No auto-renew (example copy)</div>
      </form>

      {f'<div class="danger">{escape_html(pdf_error)}</div>' if pdf_error else ''}

      {landing_boxes_placeholder()}
    </div>

    {report_html}
    """
    return page_shell(content)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)