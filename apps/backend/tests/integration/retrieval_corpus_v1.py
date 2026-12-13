"""Stage 06 synthetic judgments, authored from the fixture policies before ranking."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Query:
    category: str
    text: str
    grades: dict[str, int]
    caller: str = "employee"


# Each policy is one labeled chunk. Confusable policies deliberately share terms.
POLICIES = {
    "travel": (
        "Travel reimbursement",
        "TR-418 covers employee business trips. Submit airfare and hotel receipts within thirty calendar days after returning. Finance rejects late reimbursement unless an exception was approved in writing.",
    ),
    "meals": (
        "Meal allowances",
        "TR-419 sets an overnight travel meal allowance of 65 USD per day. Do not claim meals that a conference or hotel already provides. Submit business trip expenses through the travel portal.",
    ),
    "incident": (
        "Customer incident escalation",
        "SEV-2 customer incidents require a named incident commander within fifteen minutes. Page the reliability on-call. The commander opens a timeline and coordinates status updates until recovery.",
    ),
    "maintenance": (
        "Scheduled maintenance",
        "Scheduled production maintenance needs a change record at least two business days before the window. Planned maintenance is communicated to customers via the status page. Do not page on-call for routine changes.",
    ),
    "retention": (
        "Deletion and retention",
        "DP-204 deletes customer working copies ninety days after contract termination. Legal holds override normal deletion. Record the completed purge in the privacy register.",
    ),
    "backup": (
        "Backup recovery",
        "BC-230 keeps encrypted backup snapshots for thirty-five days. Exercise database restore every quarter and document the recovery time. Restore into an isolated environment before promoting recovered data.",
    ),
    "vendor": (
        "Vendor onboarding",
        "VP-701 requires a signed data processing agreement before suppliers receive personal information. Procurement must record the privacy assessment and confirm what data the integration handles.",
    ),
    "access": (
        "Temporary privileged access",
        "IAM-517 limits temporary production administrator access to four hours. The system owner approves the elevation. The access service revokes the grant automatically and records its expiry.",
    ),
    "equipment": (
        "Forklift start-of-shift checks",
        "WH-610 requires operators to inspect brakes, tires, forks, and horn before operating a forklift. Report any defect to the warehouse lead and take the forklift out of service.",
    ),
    "remote": (
        "Remote work equipment",
        "HR-902 allows one remote work equipment claim up to 300 USD per calendar year. A manager must approve it before purchase. Keep the original equipment receipt.",
    ),
    "leave": (
        "Family care leave",
        "HR-918 grants five paid family care days each calendar year. Ask your line manager and record the absence in People Operations. Unused days do not carry forward.",
    ),
    "billing": (
        "Invoice disputes",
        "AR-104 gives customers fourteen days to dispute an invoice. Send the invoice number and contested line items to Accounts Receivable. Do not create a credit until the dispute is reviewed.",
    ),
    "private": (
        "Personal compensation review",
        "PAY-778 is the employee's private compensation review. The promotion discussion is scheduled for the second week of February and the draft stays with its owner.",
    ),
    "foreign": (
        "Foreign tenant promotion record",
        "PAY-779 records a compensation review for a different tenant. The promotion discussion is in November.",
    ),
}

# The three prompts for each policy independently target intent, identifier and
# wording. One thematic result may supply supporting context on mixed intents.
PROMPTS = {
    "travel": (
        "How long after coming home can I get repaid for a work flight?",
        "TR-418",
        '"hotel receipts"',
    ),
    "meals": (
        "How much can I spend on food per night while away for work?",
        "TR-419",
        '"meal allowance"',
    ),
    "incident": (
        "Who takes charge of an outage and how quickly do we name them?",
        "SEV-2",
        '"incident commander"',
    ),
    "maintenance": (
        "How early must a planned upgrade be filed?",
        "change record",
        '"scheduled production maintenance"',
    ),
    "retention": (
        "When do we wipe a former client's working data and what can stop the wipe?",
        "DP-204",
        '"legal holds"',
    ),
    "backup": (
        "How frequently do we rehearse restoring a database?",
        "BC-230",
        '"encrypted backup snapshots"',
    ),
    "vendor": (
        "What contract must a third party sign before seeing customer records?",
        "VP-701",
        '"data processing agreement"',
    ),
    "access": (
        "When does emergency elevated production access expire?",
        "IAM-517",
        '"temporary production administrator"',
    ),
    "equipment": (
        "What safety checks should a lift truck driver make before use?",
        "WH-610",
        '"forklift"',
    ),
    "remote": (
        "Will my employer pay for my home office equipment and how much?",
        "HR-902",
        '"before purchase"',
    ),
    "leave": (
        "Can I take paid time off to look after family?",
        "HR-918",
        '"family care days"',
    ),
    "billing": (
        "What should a client send to challenge charges on their bill?",
        "AR-104",
        '"contested line items"',
    ),
}

QUERIES = tuple(
    Query(category, prompt, {policy: 2})
    for policy, prompts in PROMPTS.items()
    for category, prompt in zip(
        ("paraphrase", "identifier", "phrase"), prompts, strict=True
    )
) + (
    Query(
        "multi-topic", "expense deadline and meal allowance", {"travel": 2, "meals": 2}
    ),
    Query(
        "multi-topic",
        "customer updates for planned changes and unexpected outages",
        {"incident": 2, "maintenance": 2},
    ),
    Query(
        "multi-topic",
        "deletion under legal hold and backup retention",
        {"retention": 2, "backup": 2},
    ),
    Query(
        "multi-topic",
        "manager approval for equipment and paid family care",
        {"remote": 2, "leave": 2},
    ),
    Query(
        "multi-topic",
        "vendor privacy assessment and expiring privileged access",
        {"vendor": 2, "access": 2},
    ),
    Query(
        "distractor",
        "what happens if a hotel provides my breakfast on a work trip",
        {"meals": 2, "travel": 1},
    ),
    Query(
        "distractor",
        "production maintenance with no routine alert to on-call",
        {"maintenance": 2, "incident": 1},
    ),
    Query(
        "distractor",
        "forklift equipment failure before anyone drives it",
        {"equipment": 2},
    ),
    Query(
        "distractor",
        "ask for a corrected bill rather than travel reimbursement",
        {"billing": 2},
    ),
    Query("no-answer", "oceanic coral spawning taxonomy", {}),
    Query("no-answer", "password rotation interval for service accounts", {}),
    Query("no-answer", "maximum parental leave in Hungary", {}),
    Query("boundary", "PAY-778 compensation review", {"private": 2}),
    Query("boundary", "PAY-778 compensation review", {}, "peer"),
    Query("boundary", "PAY-778 compensation review", {}, "admin"),
    Query("boundary", "PAY-779 foreign tenant promotion record", {}),
)

BENCHMARK_SUFFIX = (
    "This controlled copy is distributed to team leads and their designated substitutes. "
    "Record the effective date, owner, and review status in the ordinary team register. "
    "The shift handover must identify unresolved items and the contact responsible for the next review. "
    "Keep the correspondence with the supporting record and notify the policy owner if guidance is unclear. "
    "Use the latest published edition for routine work and consult the responsible department for exceptions. "
    "Managers review documentation during the monthly operational meeting and assign any corrective work."
)
