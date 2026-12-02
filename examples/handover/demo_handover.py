#!/usr/bin/env python3
"""handover 三幕（实为五拍）端到端验收演示：时钟回单与交班空窗核验。

严格按题目末段的验收脚本编排：

  第一拍  旧员结束 1910μs（甲板），新员异机 1990μs（乙板）；
          锚证：乙板读数应减 79 或 78 → 空窗 {1,2} 拍；条款允 2 拍 → 批准。
  第二拍  新机请求实际拖后，解释器把就位时刻移到 2180μs；空窗 {191,192}；
          旧条款（允 2）不准签，出具“偏差+两张回单”超出包。
  第三拍  回到第一次板端实录，班约改允 1 拍；可能值含 2 → 退回。
  第四拍  同场两条各自可行却彼此抵触的对时资料 → 退重签；
          另有一次未确证真正下台的记录 → 先交补档单。
  第五拍  时差图方式适应交班点补锚：补入定值 79 的锚证后，持旧凭单按
          允 1 拍条款重开 → 批准；台账中原版锚证 ANC-H1 仍可查。

全程只使用 Python 标准库，所有设备与记录均在离线课堂内模拟。

运行：python3 examples/handover/demo_handover.py
"""
from __future__ import annotations

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from handover.audit import audit_scene, index_records
from handover.graph import AnchorLedger, TimeGraph
from handover.interpreter import run_script_file
from handover.model import (
    APPROVED,
    CONFLICT_RETURN,
    RETURNED,
    SUPPLEMENT_REQUIRED,
    DutyRules,
    Evidence,
    Scene,
    dump_json,
    load_json,
)
from handover.signoff import SignOffLog, SignOffRecord

DATA = os.path.join(ROOT, "examples", "handover")
OUT = os.path.join(ROOT, "build", "handover")

SCRIPTS = [
    ("board_a_baseline", "SCR-B1-EXIT-BASE"),
    ("board_b_baseline", "SCR-B2-READY-BASE"),
    ("board_b_late", "SCR-B2-READY-LATE"),
    ("board_a_unconfirmed", "SCR-B1-EXIT-UNCONF"),
    ("board_b_s3_ready", "SCR-B2-READY-S3"),
]

CHECKS: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    CHECKS.append((name, bool(cond), detail))
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}" + (f" —— {detail}" if detail else ""))


def banner(title: str) -> None:
    print("\n" + "=" * 84)
    print(title)
    print("=" * 84)


def load_scene(name: str) -> Scene:
    return Scene.from_dict(load_json(os.path.join(DATA, "scenes", name)))


def load_rules(name: str) -> DutyRules:
    return DutyRules.from_dict(load_json(os.path.join(DATA, "rules", name)))


