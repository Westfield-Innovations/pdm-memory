"""Fast Restore V3 in GuardedEffects: the boundary card, release budgets and
the release recheck (spec §2, §3, §4, §12)."""

from __future__ import annotations

import inspect

import pytest

from pdm_memory import guarded_effects as ge
from pdm_memory.guarded_effects import (
    BoundaryCard,
    BudgetExceeded,
    BudgetKey,
    BudgetRule,
    CardInvalid,
    CheckResult,
    ConditionVerdict,
    ConfigurationError,
    EffectRequest,
    GuardedEffects,
    Opening,
    Protection,
    ResourceLimitError,
)
from tests.ledger_target import ledger_target, local_only

pytestmark = local_only

DESTINATION = "receiver:sms"


def card_content(**overrides):
    content = {
        "revision": 3,
        "protection": "isolated",
        "identity_admission": {
            "owner": "the hand",
            "module": "keeper",
            "image_digest": "sha256:abc",
        },
        "reads": {"read_ticket": {"fields": ["ticket.number", "ticket.hours"]}},
        "changes": {},
        "releases": {
            "send_notice": {
                "destination": DESTINATION,
                "fields": ["customer.first_name", "ticket.number"],
            }
        },
        "relationships": {"customer": "ticket.customer"},
        "fault_containment": {"violations": ["read_staff"]},
        "witness_recovery": {"vault": "off-host"},
        "budgets": {
            "read_ticket": rule(),
            "send_notice": rule(short_records=2, long_records=2),
        },
    }
    content.update(overrides)
    return content


def rule(**overrides):
    base = {
        "short_seconds": 3600,
        "short_records": 50,
        "long_seconds": 86400,
        "long_records": 50,
        "max_bytes": 1_000_000,
        "max_requests": 100,
    }
    base.update(overrides)
    return base


def notice(
    action_id="n1",
    *,
    branch="b1",
    fields=("customer.first_name",),
    records=None,
    target=DESTINATION,
):
    parameters = {"fields": list(fields)}
    if records is not None:
        parameters["records"] = list(records)
    return EffectRequest(
        action_id=action_id,
        branch_id=branch,
        program_version="worker-1",
        policy_version="policy-1",
        operation="send_notice",
        target=target,
        parameters=parameters,
    )


def shop(
    path, calls, *, content=None, recheck=None, replace_config=False, target=DESTINATION
):
    g = GuardedEffects(
        path,
        owner="shop",
        program_version="worker-1",
        policy_version="policy-1",
        openings=[
            Opening(
                "send_notice",
                target,
                lambda r: calls.append(r.parameters) or {"sent": True},
                lambda r: True,
                recheck=recheck,
            )
        ],
        card=BoundaryCard.from_mapping(content or card_content()),
        replace_config=replace_config,
    )
    g.start_branch("b1")
    return g


def kinds(g, action_id):
    return [event["kind"] for event in g.history(action_id)]


# --- the card -------------------------------------------------------------


def test_card_carries_every_v3_section_and_the_host_loss_level():
    card = BoundaryCard.from_mapping(card_content(protection="host_loss"))
    assert card.protection is Protection.HOST_LOSS
    assert [p.value for p in Protection] == ["cooperative", "isolated", "host_loss"]
    assert card.releases["send_notice"].destination == DESTINATION
    assert card.releases["send_notice"].fields == (
        "customer.first_name",
        "ticket.number",
    )
    assert card.reads["read_ticket"].fields == ("ticket.number", "ticket.hours")
    assert card.relationships == {"customer": "ticket.customer"}
    assert card.witness_recovery == {"vault": "off-host"}
    assert BoundaryCard.from_mapping(card.to_mapping()) == card


@pytest.mark.parametrize(
    "broken",
    [
        {"witness_recovery": None},
        {"protection": "sandboxed"},
        {"identity_admission": {"owner": "the hand"}},
        {"releases": {"send_notice": {"fields": ["x"]}}},
        {"reads": {"send_notice": {"fields": []}}},
        {"fault_containment": {"violations": ["read_ticket"]}},
        {"budgets": {"send_notice": rule()}},
        {"budgets": {"read_ticket": rule(), "send_notice": rule(max_bytes=0)}},
    ],
)
def test_an_incomplete_or_contradictory_card_is_refused(broken):
    content = card_content(**broken)
    if broken.get("witness_recovery", 0) is None:
        del content["witness_recovery"]
    with pytest.raises(CardInvalid):
        BoundaryCard.from_mapping(content)


