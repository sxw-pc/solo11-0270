import json
import tempfile
import unittest
from pathlib import Path

from spreadcourt.store import connect, run, replay, one, rows

ROOT = Path(__file__).resolve().parents[1]

P = [
    {"target": "X", "outcome": "p", "stride": 1},
    {"target": "blank", "outcome": "idle", "stride": 1},
    {"target": "Y", "outcome": "ok", "stride": 1},
    {"target": "Y", "outcome": "busy", "stride": 1},
]
Q = [
    {"target": "X", "outcome": "q", "stride": 2},
    {"target": "blank", "outcome": "idle", "stride": 1},
    {"target": "Y", "outcome": "ok", "stride": 1},
    {"target": "Y", "outcome": "busy", "stride": 1},
]
DEAD_P = [
    {"target": "X", "outcome": "p", "stride": 1},
    {"target": "blank", "outcome": "idle", "stride": 1},
    {"target": "Y", "outcome": "busy", "stride": 1},
    {"target": "Y", "outcome": "busy", "stride": 1},
]
PQ = [("p", P), ("q", Q)]


def load(rig_id, cells, capacity=3, event_id=None):
    return {"event_id": event_id or "load-" + rig_id, "op": "load", "id": rig_id,
            "capacity": capacity, "cells": cells}


def issue(order_id, kind, candidates, ports, budget=3, sequence=None, event_id=None):
    x = {"event_id": event_id or "issue-" + order_id, "op": "issue", "id": order_id,
         "kind": kind,
         "candidates": [{"id": cid, "cells": cells} for cid, cells in candidates],
         "ports": ports, "budget": budget}
    if sequence is not None:
        x["sequence"] = sequence
    return x


def advance(order_id, rig_id, event_id):
    return {"event_id": event_id, "op": "advance", "id": event_id,
            "order": order_id, "rig": rig_id}


def open_port(event_id, order_id, port, receipt):
    return {"event_id": event_id, "op": "open", "id": event_id, "order": order_id,
            "port": port, "receipt": receipt}


def step(rig_id, event_id):
    return {"event_id": event_id, "op": "step", "id": rig_id}


def bare_read(rig_id, event_id):
    return {"event_id": event_id, "op": "read", "id": event_id, "rig": rig_id}


class QualificationOrderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.tmp.name) / "orders.sqlite")
        self.db = connect(self.path)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def go(self, x, command="qualification_order"):
        return run(self.db, command, x)

    def load_rig(self, rig_id, cells, capacity=3):
        return self.go(load(rig_id, cells, capacity), "carousel")

    def order(self, order_id):
        return one(self.db, "SELECT * FROM qualification_orders WHERE id=?", (order_id,))

    def test_fixture_plays_every_decision_and_replays(self):
        events = json.loads((ROOT / "fixtures" / "qualification_orders.json").read_text(encoding="utf-8"))
        results = {e["input"]["event_id"]: run(self.db, e["command"], e["input"]) for e in events}
        self.assertEqual(results["issue-fixed-xy-rr"]["decision"], "order_denied")
        self.assertEqual(results["issue-fixed-xy-rsr"]["decision"], "order_denied")
        self.assertEqual(results["issue-fixed-xy-rrr"]["decision"], "order_denied")
        self.assertEqual(results["fixed-x-read"]["decision"], "order_advanced")
        self.assertEqual(results["fixed-x-open"]["decision"], "port_opened")
        self.assertEqual(results["fixed-x-open-y"]["decision"], "port_not_on_order")
        self.assertEqual([results["onsite-p-%d" % i]["decision"] for i in (1, 2, 3)],
                         ["order_advanced"] * 3)
        self.assertEqual(results["onsite-q-2"]["spent"], 2)
        self.assertEqual(results["issue-held-dead"]["decision"], "order_held")
        self.assertEqual(results["held-advance"]["decision"], "order_not_active")
        self.assertEqual(results["stale-2"]["decision"], "order_stale")
        self.assertEqual(results["stale-theft-open"]["decision"], "receipt_not_redeemable")
        self.assertEqual(results["bare-receipt-open"]["decision"], "receipt_not_redeemable")
        openings = rows(self.db, "SELECT ord, port FROM qualification_openings ORDER BY id")
        self.assertEqual(openings, [
            {"ord": "fixed-x", "port": "X"},
            {"ord": "onsite-p", "port": "X"}, {"ord": "onsite-p", "port": "Y"},
            {"ord": "onsite-q", "port": "X"}, {"ord": "onsite-q", "port": "Y"},
        ])
        report = replay(self.path)
        self.assertTrue(report["verified"], report["divergences"])

    def test_issuance_uses_only_candidate_sheet_and_never_touches_a_rig(self):
        # No rig is loaded at all: signing must still work purely on candidates.
        result = self.go(issue("paper", "onsite", PQ, ["X", "Y"]))
        self.assertEqual(result["decision"], "order_issued")
        self.assertEqual(self.order("paper")["rig"], None)
        self.assertEqual(rows(self.db, "SELECT * FROM qualification_rigs"), [])
        self.assertEqual(rows(self.db, "SELECT * FROM qualification_reads"), [])

    def test_no_locked_fixed_table_covers_both_candidate_wirings(self):
        for name, sequence in (("rr", ["read", "read"]),
                               ("rsr", ["read", "step", "read"]),
                               ("rrr", ["read", "read", "read"])):
            with self.subTest(sequence=sequence):
                result = self.go(issue("fx-" + name, "fixed", PQ,
                                       ["X", "Y"], sequence=sequence))
                self.assertEqual(result["decision"], "order_denied")
        self.assertEqual(rows(self.db, "SELECT * FROM qualification_orders"), [])

    def test_fixed_contract_earns_partial_x_receipt_on_p_and_cannot_open_y(self):
        self.load_rig("rig-p", P)
        self.assertEqual(self.go(issue("fixed-x", "fixed", PQ, ["X"], sequence=["read"]))["decision"],
                         "order_issued")
        advanced = self.go(advance("fixed-x", "rig-p", "fixed-x-read"))
        self.assertEqual(advanced["decision"], "order_advanced")
        self.assertEqual((advanced["target"], advanced["outcome"], advanced["qualified"]),
                         ("X", "p", True))
        self.assertEqual(self.go(open_port("open-x", "fixed-x", "X", "fixed-x-read"))["decision"],
                         "port_opened")
        # Y needs a separate authorization: it is not on this order at all.
        self.assertEqual(self.go(open_port("open-y", "fixed-x", "Y", "fixed-x-read"))["decision"],
                         "port_not_on_order")
        self.assertEqual(self.order("fixed-x")["status"], "complete")

    def test_onsite_branch_tree_credentializes_each_observed_signature(self):
        self.go(issue("on", "onsite", PQ, ["X", "Y"]))
        root = json.loads(self.order("on")["plan"])["root"]
        self.assertEqual(root["type"], "branch")
        self.assertEqual(set(root["branches"]), {"X|p", "X|q"})
        p_child = root["branches"]["X|p"]
        q_child = root["branches"]["X|q"]
        # p must step past the blank cell; q lands straight on the qualified Y.
        self.assertEqual(p_child["next"]["type"], "step")
        self.assertEqual(q_child["next"]["type"], "read")
        self.assertEqual(q_child["next"]["target"], "Y")

    def test_onsite_contract_on_p_spends_three_actions_and_opens_both_ports(self):
        self.load_rig("rig-p", P)
        self.go(issue("on-p", "onsite", PQ, ["X", "Y"]))
        first = self.go(advance("on-p", "rig-p", "on-p-1"))
        self.assertEqual((first["action"], first["target"], first["position"]), ("read", "X", 1))
        second = self.go(advance("on-p", "rig-p", "on-p-2"))
        self.assertEqual((second["action"], second["position"], second["spent"]), ("step", 2, 2))
        third = self.go(advance("on-p", "rig-p", "on-p-3"))
        self.assertEqual((third["action"], third["target"], third["outcome"]), ("read", "Y", "ok"))
        self.assertEqual(self.order("on-p")["spent"], 3)
        self.assertEqual(self.go(open_port("ox", "on-p", "X", "on-p-1"))["decision"], "port_opened")
        self.assertEqual(self.go(open_port("oy", "on-p", "Y", "on-p-3"))["decision"], "port_opened")
        rig = one(self.db, "SELECT position, spent FROM qualification_rigs WHERE id='rig-p'")
        self.assertEqual((rig["position"], rig["spent"]), (3, 3))

    def test_onsite_contract_on_q_spends_two_actions_and_opens_both_ports(self):
        self.load_rig("rig-q", Q)
        self.go(issue("on-q", "onsite", PQ, ["X", "Y"]))
        first = self.go(advance("on-q", "rig-q", "on-q-1"))
        self.assertEqual((first["target"], first["outcome"], first["position"]), ("X", "q", 2))
        second = self.go(advance("on-q", "rig-q", "on-q-2"))
        self.assertEqual((second["action"], second["target"], second["outcome"]), ("read", "Y", "ok"))
        self.assertEqual(self.order("on-q")["spent"], 2)
        self.assertEqual(self.go(open_port("ox", "on-q", "X", "on-q-1"))["decision"], "port_opened")
        self.assertEqual(self.go(open_port("oy", "on-q", "Y", "on-q-2"))["decision"], "port_opened")

    def test_unredeemable_candidate_batch_is_held_without_moving_any_rig(self):
        self.load_rig("rig-p", P)
        before = one(self.db, "SELECT position, spent FROM qualification_rigs WHERE id='rig-p'")
        result = self.go(issue("held", "onsite", [("p", P), ("dead-p", DEAD_P)], ["X", "Y"]))
        self.assertEqual(result["decision"], "order_held")
        self.assertEqual((result["position"], result["spent"]), (0, 0))
        after = one(self.db, "SELECT position, spent FROM qualification_rigs WHERE id='rig-p'")
        self.assertEqual(tuple(before), tuple(after))
        held = self.order("held")
        self.assertEqual((held["status"], held["position"], held["spent"], held["plan"]),
                         ("held", 0, 0, None))
        self.assertEqual(self.go(advance("held", "rig-p", "held-1"))["decision"],
                         "order_not_active")

    def test_process_restart_resumes_the_saved_branch_instead_of_cell_zero(self):
        self.load_rig("rig-p", P)
        self.go(issue("on", "onsite", PQ, ["X", "Y"]))
        first = self.go(advance("on", "rig-p", "evt-1"))
        self.assertEqual(first["position"], 1)
        self.db.close()
        # A new process opens the same database and continues the fixed table.
        self.db = connect(self.path)
        redelivered = self.go(advance("on", "rig-p", "evt-1"))
        self.assertEqual(redelivered, first)
        self.assertEqual(self.order("on")["spent"], 1)
        second = self.go(advance("on", "rig-p", "evt-2"))
        self.assertEqual((second["action"], second["position"]), ("step", 2))
        third = self.go(advance("on", "rig-p", "evt-3"))
        self.assertEqual((third["target"], third["outcome"], third["status"]),
                         ("Y", "ok", "complete"))
        self.assertTrue(replay(self.path)["verified"])

    def test_external_advance_stalls_branch_and_blocks_borrowed_receipts(self):
        self.load_rig("rig-p", P)
        self.load_rig("rig-other", P)
        self.go(issue("victim", "onsite", PQ, ["X", "Y"]))
        self.go(issue("neighbor", "onsite", PQ, ["X", "Y"]))
        self.assertEqual(self.go(advance("victim", "rig-p", "v-1"))["decision"], "order_advanced")
        # Someone else moves the rig outside the order between two actions.
        self.go(step("rig-p", "intruder"), "carousel")
        stale = self.go(advance("victim", "rig-p", "v-2"))
        self.assertEqual(stale["decision"], "order_stale")
        self.assertEqual(self.order("victim")["status"], "stalled")
        # Its own earlier receipt can no longer open anything...
        self.assertEqual(self.go(open_port("v-open", "victim", "X", "v-1"))["decision"],
                         "order_not_active")
        # ...another order cannot borrow that receipt...
        self.assertEqual(self.go(open_port("n-open", "neighbor", "X", "v-1"))["decision"],
                         "receipt_not_redeemable")
        # ...and a bare rig read (on the now-advanced pointer) is not order evidence.
        bare = self.go(bare_read("rig-p", "bare-1"), "qualification")
        self.assertEqual(bare["decision"], "measured")
        self.assertEqual(self.go(open_port("b-open", "neighbor", "Y", "bare-1"))["decision"],
                         "receipt_not_redeemable")

    def test_order_binds_to_one_rig_and_rejects_a_switch_mid_batch(self):
        self.load_rig("rig-p", P)
        self.load_rig("rig-q", Q)
        self.go(issue("on", "onsite", PQ, ["X", "Y"]))
        self.go(advance("on", "rig-p", "on-1"))
        self.assertEqual(self.go(advance("on", "rig-q", "on-2"))["decision"], "order_rig_bound")

    def test_fixed_table_that_meets_blank_or_busy_live_is_stalled_unqualified(self):
        # q's legal table read,read is signed against a q-only sheet, then run on
        # a rig whose private second cell reports busy: the slip cannot qualify.
        sabotaged = [dict(c) for c in Q]
        sabotaged[2] = {"target": "Y", "outcome": "busy", "stride": 1}
        sabotaged[3] = {"target": "Y", "outcome": "busy", "stride": 1}
        self.load_rig("rig-bad", sabotaged)
        self.go(issue("fx", "fixed", [("q", Q)], ["X", "Y"], sequence=["read", "read"]))
        self.assertEqual(self.go(advance("fx", "rig-bad", "fx-1"))["decision"], "order_advanced")
        failed = self.go(advance("fx", "rig-bad", "fx-2"))
        self.assertEqual(failed["decision"], "fixed_plan_failed")
        self.assertEqual(self.order("fx")["status"], "stalled")
        receipt = one(self.db, "SELECT qualified FROM qualification_receipts WHERE id='fx-2'")
        self.assertEqual(receipt["qualified"], 0)
        # The stalled order cannot redeem anything, and the busy slip itself is
        # not a qualified Y receipt either.
        self.assertEqual(self.go(open_port("fx-open", "fx", "Y", "fx-2"))["decision"],
                         "order_not_active")

    def test_budget_is_shared_across_reads_and_steps(self):
        # p needs three actions; a two-action budget cannot honor the whole batch.
        held = self.go(issue("tight", "onsite", PQ, ["X", "Y"], budget=2))
        self.assertEqual(held["decision"], "order_held")
        # A fixed sequence longer than the budget is not executable either.
        denied = self.go(issue("long", "fixed", [("p", P)], ["X", "Y"], budget=2,
                               sequence=["read", "step", "read"]))
        self.assertEqual(denied["decision"], "order_denied")

    def test_identical_signature_but_diverged_pointer_cannot_be_credentialized(self):
        # Both candidates show the same X reading at cell 0, but different
        # strides leave their private pointers at different cells.  No saved
        # observation can distinguish them, so no shared branch is signable:
        # the whole-batch application must be held, not guessed.
        rig_a = [
            {"target": "X", "outcome": "ok", "stride": 1},
            {"target": "Y", "outcome": "ok", "stride": 1},
            {"target": "blank", "outcome": "idle", "stride": 1},
            {"target": "blank", "outcome": "idle", "stride": 1},
        ]
        rig_b = [
            {"target": "X", "outcome": "ok", "stride": 2},
            {"target": "blank", "outcome": "idle", "stride": 1},
            {"target": "Y", "outcome": "ok", "stride": 1},
            {"target": "blank", "outcome": "idle", "stride": 1},
        ]
        result = self.go(issue("diverged", "onsite", [("a", rig_a), ("b", rig_b)], ["X", "Y"]))
        self.assertEqual(result["decision"], "order_held")
        self.assertEqual(rows(self.db, "SELECT * FROM qualification_rigs"), [])

    def test_malformed_issue_and_unknown_op_are_rejected(self):
        self.assertEqual(self.go({"event_id": "u", "op": "frobnicate"})["decision"],
                         "unknown_operation")
        self.assertEqual(self.go(issue("bad", "onsite", [], ["X"]))["decision"], "order_denied")
        self.assertEqual(self.go({"event_id": "b2", "op": "issue", "id": "b2", "kind": "onsite",
                                  "candidates": [{"id": "p", "cells": P}],
                                  "ports": ["X"], "budget": 0})["decision"], "order_denied")
        self.assertEqual(self.go({"event_id": "b3", "op": "issue", "id": "b3", "kind": "weird",
                                  "candidates": [{"id": "p", "cells": P}],
                                  "ports": ["X"], "budget": 3})["decision"], "order_denied")


if __name__ == "__main__":
    unittest.main()
