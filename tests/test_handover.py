"""handover 时钟回单 / 交班空窗核验的单元测试。

既覆盖题目末段的四个验收数值场景（1910/1990、2180、允2/允1、冲突+未下台），
也覆盖时差图求解、负环冲突归因、补锚台账原版留存、补档单与 CLI 退出码。

运行：python3 -m unittest discover -s tests
"""
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from handover.audit import audit_scene
from handover.cli import main as cli_main
from handover.graph import AnchorLedger, TimeGraph
from handover.interpreter import run_script_file
from handover.model import (
    APPROVED,
    CONFLICT_RETURN,
    RETURNED,
    SUPPLEMENT_REQUIRED,
    Constraint,
    DutyRules,
    Evidence,
    HandoverPair,
    Receipt,
    Scene,
    load_json,
)
from handover.signoff import SignOffLog, SignOffRecord

HE = os.path.join(ROOT, "examples", "handover")
SCRIPTS = os.path.join(HE, "scripts")
SCENES = os.path.join(HE, "scenes")
RULES = os.path.join(HE, "rules")


def run_all_records():
    names = [
        "board_a_baseline", "board_b_baseline", "board_b_late",
        "board_a_unconfirmed", "board_b_s3_ready",
    ]
    runs = {n: run_script_file(os.path.join(SCRIPTS, f"{n}.json")) for n in names}
    return [r.record() for r in runs.values()], runs


def scene(name):
    return Scene.from_dict(load_json(os.path.join(SCENES, name)))


def rules(name):
    return DutyRules.from_dict(load_json(os.path.join(RULES, name)))


class InterpreterTests(unittest.TestCase):
    def test_exact_stamps_from_scripts(self):
        _, runs = run_all_records()
        self.assertEqual(runs["board_a_baseline"].receipts[0].local_beats, 1910)
        self.assertEqual(runs["board_b_baseline"].receipts[0].local_beats, 1990)
        self.assertEqual(runs["board_b_late"].receipts[0].local_beats, 2180)
        self.assertEqual(runs["board_a_unconfirmed"].receipts[0].confirmed, False)
        # 拖后版相对基线恰好后移 190 拍，且脚本里留有 delay 事件
        late_events = runs["board_b_late"].events
        self.assertTrue(any(e.op == "delay" and e.note for e in late_events))
        self.assertEqual(
            runs["board_b_late"].receipts[0].local_beats
            - runs["board_b_baseline"].receipts[0].local_beats,
            190,
        )

    def test_unknown_op_rejected(self):
        from handover.interpreter import ScriptError, run_script

        with self.assertRaises(ScriptError):
            run_script({"board_id": "B1", "service": {"service_no": "x"},
                        "steps": [{"op": "teleport", "beats": 1}]})


class GraphMathTests(unittest.TestCase):
    def _ev(self, eid, lo, hi):
        return Evidence(eid, "survey_range", eid,
                        [Constraint("B1", "B2", lo, hi)],
                        sources=["test source"], raw_text="")

    def test_baseline_correction_span_and_gaps(self):
        g = TimeGraph(["B1", "B2"])
        g.add_evidence(self._ev("ANC-H1", 78, 79))
        sol = g.solve()
        self.assertTrue(sol.feasible)
        span = sol.pair_span("B1", "B2")
        self.assertEqual((span.c_lo, span.c_hi), (78, 79))
        raw = 1990 - 1910
        gaps = [raw - c for c in span.values]
        self.assertEqual(sorted(gaps), [1, 2])
        # 端点证词都挂在同一份锚证上，且路径就是两条直接弧
        self.assertEqual(span.upper_witness.nodes, ["B1", "B2"])
        self.assertEqual(span.lower_witness.nodes, ["B2", "B1"])
        self.assertEqual(span.upper_witness.testimonies()[0]["evidence_id"], "ANC-H1")

    def test_disjoint_ranges_are_conflict_with_cycle_witnesses(self):
        g = TimeGraph(["B1", "B2"])
        g.add_evidence(self._ev("ANC-D1", 78, 79))
        g.add_evidence(self._ev("ANC-D2", 72, 73))
        sol = g.solve()
        self.assertFalse(sol.feasible)
        ids = {t["evidence_id"] for t in sol.conflicting_evidence()}
        self.assertEqual(ids, {"ANC-D1", "ANC-D2"})
        # 单独各图都可行（各自可行却彼此抵触）
        for eid, lo, hi in (("ANC-D1", 78, 79), ("ANC-D2", 72, 73)):
            sg = TimeGraph(["B1", "B2"])
            sg.add_evidence(self._ev(eid, lo, hi))
            self.assertTrue(sg.solve().feasible)

    def test_supplement_exact_anchor_narrows_span(self):
        g = TimeGraph(["B1", "B2"])
        g.add_evidence(self._ev("ANC-H1", 78, 79))
        g.add_evidence(self._ev("ANC-SUP", 79, 79))
        sol = g.solve()
        self.assertTrue(sol.feasible)
        span = sol.pair_span("B1", "B2")
        self.assertEqual((span.c_lo, span.c_hi), (79, 79))

    def test_concrete_assignment_matches_pinned_correction(self):
        g = TimeGraph(["B1", "B2"])
        g.add_evidence(self._ev("ANC-H1", 78, 79))
        sol = g.solve()
        d = sol.assignment(fixed={("B1", "B2"): 79})
        self.assertEqual(d["B2"] - d["B1"], 79)
        d2 = sol.assignment(fixed={("B1", "B2"): 78})
        self.assertEqual(d2["B2"] - d2["B1"], 78)

    def test_ledger_append_only_revisions_and_roundtrip(self):
        led = AnchorLedger("S")
        led.add(self._ev("ANC-H1", 78, 79))
        led.add(self._ev("ANC-SUP-02", 79, 79))
        self.assertEqual(led.revision_count, 2)
        old = led.evidence_as_of(1)
        self.assertEqual([e.evidence_id for e in old], ["ANC-H1"])
        self.assertEqual(old[0].constraints[0].lo, 78)
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "ledger.json")
            led.save(p)
            reloaded = AnchorLedger.load(p)
            self.assertEqual(
                [e.evidence_id for e in reloaded.evidence_as_of(1)], ["ANC-H1"])
            self.assertEqual(reloaded.get("ANC-H1").constraints[0].hi, 79)
        # 重复 evidence_id 拒绝追加
        with self.assertRaises(ValueError):
            led.add(self._ev("ANC-H1", 78, 79))


class AuditAcceptanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.records, cls.runs = run_all_records()

    def audit(self, scene_obj, rules_obj, **kw):
        return audit_scene(scene_obj, rules_obj, records=self.records, **kw)

    def test_trial1_baseline_clause2_approved(self):
        rep = self.audit(scene("s1_baseline.json"), rules("clause_max2.json"))
        item = rep.items[0]
        self.assertEqual(item.status, APPROVED)
        self.assertEqual(item.gap_values, [1, 2])
        self.assertTrue(item.verified)
        self.assertTrue(rep.overall_approved)

    def test_trial2_late_2180_rejected_with_dossier(self):
        rep = self.audit(scene("s2_late.json"), rules("clause_max2.json"),
                         out_dir=tempfile.mkdtemp())
        item = rep.items[0]
        self.assertEqual(item.status, RETURNED)
        self.assertEqual(item.gap_values, [191, 192])
        codes = {v.code for v in item.violations}
        self.assertIn("window_exceeded", codes)
        d = item.exceedance_dossier
        self.assertEqual(d["filed_deviation_set"]["gap_under_filing"], 191)
        common = [r["common_beats"]
                  for r in d["two_board_receipts_under_filing"]]
        self.assertEqual(common, [1910, 2101])
        # 落定偏差与当前锚证相容
        self.assertEqual(
            d["filed_deviation_set"]["deviations"], {"B1": 0, "B2": 79})
        self.assertFalse(rep.overall_approved)

    def test_trial3_clause1_returns_because_gap_can_be_2(self):
        rep = self.audit(scene("s1_baseline.json"), rules("clause_max1.json"))
        item = rep.items[0]
        self.assertEqual(item.status, RETURNED)
        we = [v for v in item.violations if v.code == "window_exceeded"][0]
        self.assertEqual(we.values, [2])
        # 最有利端点虽为 1，全可能值规则下仍退回
        self.assertEqual(
            item.exceedance_dossier["filed_deviation_set"]["gap_under_filing"], 1)

    def test_trial4_conflict_and_unconfirmed(self):
        out = tempfile.mkdtemp()
        rep = self.audit(scene("s3_dispute.json"), rules("clause_max2.json"),
                         out_dir=out)
        by_pair = {i.pair_id: i for i in rep.items}
        u = by_pair["HO-S3-U"]
        c = by_pair["HO-S3-C"]
        self.assertEqual(u.status, SUPPLEMENT_REQUIRED)
        self.assertTrue(u.supplement_order["order_id"].startswith("BUD-"))
        self.assertTrue(os.path.exists(
            os.path.join(out, "supplements", "BUD-S3-HO-S3-U.json")))
        self.assertEqual(c.status, CONFLICT_RETURN)
        ids = {t["evidence_id"] for t in c.conflict["conflicting_evidence"]}
        self.assertEqual(ids, {"ANC-D1", "ANC-D2"})
        self.assertFalse(rep.overall_approved)

    def test_negative_gap_overlap_is_violation_for_exclusive_post(self):
        # 原始差 5，锚证 c∈[6,8] → 空窗 [-3,-1]：必有重叠可能
        s = Scene(
            scene_id="SX", title="重叠", session_id="S-X",
            boards=[{"board_id": "B1"}, {"board_id": "B2"}],
            posts=[{"post_id": "P", "exclusive": True}],
            receipts=[
                Receipt("O", "B1", "SO", "P", "old_exit", "exit", 100, True),
                Receipt("N", "B2", "SN", "P", "new_ready", "ready", 105, True),
            ],
            evidence=[Evidence("E", "range", "e", [
                Constraint("B1", "B2", 6, 8)])],
            pairs=[],
        )
        s.pairs = [HandoverPair("H", "P", "O", "N")]
        rep = audit_scene(s, DutyRules("R", max_gap_beats=100), records=[])
        item = rep.items[0]
        self.assertEqual(item.gap_values, [-3, -2, -1])
        self.assertEqual(item.status, RETURNED)
        self.assertIn("negative_gap_overlap",
                      {v.code for v in item.violations})

    def test_shift_segment_violation(self):
        s = Scene(
            scene_id="SG", title="班段外", session_id="S-G",
            boards=[{"board_id": "B1"}, {"board_id": "B2"}],
            posts=[{"post_id": "P", "exclusive": True}],
            receipts=[
                Receipt("O", "B1", "SO", "P", "old_exit", "exit", 1910, True),
                Receipt("N", "B2", "SN", "P", "new_ready", "ready", 1990, True),
            ],
            evidence=[Evidence("E", "range", "e", [
                Constraint("B1", "B2", 78, 79)])],
            pairs=[HandoverPair("H", "P", "O", "N")],
        )
        # 当期班段 [2000, 5000)：交接时刻 1910/1911/1912 全在班段外
        rep = audit_scene(s, DutyRules("R", max_gap_beats=2,
                                       shift_segment=(2000, 5000)), records=[])
        codes = {v.code for v in rep.items[0].violations}
        self.assertIn("outside_shift_segment", codes)
        self.assertEqual(rep.items[0].status, RETURNED)

    def test_record_mismatch_detected(self):
        s = scene("s1_baseline.json")
        # 篡改场景回单拍数，使其与实录不符
        s.receipts[0].local_beats = 1911
        rep = self.audit(s, rules("clause_max2.json"))
        item = rep.items[0]
        self.assertEqual(item.status, "record_mismatch")
        self.assertFalse(item.verified)

    def test_supplement_then_reopen_with_original_anchor_pinned(self):
        s1 = scene("s1_baseline.json")
        led = AnchorLedger(s1.session_id)
        led.add(s1.evidence[0])
        r2 = rules("clause_max1.json")
        before = audit_scene(s1, r2, records=self.records, ledger=led)
        self.assertEqual(before.items[0].status, RETURNED)

        supp = Evidence.from_dict(load_json(
            os.path.join(SCENES, "anchor_supplement_s1.json")))
        led.add(supp)
        after = audit_scene(s1, r2, records=self.records, ledger=led)
        item = after.items[0]
        self.assertEqual(item.status, APPROVED)
        self.assertEqual(item.gap_values, [1])
        self.assertEqual(item.adopted_evidence_ids, ["ANC-H1", "ANC-SUP-02"])
        # 旧批次钉住 rev1，原版锚证仍可全文取回
        with tempfile.TemporaryDirectory() as td:
            log = SignOffLog(os.path.join(td, "signoffs.json"))
            log.append(SignOffRecord(
                "BATCH-OLD", "S1", s1.session_id, r2.rule_id, RETURNED,
                evidence_revision=1, evidence_ids=["ANC-H1"], pair_ids=["HO-S1-01"]))
            got = log.get("BATCH-OLD")
            self.assertEqual(got.evidence_revision, 1)
            original = led.evidence_as_of(got.evidence_revision)
            self.assertEqual(original[0].raw_text, s1.evidence[0].raw_text)


class CliTests(unittest.TestCase):
    def test_cli_audit_exit_codes(self):
        records_dir = os.path.join(ROOT, "build", "handover", "records")
        if not os.path.isdir(records_dir):
            self.skipTest("需要先运行 examples/handover/demo_handover.py 生成实录")
        with tempfile.TemporaryDirectory() as td:
            out_json = os.path.join(td, "report.json")
            code_ok = cli_main([
                "audit", os.path.join(SCENES, "s1_baseline.json"),
                os.path.join(RULES, "clause_max2.json"),
                "--records-dir", records_dir, "--json-out", out_json])
            self.assertEqual(code_ok, 0)
            self.assertTrue(os.path.exists(out_json))
            code_no = cli_main([
                "audit", os.path.join(SCENES, "s1_baseline.json"),
                os.path.join(RULES, "clause_max1.json"),
                "--records-dir", records_dir])
            self.assertEqual(code_no, 2)

    def test_rules_reject_negative_gap_limit(self):
        with self.assertRaises(ValueError):
            DutyRules("bad", max_gap_beats=-1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