def test_the_controller_keeps_its_own_copy_of_the_card(tmp_path):
    content = card_content()
    calls = []
    with shop(ledger_target(tmp_path, "g.db"), calls, content=content) as g:
        content["releases"]["send_notice"]["fields"].append("customer.phone")
        assert "customer.phone" not in g.card.releases["send_notice"].fields
        g.stage(notice(fields=["customer.phone"]))
        assert g.release("n1").status == "REJECTED"
    assert calls == []


def test_a_module_cannot_change_its_card_without_the_owner_replacing_config(tmp_path):
    path = ledger_target(tmp_path, "g.db")
    shop(path, []).close()
    wider = card_content()
    wider["releases"]["send_notice"]["fields"].append("customer.phone")
    with pytest.raises(ConfigurationError):
        shop(path, [], content=wider)


def test_replacing_the_card_fences_work_staged_under_the_old_one(tmp_path):
    path = ledger_target(tmp_path, "g.db")
    calls = []
    old = shop(path, calls)
    old.stage(notice())
    narrower = card_content()
    narrower["releases"]["send_notice"]["fields"] = ["ticket.number"]
    with GuardedEffects(
        path,
        owner="shop",
        program_version="worker-1",
        policy_version="policy-1",
        openings=[
            Opening(
                "send_notice", DESTINATION, lambda r: calls.append(1), lambda r: True
            )
        ],
        card=BoundaryCard.from_mapping(narrower),
        replace_config=True,
    ) as new:
        receipt = new.release("n1")
        assert receipt.status == "REJECTED"
        assert "superseded" in receipt.reason
    with pytest.raises(ConfigurationError):
        old.release("n1")
    old.close()
    assert calls == []


def test_an_opening_the_card_does_not_list_is_refused_at_construction(tmp_path):
    with pytest.raises(CardInvalid):
        shop(ledger_target(tmp_path, "g.db"), [], target="receiver:email")
    with pytest.raises(CardInvalid):
        GuardedEffects(
            ledger_target(tmp_path, "h.db"),
            owner="shop",
            program_version="worker-1",
            policy_version="policy-1",
            openings=[Opening("read_staff", "db", lambda r: None, lambda r: True)],
            card=BoundaryCard.from_mapping(card_content()),
        )


# --- AC1: a field outside the card -------------------------------------------


def test_a_release_with_a_field_outside_the_card_is_refused_at_an_allowed_destination(
    tmp_path,
):
    calls = []
    with shop(ledger_target(tmp_path, "g.db"), calls) as g:
        g.stage(notice(fields=["customer.first_name", "customer.last_name"]))
        receipt = g.release("n1")
        assert receipt.status == "REJECTED"
        assert receipt.disposition == CheckResult.CONTRADICTED
        assert receipt.reason == "field_not_on_card"
        assert receipt.evidence == {"fields": ["customer.last_name"]}
        assert calls == []
        assert g.dispatch_count("send_notice", DESTINATION) == 0
        assert kinds(g, "n1")[-2:] == ["RELEASE_DENIED", "REJECTED"]


@pytest.mark.parametrize(
    "extra, leaves",
    [
        ({"phone": "+1-555-0100"}, ["phone"]),
        ({"body": "call me"}, ["body"]),
        ({"customer": {"phone": "+1-555-0100"}}, ["customer.phone"]),
        ({"customer.last_name": "Smith"}, ["customer.last_name"]),
        ({"notes": [{"internal": "x"}, {"internal": "y"}]}, ["notes.internal"]),
        ({"notes": []}, ["notes"]),
        ({"customer": {"first_name": {"phone": "x"}}}, ["customer.first_name.phone"]),
    ],
)
def test_content_outside_the_card_is_refused_even_when_not_declared(
    tmp_path, extra, leaves
):
    calls = []
    with shop(ledger_target(tmp_path, "g.db"), calls) as g:
        request = notice()
        request.parameters.update(extra)
        g.stage(request)
        receipt = g.release("n1")
        assert receipt.status == "REJECTED"
        assert receipt.reason == "field_not_on_card"
        assert receipt.evidence == {"fields": leaves}
        assert kinds(g, "n1")[-2:] == ["RELEASE_DENIED", "REJECTED"]
    assert calls == []


