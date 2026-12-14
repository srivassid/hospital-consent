"""Synthetic demo data only. Run:  python -m hospitalconsent.seed   (add --crm-secret-file to print the CRM secret)"""
import sys

from . import db, ledger

PURPOSES = [
    ("treatment", "Treatment and care", "legitimate_use_other", "identity, history, diagnosis, prescriptions", 3650,
     "Medical records kept as the law requires; erasure refused with the reason recorded", 0, 1),
    ("emergency_care", "Emergency care", "medical_emergency", "identity, vitals, history", 3650, "", 0, 1),
    ("marketing_sms", "Health-camp and offer messages by SMS", "consent", "name, phone", 365, "Delete on withdrawal", 1, 0),
    ("research_deidentified", "Research on de-identified records", "consent", "diagnosis, outcomes", 1825, "", 0, 0),
    ("follow_up_reminders", "Appointment and follow-up reminders", "consent", "name, phone, appointments", 365, "", 0, 0),
]


def main():
    c = db.connect()
    if c.execute("SELECT COUNT(*) FROM purpose").fetchone()[0]:
        print("Already seeded.")
        return
    for code, name, basis, cats, days, rule, mk, care in PURPOSES:
        c.execute("INSERT INTO purpose(code,name,basis,data_categories,retention_days,retention_rule,is_marketing,care_related)"
                  " VALUES (?,?,?,?,?,?,?,?)", (code, name, basis, cats, days, rule, mk, care))
    for code, text in [
        ("marketing_sms", "We would like to send you health-camp and offer messages by SMS. This is optional and never affects your treatment. You can stop at any time at the front desk or through any message we send."),
        ("research_deidentified", "We may use your records, with your name and contact details removed, for medical research. This is optional and never affects your treatment."),
        ("follow_up_reminders", "We will use your name and phone number to remind you of appointments and follow-ups. You can stop these at any time."),
    ]:
        pid = c.execute("SELECT id FROM purpose WHERE code=?", (code,)).fetchone()["id"]
        ledger.publish_notice(c, pid, "en", text)
    pid = c.execute("SELECT id FROM purpose WHERE code='marketing_sms'").fetchone()["id"]
    ledger.publish_notice(c, pid, "hi", "हम आपको स्वास्थ्य शिविर और ऑफ़र के संदेश SMS से भेजना चाहते हैं। यह वैकल्पिक है और आपके इलाज पर असर नहीं डालता। आप कभी भी इसे रोक सकते हैं।")
    for name, kind, transport, url in [("CRM", "vendor", "webhook", "http://127.0.0.1:9001/hook"), ("HIS", "internal", "pull", None)]:
        c.execute("INSERT INTO system(name,kind,transport,webhook_url,secret) VALUES (?,?,?,?,?)",
                  (name, kind, transport, url, ledger.new_secret()))
    crm = c.execute("SELECT id FROM system WHERE name='CRM'").fetchone()["id"]
    his = c.execute("SELECT id FROM system WHERE name='HIS'").fetchone()["id"]
    for code in ("marketing_sms", "follow_up_reminders"):
        c.execute("INSERT INTO system_purpose SELECT ?, id FROM purpose WHERE code=?", (crm, code))
    for code in ("marketing_sms", "research_deidentified", "follow_up_reminders"):
        c.execute("INSERT INTO system_purpose SELECT ?, id FROM purpose WHERE code=?", (his, code))
    c.execute("INSERT INTO vendor(name,system_id,agreement_ref,agreement_expiry) VALUES ('Example CRM Vendor Pvt Ltd',?,'DPA-DEMO-001','2027-03-31')", (crm,))
    c.execute("INSERT INTO principal(ref,name,phone,dob,language) VALUES ('DEMO-0001','Demo Adult','0000000001','1985-04-12','en')")
    c.execute("INSERT INTO principal(ref,name,phone,dob,language) VALUES ('DEMO-0002','Demo Child','0000000002','2018-09-01','en')")
    print("Seeded synthetic data. CRM secret:", c.execute("SELECT secret FROM system WHERE name='CRM'").fetchone()["secret"]
          if "--show-secret" in sys.argv else "(run with --show-secret to print it)")


if __name__ == "__main__":
    main()
