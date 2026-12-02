"""handover：离线课堂双板时钟回单与交班空窗核验（纯标准库）。

典型用法见 ``examples/handover/demo_handover.py`` 与
``python3 -m handover.cli --help``。
"""
from .audit import AuditReport, PairReport, audit_scene, audit_files, index_records
from .graph import AnchorLedger, TimeGraph, SolveResult, PairSpan
from .interpreter import DutyRun, run_script, run_script_file, verify_receipt_against_record
from .model import (
    APPROVED,
    CONFLICT_RETURN,
    RETURNED,
    SUPPLEMENT_REQUIRED,
    DutyRules,
    Evidence,
    HandoverPair,
    Receipt,
    Scene,
)
from .signoff import SignOffLog, SignOffRecord

__all__ = [
    "audit_scene",
    "audit_files",
    "index_records",
    "AuditReport",
    "PairReport",
    "AnchorLedger",
    "TimeGraph",
    "SolveResult",
    "PairSpan",
    "DutyRun",
    "run_script",
    "run_script_file",
    "verify_receipt_against_record",
    "DutyRules",
    "Evidence",
    "HandoverPair",
    "Receipt",
    "Scene",
    "SignOffLog",
    "SignOffRecord",
    "APPROVED",
    "RETURNED",
    "CONFLICT_RETURN",
    "SUPPLEMENT_REQUIRED",
]

__version__ = "1.0.0"