def test_content_on_the_card_must_also_be_declared(tmp_path):
    calls = []
    with shop(ledger_target(tmp_path, "g.db"), calls) as g:
        request = notice(fields=["customer.first_name"])
        request.parameters["ticket"] = {"number": 7}
        g.stage(request)
        receipt = g.release("n1")
        assert receipt.reason == "content_not_declared"
        assert receipt.evidence == {"fields": ["ticket.number"]}
    assert calls == []


def test_declared_content_on_the_card_is_delivered_in_either_notation(tmp_path):
    calls = []
    with shop(ledger_target(tmp_path, "g.db"), calls) as g:
        nested = notice("n1", fields=["customer.first_name", "ticket.number"])
        nested.parameters["customer"] = {"first_name": "Ann"}
        nested.parameters["ticket.number"] = 7
        g.stage(nested)
        assert g.release("n1").status == "RETURNED"
    assert calls[0]["customer"] == {"first_name": "Ann"}


@pytest.mark.parametrize("fields", [None, "customer.first_name", [1]])
def test_a_release_that_does_not_name_its_fields_is_refused(tmp_path, fields):
    calls = []
    with shop(ledger_target(tmp_path, "g.db"), calls) as g:
        request = notice()
        request.parameters["fields"] = fields
        g.stage(request)
        assert g.release("n1").reason == "fields_not_declared"
    assert calls == []


def test_a_release_inside_the_card_is_authorized_then_its_outcome_recorded(tmp_path):
    calls = []
    with shop(ledger_target(tmp_path, "g.db"), calls) as g:
        g.stage(notice(fields=["customer.first_name", "ticket.number"]))
        assert g.release("n1").status == "RETURNED"
        assert kinds(g, "n1") == [
            "REQUEST_CAPTURED",
            "HELD",
            "RELEASE_AUTHORIZED",
            "DISPATCHING",
            "RETURNED",
        ]
        authorized = g.history("n1")[2]["payload"]
        assert authorized["card_hash"] == g.card.fingerprint()
        assert authorized["branch_id"] == "b1"
        assert authorized["target"] == DESTINATION
        assert authorized["fields"] == ["customer.first_name", "ticket.number"]
        assert g.verify_history()
    assert len(calls) == 1


# --- AC3: the release recheck and retired generations ----------------------


def test_the_recheck_hook_runs_at_final_dispatch_and_its_denial_is_recorded(tmp_path):
    state = {"mode": "RUNNING", "generation": 7}
    seen = []

    def recheck(request):
        seen.append(request.parameters)
        if state["mode"] != "RUNNING":
            return ConditionVerdict(CheckResult.UNKNOWN, "scope_closed")
        if state["generation"] != 7:
            return ConditionVerdict(CheckResult.CONTRADICTED, "stale_generation")
        return True

    calls = []
    with shop(ledger_target(tmp_path, "g.db"), calls, recheck=recheck) as g:
        g.stage(notice())
        assert seen == []
        state["mode"] = "CONTAINED"
        held = g.release("n1")
        assert (held.status, held.reason) == ("HELD", "scope_closed")
        state.update(mode="RUNNING", generation=8)
        refused = g.release("n1")
        assert (refused.status, refused.reason) == ("REJECTED", "stale_generation")
        denial = g.history("n1")[-2]
        assert denial["kind"] == "RELEASE_DENIED"
        assert denial["payload"]["stage"] == "recheck"
    assert calls == []
    assert len(seen) == 2


