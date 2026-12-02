"""handover —— 离线课堂内的双板时钟回单与交班空窗核验工具。

全部模拟只在离线课堂内进行：不访问网络、不触碰真实设备。

核心约定（整场不变）：

* 每块教学板的表有一个**恒定且整数**的小偏差 ``d_b``（单位：拍，1 拍 = 1 μs），
  本地读数与共同参考时的关系为 ``L_b = T + d_b``；
* 两张板端回单分别报出旧员结束（甲板 ``B1`` 的 ``exit`` 本地拍数）与
  新员就位（异机乙板 ``B2`` 的 ``ready`` 本地拍数）；
* 签收锚证以整数区间给出两板偏差差 ``c = d_B2 - d_B1``，即“乙板当地读数
  校正到甲板尺度所需减去的拍数”；
* 交接空窗（共同时间轴）为
  ``g = (L_ready - L_exit) - c``，
  空窗可能值因此是一个整数区间；
* 只有**所有符合签收锚证的可能空窗值**都满足值班条款（岗位不重值故不可为负、
  不超过允许最长交接空窗、落在当期班段内），整班才批准。

本包采用题目允许的**时差图**方案：锚证是带来源的有向约束边，极值时刻与端点
证词在值班员查询具体交接点时才沿图求解；锚证只追加、不覆盖，交班点补锚与
持旧凭单重开都能取回所采用的原版锚证。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

# 核验结论
APPROVED = "approved"                  # 全部可能值合格，整班批准
RETURNED = "returned"                  # 有空窗值越出条款，退回（附超出包）
CONFLICT_RETURN = "conflict_return"    # 对时资料互相抵触、无共同相容偏差，退重签
SUPPLEMENT_REQUIRED = "supplement"     # 缺一端实际服务凭联，先交补档单
RECORD_MISMATCH = "record_mismatch"    # 回单与离线解释器实录核验不符

# 回单点位
POINT_EXIT = "exit"                    # 旧员结束服务
POINT_READY = "ready"                  # 新员进入岗位 / 就绪


@dataclass(frozen=True)
class Constraint:
    """一条整数时差约束：``lo <= d_v - d_u <= hi``（拍）。"""

    u: str
    v: str
    lo: int
    hi: int

    def __post_init__(self) -> None:
        if not isinstance(self.lo, int) or not isinstance(self.hi, int):
            raise ValueError("时差约束端点必须是整数拍")
        if self.lo > self.hi:
            raise ValueError(f"时差约束区间倒置: [{self.lo}, {self.hi}]")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Constraint":
        return cls(u=d["u"], v=d["v"], lo=int(d["lo"]), hi=int(d["hi"]))


@dataclass
class Evidence:
    """一份对时资料 / 锚证（勘验时差范围、点名同锚、交班点补锚等）。

    ``sources`` 保留可查的来源描述（勘验单号、点名同锚记录、补锚单等）；
    ``raw_text`` 保留证书原文措辞，例如“后者的当地读数应减七十九或七十八”。
    证据进入台账后获得单调 ``revision``，且内容不可变。
    """

    evidence_id: str
    kind: str                       # survey_range / rollcall / supplement / filing_anchor
    title: str
    constraints: list[Constraint]
    sources: list[str] = field(default_factory=list)
    raw_text: str = ""
    signed: bool = True
    revision: int | None = None      # 由 AnchorLedger 分配
    added_note: str = ""

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["constraints"] = [c.to_dict() if isinstance(c, Constraint) else c
                            for c in self.constraints]
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Evidence":
        return cls(
            evidence_id=d["evidence_id"],
            kind=d.get("kind", "survey_range"),
            title=d.get("title", ""),
            constraints=[Constraint.from_dict(c) for c in d.get("constraints", [])],
            sources=list(d.get("sources", [])),
            raw_text=d.get("raw_text", ""),
            signed=bool(d.get("signed", True)),
            revision=d.get("revision"),
            added_note=d.get("added_note", ""),
        )


@dataclass
class Receipt:
    """一张板端时钟回单：服务号 + 就绪/退出时报出的本地拍数。"""

    receipt_id: str
    board_id: str
    service_no: str
    post_id: str
    role: str                      # old_exit / new_ready
    point: str                     # exit / ready
    local_beats: int
    confirmed: bool = True         # 该端是否确证实际服务（真正下台 / 真正就位）
    board_name: str = ""
    member: str = ""
    record_ref: str = ""           # 离线解释器实录中的定位（文件#事件序号）
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Receipt":
        return cls(
            receipt_id=d["receipt_id"],
            board_id=d["board_id"],
            service_no=d["service_no"],
            post_id=d["post_id"],
            role=d.get("role", ""),
            point=d["point"],
            local_beats=int(d["local_beats"]),
            confirmed=bool(d.get("confirmed", True)),
            board_name=d.get("board_name", ""),
            member=d.get("member", ""),
            record_ref=d.get("record_ref", ""),
            note=d.get("note", ""),
        )


@dataclass
class DutyRules:
    """值班处条款：当期班段、不得同时占用的岗位、允许的最长交接空窗。"""

    rule_id: str
    max_gap_beats: int
    shift_id: str = ""
    shift_segment: tuple[int, int] | None = None   # 共同时间轴上的[起,止)班段
    require_nonoverlap: bool = True                 # 独占岗位：空窗不可为负
    exclusive_posts: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not isinstance(self.max_gap_beats, int) or self.max_gap_beats < 0:
            raise ValueError("最长交接空窗必须是非负整数拍")
        if self.shift_segment is not None:
            lo, hi = self.shift_segment
            if lo > hi:
                raise ValueError("班段区间倒置")

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "max_gap_beats": self.max_gap_beats,
            "shift_id": self.shift_id,
            "shift_segment": list(self.shift_segment) if self.shift_segment else None,
            "require_nonoverlap": self.require_nonoverlap,
            "exclusive_posts": list(self.exclusive_posts),
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "DutyRules":
        seg = d.get("shift_segment")
        return cls(
            rule_id=d["rule_id"],
            max_gap_beats=int(d["max_gap_beats"]),
            shift_id=d.get("shift_id", ""),
            shift_segment=tuple(seg) if seg else None,
            require_nonoverlap=bool(d.get("require_nonoverlap", True)),
            exclusive_posts=list(d.get("exclusive_posts", [])),
        )


@dataclass
class HandoverPair:
    """一对交接点：旧员退出回单 + 新员就位回单（同一岗位）。"""

    pair_id: str
    post_id: str
    old_receipt_id: str
    new_receipt_id: str
    label: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "HandoverPair":
        return cls(
            pair_id=d["pair_id"],
            post_id=d["post_id"],
            old_receipt_id=d["old_receipt_id"],
            new_receipt_id=d["new_receipt_id"],
            label=d.get("label", ""),
        )


@dataclass
class Scene:
    """一场值守演示的签收包：两块板、回单、对时资料、交接对与班段/岗位登记。"""

    scene_id: str
    title: str
    session_id: str
    boards: list[dict[str, str]]
    receipts: list[Receipt]
    evidence: list[Evidence]
    pairs: list[HandoverPair]
    shift: dict[str, Any] = field(default_factory=dict)
    posts: list[dict[str, Any]] = field(default_factory=list)
    note: str = ""

    def receipt(self, rid: str) -> Receipt:
        for r in self.receipts:
            if r.receipt_id == rid:
                return r
        raise KeyError(f"场景 {self.scene_id} 中找不到回单 {rid}")

    def post_exclusive(self, post_id: str) -> bool:
        for p in self.posts:
            if p.get("post_id") == post_id:
                return bool(p.get("exclusive", True))
        return True  # 教学交接岗默认独占

    def to_dict(self) -> dict[str, Any]:
        return {
            "scene_id": self.scene_id,
            "title": self.title,
            "session_id": self.session_id,
            "boards": self.boards,
            "shift": self.shift,
            "posts": self.posts,
            "note": self.note,
            "receipts": [r.to_dict() for r in self.receipts],
            "evidence": [e.to_dict() for e in self.evidence],
            "pairs": [p.to_dict() for p in self.pairs],
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Scene":
        return cls(
            scene_id=d["scene_id"],
            title=d.get("title", ""),
            session_id=d.get("session_id", ""),
            boards=list(d.get("boards", [])),
            receipts=[Receipt.from_dict(r) for r in d.get("receipts", [])],
            evidence=[Evidence.from_dict(e) for e in d.get("evidence", [])],
            pairs=[HandoverPair.from_dict(p) for p in d.get("pairs", [])],
            shift=dict(d.get("shift", {})),
            posts=list(d.get("posts", [])),
            note=d.get("note", ""),
        )


def load_json(path: str) -> dict[str, Any]:
    import json

    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def dump_json(obj: Any, path: str) -> None:
    import json
    import os

    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
