# fwstack — 完全离线的固件栈检查与装板工具

纯 Python 标准库实现，无任何外部依赖、无网络访问。装板员拿到的是一份可在本地
解释器回放的 JSON 配置；未获保证的程序/板卡组合会被明确指出具体缺口，且无法交付。

## 它解决什么问题

一份采样固件包含：

- **普通调用**：每个函数有独立栈帧 `frame`（字节）和自身执行时间 `work`（微秒）；
- **两种互斥运行模式**：模式专用函数只能从本模式入口到达；
- **高低两级中断**：只在 `region` 标记区间或 `irq on` 之后开放，高级可打断低级
  形成嵌套，调用者被打断时原帧保留；
- 板卡列出 **RAM 总量、保留区、采样周期、两级最晚响应时间**。

工具回答：**这份固件能安全装进哪块小板？用哪种栈接法？响应时间还兑不兑现？**

## 两种栈接法（模拟板都支持，配置里二选一）

| 接法 | 峰值构成 | 等待 | 内存代价 |
|---|---|---|---|
| `shared` 共享栈 | 最深前台帧 + 嵌套中断链 | 中断可在可证明的短封闭区间内被推迟 | 只需一段连续栈 |
| `isolated` 隔离栈 | 前台栈与中断栈分区，各自独立峰值 | 中断少等待，嵌套返回走独立栈 | 从固定内存切两个区，受保留区碎片约束 |

内存放置采用穷举搜索（栈区数 ≤ 2），能区分两种失败：
**总容量不足** 与 **总量够但被保留区切成碎片、没有足够大的连续块**。

## 静态分析给出的承诺

- 每个模式的前台栈峰值、前台执行时间、最长封闭区间 `W_L`；
- 每级中断处理峰值、高打断低的嵌套峰值、处理时间 `C_L`；
- 最坏响应上界：
  `R_L = W_L + Σ(更高优先级到达数 × 其处理时间) + C_L`
  （低级要计入高级在本周期内的全部到达，嵌套中断据此计入）；
- 每周期最少占用 ≤ 采样周期；
- 两种栈接法各自需要的总栈量与在空闲块中的具体放置地址。

静态峰值是**安全上界**；本地回放给出某条具体事件列的实测峰值，实测永远不超过上界。

## 目录

```
fwstack/            库代码（model/parser/analyzer/deliver/interpreter/cli）
handover/           时钟回单与交班空窗核验（model/graph/interpreter/audit/signoff/cli）
examples/
  programs/         三份固件描述：基线 / 仅移动开放点的推迟版 / 宽区间版
  boards/           板卡描述：NANO、NANO_P（外设预留）、NANO_F（纯碎片）、MID（紧响应）
  events_baseline.json  短事件列
  demo.py           三幕端到端演示
  handover/         时钟交接验收：值守脚本、场景签收包、条款、补锚证与五拍演示
tests/              33 个单元测试（fwstack 17 + handover 16）
```

## 快速上手

```bash
# 静态分析（不绑板卡也可，只算栈与响应）
python3 -m fwstack.cli analyze examples/programs/sampler.fw \
    examples/boards/boards.fwboard:NANO

# 交付可回放配置（二选一栈接法）；有缺口时退出码 2 且不写文件
python3 -m fwstack.cli deliver examples/programs/sampler.fw \
    examples/boards/boards.fwboard:NANO --stack-model shared --out build/cfg.json

# 校验指纹：程序或板卡源文件一旦改动（含只移动开放中断点），旧配置立即失效
python3 -m fwstack.cli check build/cfg.json

# 本地解释器回放短事件列，取回采样记录
python3 -m fwstack.cli replay build/cfg.json examples/events_baseline.json --mode SAMPLE

# 一键三幕演示
python3 examples/demo.py

# 测试
python3 -m unittest discover -s tests
```

## 三幕演示对应关系