def test_a_worker_cannot_release_under_a_retired_generation(tmp_path):
    calls = []
    with shop(ledger_target(tmp_path, "g.db"), calls) as g:
        g.checkpoint("c1", branch_id="b1", state={})
        g.stage(notice("n1"))
        g.recover("c1", new_branch_id="b2")
        # Work staged before retirement is cancelled, never dispatched.
        assert g.release("n1").status == "CANCELLED"
        # A worker still holding the retired generation cannot get a release in.
        assert g.stage(notice("n2", branch="b1")).status == "REJECTED"
        assert g.release("n2").status == "REJECTED"
        assert g.dispatch_count("send_notice", DESTINATION) == 0
    assert calls == []


def test_a_release_whose_generation_is_retired_after_staging_is_denied(tmp_path):
    calls = []
    with shop(ledger_target(tmp_path, "g.db"), calls) as g:
        g.stage(notice("n1"))
        # The owner retires the generation by hand, between stage and release.
        g._conn.execute("UPDATE ge_owners SET active_branch='b9' WHERE owner='shop'")
        receipt = g.release("n1")
        assert receipt.status == "REJECTED"
        assert "retired branch" in receipt.reason
        assert kinds(g, "n1")[-2:] == ["RELEASE_DENIED", "REJECTED"]
    assert calls == []


# --- AC2: budgets ----------------------------------------------------------


def test_a_release_budget_survives_restart_and_is_refused_before_delivery(tmp_path):
    path = ledger_target(tmp_path, "g.db")
    calls = []
    with shop(path, calls) as g:
        g.stage(notice("n1", records=["t:1"]))
        g.stage(notice("n2", records=["t:2"]))
        assert g.release("n1").status == "RETURNED"
        assert g.release("n2").status == "RETURNED"
    # A new process, a new session, the same owner and destination.
    with shop(path, calls) as g:
        g.stage(notice("n3", records=["t:3"]))
        receipt = g.release("n3")
        assert receipt.status == "REJECTED"
        assert receipt.reason == "budget_exceeded"
        assert receipt.evidence == {"window": "short", "measure": "records"}
        assert kinds(g, "n3")[-2:] == ["RELEASE_DENIED", "REJECTED"]
        assert g.dispatch_count("send_notice", DESTINATION) == 2
    assert len(calls) == 2


def test_a_record_already_released_in_the_window_is_counted_once(tmp_path):
    calls = []
    with shop(ledger_target(tmp_path, "g.db"), calls) as g:
        for action_id in ("n1", "n2", "n3"):
            g.stage(notice(action_id, records=["t:1"]))
            assert g.release(action_id).status == "RETURNED"
    assert len(calls) == 3


def test_a_release_cannot_avoid_the_record_budget_with_an_empty_list(tmp_path):
    calls = []
    with shop(ledger_target(tmp_path, "g.db"), calls) as g:
        for action_id in ("n1", "n2", "n3"):
            g.stage(notice(action_id, records=[]))
            receipt = g.release(action_id)
            assert receipt.status == "REJECTED"
            assert receipt.reason == "records_not_declared"
            assert kinds(g, action_id)[-2:] == ["RELEASE_DENIED", "REJECTED"]
    assert calls == []


@pytest.mark.parametrize("records", [None, "t:1", [1], [""]])
def test_a_release_with_records_that_are_not_references_is_refused(tmp_path, records):
    calls = []
    with shop(ledger_target(tmp_path, "g.db"), calls) as g:
        request = notice()
        request.parameters["records"] = records
        g.stage(request)
        assert g.release("n1").reason == "records_not_declared"
    assert calls == []


def shop_with_records(path, calls, resolver):
    g = GuardedEffects(
        path,
        owner="shop",
        program_version="worker-1",
        policy_version="policy-1",
        openings=[
            Opening(
                "send_notice",
                DESTINATION,
                lambda r: calls.append(r.parameters) or {"sent": True},
                lambda r: True,
                records=resolver,
            )
        ],
        card=BoundaryCard.from_mapping(card_content()),
    )
    g.start_branch("b1")
    return g


