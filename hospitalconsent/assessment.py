"""Gap questionnaire. Each question: area, text, weight (1-3), and what to do if the answer is not 'yes'.
Law references follow the build plan; have a privacy lawyer confirm before relying on them."""

QUESTIONS = [
 # id, area, question, weight, remediation
 ("n1", "Notice", "Do patients get a notice, before or at registration, saying what data is used and for which purposes?", 3,
  "Publish a plain-language notice per purpose and show it at every capture point."),
 ("n2", "Notice", "Is the notice available in the languages your patients actually read?", 2,
  "Translate notices into local languages; keep each version and its language on record."),
 ("n3", "Notice", "Have patients who consented before 13 May 2027 been given a fresh notice?", 2,
  "Run a notice campaign for past patients (SMS/WhatsApp link and front-desk prompt)."),
 ("c1", "Consent and lawful basis", "For each use of patient data, have you recorded whether it rests on consent or a legitimate use?", 3,
  "Build a register of purposes with a lawful basis for each. Get counsel to sign off the default for routine treatment."),
 ("c2", "Consent and lawful basis", "Can you show who consented to what, when, on which notice version, and through which channel?", 3,
  "Replace signed paper and tick-boxes with a consent record per purpose, linked to the notice version shown."),
 ("c3", "Consent and lawful basis", "Is marketing, research and analytics consent separate from consent to treatment?", 3,
  "Split purposes; treatment must never depend on agreeing to marketing."),
 ("c4", "Consent and lawful basis", "Is emergency care always possible without a consent screen blocking it?", 3,
  "Add an emergency path that records the reason and proceeds."),
 ("w1", "Withdrawal", "Can a patient withdraw consent as easily as they gave it?", 3,
  "Offer withdrawal on the same channels as capture: front desk, link and web."),
 ("w2", "Withdrawal", "When consent is withdrawn, do your HIS, CRM, billing and marketing systems stop automatically?", 3,
  "Connect each system to a consent check or webhook and track acknowledgements."),
 ("w3", "Withdrawal", "Do your vendors and processors stop processing on withdrawal, and can you prove it?", 3,
  "Add withdrawal clauses to vendor agreements and collect acknowledgements."),
 ("r1", "Rights and grievance", "Is there a published way to ask for access, correction, erasure or to complain?", 3,
  "Publish a request channel and a named contact; log every request."),
 ("r2", "Rights and grievance", "Do you track a response deadline for each request and escalate before it passes?", 2,
  "Set deadlines per request type (grievances: 90 days at most) with escalation."),
 ("r3", "Rights and grievance", "When you cannot erase something because the law requires you to keep it, do you record the reason?", 2,
  "Attach retention rules to each purpose and record the reason when erasure is refused or partial."),
 ("b1", "Breach", "Do you have a written breach procedure with named owners?", 3,
  "Write the procedure; test it with a drill."),
 ("b2", "Breach", "Can you notify CERT-In within 6 hours and the Board and affected patients without delay, with a detailed report in 72 hours?", 3,
  "Track separate clocks per incident and keep an affected-patient lookup ready."),
 ("k1", "Children", "Do you check the age of patients and obtain verifiable consent from a parent or guardian for under-18s?", 3,
  "Record date of birth, guardian and the proof checked; block marketing and tracking for children."),
 ("k2", "Children", "Do you re-check consent when a child turns 18?", 1,
  "List patients reaching 18 whose consent came from a guardian and ask them again."),
 ("m1", "Data map and retention", "Do you have a record of which systems hold patient data and where it flows?", 2,
  "Build a register of systems, purposes, vendors and retention periods."),
 ("m2", "Data map and retention", "Does every category of data have a retention period?", 2,
  "Set and enforce retention per purpose; delete or anonymise at expiry."),
 ("v1", "Vendors", "Is there a data processing agreement with every vendor that sees patient data?", 3,
  "Inventory vendors and sign agreements; track renewal dates."),
 ("g1", "Governance and security", "Are logs and records of processing kept for at least one year, and protected from edits?", 2,
  "Keep an append-only audit trail for at least one year."),
 ("g2", "Governance and security", "Do you have reasonable security safeguards (access control, encryption, backups) for patient data?", 3,
  "Run a security review: role-based access, encryption in transit and at rest, tested backups."),
 ("g3", "Governance and security", "Is someone named as responsible for DPDP compliance, with staff trained at the front desk?", 2,
  "Name an owner and train registration and billing staff."),
]

CHOICES = {"yes": 1.0, "partial": 0.5, "no": 0.0}


def score(answers: dict[str, str]) -> dict:
    total_w = sum(q[3] for q in QUESTIONS)
    got = 0.0
    areas: dict[str, list[float]] = {}
    gaps = []
    for qid, area, text, w, fix in QUESTIONS:
        a = answers.get(qid, "no")
        v = CHOICES.get(a, 0.0)
        got += v * w
        s = areas.setdefault(area, [0.0, 0.0])
        s[0] += v * w
        s[1] += w
        if v < 1.0:
            gaps.append({"id": qid, "area": area, "question": text, "answer": a, "weight": w, "fix": fix,
                         "severity": round((1 - v) * w, 2)})
    gaps.sort(key=lambda g: (-g["severity"], g["id"]))
    return {"score": round(100 * got / total_w, 1),
            "areas": [{"area": k, "score": round(100 * v[0] / v[1])} for k, v in areas.items()],
            "gaps": gaps}
