"""Query normalisation for SOP search (ARCHITECTURE.md §6.2 step 1): synonym/acronym expansion and soft filters
(vendor type, change type, state, amount) that the knowledge graph uses. Expansion only adds terms to the BM25 query;
the dense query keeps the user's wording."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

SYNONYMS: list[tuple[str, str]] = [
    (r"\bgst(in)?\b", "GSTIN GST registration certificate"),
    (r"\budyam\b", "Udyam MSME registration"),
    (r"\bmsme\b", "Udyam"),
    (r"\b(cancell?ed )?cheque\b", "cancelled cheque bank proof"),
    (r"\bbank (proof|letter|details?|account)\b", "bank details cancelled cheque bank letter"),
    (r"\bpenny[- ]?drop\b", "penny drop bank account validation"),
    # "how is a bank account verified?" is answered by the penny-drop and call-back sections (SOP-MDM-004 §5)
    (r"\bbank\b.*\b(verif\w*|validat\w*|check(ed)?|confirm\w*)\b|\b(verif\w*|validat\w*)\b.*\bbank\b", "penny drop validation call-back verification"),
    (r"\bifsc\b", "IFSC bank branch code"),
    (r"\bpan\b", "PAN permanent account number"),
    (r"\baadha?ar\b", "Aadhaar masking KYC"),
    (r"\bkyc\b", "KYC identity proof"),
    (r"\b(doa|delegation of authority)\b", "delegation of authority approval matrix"),
    (r"\b(approver|approve|approval|sign[- ]?off)s?\b", "approval matrix approver"),
    (r"\bon leave|absent|out of office|ooo\b", "delegation leave delegate permitted delegate maximum period"),
    (r"\b(sent back|send[- ]back|returned)\b", "send-back rework"),
    (r"\b(reject(ed|ion)?)\b", "rejection reason code"),
    (r"\b(remind(er)?|nudge|follow[- ]?up)\b", "reminder"),
    (r"\bescalat\w*\b", "escalation"),
    (r"\b(block|deactivat\w*)\b", "block deactivation"),
    (r"\b(unblock|reactivat\w*)\b", "unblock reactivation"),
    (r"\bone[- ]time\b", "one-time vendor"),
    (r"\b(foreign|overseas|import)\b", "import foreign vendor"),
    (r"\b(proprietor|individual)\b", "individual proprietor"),
    (r"\b(psu|government|govt)\b", "government PSU"),
    (r"\b(docs?|documents?|paperwork|attachments?|proofs?)\b", "documents required"),
    (r"\b(new vendor|onboard\w*|create|creation|register)\b", "vendor creation onboarding"),
    (r"\b(address|relocat\w*|moved?)\b", "address change"),
    (r"\b(name change|rename|legal name)\b", "legal name change"),
    (r"\bpayment terms?\b", "payment terms"),
    (r"\b(extend|extension|company code|purchasing org)\b", "company code purchasing org extension"),
    (r"\bcr\b", "batch request"),
    (r"\bbatch(es)?\b", "batch request"),
    (r"\b(hod|head of (the )?department|reporting manager|line manager)\b", "HOD approver"),
    (r"\b(validat\w*|data steward|steward)\b", "MDM Validator"),
    (r"\b(upload\w*|sap)\b", "MDM Uploader SAP"),
    (r"\b(mandatory|required) fields?\b|\bfield dictionary\b|\battributes?\b", "field dictionary mandatory account group"),
]

STATES = {
    "andhra pradesh": "AP", "arunachal pradesh": "AR", "assam": "AS", "bihar": "BR", "chhattisgarh": "CG", "goa": "GA",
    "gujarat": "GJ", "haryana": "HR", "himachal pradesh": "HP", "jharkhand": "JH", "karnataka": "KA", "kerala": "KL",
    "madhya pradesh": "MP", "maharashtra": "MH", "manipur": "MN", "meghalaya": "ML", "mizoram": "MZ", "nagaland": "NL",
    "odisha": "OD", "punjab": "PB", "rajasthan": "RJ", "sikkim": "SK", "tamil nadu": "TN", "telangana": "TS",
    "tripura": "TR", "uttar pradesh": "UP", "uttarakhand": "UK", "west bengal": "WB", "delhi": "DL",
    "jammu and kashmir": "JK", "ladakh": "LA", "chandigarh": "CH", "puducherry": "PY", "lakshadweep": "LD",
    "andaman and nicobar": "AN", "dadra and nagar haveli and daman and diu": "DH",
}
VENDOR_TYPE_WORDS = [
    (r"\bmsme|udyam|micro|small enterprise\b", "MSME"),
    (r"\b(import|foreign|overseas)\b", "IMPORT"),
    (r"\bone[- ]time\b", "ONE_TIME"),
    (r"\b(government|govt|psu)\b", "GOVT"),
    (r"\b(individual|proprietor|proprietorship)\b", "INDIV"),
    (r"\bservice", "DOM_SERV"),
    (r"\b(goods|supplier|material)\b", "DOM_GOODS"),
]
CHANGE_TYPE_WORDS = [
    (r"\bbank\b", "BANK_CHANGE"),
    (r"\b(another|different|other) state|state change|inter[- ]?state\b", "ADDR_STATE_CHANGE"),
    (r"\baddress\b", "ADDR_SAME_STATE"),
    (r"\bgst(in)?\b.*\b(change|update|add)", "GST_CHANGE"),
    (r"\b(legal )?name change|rename\b", "NAME_CHANGE"),
    (r"\b(msme|udyam)\b.*\b(update|change|status)\b", "MSME_UPDATE"),
    (r"\bcontact|phone|email\b", "CONTACT_CHANGE"),
    (r"\bpayment terms?\b", "PAYMENT_TERMS"),
    (r"\b(extend|extension|company code|purchasing org)\b", "EXTEND"),
    (r"\bunblock|reactivat", "UNBLOCK"),
    (r"\bblock|deactivat", "BLOCK"),
    (r"\b(new|creat(e|es|ed|ing|ion)|onboard\w*|register|registering|set(ting)?\s+up)\b", "CREATE"),
]
# Masters other than vendor. The knowledge-graph rules (approval matrix, document and field requirements, state
# table) come from the vendor SOPs only, so a question about one of these, with no vendor / supplier in it, must not
# get vendor rule cards or vendor search terms (SOPs for these masters can be added through the SOP library).
OTHER_MASTER_WORDS = [
    (r"\bcustomers?\b", "customer"),
    (r"\bmaterial\s+(master|codes?|numbers?|descriptions?|creation|groups?|types?)\b|\b(new|create|creating|extend\w*)\s+"
     r"(an?\s+)?(raw\s+|packing\s+)?materials?\b|\bmaterials? master\b", "material"),
    (r"\b(gl|g/l|general ledger)( accounts?| master)?\b", "GL account"),
    (r"\b(cost|profit) cent(er|re)s?\b", "cost / profit centre"),
    (r"\bemployees? master\b|\bemployee (code|record)s?\b", "employee"),
    (r"\b(fixed )?assets? master\b|\basset (code|creation)s?\b", "asset"),
    (r"\bbuyer master\b", "buyer"),
    (r"\bpackaging master\b", "packaging"),
    (r"\bgst master\b", "GST master"),
]
VENDOR_WORDS = re.compile(r"\b(vendors?|suppliers?|msme|udyam|payees?)\b", re.I)
AMOUNT_RE = re.compile(r"(?:₹|rs\.?|inr)?\s*(\d+(?:\.\d+)?)\s*(lakh|lac|l\b|crore|cr\b)", re.I)


@dataclass
class QueryInfo:
    text: str
    expanded: str                   # synonym terms only (weighted lower than the user's words)
    vendor_types: list[str] = field(default_factory=list)
    change_types: list[str] = field(default_factory=list)
    states: list[str] = field(default_factory=list)
    amount_inr: int | None = None
    doc_ids: list[str] = field(default_factory=list)
    other_master: str | None = None   # the question is about this non-vendor master (no vendor rules apply)


def analyse(q: str) -> QueryInfo:
    low = q.lower()
    extra = [rep for pat, rep in SYNONYMS if re.search(pat, low)]
    states = [code for name, code in STATES.items() if re.search(rf"\b{name}\b", low)]
    states += [m for m in re.findall(r"\b([A-Z]{2})\b", q) if m in STATES.values() and m not in states]
    vts = [code for pat, code in VENDOR_TYPE_WORDS if re.search(pat, low)]
    cts = []
    for pat, code in CHANGE_TYPE_WORDS:
        if re.search(pat, low) and code not in cts:
            if code == "ADDR_SAME_STATE" and "ADDR_STATE_CHANGE" in cts:
                continue
            if code == "BLOCK" and "UNBLOCK" in cts:
                continue
            cts.append(code)
    amount = None
    if m := AMOUNT_RE.search(q):
        n = float(m.group(1))
        amount = int(n * (10_000_000 if m.group(2).lower().startswith("cr") else 100_000))
        # spend bands are [min, max): "below/under ₹50 lakh" means just under the amount, not the amount itself
        if re.search(r"\b(below|under|less than|lower than)\s*$|<\s*$", q[:m.start()].rstrip(), re.I):
            amount -= 1
    doc_ids = sorted(set(re.findall(r"\b((?:SOP|WI)-MDM-\d{3})\b", q.upper())))
    other = other_master(q)
    if other:
        # vendor change / vendor types / the vendor state table do not apply; nor do vendor-only search terms
        vts, cts, states = [], [], []
        extra = [e for e in extra if "vendor" not in e]
    if states:
        extra.append("state " + " ".join(states))
    return QueryInfo(q, " ".join(extra), vts, cts, states, amount, doc_ids, other)


def other_master(q: str) -> str | None:
    """The non-vendor master a question is about ("customer", "material", ...), or None when it names none or also
    names vendors / suppliers (then the vendor rules may well apply)."""
    if VENDOR_WORDS.search(q):
        return None
    low = q.lower()
    return next((name for pat, name in OTHER_MASTER_WORDS if re.search(pat, low)), None)