def test_an_owner_resolver_names_the_records_whatever_the_request_says(tmp_path):
    calls = []
    owned = {"n1": ["t:1"], "n2": ["t:2"], "n3": ["t:3"]}
    resolver = lambda r: owned[r.action_id]
    with shop_with_records(ledger_target(tmp_path, "g.db"), calls, resolver) as g:
        # A request that says nothing about records, or empties them, is
        # still charged for the owner's records.
        g.stage(notice("n1"))
        g.stage(notice("n2", records=["t:2"]))
        g.stage(notice("n3"))
        assert g.release("n1").status == "RETURNED"
        assert g.release("n2").status == "RETURNED"
        receipt = g.release("n3")
        assert receipt.reason == "budget_exceeded"
        assert receipt.evidence == {"window": "short", "measure": "records"}
        recorded = [e for e in g.history("n1") if e["kind"] == "RELEASE_AUTHORIZED"]
        assert recorded[0]["payload"]["records"] == ["t:1"]
    assert len(calls) == 2


@pytest.mark.parametrize(
    "declared, reason",
    [([], "records_mismatch"), (["t:9"], "records_mismatch"), (["t:1", "t:9"], "records_mismatch")],
)
def test_records_the_request_names_must_match_the_owner_resolver(
    tmp_path, declared, reason
):
    calls = []
    with shop_with_records(
        ledger_target(tmp_path, "g.db"), calls, lambda r: ["t:1"]
    ) as g:
        g.stage(notice(records=declared))
        assert g.release("n1").reason == reason
    assert calls == []


@pytest.mark.parametrize("answer", [[], None, "t:1", [1]])
def test_a_resolver_that_names_no_usable_records_refuses_the_release(tmp_path, answer):
    calls = []
    with shop_with_records(ledger_target(tmp_path, "g.db"), calls, lambda r: answer) as g:
        g.stage(notice())
        assert g.release("n1").reason in ("records_not_resolved", "records_not_declared")
        assert g.release("n1").status == "REJECTED"
    assert calls == []


def test_a_resolver_that_fails_holds_the_release_without_delivering(tmp_path):
    calls = []

    def failing(request):
        raise RuntimeError("store down")

    with shop_with_records(ledger_target(tmp_path, "g.db"), calls, failing) as g:
        g.stage(notice())
        receipt = g.release("n1")
        assert receipt.status == "HELD"
        assert "RuntimeError" in receipt.reason
    assert calls == []


def test_a_records_resolver_needs_a_card(tmp_path):
    with pytest.raises(ConfigurationError):
        GuardedEffects(
            ledger_target(tmp_path, "g.db"),
            owner="o",
            program_version="v",
            policy_version="p",
            openings=[
                Opening("set", "pump", lambda r: {}, lambda r: True, records=lambda r: ["a"])
            ],
        )


def test_the_records_the_budget_counted_are_kept_in_the_authorization(tmp_path):
    calls = []
    with shop(ledger_target(tmp_path, "g.db"), calls) as g:
        g.stage(notice("n1", records=["t:1", "t:2"]))
        g.release("n1")
        authorized = [e for e in g.history("n1") if e["kind"] == "RELEASE_AUTHORIZED"]
        assert authorized[0]["payload"]["records"] == ["t:1", "t:2"]


def test_a_refused_release_does_not_spend_the_budget(tmp_path):
    calls = []
    with shop(ledger_target(tmp_path, "g.db"), calls) as g:
        g.stage(notice("bad", fields=["customer.phone"], records=["t:1"]))
        assert g.release("bad").status == "REJECTED"
        for action_id, ref in (("n1", "t:1"), ("n2", "t:2")):
            g.stage(notice(action_id, records=[ref]))
            assert g.release(action_id).status == "RETURNED"


def test_read_budgets_are_charged_by_the_owner_and_survive_restart(tmp_path):
    path = ledger_target(tmp_path, "g.db")
    key = BudgetKey("the hand", "keeper", "read_ticket", "worker")
    tight = BudgetRule.from_mapping(rule(short_records=3, long_records=3))
    with shop(path, []) as g:
        g.charge(key, tight, records=["t:1", "t:2"], nbytes=10, now=1000)
    with shop(path, []) as g:
        g.charge(key, tight, records=["t:2", "t:3"], nbytes=10, now=1001)
        with pytest.raises(BudgetExceeded) as refused:
            g.charge(key, tight, records=["t:4"], nbytes=10, now=1002)
        assert (refused.value.window, refused.value.measure) == ("short", "records")
        assert isinstance(refused.value, ResourceLimitError)
        # Another destination has its own counters.
        g.charge(
            BudgetKey("the hand", "keeper", "read_ticket", "other"),
            tight,
            records=["t:4"],
            nbytes=1,
            now=1002,
        )


