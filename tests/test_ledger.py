import pytest
from hospitalconsent import ledger


def ids(c, ref, code):
    return (c.execute("SELECT id FROM principal WHERE ref=?", (ref,)).fetchone()["id"],
            c.execute("SELECT id FROM purpose WHERE code=?", (code,)).fetchone()["id"])


def test_grant_then_withdraw_changes_check(world):
    a, mkt = ids(world, "A1", "mkt")
    assert ledger.check(world, "A1", "mkt")["reason"] == "no_consent"
    ledger.record(world, a, mkt, "granted", "front_desk", "desk1")
    assert ledger.check(world, "A1", "mkt")["allowed"] is True
    ledger.record(world, a, mkt, "withdrawn", "web", "patient")
    r = ledger.check(world, "A1", "mkt")
    assert r["allowed"] is False and r["reason"] == "withdrawn"


def test_repeat_is_noop_and_withdraw_needs_prior_consent(world):
    a, mkt = ids(world, "A1", "mkt")
    with pytest.raises(ledger.LedgerError):
        ledger.record(world, a, mkt, "withdrawn", "web", "x")
    _, created = ledger.record(world, a, mkt, "granted", "web", "x")
    _, again = ledger.record(world, a, mkt, "granted", "web", "x")
    assert created and not again
    assert world.execute("SELECT COUNT(*) FROM consent_event").fetchone()[0] == 1


def test_events_are_append_only(world):
    a, mkt = ids(world, "A1", "mkt")
    ledger.record(world, a, mkt, "granted", "web", "x")
    for sql in ("UPDATE consent_event SET action='withdrawn'", "DELETE FROM consent_event",
                "UPDATE notice_version SET text='changed'"):
        with pytest.raises(Exception, match="append-only|immutable"):
            world.execute(sql)


def test_hash_chain_detects_tampering(world):
    a, mkt = ids(world, "A1", "mkt")
    for act in ("granted", "withdrawn", "granted"):
        ledger.record(world, a, mkt, act, "web", "x")
    assert ledger.verify_chain(world)["ok"]
    world.execute("DROP TRIGGER consent_event_no_update")  # an attacker with raw DB access
    world.execute("UPDATE consent_event SET actor='someone else' WHERE seq=2")
    v = ledger.verify_chain(world)
    assert not v["ok"] and v["broken_at"] == 2


def test_consent_needs_a_published_notice(world):
    world.execute("INSERT INTO purpose(code,name,basis) VALUES ('nonotice','x','consent')")
    a, p = ids(world, "A1", "nonotice")
    with pytest.raises(ledger.LedgerError, match="notice"):
        ledger.record(world, a, p, "granted", "web", "x")


def test_event_links_the_notice_version_shown(world):
    a, mkt = ids(world, "A1", "mkt")
    ev, _ = ledger.record(world, a, mkt, "granted", "web", "x")
    ledger.publish_notice(world, mkt, "en", "A newer notice")
    assert world.execute("SELECT text FROM notice_version WHERE id=?", (ev["notice_id"],)).fetchone()["text"] == "Notice for mkt"


def test_non_consent_purpose_cannot_be_recorded_but_checks_allowed(world):
    a, treat = ids(world, "A1", "treat")
    with pytest.raises(ledger.LedgerError, match="not consent"):
        ledger.record(world, a, treat, "granted", "web", "x")
    r = ledger.check(world, "A1", "treat")
    assert r["allowed"] and r["basis"] == "legitimate_use_other"


def test_child_needs_guardian_and_never_marketing(world):
    k, mkt = ids(world, "K1", "mkt")
    _, remind = ids(world, "K1", "remind")
    with pytest.raises(ledger.LedgerError, match="[Mm]arketing"):
        ledger.record(world, k, mkt, "granted", "web", "x")
    with pytest.raises(ledger.LedgerError, match="guardian"):
        ledger.record(world, k, remind, "granted", "web", "x")
    world.execute("INSERT INTO representative(principal_id,name,relation,proof) VALUES (?,?,?,?)", (k, "Mum", "mother", "ID sighted"))
    ledger.record(world, k, remind, "granted", "front_desk", "x", 1)
    assert ledger.check(world, "K1", "remind")["allowed"]
    assert ledger.check(world, "K1", "mkt")["reason"] == "child_marketing_prohibited"


def test_guardian_must_belong_to_that_child(world):
    k, remind = ids(world, "K1", "remind")
    a, _ = ids(world, "A1", "remind")
    world.execute("INSERT INTO representative(principal_id,name,relation,proof) VALUES (?,?,?,?)", (a, "Other", "x", "y"))
    with pytest.raises(ledger.LedgerError, match="guardian"):
        ledger.record(world, k, remind, "granted", "web", "x", 1)


def test_emergency_never_blocked_for_care_purposes_only(world):
    assert ledger.check(world, "A1", "scan")["allowed"] is False
    r = ledger.check(world, "A1", "scan", emergency=True)
    assert r["allowed"] and r["reason"] == "emergency_override"
    assert ledger.check(world, "A1", "mkt", emergency=True)["allowed"] is False


def test_unknown_inputs_fail_closed(world):
    assert ledger.check(world, "NOPE", "mkt")["allowed"] is False
    assert ledger.check(world, "A1", "nope")["allowed"] is False


def test_reconsent_due_at_18(world):
    world.execute("INSERT INTO principal(ref,name,dob) VALUES ('T1','Teen turned adult','2000-01-01')")
    t, remind = ids(world, "T1", "remind")
    world.execute("INSERT INTO representative(principal_id,name,relation,proof) VALUES (?,?,?,?)", (t, "Dad", "father", "ID"))
    # consent given by a guardian while a minor is simulated by inserting via the ledger with a past-dob swap
    world.execute("UPDATE principal SET dob='2015-01-01' WHERE id=?", (t,))
    ledger.record(world, t, remind, "granted", "front_desk", "x", 1)
    world.execute("UPDATE principal SET dob='2000-01-01' WHERE id=?", (t,))
    assert [r["ref"] for r in ledger.reconsent_due(world)] == ["T1"]