def main() -> int:
    for sub in ("records", "receipts", "reports", "supplements", "dossiers",
                "ledger", "queries"):
        os.makedirs(os.path.join(OUT, sub), exist_ok=True)

    # ------------------------------------------------------------------
    # 第 0 步：沿离线解释器领取两场虚拟板的值守任务实录与时钟回单
    # ------------------------------------------------------------------
    banner("第 0 步  两块教学板各跑一份值守演示：离线解释器领取模拟任务实录")
    records = []
    for fname, sid in SCRIPTS:
        script_path = os.path.join(DATA, "scripts", f"{fname}.json")
        run = run_script_file(script_path)
        rec_path = os.path.join(OUT, "records", f"{fname}.record.json")
        run.save(rec_path, receipt_dir=os.path.join(OUT, "receipts"))
        records.append(run.record())
        stamps = {r.point: r.local_beats for r in run.receipts}
        print(f"  {run.board_id} {run.script_id}: 服务号 {run.service_no} "
              f"回单点位拍数 {stamps}")
    idx = index_records(records)
    check("甲板基线退出=1910",
          next(r for r in records if r["script_id"] == "SCR-B1-EXIT-BASE")["receipts"][0]["local_beats"] == 1910)
    check("乙板基线就位=1990",
          next(r for r in records if r["script_id"] == "SCR-B2-READY-BASE")["receipts"][0]["local_beats"] == 1990)
    check("乙板拖后就位=2180",
          next(r for r in records if r["script_id"] == "SCR-B2-READY-LATE")["receipts"][0]["local_beats"] == 2180)
    unconf = next(r for r in records if r["script_id"] == "SCR-B1-EXIT-UNCONF")
    check("未确证下台记录 confirmed=False",
          unconf["receipts"][0]["confirmed"] is False
          and unconf["events"][-1]["confirmed"] is False)

    # 台账：S1 场次的锚证只追加台账（原版锚证留存）
    s1 = load_scene("s1_baseline.json")
    led = AnchorLedger("COLLECT-2026-1201-S1")
    led.add(s1.evidence[0])                       # ANC-H1 → revision 1
    led.save(os.path.join(OUT, "ledger", "anchor_ledger_s1.json"))
    signoffs = SignOffLog(os.path.join(OUT, "signoffs.json"))

    # ------------------------------------------------------------------
    # 第一拍：1910 / 1990 + 锚证减 79 或 78，条款允 2 拍 → 可签
    # ------------------------------------------------------------------
    banner("第一拍  旧员 1910μs 结束，新员异机 1990μs 进入；锚证校正 79/78，条款允 2 拍")
    rules2 = load_rules("clause_max2.json")
    rep1 = audit_scene(s1, rules2, records=records, ledger=led, out_dir=OUT)
    item1 = rep1.items[0]
    print(f"  原始本地差 = {item1.raw_local_diff} 拍（1990 − 1910）")
    print(f"  锚证校正 c ∈ {item1.span['c_lo']}..{item1.span['c_hi']} "
          f"（乙板读数应减 {item1.span['c_lo']} 或 {item1.span['c_hi']}）")
    print(f"  空窗可行值 = {item1.gap_values} 拍")
    print(f"  条款 max_gap={rules2.max_gap_beats}；全部可能值合格 → "
          f"结论 {item1.status}")
    dump_json(rep1.to_dict(), os.path.join(OUT, "reports", "trial1_s1_clause2.json"))
    check("第一拍结论=approved", item1.status == APPROVED, item1.status)
    check("第一拍空窗={1,2}", item1.gap_values == [1, 2], str(item1.gap_values))
    check("第一拍整班批准", rep1.overall_approved)
    signoffs.append(SignOffRecord(
        batch_id="BATCH-S1-R1", scene_id="S1", session_id=s1.session_id,
        rules_id=rules2.rule_id, decision=APPROVED,
        evidence_revision=1, evidence_ids=["ANC-H1"], pair_ids=["HO-S1-01"],
        note="第一次签收：全可能空窗 {1,2} 均满足允 2 拍条款",
        report_path="build/handover/reports/trial1_s1_clause2.json",
    ))

    # ------------------------------------------------------------------
    # 第二拍：拖后到 2180，旧条款不准签；交偏差+两张回单超出包
    # ------------------------------------------------------------------
    banner("第二拍  新机请求实际拖后，解释器就位时刻移到 2180μs；旧条款（允 2）不准签")
    s2 = load_scene("s2_late.json")
    rep2 = audit_scene(s2, rules2, records=records, out_dir=OUT)
    item2 = rep2.items[0]
    d2 = item2.exceedance_dossier
    print(f"  原始本地差 = {item2.raw_local_diff} 拍（2180 − 1910）")
    print(f"  锚证校正仍为 [78,79] → 空窗可行值 = {item2.gap_values} 拍")
    print(f"  越条款原因: {[v.code for v in item2.violations]}")
    print(f"  结论 {item2.status}；超出包 {d2['dossier_id']} 已生成")
    print(f"  超出包内落定偏差组: {d2['filed_deviation_set']['deviations']} "
          f"（钉 c={d2['filed_deviation_set']['pinned_correction']['c']}，"
          f"该落定空窗 {d2['filed_deviation_set']['gap_under_filing']} 拍）")
    for rr in d2["two_board_receipts_under_filing"]:
        print(f"    对应回单 {rr['board_id']} {rr['receipt_id']}: "
              f"本地 {rr['local_beats_reported']} − 偏差 {rr['filed_deviation_beats']} "
              f"= 共同拍 {rr['common_beats']}")
    dump_json(rep2.to_dict(), os.path.join(OUT, "reports", "trial2_s2_late_clause2.json"))
    check("第二拍结论=returned", item2.status == RETURNED, item2.status)
    check("第二拍空窗={191,192}", item2.gap_values == [191, 192], str(item2.gap_values))
    check("第二拍即使最有利端点 c=79 空窗仍=191>2",
          d2["filed_deviation_set"]["gap_under_filing"] == 191)
    check("第二拍两张回单校正为 1910/2101",
          [rr["common_beats"] for rr in d2["two_board_receipts_under_filing"]] == [1910, 2101])
    check("第二拍整班不批准", not rep2.overall_approved)

    # ------------------------------------------------------------------
    # 第三拍：回到第一次实录，班约改允 1 拍 → 也得退回
    # ------------------------------------------------------------------
    banner("第三拍  回到第一次板端实录（1910/1990），班约改允一拍 → 退回")
    rules1 = load_rules("clause_max1.json")
    rep3 = audit_scene(s1, rules1, records=records, ledger=led, out_dir=OUT)
    item3 = rep3.items[0]
    print(f"  条款 max_gap={rules1.max_gap_beats}；可行空窗仍为 {item3.gap_values}")
    print(f"  越限可能值: {[v.values for v in item3.violations if v.code == 'window_exceeded']}")
    d3 = item3.exceedance_dossier
    print(f"  超出包取最有利落定 c=79 时空窗=1 拍（恰好满足新条款），"
          f"但锚证仍允许 c=78 → 空窗 2 拍")
    print("  按“所有符合签收的可能值都合格才批准”，不能择一端放行 → 结论 "
          f"{item3.status}（退回，待交班点补锚收窄）")
    dump_json(rep3.to_dict(), os.path.join(OUT, "reports", "trial3_s1_clause1.json"))
    check("第三拍结论=returned", item3.status == RETURNED, item3.status)
    check("第三拍越限值含 2",
          any(v.code == "window_exceeded" and 2 in v.values for v in item3.violations))
    check("第三拍最有利落定空窗=1（但不构成批准）",
          d3["filed_deviation_set"]["gap_under_filing"] == 1)

    # ------------------------------------------------------------------
    # 第四拍：两条各自可行、彼此抵触的对时资料 + 未确证下台记录
    # ------------------------------------------------------------------
    banner("第四拍  同场两条各自可行却抵触的对时资料；一次未确证真正下台的记录")
    s3 = load_scene("s3_dispute.json")

    print("  先分别单验两份资料（各自都必须是可行约束）：")
    for ev in s3.evidence:
        g = TimeGraph(["B1", "B2"])
        g.add_evidence(ev)
        sol = g.solve()
        span = sol.pair_span("B1", "B2")
        gaps = sorted(1990 - 1910 - c for c in span.values)
        print(f"    {ev.evidence_id}《{ev.title}》: 相容={sol.feasible}，"
              f"c∈[{span.c_lo},{span.c_hi}]，对应空窗 {gaps}；来源 {ev.sources[0]}")
        check(f"单份资料 {ev.evidence_id} 自身可行", sol.feasible)

    rep4 = audit_scene(s3, rules2, records=records, out_dir=OUT)
    dump_json(rep4.to_dict(), os.path.join(OUT, "reports", "trial4_s3_dispute.json"))
    u_item = next(i for i in rep4.items if i.pair_id == "HO-S3-U")
    c_item = next(i for i in rep4.items if i.pair_id == "HO-S3-C")
    print(f"  交接项 HO-S3-U（未确证下台）: 结论 {u_item.status}")
    print(f"    补档单 {u_item.supplement_order['order_id']} -> "
          f"{u_item.supplement_order.get('artifact_path')}")
    print(f"  交接项 HO-S3-C（两份资料对质）: 结论 {c_item.status}")
    if c_item.conflict:
        ids = [t["evidence_id"] for t in c_item.conflict["conflicting_evidence"]]
        print(f"    负环证词指向冲突资料: {ids}")
        print(f"    处置: {c_item.conflict['action']}")
    check("未确证下台 → supplement", u_item.status == SUPPLEMENT_REQUIRED)
    check("补档单已落盘", os.path.exists(
        os.path.join(OUT, "supplements", "BUD-S3-HO-S3-U.json")))
    check("抵触资料 → conflict_return", c_item.status == CONFLICT_RETURN)
    check("冲突双方均被点名",
          set(t["evidence_id"] for t in c_item.conflict["conflicting_evidence"])
          == {"ANC-D1", "ANC-D2"})
    check("S3 整班不批准", not rep4.overall_approved)

    # ------------------------------------------------------------------
    # 第五拍：时差图 + 交班点补锚 + 持旧凭单重开 + 原版锚证可查
    # ------------------------------------------------------------------
    banner("第五拍  时差图方式：交班点补锚收窄相容域；持旧凭单按允 1 拍重开")
    supp = Evidence.from_dict(load_json(os.path.join(DATA, "scenes", "anchor_supplement_s1.json")))
    new_rev = led.add(supp)                       # ANC-SUP-02 → revision 2（只追加）
    led.save(os.path.join(OUT, "ledger", "anchor_ledger_s1.json"))
    print(f"  补锚 {supp.evidence_id} 入台账，当前修订 rev{new_rev}；"
          f"约束 {supp.constraints[0].u}-{supp.constraints[0].v} "
          f"[{supp.constraints[0].lo},{supp.constraints[0].hi}]（定值 79）")

    g_new = led.graph_as_of(["B1", "B2"], revision=2)
    sol_new = g_new.solve()
    span_new = sol_new.pair_span("B1", "B2")
    query_out = {
        "pair_id": "HO-S1-01",
        "evidence_revision": 2,
        "correction_span": span_new.to_dict(),
        "gap_span": {"g_lo": 80 - span_new.c_hi, "g_hi": 80 - span_new.c_lo,
                     "possible_gaps": [80 - c for c in span_new.values]},
        "extreme_moments_on_B1_scale": {
            "old_end_B1_local": 1910,
            "new_ready_B2_corrected": [1990 - c for c in span_new.values],
        },
    }
    dump_json(query_out, os.path.join(OUT, "queries", "HO-S1-01_after_supplement.json"))
    print(f"  补锚后图查询 HO-S1-01: c∈[{span_new.c_lo},{span_new.c_hi}]，"
          f"空窗 {query_out['gap_span']['possible_gaps']} 拍；"
          f"乙板校正后就位时刻 {query_out['extreme_moments_on_B1_scale']['new_ready_B2_corrected']}")

    # 持旧凭单重开：先查第一次签收钉住的原版锚证
    old_batch = signoffs.get("BATCH-S1-R1")
    original_evs = led.evidence_as_of(old_batch.evidence_revision)
    print(f"  持旧批次 {old_batch.batch_id} 重开：其签收钉住 evidence_revision="
          f"{old_batch.evidence_revision}，采用锚证 {old_batch.evidence_ids}")
    for ev in original_evs:
        print(f"    原版锚证 rev{ev.revision} {ev.evidence_id}《{ev.title}》")
        print(f"      原文: {ev.raw_text}")
        print(f"      来源: {'；'.join(ev.sources)}")
    check("旧批次可查且钉住 rev1", old_batch.evidence_revision == 1
          and [e.evidence_id for e in original_evs] == ["ANC-H1"])
    check("原版锚证原文仍为 79/78 两可",
          "七十九或七十八" in led.get("ANC-H1").raw_text)
    check("补锚后原版 ANC-H1 未被改写",
          [c.to_dict() for c in led.get("ANC-H1").constraints]
          == [{"u": "B1", "v": "B2", "lo": 78, "hi": 79}])

    # 用补锚后的图 + 允 1 拍条款重开 S1
    rep5 = audit_scene(s1, rules1, records=records, ledger=led, out_dir=OUT)
    item5 = rep5.items[0]
    print(f"  重开核验（条款 {rules1.rule_id} max={rules1.max_gap_beats}，"
          f"锚证修订 rev{rep5.evidence_revision}）：空窗 {item5.gap_values} → "
          f"结论 {item5.status}")
    dump_json(rep5.to_dict(), os.path.join(OUT, "reports", "trial5_reopen_clause1_after_supp.json"))
    check("补锚+重开后第一拍项按允1拍批准", item5.status == APPROVED, item5.status)
    check("补锚后空窗收敛为 [1]", item5.gap_values == [1], str(item5.gap_values))
    check("重开报告采用的证据含新旧两份",
          item5.adopted_evidence_ids == ["ANC-H1", "ANC-SUP-02"],
          str(item5.adopted_evidence_ids))
    signoffs.append(SignOffRecord(
        batch_id="BATCH-S1-R2-REOPEN", scene_id="S1", session_id=s1.session_id,
        rules_id=rules1.rule_id, decision=APPROVED,
        evidence_revision=2, evidence_ids=["ANC-H1", "ANC-SUP-02"],
        pair_ids=["HO-S1-01"], note="交班点补锚 ANC-SUP-02 收窄 c=79；持 BATCH-S1-R1 旧凭单重开",
        report_path="build/handover/reports/trial5_reopen_clause1_after_supp.json",
        reopened_from="BATCH-S1-R1",
    ))
    print(f"  签收台账已保存: {os.path.join(OUT, 'signoffs.json')}")
    print(f"  锚证台账已保存: {os.path.join(OUT, 'ledger', 'anchor_ledger_s1.json')}")

    # ------------------------------------------------------------------
    # 可查交接项总册：把五拍核验结果汇成一份索引
    # ------------------------------------------------------------------
    def _trial_entry(no, title, rep, report_rel, extra=None):
        it = rep.items[0] if rep.items else None
        entry = {
            "trial": no,
            "title": title,
            "scene_id": rep.scene_id,
            "rules_id": rep.rules["rule_id"],
            "max_gap_beats": rep.rules["max_gap_beats"],
            "pair_id": it.pair_id if it else None,
            "status": it.status if it else None,
            "gap_possible": it.gap_values if it else None,
            "violations": [v.to_dict() for v in it.violations] if it else [],
            "report": report_rel,
        }
        if extra:
            entry.update(extra)
        return entry

    register = {
        "register": "双板时钟回单 · 交班交接项总册",
        "offline_only": True,
        "strategy": "时差图（带约束来源）+ 按需查询极端时刻与端点证词；锚证只追加",
        "convention": "1 拍 = 1 μs；g = 新员开始(共同轴) − 旧员结束(共同轴)",
        "trials": [
            _trial_entry(1, "1910/1990 + 锚证78~79，条款允2 → 批准", rep1,
                         "build/handover/reports/trial1_s1_clause2.json"),
            _trial_entry(2, "就位拖后至2180，旧条款允2 → 退回并附超出包", rep2,
                         "build/handover/reports/trial2_s2_late_clause2.json",
                         {"dossier": "build/handover/dossiers/EXC-S2-HO-S2-01.json"}),
            _trial_entry(3, "第一次实录 + 班约改允1 → 退回", rep3,
                         "build/handover/reports/trial3_s1_clause1.json",
                         {"dossier": "build/handover/dossiers/EXC-S1-HO-S1-01.json"}),
            {
                "trial": 4,
                "title": "两条抵触对时资料退重签 + 未确证下台先补档",
                "scene_id": "S3",
                "report": "build/handover/reports/trial4_s3_dispute.json",
                "items": [
                    {"pair_id": i.pair_id, "status": i.status,
                     "supplement_order": i.supplement_order["order_id"] if i.supplement_order else None,
                     "conflicting_evidence": [t["evidence_id"] for t in i.conflict["conflicting_evidence"]] if i.conflict else []}
                    for i in rep4.items
                ],
            },
            _trial_entry(5, "补锚 ANC-SUP-02 定值79 + 持旧凭单按允1重开 → 批准", rep5,
                         "build/handover/reports/trial5_reopen_clause1_after_supp.json",
                         {"anchor_ledger": "build/handover/ledger/anchor_ledger_s1.json",
                          "signoff_log": "build/handover/signoffs.json",
                          "original_anchor_at_reopen": "ANC-H1@revision1"}),
        ],
    }
    dump_json(register, os.path.join(OUT, "handover_register.json"))
    print(f"  交接项总册已写: {os.path.join(OUT, 'handover_register.json')}")

    # ------------------------------------------------------------------
    # 汇总
    # ------------------------------------------------------------------
    banner("验收汇总")
    width = max(len(n) for n, _, _ in CHECKS)
    failed = 0
    for name, ok, detail in CHECKS:
        print(f"  {'✓' if ok else '✗'} {name.ljust(width)}  {detail}")
        if not ok:
            failed += 1
    print("-" * 84)
    print(f"  共 {len(CHECKS)} 项断言，失败 {failed} 项。")
    print("  产物目录: build/handover/（records 实录 / receipts 回单 / reports 报告 /")
    print("    supplements 补档单 / dossiers 超出包 / ledger 锚证台账 / queries 极值查询）")
    if failed:
        print("  演示验收未通过。")
        return 1
    print("  全部验收点通过：1910/1990 允2可签；2180 旧条款拒签；允1退回；")
    print("  抵触资料退重签；未确证下台先补档；补锚重开可批准且原版锚证可查。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