@pytest.mark.parametrize(
    ("limits", "charge", "measure"),
    [
        ({"max_requests": 1}, {"records": ["a"], "nbytes": 1}, "requests"),
        ({"max_bytes": 15}, {"records": ["a"], "nbytes": 10}, "bytes"),
    ],
)
def test_each_short_window_ceiling_refuses(tmp_path, limits, charge, measure):
    key = BudgetKey("o", "m", "read_ticket", "d")
    with shop(ledger_target(tmp_path, "g.db"), []) as g:
        limit = BudgetRule.from_mapping(rule(**limits))
        g.charge(key, limit, now=0, **charge)
        with pytest.raises(BudgetExceeded) as refused:
            g.charge(key, limit, now=1, **charge)
        assert refused.value.measure == measure


def test_the_short_window_resets_but_the_long_window_holds(tmp_path):
    key = BudgetKey("o", "m", "read_ticket", "d")
    limit = BudgetRule.from_mapping(
        rule(short_seconds=60, short_records=2, long_seconds=86400, long_records=3)
    )
    content = card_content()
    content["budgets"]["read_ticket"] = limit.to_mapping()
    with shop(ledger_target(tmp_path, "g.db"), [], content=content) as g:
        g.charge(key, limit, records=["a", "b"], nbytes=1, now=0)
        with pytest.raises(BudgetExceeded):
            g.charge(key, limit, records=["c"], nbytes=1, now=30)
        g.charge(key, limit, records=["c"], nbytes=1, now=61)
        with pytest.raises(BudgetExceeded) as refused:
            g.charge(key, limit, records=["d"], nbytes=1, now=62)
        assert refused.value.window == "long"


def test_a_release_budget_uses_the_card_identity_as_its_key(tmp_path):
    with shop(ledger_target(tmp_path, "g.db"), []) as g:
        g.stage(notice("n1", records=["t:1"]))
        g.release("n1")
        row = g._conn.execute(
            "SELECT principal, module, operation, destination, records FROM ge_budgets"
            " WHERE owner='shop' ORDER BY window_seconds"
        ).fetchone()
        assert tuple(row) == ("the hand", "keeper", "send_notice", DESTINATION, 1)


# --- the card holds the owner-side budgets too ------------------------------


def test_charge_refuses_a_rule_looser_than_the_card_and_an_operation_off_it(tmp_path):
    key = BudgetKey("the hand", "keeper", "read_ticket", "worker")
    with shop(ledger_target(tmp_path, "g.db"), []) as g:
        for looser in (
            rule(short_records=51),
            rule(long_records=51),
            rule(max_bytes=1_000_001),
            rule(max_requests=101),
            rule(short_seconds=60),
            rule(long_seconds=172800),
        ):
            with pytest.raises(ConfigurationError, match="looser"):
                g.charge(
                    key,
                    BudgetRule.from_mapping(looser),
                    records=["t:1"],
                    nbytes=1,
                    now=0,
                )
        with pytest.raises(ConfigurationError, match="not on the card"):
            g.charge(
                BudgetKey("the hand", "keeper", "dump_everything", "worker"),
                BudgetRule.from_mapping(rule()),
                records=["t:1"],
                nbytes=1,
                now=0,
            )
        # The card's own rule, or a tighter one, is accepted.
        g.charge(key, g.card.budgets["read_ticket"], records=["t:1"], nbytes=1, now=0)
        g.charge(
            key,
            BudgetRule.from_mapping(rule(short_records=5)),
            records=["t:2"],
            nbytes=1,
            now=0,
        )


