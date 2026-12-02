"""时差图：把带源锚证变成整数时差约束边，求共同相容偏差域与端点证词。

图中节点是各教学板的时钟变量 ``d_b``（恒定整数偏差，本地读数 = 共同时 + d_b）。
每份锚证的每条区间约束 ``lo <= d_v - d_u <= hi`` 落成两条有向不等式弧：

* ``u -> v`` 权 ``hi``，表示 ``d_v - d_u <= hi``（校正量上界端点）；
* ``v -> u`` 权 ``-lo``，表示 ``d_v - d_u >= lo``（校正量下界端点）。

于是一对板的校正量可行整数区间为

    c_hi = 最短路 dist[u][v]
    c_lo = -最短路 dist[v][u]

全图出现负环即说明所有锚证**不存在一组共同相容的偏差**（互相抵触，应退重签）；
负环上的弧各自挂着来源证据，可直接指出是哪两份对时材料冲突。

方案选择：本工具采用“时差图 + 按需查询”，不做每批预制报告。补锚只需向台账
追加证据并重新求图；值班员问某个具体交接点时才计算极端时刻与证词链。
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any

from .model import Evidence, load_json

INF = 10**18


@dataclass
class Arc:
    """一条带证词来源的不等式弧。"""

    src: str
    dst: str
    weight: int
    evidence_id: str
    evidence_title: str
    source: str
    kind: str
    raw_text: str
    bound: str                      # "hi"（区间上界弧）或 "lo"（区间下界弧）

    def testimony(self) -> dict[str, Any]:
        return {
            "evidence_id": self.evidence_id,
            "evidence_title": self.evidence_title,
            "kind": self.kind,
            "source": self.source,
            "raw_text": self.raw_text,
            "bound_endpoint": self.bound,
            "arc": f"{self.src}→{self.dst} 权 {self.weight}",
        }


@dataclass
class PathWitness:
    """一条极值路径及其上的端点证词链。"""

    nodes: list[str]
    arcs: list[Arc]

    @property
    def weight(self) -> int:
        return sum(a.weight for a in self.arcs)

    def testimonies(self) -> list[dict[str, Any]]:
        seen: set[str] = set()
        out: list[dict[str, Any]] = []
        for a in self.arcs:
            if a.evidence_id in seen:
                continue
            seen.add(a.evidence_id)
            out.append(a.testimony())
        return out


@dataclass
class PairSpan:
    """一对板之间校正量 c = d_v - d_u 的可行跨度与两端证词。"""

    u: str
    v: str
    c_lo: int
    c_hi: int
    upper_witness: PathWitness       # u→v 最短路，决定 c_hi
    lower_witness: PathWitness       # v→u 最短路，决定 c_lo（取负）

    @property
    def values(self) -> list[int]:
        return list(range(self.c_lo, self.c_hi + 1))

    def to_dict(self) -> dict[str, Any]:
        return {
            "boards": [self.u, self.v],
            "correction": f"c = d_{self.v} - d_{self.u} = 乙板当地读数应减的拍数",
            "c_lo": self.c_lo,
            "c_hi": self.c_hi,
            "possible_c": self.values,
            "upper_endpoint": {
                "c": self.c_hi,
                "path": " → ".join(self.upper_witness.nodes),
                "path_weight": self.upper_witness.weight,
                "testimony": self.upper_witness.testimonies(),
            },
            "lower_endpoint": {
                "c": self.c_lo,
                "path": " → ".join(self.lower_witness.nodes),
                "path_weight": self.lower_witness.weight,
                "testimony": self.lower_witness.testimonies(),
            },
        }


@dataclass
class SolveResult:
    graph: "TimeGraph"
    feasible: bool
    dist: list[list[int]]
    cycle: list[Arc] | None = None

    def pair_span(self, u: str, v: str) -> PairSpan:
        if not self.feasible:
            raise ValueError("约束图不相容，无法求可行跨度；应先退重签冲突材料")
        gi = self.graph.index
        iu, iv = gi[u], gi[v]
        upper_path = self.graph.shortest_path(u, v, self.dist)
        lower_path = self.graph.shortest_path(v, u, self.dist)
        c_hi = self.dist[iu][iv]
        c_lo = -self.dist[iv][iu]
        if c_lo > c_hi:
            # 理论上不会发生（区间约束自身保证），防御性报错
            raise ValueError(f"{u}/{v} 校正域倒置: [{c_lo},{c_hi}]")
        return PairSpan(u, v, c_lo, c_hi, upper_path, lower_path)

    def conflicting_evidence(self) -> list[dict[str, Any]]:
        """负环上涉及的证据（即互相抵触的对时资料）。"""
        if self.cycle is None:
            return []
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for a in self.cycle:
            if a.evidence_id in seen:
                continue
            seen.add(a.evidence_id)
            out.append(a.testimony())
        return out

    def assignment(self, fixed: dict[tuple[str, str], int] | None = None) -> dict[str, int]:
        """求一组满足全部约束的整数偏差 ``d_b``（差分约束的 Bellman-Ford 解）。

        ``fixed`` 可临时钉死某对板的校正量（用于生成“一组落定偏差”回单），
        临时等式弧不属于锚证、不会写入台账。
        """
        return self.graph.concrete_assignment(fixed)


class TimeGraph:
    """节点为板时钟，弧为带来源的时差约束。"""

    def __init__(self, boards: list[str]):
        self.boards: list[str] = list(boards)
        self.index: dict[str, int] = {b: i for i, b in enumerate(self.boards)}
        self.arcs: list[Arc] = []

    # -- 建图 ---------------------------------------------------------------
    def add_evidence(self, ev: Evidence) -> None:
        for c in ev.constraints:
            if c.u not in self.index or c.v not in self.index:
                raise ValueError(
                    f"证据 {ev.evidence_id} 引用了未登记板卡: {c.u} / {c.v} "
                    f"（图节点 {self.boards}）"
                )
            base = dict(
                evidence_id=ev.evidence_id,
                evidence_title=ev.title,
                source="；".join(ev.sources) if ev.sources else ev.title,
                kind=ev.kind,
                raw_text=ev.raw_text,
            )
            self.arcs.append(Arc(c.u, c.v, c.hi, bound="hi", **base))
            self.arcs.append(Arc(c.v, c.u, -c.lo, bound="lo", **base))

    def add_evidence_list(self, evs: list[Evidence]) -> None:
        for ev in evs:
            self.add_evidence(ev)

    def _adjacency(self) -> list[list[tuple[int, Arc]]]:
        n = len(self.boards)
        adj: list[list[tuple[int, Arc]]] = [[] for _ in range(n)]
        for a in self.arcs:
            adj[self.index[a.src]].append((self.index[a.dst], a))
        return adj

    # -- 求解 ---------------------------------------------------------------
    def floyd(self) -> list[list[int]]:
        n = len(self.boards)
        dist = [[0 if i == j else INF for j in range(n)] for i in range(n)]
        for a in self.arcs:
            i, j = self.index[a.src], self.index[a.dst]
            if a.weight < dist[i][j]:
                dist[i][j] = a.weight
        for k in range(n):
            dk = dist[k]
            for i in range(n):
                dik = dist[i][k]
                if dik == INF:
                    continue
                di = dist[i]
                for j in range(n):
                    if dk[j] == INF:
                        continue
                    nd = dik + dk[j]
                    if nd < di[j]:
                        di[j] = nd
        return dist

    def solve(self) -> SolveResult:
        dist = self.floyd()
        cycle = None
        if any(dist[i][i] < 0 for i in range(len(self.boards))):
            cycle = self._negative_cycle()
        return SolveResult(graph=self, feasible=cycle is None, dist=dist, cycle=cycle)

    def _negative_cycle(self) -> list[Arc]:
        """Bellman-Ford 前驱回溯，取出一条负环上的弧（带证词）。"""
        n = len(self.boards)
        dist = [0] * n                 # 超级源向所有节点连 0 权边
        pred_node: list[int | None] = [None] * n
        pred_arc: list[Arc | None] = [None] * n
        last_update = -1
        for rnd in range(n):
            updated = False
            for a in self.arcs:
                i, j = self.index[a.src], self.index[a.dst]
                nd = dist[i] + a.weight
                if nd < dist[j]:
                    dist[j] = nd
                    pred_node[j] = i
                    pred_arc[j] = a
                    updated = True
                    last_update = j
            if not updated:
                return []
        # 第 n 轮仍可松弛 => 存在负环；从 last_update 沿前驱找环
        if last_update < 0:
            return []
        cur = last_update
        seen: dict[int, int] = {}
        chain: list[int] = []
        for _ in range(n + 1):
            if cur in seen:
                start = seen[cur]
                cyc_nodes = chain[start:] + [cur]
                break
            seen[cur] = len(chain)
            chain.append(cur)
            p = pred_node[cur]
            if p is None:
                return []
            cur = p
        else:
            return []
        arcs: list[Arc] = []
        for k in range(len(cyc_nodes) - 1):
            node = cyc_nodes[k + 1]
            arc = pred_arc[node]
            if arc is not None:
                arcs.append(arc)
        # 去重保序
        uniq: list[Arc] = []
        keys: set[tuple[str, str, int, str]] = set()
        for a in arcs:
            key = (a.src, a.dst, a.weight, a.evidence_id)
            if key not in keys:
                keys.add(key)
                uniq.append(a)
        return uniq

    def shortest_path(self, u: str, v: str, dist: list[list[int]] | None = None) -> PathWitness:
        """按 Floyd 结果重建 u→v 的一条最短路及其原始弧证词链。"""
        n = len(self.boards)
        gi = self.index
        if dist is None:
            dist = self.floyd()
        # 直接最小弧表 + Floyd 后继重建
        direct: dict[tuple[int, int], list[Arc]] = {}
        for a in self.arcs:
            key = (gi[a.src], gi[a.dst])
            direct.setdefault(key, []).append(a)
        nxt: list[list[int]] = [[-1] * n for _ in range(n)]
        for (i, j), arcs in direct.items():
            nxt[i][j] = j
        # 重新跑带 next 的 Floyd（图极小，直接重算最稳妥）
        d = [[0 if i == j else INF for j in range(n)] for i in range(n)]
        for (i, j), arcs in direct.items():
            w = min(a.weight for a in arcs)
            d[i][j] = w
        for k in range(n):
            for i in range(n):
                if d[i][k] == INF:
                    continue
                for j in range(n):
                    if d[k][j] == INF:
                        continue
                    if d[i][k] + d[k][j] < d[i][j]:
                        d[i][j] = d[i][k] + d[k][j]
                        nxt[i][j] = nxt[i][k]
        iu, iv = gi[u], gi[v]
        if d[iu][iv] == INF:
            raise ValueError(f"图中没有 {u}→{v} 的约束路径")
        nodes = [u]
        cur = iu
        guard = 0
        while cur != iv:
            cur = nxt[cur][iv]
            if cur < 0 or guard > n + 2:
                raise ValueError(f"路径重建失败 {u}→{v}")
            nodes.append(self.boards[cur])
            guard += 1
        arcs: list[Arc] = []
        for a_name, b_name in zip(nodes, nodes[1:]):
            i, j = gi[a_name], gi[b_name]
            hop_arcs = direct[(i, j)]
            w = min(x.weight for x in hop_arcs)
            for x in hop_arcs:
                if x.weight == w:
                    arcs.append(x)
        return PathWitness(nodes=nodes, arcs=arcs)

    def concrete_assignment(
        self, fixed: dict[tuple[str, str], int] | None = None
    ) -> dict[str, int]:
        """Bellman-Ford 求一组整数偏差；``fixed`` 钉死若干校对量等式。"""
        n = len(self.boards)
        arcs = list(self.arcs)
        if fixed:
            for (u, v), c in fixed.items():
                arcs.append(Arc(u, v, c, "_filing", "落定偏差申报（非锚证）",
                                "交班超出包", "deviation_filing", "", "filing"))
                arcs.append(Arc(v, u, -c, "_filing", "落定偏差申报（非锚证）",
                                "交班超出包", "deviation_filing", "", "filing"))
        dist = [0] * n
        for _ in range(n):
            changed = False
            for a in arcs:
                i, j = self.index[a.src], self.index[a.dst]
                nd = dist[i] + a.weight
                if nd < dist[j]:
                    dist[j] = nd
                    changed = True
            if not changed:
                break
        else:
            # n 轮后仍在松弛 => 不相容（fixed 超出可行域）
            raise ValueError("落定偏差与当前锚证不相容")
        return {b: dist[i] for b, i in self.index.items()}


class AnchorLedger:
    """按场次保存、只追加的锚证台账（原版锚证永远可查）。"""

    def __init__(self, session_id: str):
        self.session_id = session_id
        self._evidence: dict[str, Evidence] = {}
        self._order: list[str] = []
        self._revision = 0

    def add(self, ev: Evidence) -> int:
        if ev.evidence_id in self._evidence:
            raise ValueError(f"锚证 {ev.evidence_id} 已在台账中；补锚请使用新的 evidence_id")
        self._revision += 1
        stored = Evidence.from_dict(ev.to_dict())   # 深拷贝，外部改动不影响台账
        stored.revision = self._revision
        self._evidence[stored.evidence_id] = stored
        self._order.append(stored.evidence_id)
        return self._revision

    def get(self, evidence_id: str) -> Evidence:
        if evidence_id not in self._evidence:
            raise KeyError(f"台账 {self.session_id} 中没有原版锚证 {evidence_id}")
        return self._evidence[evidence_id]

    @property
    def revision_count(self) -> int:
        return self._revision

    def evidence_as_of(self, revision: int | None = None) -> list[Evidence]:
        rev = self._revision if revision is None else revision
        if rev < 1 or rev > self._revision:
            raise ValueError(f"锚证修订号 {rev} 不存在（当前 {self._revision}）")
        ids = self._order[:rev] if rev <= len(self._order) else self._order
        return [self._evidence[eid] for eid in ids]

    def graph_as_of(self, boards: list[str], revision: int | None = None) -> TimeGraph:
        g = TimeGraph(boards)
        g.add_evidence_list(self.evidence_as_of(revision))
        return g

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "revision_count": self._revision,
            "evidence": [self._evidence[eid].to_dict() for eid in self._order],
        }

    def save(self, path: str) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(self.to_dict(), fh, ensure_ascii=False, indent=2)
            fh.write("\n")

    @classmethod
    def load(cls, path: str) -> "AnchorLedger":
        data = load_json(path)
        led = cls(data["session_id"])
        for evd in data.get("evidence", []):
            ev = Evidence.from_dict(evd)
            rev = ev.revision or (led._revision + 1)
            led._revision = max(led._revision, rev)
            led._evidence[ev.evidence_id] = ev
            led._order.append(ev.evidence_id)
        led._order.sort(key=lambda eid: led._evidence[eid].revision or 0)
        return led