1. **正常入口装入并回放**：基线固件在 NANO 上两种接法都达标，交付共享栈配置，
   提交短事件列，取回每个事件的到达/启动/完成/延迟/响应与实测栈峰值。
2. **只移动开放中断点**：`sampler_late.fw` 的函数帧与 `work` 全部不变，仅把开放
   区间后移。旧配置指纹失配、回放被拒；重算后栈峰值不变，但封闭区间 950→1440us，
   high 最坏响应 1640us 超过 1400us，该组合被标记响应违约并禁止交付。
3. **恢复程序、仅给新外设留内存**：同一固件放到 NANO_P，响应承诺不变；共享栈仍
   放得下，隔离栈因保留区碎片放不下，缺口精确到栈区与空闲块尺寸。NANO_F 进一步
   演示“空闲总量够却纯因碎片失败”。

## 描述文件文法（节选）

```
program 名称 {
    mode 名称 entry 入口 ;
    irq high|low handler 函数 arrivals N per_period ;
    func 名称(frame N bytes, work N us) [: mode 名称] {
        call 函数 ;
        irq on|off high|low|all ;
        region 名称 open high, low { ... }
    }
}

board 名称 {
    ram N bytes ;
    reserve 名称 [起, 止) ;
    period N us ;
    deadline high|low N us ;
}
```

中断处理函数不能被前台直接 `call`（只能由硬件进入），也不能限定模式；
保留区重叠或越界、模式专用函数不可达等都会在解析期报错。

---

# 时钟回单与交班空窗核验（`handover/`）

采集课的两块虚拟教学板各跑一份值守演示：甲板（`B1`）的旧员结束服务，异机
乙板（`B2`）的新员进入岗位。工具沿**离线解释器**回放值守脚本、领取模拟任务
实录与两张板端时钟回单，核验服务号和就绪/退出时报出的本地拍数，再依据双方
勘验的时差范围与点名同锚，求整场**一组共同相容的整数偏差**，按值班条款判定
交接项能否签收。所有设备与记录只在离线课堂内模拟，纯标准库、无网络。

## 计时约定（1 拍 = 1 μs）

每块表的小偏差 `d_b` 在一场内恒定且为整数，本地读数 `L = T + d_b`。
签收锚证给出校正量 `c = d_B2 − d_B1`，即“乙板当地读数校正到甲板尺度应减的
拍数”（本题锚证为 `c ∈ {78,79}`）。交接空窗在共同时间轴上为

```
g = 新员开始 − 旧员结束 = (L_ready − L_exit) − c
```

批准标准是**全称**的：锚证下所有可能的整数空窗值都必须满足条款——
独占岗位不重值，故 `g ≥ 0` 不可为负；`g ≤ max_gap`（允许的最长交接空窗）；
并落在当期班段内——整班才批准。任一可能值越界即退回；锚证之间无共同相容
偏差（约束图含负环）即“互相抵触的对时材料”，退重签；缺一端实际服务凭联
（未确证真正下台/就位）先出**补档单**。

## 采用方案：带约束来源的时差图（按需查询）

`handover/graph.py` 把每份锚证的区间约束落成带来源证词的有向不等式弧，
Floyd-Warshall / Bellman-Ford 求共同偏差域、极值路径与负环冲突归因：

* 值班员问某个具体交接点时，才查询该对板的可行校正跨度、空窗跨度、
  两端极端时刻，以及决定端点的证据链（勘验单号 / 点名同锚 / 补锚单原文）；
* 补锚只向 `AnchorLedger` **追加修订**，原图重算即可适应中途补锚；
* 每次签收用 `SignOffLog` 钉住当时的 `evidence_revision`；持旧凭单重开
  封定旧班时，按修订号取回**所采用的原版锚证全文**，新补观察不会改写旧证。

（题目允许的另一种“每批预制跨度报告”方案未采用；图查询本身即可即时给出
每对交接点的可行跨度与端点证词。）

