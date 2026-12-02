"""命令行入口：interp（离线解释器）/ audit（签收核验）/ query（查具体交接极值）/ anchors（查原版锚证）。

全程离线、纯标准库。退出码：0 整班批准；2 存在退回/补档/冲突项；3 输入或解释错误。
"""
from __future__ import annotations

import argparse
import json
import sys

from .audit import audit_files, load_record_dir
from .graph import AnchorLedger, TimeGraph
from .interpreter import run_script_file
from .model import (
    APPROVED,
    CONFLICT_RETURN,
    RETURNED,
    SUPPLEMENT_REQUIRED,
    DutyRules,
    Scene,
    load_json,
)

_STATUS_CN = {
    APPROVED: "✓ 批准",
    RETURNED: "✗ 退回（空窗越条款，附超出包）",
    CONFLICT_RETURN: "✗ 退重签（对时资料互相抵触）",
    SUPPLEMENT_REQUIRED: "△ 先交补档单（缺实际服务凭联）",
    "record_mismatch": "✗ 回单与实录核验不符",
}


def _print_run(run) -> None:
    print(f"离线解释器回放脚本 {run.script_id}（{run.board_name}）")
    print(f"  场次 {run.session_id or '-'}  服务号 {run.service_no}  岗位 {run.post_id}")
    print("-" * 72)
    for e in run.events:
        extra = f"  [{e.note}]" if e.note else ""
        conf = ""
        if e.confirmed is False:
            conf = "  ⚠ 未确证真正下台/就位"
        print(f"  #{e.seq:<2} {e.op:<9s} 本地拍数={e.local_beats:>5}{conf}{extra}")
    for r in run.receipts:
        flag = "凭联确证" if r.confirmed else "凭联缺失"
        print(f"  → 时钟回单 {r.receipt_id}: {r.point}@{r.local_beats} 拍 "
              f"服务号 {r.service_no}（{flag}）")


def _cmd_interp(args) -> int:
    try:
        run = run_script_file(args.script, session_id=args.session or "")
    except Exception as exc:  # ScriptError / KeyError / json 错误
        print(f"解释器拒绝执行: {exc}", file=sys.stderr)
        return 3
    _print_run(run)
    if args.record_out:
        paths = run.save(args.record_out, args.receipt_dir)
        print(f"实录已写 {paths['record']}")
        for rid, p in paths.items():
            if rid != "record":
                print(f"回单已写 {p}")
    return 0


def _print_report(report) -> None:
    print(f"场次 {report.scene_id}《{report.scene_title}》  规则 {report.rules['rule_id']}")
    print(f"条款: 最长空窗 {report.rules['max_gap_beats']} 拍；"
          f"独占岗位不可为负={report.rules['require_nonoverlap']}；"
          f"班段 {report.rules['shift_segment'] or '未限定'}")
    print("=" * 78)
    for it in report.items:
        print(f"交接项 {it.pair_id}（岗位 {it.post_id}）  {it.label}")
        print(f"  旧端 {it.old_board} {it.old_service_no} 退出@{it._old_local}拍 "
              f"[{it.old_receipt_id}]")
        print(f"  新端 {it.new_board} {it.new_service_no} 就位@{it._new_local}拍 "
              f"[{it.new_receipt_id}]")
        print(f"  回单↔实录核验: {'通过' if it.verified else '不符'}")
        for p in it.verification_problems:
            print(f"    ✗ {p}")
        if it.span:
            s = it.span
            print(f"  锚证校正 c=d_{it.new_board}-d_{it.old_board} ∈ "
                  f"[{s['c_lo']}, {s['c_hi']}]（乙板读数应减的拍数）")
            print(f"  空窗 g=新始−旧终 = 原始差 {it.raw_local_diff} − c "
                  f"∈ [{it.gap_lo}, {it.gap_hi}] 拍；可能值 {it.gap_values}")
            lo_t = s["lower_endpoint"]["testimony"]
            hi_t = s["upper_endpoint"]["testimony"]
            print(f"  低端证词 c={s['c_lo']}: "
                  + "；".join(f"{t['evidence_id']}({t['source']})" for t in lo_t))
            print(f"  高端证词 c={s['c_hi']}: "
                  + "；".join(f"{t['evidence_id']}({t['source']})" for t in hi_t))
        for m in it.proof_missing:
            print(f"  ⚠ 缺凭联: {m['side']} {m['receipt_id']} "
                  f"服务 {m['service_no']}@{m['local_beats']}拍 —— {m['issue']}")
        if it.supplement_order:
            print(f"  → 补档单 {it.supplement_order['order_id']} "
                  f"已生成: {it.supplement_order.get('artifact_path', '(仅报告内)')}")
        if it.conflict:
            print(f"  ✗ 相容性: {it.conflict['reason']}")
            for t in it.conflict["conflicting_evidence"]:
                print(f"      冲突资料 {t['evidence_id']}《{t['evidence_title']}》"
                      f" 来源: {t['source']}")
        for v in it.violations:
            print(f"  ✗ [{v.code}] {v.message}")
        if it.exceedance_dossier:
            d = it.exceedance_dossier
            print(f"  → 超出包 {d['dossier_id']}: 落定 c={d['filed_deviation_set']['pinned_correction']['c']} "
                  f"下空窗 {d['filed_deviation_set']['gap_under_filing']} 拍；"
                  f"偏差 {d['filed_deviation_set']['deviations']}")
            print(f"    两张板端回单（按落定偏差校正）:")
            for rr in d["two_board_receipts_under_filing"]:
                print(f"      {rr['board_id']} {rr['receipt_id']} 本地{rr['local_beats_reported']} "
                      f"− 偏差{rr['filed_deviation_beats']} = 共同时 {rr['common_beats']}")
            print(f"    包文件: {d.get('artifact_path', '(仅报告内)')}")
        print(f"  结论: {_STATUS_CN.get(it.status, it.status)}")
        print("-" * 78)
    print(f"汇总: {report.counts()}  整班: {'批准' if report.overall_approved else '不予批准'}")