def test_a_refused_read_is_kept_in_history(tmp_path):
    key = BudgetKey("the hand", "keeper", "read_ticket", "worker")
    tight = BudgetRule.from_mapping(rule(short_records=1))
    with shop(ledger_target(tmp_path, "g.db"), []) as g:
        g.charge(key, tight, records=["t:1"], nbytes=1, now=0)
        assert "READ_DENIED" not in [e["kind"] for e in g.history()]
        with pytest.raises(BudgetExceeded):
            g.charge(key, tight, records=["t:2", "t:3"], nbytes=7, now=1)
        denied = g.history()[-1]
        assert denied["kind"] == "READ_DENIED"
        assert denied["action_id"] is None
        assert {
            name: denied["payload"][name]
            for name in ("operation", "destination", "window", "measure", "records", "bytes")
        } == {
            "operation": "read_ticket",
            "destination": "worker",
            "window": "short",
            "measure": "records",
            "records": 2,
            "bytes": 7,
        }
        assert g.verify_history()


def test_an_unknown_recheck_is_recorded_as_a_denial_of_its_own(tmp_path):
    calls = []
    with shop(
        ledger_target(tmp_path, "g.db"), calls, recheck=lambda r: None
    ) as g:
        g.stage(notice())
        assert g.release("n1").status == "HELD"
        assert kinds(g, "n1")[-2:] == ["RELEASE_DENIED", "HELD"]
        assert g.history("n1")[-2]["payload"]["stage"] == "recheck"
    assert calls == []


def window_card(short_seconds):
    content = card_content()
    content["revision"] = 4
    content["budgets"]["send_notice"] = rule(
        short_records=2, long_records=2, short_seconds=short_seconds
    )
    return content


def test_a_new_card_revision_cannot_silently_reset_a_spent_budget(tmp_path):
    path = ledger_target(tmp_path, "g.db")
    calls = []
    with shop(path, calls) as g:
        for action_id, ref in (("n1", "t:1"), ("n2", "t:2")):
            g.stage(notice(action_id, records=[ref]))
            assert g.release(action_id).status == "RETURNED"
    with pytest.raises(ConfigurationError, match="reset the spent budget"):
        shop(path, calls, content=window_card(7200), replace_config=True)
    # The refused replacement left the old card in force and its budget spent.
    with shop(path, calls) as g:
        g.stage(notice("n3", records=["t:3"]))
        assert g.release("n3").reason == "budget_exceeded"
    # A new revision that keeps the window lengths keeps the spent budget.
    with shop(path, calls, content=window_card(3600), replace_config=True) as g:
        g.stage(notice("n4", records=["t:4"]))
        assert g.release("n4").reason == "budget_exceeded"
    assert len(calls) == 2


def test_a_changed_window_is_accepted_once_the_spent_window_has_closed(tmp_path):
    path = ledger_target(tmp_path, "g.db")
    with shop(path, []) as g:
        g.stage(notice("n1", records=["t:1"]))
        g.release("n1")
        with g._transaction():
            g._conn.execute("UPDATE ge_budgets SET window_start=0")
    shop(path, [], content=window_card(7200), replace_config=True).close()


# --- AC4: compatibility ----------------------------------------------------


def _parameters(function):
    return [
        (p.name, p.kind, p.default)
        for p in inspect.signature(function).parameters.values()
    ]