## 一键验收五拍

```bash
python3 examples/handover/demo_handover.py
python3 -m unittest tests.test_handover -v
```

演示脚本内置 28 项断言，逐拍复现题末验收场景，并把可查产物写入
`build/handover/`：

| 拍 | 输入 | 求得可行空窗 | 结论 |
|---|---|---|---|
| 1 | 旧员退出 `1910`、新员就位 `1990`；锚证减 `79/78`；条款允 **2** 拍 | `{1,2}` | ✓ 批准（`trial1_*`） |
| 2 | 新机请求实际拖后，解释器就位移到 `2180`；条款允 2 | `{191,192}` | ✗ 退回，附超出包（落定 `c=79` 时仍 `191` 拍；两张回单校正为 `1910/2101`） |
| 3 | 回到第一次实录，班约改允 **1** 拍 | `{1,2}` | ✗ 退回（可能值 `2` 越限；择有利端点不能替代全可能值规则） |
| 4 | 同场资料甲 `c∈[78,79]`、资料乙 `c∈[72,73]`（各自可行、交集为空）；另有 `SV-COL-A-03` 退出未确证下台 | — | 冲突对 `HO-S3-C` 退重签并点名 `ANC-D1/ANC-D2`；未下台项 `HO-S3-U` 出补档单 `BUD-S3-HO-S3-U` |
| 5 | 交班点补锚 `ANC-SUP-02` 定值 `c=79`，持 `BATCH-S1-R1` 旧凭单按允 1 拍重开 | `{1}` | ✓ 批准；台账 rev1 原版 `ANC-H1`（“减七十九或七十八”）仍可全文查得 |

产物索引见 `build/handover/handover_register.json`；实录在 `records/`、
回单在 `receipts/`、报告在 `reports/`、补档单在 `supplements/`、
超出包在 `dossiers/`、锚证台账在 `ledger/anchor_ledger_s1.json`、
签收批次在 `build/handover/signoffs.json`、极值查询在 `queries/`。

## 命令行

```bash
# 离线解释器回放值守脚本，写实录与板端回单
python3 -m handover.cli interp examples/handover/scripts/board_b_late.json \
    --record-out build/handover/records/board_b_late.record.json \
    --receipt-dir build/handover/receipts

# 签收核验（回单↔实录、相容性、全可能值条款；退出码 0 批准 / 2 退回或补档冲突 / 3 输入错）
python3 -m handover.cli audit examples/handover/scenes/s1_baseline.json \
    examples/handover/rules/clause_max2.json \
    --records-dir build/handover/records --out-dir build/handover \
    --json-out build/handover/reports/s1_clause2.json

# 查具体交接对的可行跨度、极端时刻与端点证词
python3 -m handover.cli query examples/handover/scenes/s1_baseline.json HO-S1-01

# 查锚证台账某修订版的原版锚证（补锚/旧凭单重开审计）
python3 -m handover.cli anchors --ledger build/handover/ledger/anchor_ledger_s1.json --revision 1
```

## 数据文件约定

* `examples/handover/scripts/*.json`：值守脚本，步骤 `tick / request / delay /
  rollcall / ready / exit`；`ready`、`exit` 里程碑生成带服务号与本地拍数的
  回单，`exit` 的 `confirmed:false` 表示未确证真正下台；
* `examples/handover/scenes/*.json`：一场签收包——板册、回单（含
  `record_ref` 指向实录）、锚证（`constraints:[{u,v,lo,hi}]` + 来源 + 原文）、
  交接对、岗位独占登记；
* `examples/handover/rules/*.json`：值班处条款——`shift_id/shift_segment`
  当期班段、`exclusive_posts` 不得同时占用的岗位、`max_gap_beats` 最长空窗。

库入口为 `handover.audit.audit_scene(scene, rules, records=...)`，
配合 `handover.graph.AnchorLedger` 可在自有流程中接入补锚与重开。
