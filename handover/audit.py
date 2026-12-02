"""交班核验：回单↔实录核验、时差图求解、条款逐项判定与补档/超出包生成。

判定顺序（与题目流程一致）：

1. **核验凭联**：每张回单必须能在离线解释器实录中按服务号/点位/本地拍数对上，
   且该端确证实际服务；缺一端 → 生成补档单（``supplement``），先补档再签收；
2. **相容性**：整场锚证必须在同一张时差图上存在一组共同相容的整数偏差；
   否则对时材料互相抵触 → ``conflict_return``，退重签并指出冲突证据；
3. **全可能值条款**：对每个交接对求空窗可行整数区间，要求其中**每一个**值都
   满足“独占岗位不可为负（不重值）”“不超过最长交接空窗”“落在当期班段”；
   全部满足才 ``approved``；否则 ``returned`` 并出具超出包
   （一组符合当前锚证的落定偏差 + 对应的两张板端回单 + 两端证词）。
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any

from .graph import PairSpan, TimeGraph
from .interpreter import verify_receipt_against_record
from .model import (
    APPROVED,
    CONFLICT_RETURN,
    RETURNED,
    SUPPLEMENT_REQUIRED,
    RECORD_MISMATCH,
    DutyRules,
    Receipt,
    Scene,
    dump_json,
)


# ---------------------------------------------------------------------------
# 实录索引
# ---------------------------------------------------------------------------

def index_records(records: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """按 script_id 与 receipt_id 建立解释器实录索引。"""
    idx: dict[str, dict[str, Any]] = {}
    for rec in records:
        if rec.get("script_id"):
            idx[f"script:{rec['script_id']}"] = rec
        for r in rec.get("receipts", []):
            idx[f"receipt:{r['receipt_id']}"] = rec
        for ev in rec.get("events", []):
            if ev.get("receipt_id"):
                idx[f"receipt:{ev['receipt_id']}"] = rec
    return idx


def load_record_dir(record_dir: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not record_dir or not os.path.isdir(record_dir):
        return out
    for name in sorted(os.listdir(record_dir)):
        if name.endswith(".record.json") or name.endswith(".json"):
            p = os.path.join(record_dir, name)
            try:
                with open(p, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
            except (json.JSONDecodeError, OSError):
                continue
            if isinstance(data, dict) and "events" in data and "board_id" in data:
                out.append(data)
    return out


def find_record(receipt: Receipt, idx: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    if receipt.receipt_id and f"receipt:{receipt.receipt_id}" in idx:
        return idx[f"receipt:{receipt.receipt_id}"]
    if receipt.record_ref and "#" in receipt.record_ref:
        sid = receipt.record_ref.split("#", 1)[0]
        if f"script:{sid}" in idx:
            return idx[f"script:{sid}"]
    return None


# ---------------------------------------------------------------------------
# 结果结构
# ---------------------------------------------------------------------------

@dataclass
class Violation:
    code: str
    message: str
    values: list[int] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "values": self.values}


@dataclass
class PairReport:
    pair_id: str
    post_id: str
    label: str
    old_receipt_id: str
    new_receipt_id: str
    old_service_no: str
    new_service_no: str
    old_board: str
    new_board: str
    status: str
    verified: bool
    verification_problems: list[str]
    proof_missing: list[dict[str, Any]]
    raw_local_diff: int | None
    span: dict[str, Any] | None
    gap_lo: int | None
    gap_hi: int | None
    gap_values: list[int]
    violations: list[Violation]
    conflict: dict[str, Any] | None
    supplement_order: dict[str, Any] | None
    exceedance_dossier: dict[str, Any] | None
    adopted_evidence_ids: list[str]

    @property
    def approved(self) -> bool:
        return self.status == APPROVED

    def to_dict(self) -> dict[str, Any]:
        return {
            "pair_id": self.pair_id,
            "post_id": self.post_id,
            "label": self.label,
            "status": self.status,
            "approved": self.approved,
            "verified": self.verified,
            "verification_problems": self.verification_problems,
            "proof_missing": self.proof_missing,
            "old_end": {
                "receipt_id": self.old_receipt_id,
                "board_id": self.old_board,
                "service_no": self.old_service_no,
                "local_beats": self._old_local,
            },
            "new_start": {
                "receipt_id": self.new_receipt_id,
                "board_id": self.new_board,
                "service_no": self.new_service_no,
                "local_beats": self._new_local,
            },
            "raw_local_diff_beats": self.raw_local_diff,
            "gap_feasible_span": (
                None if self.gap_lo is None else {
                    "g_lo": self.gap_lo, "g_hi": self.gap_hi,
                    "possible_gaps": self.gap_values,
                    "unit": "拍（1拍=1μs，共同时间轴：新员开始−旧员结束）",
                }
            ),
            "correction_span": self.span,
            "violations": [v.to_dict() for v in self.violations],
            "conflict": self.conflict,
            "supplement_order": self.supplement_order,
            "exceedance_dossier": self.exceedance_dossier,
            "adopted_evidence_ids": self.adopted_evidence_ids,
        }

    # 由 audit 内部回填的本地拍数（to_dict 用）
    _old_local: int = 0
    _new_local: int = 0


@dataclass
class AuditReport:
    scene_id: str
    scene_title: str
    session_id: str
    rules: dict[str, Any]
    graph_feasible: bool
    graph_conflict: dict[str, Any] | None
    items: list[PairReport]
    evidence_revision: int | None = None

    @property
    def overall_approved(self) -> bool:
        return bool(self.items) and all(i.approved for i in self.items)

    def counts(self) -> dict[str, int]:
        c: dict[str, int] = {}
        for i in self.items:
            c[i.status] = c.get(i.status, 0) + 1
        return c

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.overall_approved,
            "scene_id": self.scene_id,
            "scene_title": self.scene_title,
            "session_id": self.session_id,
            "rules": self.rules,
            "evidence_revision": self.evidence_revision,
            "graph_feasible": self.graph_feasible,
            "graph_conflict": self.graph_conflict,
            "counts": self.counts(),
            "overall": APPROVED if self.overall_approved else "not_approved",
            "handover_items": [i.to_dict() for i in self.items],
        }


# ---------------------------------------------------------------------------
# 补档单 / 超出包
# ---------------------------------------------------------------------------

def build_supplement_order(scene: Scene, pair, missing: list[dict[str, Any]],
                           out_dir: str | None = None) -> dict[str, Any]:
    order_id = f"BUD-{scene.scene_id}-{pair.pair_id}"
    order = {
        "order_id": order_id,
        "type": "补档单（缺一端实际服务凭联）",
        "scene_id": scene.scene_id,
        "session_id": scene.session_id,
        "pair_id": pair.pair_id,
        "post_id": pair.post_id,
        "issued_by": "handover.audit（离线课堂值班核验）",
        "offline_only": True,
        "missing_ends": missing,
        "requirement": (
            "缺一端的实际服务凭联：请先补交该端真实服务/下台（或就位）确认凭联，"
            "经离线解释器实录与服务号核验后重新签收；本交接项在补档完成前不得批准。"
        ),
        "status": "open",
    }
    if out_dir:
        path = os.path.join(out_dir, "supplements", f"{order_id}.json")
        dump_json(order, path)
        order["artifact_path"] = path
    return order


def _normalized_receipt(r: Receipt, d: dict[str, int]) -> dict[str, Any]:
    dev = d[r.board_id]
    return {
        "receipt_id": r.receipt_id,
        "board_id": r.board_id,
        "service_no": r.service_no,
        "role": r.role,
        "point": r.point,
        "local_beats_reported": r.local_beats,
        "filed_deviation_beats": dev,
        "common_beats": r.local_beats - dev,
        "confirmed": r.confirmed,
        "note": r.note,
    }


def build_exceedance_dossier(scene: Scene, pair, old_r: Receipt, new_r: Receipt,
                             span: PairSpan, gap_lo: int, gap_hi: int,
                             violations: list[Violation],
                             solve_result, out_dir: str | None = None,
                             tag: str = "") -> dict[str, Any]:
    """生成“一组符合当前锚证的偏差 + 对应的两张板端回单”超出包。

    落定偏差取可行域中对窗口最有利的端点 ``c = c_hi``（即空窗最小端），
    用带等式钉扎的差分约束求出整场全部板的一组共同整数偏差；该申报只是
    超出案要求随附的落定材料，**不改变“所有可能值合格才批准”的签收标准**。
    """
    u, v = old_r.board_id, new_r.board_id
    c_filed = span.c_hi
    deviations = solve_result.assignment(fixed={(u, v): c_filed})
    # 偏差绝对值有任意零点（时差图只约束差）；把旧端板校准轴归零，
    # 两张回单的“本地−偏差=共同拍”即可直接读作值班轴时刻。
    gauge = deviations[u]
    deviations = {b: d - gauge for b, d in deviations.items()}
    gap_filed = (new_r.local_beats - old_r.local_beats) - c_filed

    dossier = {
        "dossier_id": f"EXC-{scene.scene_id}-{pair.pair_id}{('-'+tag) if tag else ''}",
        "type": "交接超出包：落定偏差申报 + 两张板端回单",
        "scene_id": scene.scene_id,
        "session_id": scene.session_id,
        "pair_id": pair.pair_id,
        "post_id": pair.post_id,
        "offline_only": True,
        "current_anchor_evidence_ids": [e.evidence_id for e in scene.evidence],
        "feasible_correction_span": span.to_dict(),
        "feasible_gap_span": {"g_lo": gap_lo, "g_hi": gap_hi},
        "clause_violations": [v.to_dict() for v in violations],
        "filed_deviation_set": {
            "convention": "d_b 为板钟恒定整数偏差；本地读数 L = 共同时间 T + d_b",
            "deviations": deviations,
            "pinned_correction": {
                "c": c_filed,
                "relation": f"c = d_{v} - d_{u} = 新板 {v} 当地读数应减拍数",
            },
            "gap_under_filing": gap_filed,
            "filing_is_new_anchor": False,
            "note": "该落定组只从当前锚证可行域中取一个端点，不是新的对时锚证；"
                    "锚证仍允许跨度内其他值时，整班批准仍按全可能值规则判定。",
        },
        "two_board_receipts_under_filing": [
            _normalized_receipt(old_r, deviations),
            _normalized_receipt(new_r, deviations),
        ],
        "endpoint_testimony_summary": {
            "c_hi": span.upper_witness.testimonies(),
            "c_lo": span.lower_witness.testimonies(),
        },
    }
    if out_dir:
        path = os.path.join(out_dir, "dossiers", f"{dossier['dossier_id']}.json")
        dump_json(dossier, path)
        dossier["artifact_path"] = path
    return dossier


# ---------------------------------------------------------------------------
# 主核验
# ---------------------------------------------------------------------------

def audit_scene(
    scene: Scene,
    rules: DutyRules,
    records: list[dict[str, Any]] | None = None,
    ledger: AnchorLedger | None = None,
    evidence_revision: int | None = None,
    out_dir: str | None = None,
) -> AuditReport:
    idx = index_records(records or [])

    # 整场一张时差图：所有交接对共用同一组共同相容偏差
    boards = [b["board_id"] for b in scene.boards] or sorted(
        {r.board_id for r in scene.receipts}
    )
    if ledger is not None:
        graph = ledger.graph_as_of(boards, evidence_revision)
        rev = ledger.revision_count if evidence_revision is None else evidence_revision
        adopted_ids = [e.evidence_id for e in ledger.evidence_as_of(rev)]
    else:
        graph = TimeGraph(boards)
        graph.add_evidence_list(scene.evidence)
        rev = evidence_revision
        adopted_ids = [e.evidence_id for e in scene.evidence]
    solve = graph.solve()

    conflict_dict: dict[str, Any] | None = None
    if not solve.feasible:
        conflict_dict = {
            "reason": "同场对时资料不存在一组共同相容的整数偏差（约束图含负环）",
            "conflicting_evidence": solve.conflicting_evidence(),
            "action": "互相抵触的对时材料应退重签",
        }

    items: list[PairReport] = []
    for pair in scene.pairs:
        old_r = scene.receipt(pair.old_receipt_id)
        new_r = scene.receipt(pair.new_receipt_id)

        # 1) 回单 ↔ 实录核验
        problems: list[str] = []
        rec_o = find_record(old_r, idx)
        rec_n = find_record(new_r, idx)
        if records:
            if rec_o is None:
                problems.append(f"旧端回单 {old_r.receipt_id} 找不到对应离线解释器实录")
            else:
                problems += [f"[旧端] {p}" for p in verify_receipt_against_record(old_r, rec_o)]
            if rec_n is None:
                problems.append(f"新端回单 {new_r.receipt_id} 找不到对应离线解释器实录")
            else:
                problems += [f"[新端] {p}" for p in verify_receipt_against_record(new_r, rec_n)]
        verified = not problems

        # 2) 两端实际服务凭联
        proof_missing: list[dict[str, Any]] = []
        for r, side in ((old_r, "旧员结束"), (new_r, "新员就位")):
            if not r.confirmed:
                proof_missing.append({
                    "receipt_id": r.receipt_id,
                    "board_id": r.board_id,
                    "service_no": r.service_no,
                    "point": r.point,
                    "local_beats": r.local_beats,
                    "side": side,
                    "issue": r.note or f"{side}记录存在但未确证真正实际服务",
                })

        base = PairReport(
            pair_id=pair.pair_id, post_id=pair.post_id, label=pair.label,
            old_receipt_id=old_r.receipt_id, new_receipt_id=new_r.receipt_id,
            old_service_no=old_r.service_no, new_service_no=new_r.service_no,
            old_board=old_r.board_id, new_board=new_r.board_id,
            status=APPROVED, verified=verified, verification_problems=problems,
            proof_missing=proof_missing, raw_local_diff=None,
            span=None, gap_lo=None, gap_hi=None, gap_values=[],
            violations=[], conflict=None, supplement_order=None,
            exceedance_dossier=None,
            adopted_evidence_ids=adopted_ids,
        )
        base._old_local = old_r.local_beats
        base._new_local = new_r.local_beats

        if problems:
            base.status = RECORD_MISMATCH
            base.violations.append(Violation(
                "record_mismatch", "回单与离线解释器实录核验不符：" + "；".join(problems)))
            items.append(base)
            continue

        if proof_missing:
            base.status = SUPPLEMENT_REQUIRED
            base.supplement_order = build_supplement_order(
                scene, pair, proof_missing, out_dir)
            items.append(base)
            continue

        # 3) 相容性（整场图已解）
        if not solve.feasible:
            base.status = CONFLICT_RETURN
            base.conflict = conflict_dict
            items.append(base)
            continue

        # 4) 求该交接对的校正/空窗可行跨度
        span = solve.pair_span(old_r.board_id, new_r.board_id)
        raw_diff = new_r.local_beats - old_r.local_beats
        g_lo = raw_diff - span.c_hi
        g_hi = raw_diff - span.c_lo
        gap_values = list(range(g_lo, g_hi + 1))
        base.raw_local_diff = raw_diff
        base.span = span.to_dict()
        base.gap_lo = g_lo
        base.gap_hi = g_hi
        base.gap_values = gap_values

        violations: list[Violation] = []
        exclusive = rules.require_nonoverlap and scene.post_exclusive(pair.post_id)
        if exclusive and g_lo < 0:
            bad = [g for g in gap_values if g < 0]
            violations.append(Violation(
                "negative_gap_overlap",
                f"独占岗位 {pair.post_id} 要求新旧班不重值：可行空窗含负值 {bad}，"
                f"即存在新员先于旧员结束的重叠可能",
                bad,
            ))
        if g_hi > rules.max_gap_beats:
            bad = [g for g in gap_values if g > rules.max_gap_beats]
            violations.append(Violation(
                "window_exceeded",
                f"最长交接空窗条款允 {rules.max_gap_beats} 拍，而签收锚证下可行空窗 "
                f"[{g_lo},{g_hi}] 含越限值 {bad}（全部可能值合格才批准）",
                bad,
            ))
        if rules.shift_segment is not None:
            seg_lo, seg_hi = rules.shift_segment
            # 以旧板尺度为值班轴（c 已把新板读数校正到旧板尺度）
            moments = [old_r.local_beats] + [new_r.local_beats - c for c in span.values]
            out_of_seg = [m for m in moments if m < seg_lo or m >= seg_hi]
            if out_of_seg:
                violations.append(Violation(
                    "outside_shift_segment",
                    f"交接时刻 {sorted(set(out_of_seg))} 落在当期班段 "
                    f"[{seg_lo},{seg_hi}) 之外", out_of_seg,
                ))

        base.violations = violations
        if violations:
            base.status = RETURNED
            base.exceedance_dossier = build_exceedance_dossier(
                scene, pair, old_r, new_r, span, g_lo, g_hi,
                violations, solve, out_dir=out_dir,
            )
        else:
            base.status = APPROVED
        items.append(base)

    return AuditReport(
        scene_id=scene.scene_id, scene_title=scene.title,
        session_id=scene.session_id, rules=rules.to_dict(),
        graph_feasible=solve.feasible, graph_conflict=conflict_dict,
        items=items, evidence_revision=rev,
    )


def audit_files(scene_path: str, rules_path: str, record_dir: str | None = None,
                out_dir: str | None = None) -> AuditReport:
    from .model import Scene, load_json

    scene = Scene.from_dict(load_json(scene_path))
    rules = DutyRules.from_dict(load_json(rules_path))
    records = load_record_dir(record_dir) if record_dir else None
    return audit_scene(scene, rules, records=records, out_dir=out_dir)