def _cmd_audit(args) -> int:
    try:
        report = audit_files(args.scene, args.rules,
                             record_dir=args.records_dir, out_dir=args.out_dir)
    except (FileNotFoundError, KeyError, ValueError, json.JSONDecodeError) as exc:
        print(f"核验输入有误: {exc}", file=sys.stderr)
        return 3
    _print_report(report)
    if args.json_out:
        from .model import dump_json
        dump_json(report.to_dict(), args.json_out)
        print(f"核验报告 JSON 已写 {args.json_out}")
    return 0 if report.overall_approved else 2


def _cmd_query(args) -> int:
    scene = Scene.from_dict(load_json(args.scene))
    pair = next((p for p in scene.pairs if p.pair_id == args.pair), None)
    if pair is None:
        print(f"场景 {scene.scene_id} 没有交接对 {args.pair}", file=sys.stderr)
        return 3
    old_r = scene.receipt(pair.old_receipt_id)
    new_r = scene.receipt(pair.new_receipt_id)
    boards = [b["board_id"] for b in scene.boards]
    g = TimeGraph(boards)
    g.add_evidence_list(scene.evidence)
    sol = g.solve()
    if not sol.feasible:
        print("锚证图不相容，无法查询极值；冲突资料：")
        for t in sol.conflicting_evidence():
            print(f"  - {t['evidence_id']}《{t['evidence_title']}》: {t['source']}")
        return 2
    span = sol.pair_span(old_r.board_id, new_r.board_id)
    raw = new_r.local_beats - old_r.local_beats
    out = {
        "pair_id": pair.pair_id,
        "old_end": {"board": old_r.board_id, "service_no": old_r.service_no,
                    "local_beats": old_r.local_beats},
        "new_start": {"board": new_r.board_id, "service_no": new_r.service_no,
                      "local_beats": new_r.local_beats},
        "raw_local_diff": raw,
        "correction_span": span.to_dict(),
        "gap_span": {
            "g_lo": raw - span.c_hi,
            "g_hi": raw - span.c_lo,
            "possible_gaps": list(range(raw - span.c_hi, raw - span.c_lo + 1)),
        },
        "extreme_moments_on_old_board_scale": {
            "old_end_local": old_r.local_beats,
            "new_ready_corrected_earliest": new_r.local_beats - span.c_hi,
            "new_ready_corrected_latest": new_r.local_beats - span.c_lo,
        },
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    if args.json_out:
        from .model import dump_json
        dump_json(out, args.json_out)
    return 0


def _cmd_anchors(args) -> int:
    if args.ledger:
        led = AnchorLedger.load(args.ledger)
        if args.evidence:
            ev = led.get(args.evidence)
            print(json.dumps(ev.to_dict(), ensure_ascii=False, indent=2))
            return 0
        rev = args.revision
        evs = led.evidence_as_of(rev)
        print(f"台账 {led.session_id}：当前修订 {led.revision_count}，"
              f"查看修订 {rev or led.revision_count}（含 {len(evs)} 份原版锚证）")
        for ev in evs:
            print(f"  rev{ev.revision} {ev.evidence_id} [{ev.kind}] {ev.title}")
            for c in ev.constraints:
                print(f"      约束 {c.u} vs {c.v}: [{c.lo}, {c.hi}]")
            for s in ev.sources:
                print(f"      来源: {s}")
            if ev.raw_text:
                print(f"      原文: {ev.raw_text}")
        return 0
    if args.scene:
        scene = Scene.from_dict(load_json(args.scene))
        for ev in scene.evidence:
            print(json.dumps(ev.to_dict(), ensure_ascii=False, indent=2))
        return 0
    print("请指定 --ledger 台账文件 或 --scene 场景文件", file=sys.stderr)
    return 3


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="handover",
        description="离线课堂双板时钟回单 / 交班空窗 / 锚证相容性核验（纯标准库）",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("interp", help="用离线解释器回放值守脚本，领取实录与回单")
    p.add_argument("script")
    p.add_argument("--session", default="")
    p.add_argument("--record-out")
    p.add_argument("--receipt-dir")
    p.set_defaults(func=_cmd_interp)

    p = sub.add_parser("audit", help="按场景签收包与值班条款核验全部交接项")
    p.add_argument("scene")
    p.add_argument("rules")
    p.add_argument("--records-dir", help="解释器实录目录（*.record.json）")
    p.add_argument("--out-dir", help="补档单/超出包输出目录")
    p.add_argument("--json-out", help="核验报告 JSON 输出路径")
    p.set_defaults(func=_cmd_audit)

    p = sub.add_parser("query", help="查询某个具体交接对的可行跨度、极端时刻与端点证词")
    p.add_argument("scene")
    p.add_argument("pair")
    p.add_argument("--json-out")
    p.set_defaults(func=_cmd_query)

    p = sub.add_parser("anchors", help="查看台账中某修订版的原版锚证（补锚/重开可查）")
    p.add_argument("--ledger")
    p.add_argument("--scene")
    p.add_argument("--revision", type=int)
    p.add_argument("--evidence")
    p.set_defaults(func=_cmd_anchors)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