def test_existing_public_calls_keep_their_signatures():
    init = _parameters(GuardedEffects.__init__)
    assert init[:11] == [
        ("self", inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.empty),
        ("path", inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.empty),
        ("owner", inspect.Parameter.KEYWORD_ONLY, inspect.Parameter.empty),
        ("program_version", inspect.Parameter.KEYWORD_ONLY, inspect.Parameter.empty),
        ("policy_version", inspect.Parameter.KEYWORD_ONLY, inspect.Parameter.empty),
        ("openings", inspect.Parameter.KEYWORD_ONLY, inspect.Parameter.empty),
        ("max_request_bytes", inspect.Parameter.KEYWORD_ONLY, 65_536),
        ("max_pending", inspect.Parameter.KEYWORD_ONLY, 128),
        ("max_state_bytes", inspect.Parameter.KEYWORD_ONLY, 1_048_576),
        ("max_result_bytes", inspect.Parameter.KEYWORD_ONLY, 65_536),
        ("replace_config", inspect.Parameter.KEYWORD_ONLY, False),
    ]
    assert all(
        kind is inspect.Parameter.KEYWORD_ONLY and default is None
        for _, kind, default in init[11:]
    )
    expected = {
        "start_branch": ["self", "branch_id"],
        "stage": ["self", "request"],
        "release": ["self", "action_id"],
        "receipt": ["self", "action_id"],
        "dispatch_count": ["self", "operation", "target"],
        "cancel": ["self", "action_id", "reason"],
        "reconcile": ["self", "action_id", "executed", "evidence"],
        "checkpoint": ["self", "checkpoint_id", "branch_id", "state"],
        "recover": ["self", "checkpoint_id", "new_branch_id", "receipt_limit"],
        "history": ["self", "action_id", "after_sequence", "limit"],
        "verify_history": ["self"],
    }
    for name, names in expected.items():
        assert [p[0] for p in _parameters(getattr(GuardedEffects, name))] == names
    # Opening stays positional in its old order; new hooks are only appended.
    assert list(inspect.signature(Opening).parameters) == [
        "operation",
        "target",
        "handler",
        "validate",
        "check",
        "max_dispatches",
        "recheck",
        "records",
    ]


def test_a_controller_without_a_card_keeps_its_fingerprint_and_history(tmp_path):
    def build():
        return GuardedEffects(
            ledger_target(tmp_path, "g.db"),
            owner="o",
            program_version="v",
            policy_version="p",
            openings=[Opening("set", "pump", lambda r: {}, lambda r: True)],
        )

    with build() as g:
        recorded = g._conn.execute(
            "SELECT openings_hash FROM ge_config WHERE owner='o'"
        ).fetchone()[0]
        assert recorded == ge._openings_hash(g._openings)
        g.start_branch("b1")
        g.stage(EffectRequest("a1", "b1", "v", "p", "set", "pump", {}))
        g.release("a1")
        assert "RELEASE_AUTHORIZED" not in kinds(g, "a1")
    build().close()


# --- upgrade: a ledger that never uses budgets stays openable by 0.2.x -------


def plain(path):
    return GuardedEffects(
        path,
        owner="o",
        program_version="v",
        policy_version="p",
        openings=[Opening("set", "pump", lambda r: {}, lambda r: True)],
    )


def schema_version(g):
    return g._conn.execute(
        "SELECT version FROM pdm_schema_versions WHERE kind='ge'"
    ).fetchone()[0]


def opens_as_0_2_x(path):
    """What 0.2.x does on open: its two migration steps, nothing newer."""
    db = ge.Database(path, lock_key="pdm:ge")
    try:
        db.migrate("ge", ge._GE_MIGRATIONS[:2])
    finally:
        db.close()


def test_a_ledger_without_a_card_or_budgets_stays_at_the_0_2_x_schema(tmp_path):
    path = ledger_target(tmp_path, "g.db")
    with plain(path) as g:
        assert schema_version(g) == 2
        assert g._conn.columns("ge_config")
    plain(path).close()
    opens_as_0_2_x(path)


def test_using_a_card_takes_the_ledger_past_0_2_x_for_good(tmp_path):
    path = ledger_target(tmp_path, "g.db")
    shop(path, []).close()
    with pytest.raises(ConfigurationError, match="newer"):
        opens_as_0_2_x(path)
    # A controller without a card still opens it, at the schema it has.
    with GuardedEffects(
        path,
        owner="other",
        program_version="v",
        policy_version="p",
        openings=[Opening("set", "pump", lambda r: {}, lambda r: True)],
    ) as g:
        assert schema_version(g) == 3


def test_charge_without_a_card_adds_the_budget_tables_when_first_used(tmp_path):
    path = ledger_target(tmp_path, "g.db")
    key = BudgetKey("o", "m", "read_ticket", "d")
    with plain(path) as g:
        assert schema_version(g) == 2
        g.charge(key, BudgetRule.from_mapping(rule()), records=["a"], nbytes=1, now=0)
        assert schema_version(g) == 3
    with pytest.raises(ConfigurationError, match="newer"):
        opens_as_0_2_x(path)

