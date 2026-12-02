"""离线值守演示解释器：在虚拟教学板上回放一份值守脚本，领取模拟任务实录。

纯标准库、确定性、全程离线。脚本是一串带本地拍数语义的步骤：

* ``tick N``           板钟前进 N 拍（μs），可带 note；
* ``request``          新机/服务请求到达，记录当前本地拍数；
* ``delay N``          实际拖后 N 拍（课堂注入），板钟前进并留下拖后记录；
* ``rollcall``         点名同锚 marker（``anchor_id``），记录双板同锚对读时刻；
* ``ready``            新员就位 / 两端就绪，生成一张 ``ready`` 时钟回单；
* ``exit``             旧员结束服务，生成一张 ``exit`` 时钟回单；
  ``confirmed=false`` 表示只报了退出、但没有确证真正下台的实际服务凭联。

解释器只负责按脚本忠实地报出**板端本地拍数**与服务号；偏差相容性由
``handover.graph`` 依据签收锚证另行核验，解释器内部的模拟底牌（若脚本给了
``clock.deviation_truth``）不会进入回单与核验结论。
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any

from .model import Receipt, dump_json

# 需要生成回单的里程碑操作
_RECEIPT_OPS = {"ready", "exit"}


class ScriptError(Exception):
    pass


@dataclass
class RunEvent:
    seq: int
    op: str
    local_beats: int
    service_no: str
    note: str = ""
    anchor_id: str = ""
    confirmed: bool | None = None
    receipt_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "op": self.op,
            "local_beats": self.local_beats,
            "service_no": self.service_no,
            "note": self.note,
            **({"anchor_id": self.anchor_id} if self.anchor_id else {}),
            **({"confirmed": self.confirmed} if self.confirmed is not None else {}),
            **({"receipt_id": self.receipt_id} if self.receipt_id else {}),
        }


@dataclass
class DutyRun:
    script_id: str
    board_id: str
    board_name: str
    session_id: str
    service_no: str
    member: str
    post_id: str
    role: str
    events: list[RunEvent] = field(default_factory=list)
    receipts: list[Receipt] = field(default_factory=list)
    final_local_beats: int = 0
    offline: bool = True

    def record(self) -> dict[str, Any]:
        """模拟任务实录（解释器输出）。"""
        return {
            "ok": True,
            "tool": "handover.interpreter",
            "offline": True,
            "script_id": self.script_id,
            "session_id": self.session_id,
            "board_id": self.board_id,
            "board_name": self.board_name,
            "service_no": self.service_no,
            "member": self.member,
            "post_id": self.post_id,
            "role": self.role,
            "final_local_beats": self.final_local_beats,
            "events": [e.to_dict() for e in self.events],
            "receipts": [r.to_dict() for r in self.receipts],
        }

    def save(self, record_path: str, receipt_dir: str | None = None) -> dict[str, str]:
        """写实录；每张回单另写一份板端回单文件，返回路径映射。"""
        dump_json(self.record(), record_path)
        paths = {"record": record_path}
        if receipt_dir:
            os.makedirs(receipt_dir, exist_ok=True)
            for r in self.receipts:
                p = os.path.join(receipt_dir, f"{r.receipt_id}.receipt.json")
                dump_json(r.to_dict(), p)
                paths[r.receipt_id] = p
        return paths


def run_script(script: dict[str, Any], session_id: str = "") -> DutyRun:
    """执行一份值守脚本，返回实录与回单。"""
    try:
        board_id = script["board_id"]
        script_id = script.get("script_id", f"SCR-{board_id}")
        svc = script.get("service", {})
        service_no = svc["service_no"]
        post_id = svc.get("post_id", "")
        role = svc.get("role", "")
    except KeyError as exc:
        raise ScriptError(f"脚本缺少必需字段: {exc}") from exc

    clock = script.get("clock", {})
    t = int(clock.get("initial_beats", 0))
    run = DutyRun(
        script_id=script_id,
        board_id=board_id,
        board_name=script.get("board_name", board_id),
        session_id=session_id or script.get("session_id", ""),
        service_no=service_no,
        member=svc.get("member", ""),
        post_id=post_id,
        role=role,
    )

    for raw in script.get("steps", []):
        op = raw.get("op")
        if op is None:
            raise ScriptError(f"{script_id}: 存在没有 op 的步骤: {raw}")
        note = raw.get("note", "")
        if op == "tick":
            t += int(raw["beats"])
        elif op == "delay":
            beats = int(raw["beats"])
            t += beats
            run.events.append(RunEvent(
                seq=len(run.events), op="delay", local_beats=t,
                service_no=service_no,
                note=note or f"实际拖后 {beats} 拍",
            ))
            continue
        elif op in ("request", "rollcall"):
            ev = RunEvent(
                seq=len(run.events), op=op, local_beats=t,
                service_no=service_no, note=note,
                anchor_id=raw.get("anchor_id", ""),
            )
            run.events.append(ev)
            continue
        elif op in _RECEIPT_OPS:
            confirmed = bool(raw.get("confirmed", True))
            rid = raw.get("receipt_id") or f"RCP-{board_id}-{op.upper()}-{len(run.receipts) + 1}"
            ev = RunEvent(
                seq=len(run.events), op=op, local_beats=t,
                service_no=service_no, note=note, confirmed=confirmed,
                receipt_id=rid,
            )
            run.events.append(ev)
            run.receipts.append(Receipt(
                receipt_id=rid,
                board_id=board_id,
                service_no=service_no,
                post_id=post_id,
                role=role if role else ("old_exit" if op == "exit" else "new_ready"),
                point=op,
                local_beats=t,
                confirmed=confirmed,
                board_name=run.board_name,
                member=run.member,
                record_ref=f"{script_id}#{ev.seq}:{op}",
                note=note,
            ))
        else:
            raise ScriptError(f"{script_id}: 未知操作 {op!r}")

    run.final_local_beats = t
    return run


def load_script(path: str) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def run_script_file(path: str, session_id: str = "") -> DutyRun:
    return run_script(load_script(path), session_id=session_id)


def verify_receipt_against_record(receipt: Receipt, record: dict[str, Any]) -> list[str]:
    """核验一张回单与离线解释器实录：服务号一致、点位本地拍数一致、板号一致。

    返回问题列表；空列表表示核验通过。
    """
    problems: list[str] = []
    if receipt.board_id != record.get("board_id"):
        problems.append(
            f"回单 {receipt.receipt_id} 板号 {receipt.board_id} 与实录板号 "
            f"{record.get('board_id')} 不一致"
        )
    if receipt.service_no != record.get("service_no"):
        problems.append(
            f"回单 {receipt.receipt_id} 服务号 {receipt.service_no} 与实录服务号 "
            f"{record.get('service_no')} 不一致"
        )
    match = [
        e for e in record.get("events", [])
        if e.get("op") == receipt.point and e.get("receipt_id") == receipt.receipt_id
    ]
    if not match:
        # 退化为按服务号+点位+拍数匹配
        match = [
            e for e in record.get("events", [])
            if e.get("op") == receipt.point
            and e.get("service_no") == receipt.service_no
            and int(e.get("local_beats", -1)) == receipt.local_beats
        ]
    if not match:
        problems.append(
            f"回单 {receipt.receipt_id} 的 {receipt.point}@{receipt.local_beats} "
            f"在实录 {record.get('script_id')} 中找不到对应里程碑"
        )
    else:
        ev = match[0]
        if int(ev["local_beats"]) != receipt.local_beats:
            problems.append(
                f"回单 {receipt.receipt_id} 报出 {receipt.local_beats} 拍，"
                f"实录为 {ev['local_beats']} 拍"
            )
        if receipt.confirmed != bool(ev.get("confirmed", True)):
            problems.append(
                f"回单 {receipt.receipt_id} 确证状态 {receipt.confirmed} 与实录 "
                f"{ev.get('confirmed', True)} 不一致"
            )
    return problems
