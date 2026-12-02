"""签收批次台账：把某次签收采用的锚证修订号与证据清单钉死。

持旧凭单重开封定旧班时，仅凭回单不够，还要能查到**当时采用的原版锚证**。
``AnchorLedger`` 只追加、不改写；``SignOffLog`` 记录每个批次采用的
``evidence_revision`` 与证据 id，重开时按修订号取回原版锚证全文。
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any

from .model import dump_json, load_json


@dataclass
class SignOffRecord:
    batch_id: str
    scene_id: str
    session_id: str
    rules_id: str
    decision: str                      # approved / returned / conflict_return / supplement
    evidence_revision: int | None
    evidence_ids: list[str]
    pair_ids: list[str]
    note: str = ""
    report_path: str = ""
    reopened_from: str = ""            # 若为重开，记录原批次号

    def to_dict(self) -> dict[str, Any]:
        return {
            "batch_id": self.batch_id,
            "scene_id": self.scene_id,
            "session_id": self.session_id,
            "rules_id": self.rules_id,
            "decision": self.decision,
            "evidence_revision": self.evidence_revision,
            "evidence_ids": list(self.evidence_ids),
            "pair_ids": list(self.pair_ids),
            "note": self.note,
            "report_path": self.report_path,
            "reopened_from": self.reopened_from,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "SignOffRecord":
        return cls(
            batch_id=d["batch_id"], scene_id=d["scene_id"],
            session_id=d.get("session_id", ""), rules_id=d.get("rules_id", ""),
            decision=d.get("decision", ""),
            evidence_revision=d.get("evidence_revision"),
            evidence_ids=list(d.get("evidence_ids", [])),
            pair_ids=list(d.get("pair_ids", [])),
            note=d.get("note", ""), report_path=d.get("report_path", ""),
            reopened_from=d.get("reopened_from", ""),
        )


class SignOffLog:
    def __init__(self, path: str):
        self.path = path
        self._records: dict[str, SignOffRecord] = {}
        if os.path.exists(path):
            data = load_json(path)
            for d in data.get("signoffs", []):
                rec = SignOffRecord.from_dict(d)
                self._records[rec.batch_id] = rec

    def append(self, rec: SignOffRecord) -> None:
        self._records[rec.batch_id] = rec
        self.save()

    def get(self, batch_id: str) -> SignOffRecord:
        if batch_id not in self._records:
            raise KeyError(f"签收批次 {batch_id} 不存在；已有: {sorted(self._records)}")
        return self._records[batch_id]

    def all(self) -> list[SignOffRecord]:
        return [self._records[k] for k in sorted(self._records)]

    def save(self) -> None:
        dump_json({"signoffs": [r.to_dict() for r in self.all()]}, self.path)
