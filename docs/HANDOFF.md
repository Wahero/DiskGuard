# DiskGuard 开发交接

> 更新日期：2026-12-02
>
> 当前正式版本：v1.4.1
>
> 开发分支：`main`
>
> 下一版本：待规划

## 1. 当前状态

- GitHub 仓库：<https://github.com/Wahero/DiskGuard>
- v1.4.1 已发布，tag 与 Release 均为 `v1.4.1`（两个「没反应」缺陷修正）。
- `cdisk-guard/VERSION` 为 `1.4.1`。
- 本次提交只包含项目文件；根目录 3 个未跟踪 PNG 未纳入提交。

## 0. v1.4.1 缺陷修正（2026-12-02）

- **分析页开着按删除报 `Failed to fetch`**：后端满 600 秒闲置关埠，用户挑 A 档期间服务已关。新增 `GET /api/ping` ＋页面可见时每 60 秒报到（背景分页不 ping，保留闲置关闭）；错误提示改为明确指引重开分析网页、不用重扫。
- **点「结束程式」没反应**：`MessageBoxW` 未带 `MB_TOPMOST`，确认框被 WorkBuddy／Edge 压在 z-order 后段；连点三次叠三个看不见的框。补 `MB_TOPMOST | MB_SETFOREGROUND` ＋防重入，弹出／取消／确认三种结果都记事件（`menu_exit_confirm`／`menu_exit_cancel`／`menu_exit`）。
- 新增环境假设 H30／H31；CLI 自测 19→20；发版前回归 148 项全过。

## 2. v1.4.0 已实现

### 动态空间预测

- 每 15 分钟采样一次，默认保留 30 天。
- 至少 24 笔样本且跨度 6 小时才进行趋势判断。
- 使用稳健回归、异常值过滤和保守下降速度估算。
- 样本不足或噪音过高时不提供耗尽时间。
- 用量面板与报告页显示方向、可信度、样本数和预测提示。

### 开发者缓存识别

- 复用现有单次 BFS 扫描，不增加第二次全盘遍历。
- 仅在父目录存在对应项目标记时识别缓存目录。
- 支持 `node_modules`、`.venv`、`venv`、`.tox`、`target`、`.next`、`.nuxt`、`.svelte-kit`、`.angular`、`.turbo`、`.gradle`、`build`、`bin`、`obj`、`vendor`。
- 不跟随 junction、symlink 或 reparse point。
- 新增“开发者快取”分类，一律 B 级且永不默认勾选。

### 交互与页尾说明

- 左键点击桌宠打开用量面板。
- 面板显示期间，左键点击面板与桌宠以外的位置会关闭面板。
- 再次点击桌宠可重新打开面板。
- 面板内左键仍为关闭操作，并避免误触桌宠拖曳。
- “七、安全边界与执行流程”移出折叠区，固定显示在网页尾部。
- 常驻区域沿用原有字体、色彩和卡片样式。

## 3. 关键文件

| 文件 | 用途 |
|---|---|
| `cdisk-guard/scripts/disk_trend.py` | 趋势采样、修剪、稳健回归与保守预测 |
| `cdisk-guard/scripts/devcache.py` | 开发者缓存标记识别与安全说明 |
| `cdisk-guard/scripts/cdiskctl.py` | 扫描、趋势采样、缓存聚合、报告与 CLI |
| `cdisk-guard/scripts/pet.py` | 桌宠交互、外部点击关闭、用量面板 |
| `cdisk-guard/scripts/page.html` | 报告页、趋势提示、开发者缓存分类、页尾常驻说明 |
| `cdisk-guard/config.json` | `trend` 与 `devcache` 配置 |
| `cdisk-guard/scripts/selftest_trend.py` | 趋势模块 20 项隔离测试 |
| `cdisk-guard/scripts/selftest_devcache.py` | 缓存识别 11 项隔离测试 |
| `cdisk-guard/scripts/selftest_safety.py` | 删除安全及趋势／缓存集成测试 |
| `README.md` | 用户说明与开发进度 |
| `CHANGELOG.md` | v1.4.0 未发布更新记录 |
| `docs/项目记忆.md` | 架构决策、范围与长期记忆 |
| `docs/HANDOFF.md` | 本交接文档 |

## 4. 验证基线

在项目根目录执行：

```powershell
python cdisk-guard/scripts/cdiskctl.py selftest
python cdisk-guard/scripts/selftest_safety.py
python cdisk-guard/scripts/selftest_trend.py
python cdisk-guard/scripts/selftest_devcache.py
python cdisk-guard/scripts/selftest_history.py
python cdisk-guard/scripts/selftest_api.py
python cdisk-guard/scripts/selftest_dnd.py
python cdisk-guard/scripts/pet.py --selftest
python -c "import pathlib; [compile(p.read_text(encoding='utf-8'), str(p), 'exec') for p in pathlib.Path('cdisk-guard/scripts').glob('*.py')]"
```

当前结果：

- CLI 自测：20／20（新增 `/api/ping` 存活信号断言）
- 删除安全与集成回归：14／14
- 趋势模块：20／20
- 开发者缓存识别：11／11
- 历史索引：10／10
- HTTP 集成：9／9
- DND 隔离回归：31／31
- 桌宠自测：全部通过
- 真实交互：面板打开 → 外部左键关闭 → 再点桌宠重新打开
- 报告页：安全边界常驻、无折叠、无控制台错误、无横向溢出

## 5. 安全与产品边界

- 完全离线，不引入遥测、账号、云同步或外部模型调用。
- 所有本机服务只绑定 `127.0.0.1`。
- 删除仍以前端勾选、后端即时复核、扫描时效和互斥锁为基础。
- 开发者缓存可以重建，但仍属于 B 级，必须由用户明确选择。
- 动态预测只提供辅助提示，不自动删除任何内容。

## 6. 已知运行状态

- 趋势预测需要时间积累；样本不足时界面会明确显示资料不足。
- 旧扫描缓存没有 `devcache` 字段，需要重新扫描后才会显示实际缓存项。
- 桌宠交互依赖 Windows 低阶鼠标钩子；钩子只在用量面板可见期间安装，关闭或退出时移除。
- **`vssadmin list shadowstorage` 的 Used／Allocated 是记账值，不是簇占用**（2026-11-30 更正）。曾据「清回收筒 5.68 GB 只回 1.02 GB、差额被 4.56 GB 快照扣住」下结论，20:14 实测删掉该快照后磁盘 free **零变化**（17.66 → 17.65 GB，少的 0.01 是同时新建还原点的开销），证明差额根本不存在——5.68 GB 是 `$I` 记的**逻辑**大小，实际簇约 1.02 GB，已完全释放。判断「删了能回收多少」必须删前后各跑一次 `fsutil volume diskfree C:` 看 free 差。
- **`SHQueryRecycleBinW` 的 `i64Size` 是逻辑大小**（读 `$I` 记的 `st_size`），不能用来推算物理释放量。
- **不同口径的数字不得相减**：逻辑大小／簇占用／VSS 记账三者混用，会凭空造出一个「缺口」，再去找机制解释它，就必然误判（本次虚报 4.4 GB 缺口、误指 VSS 为真凶）。报数前先过 `references/rules.md` §4.2 维护约定 5 的「口径五问」，案例簿见 §4.3。
- 根目录以下文件是既有未跟踪 PNG，提交时应继续排除：
  - `1795924684351.png`
  - `1795924684351 (1).png`
  - `1795924684385.png`

## 7. 下一步

v1.4.0 已发布，本条待办已清空。后续候选（按优先级）：

1. 受限清理规则自定义（白名单／黑名单规则可配置）
2. 关键目录监控（对指定目录单独告警，不必等整盘低于阈值）
3. ~~极简资源模式（常驻内存目标 ≤20 MB）~~ **已达标，无需瘦身（2026-11-30）**：按 N1 的 Working Set 口径实测 **7.1 MB**（门槛 ≤20、目标 8–15）。此前记录的 30–49 MB 是 **Private Commit，非 N1 指标**——其中约 27 MB 在 pagefile、不占实体内存；Working Set − Private 仅 3.3 MB；峰值 51.4 MB 为启动瞬间，系统随后自动 trim 回 7 MB
4. ~~真机多碟验收~~ **已完成端到端（2026-11-30 6.48）**：以 2 GB VHD 挂为 D:，7 项全过（scan 758 项、report id 全唯一、跨碟 dry-run 按碟分组、serve 三处两碟、面板一碟一行、拔盘不崩、重启 state 保留）。VHD 与物理盘共用同一存储驱动栈，物理多碟仅在需要时补验。
5. **D 盘根目录资料夹「看得到、删不了」（待决策）**：`PROFILE_ALLOWED` 只认 `users/windows/programdata/tmp/temp/$recycle.bin`。C 的 `Downloads` 走 `Users\…` 进来；D 根下直接叫 `Downloads`／`MyData` 就被判「根目录下的整层目录不提供删除」——报告里 B 级可勾，按下被拒。属安全边界变更，未擅自放宽

**已处理（2026-11-30 20:14）**

- VSS 快照 `{f69803a7…}`（16:09，报占 4.60 GB）已按用户选择的 B 方案删除，并立即建立新还原点 #96（`DiskGuard 手动还原点`）。删除**未释放任何空间**——这正是上条更正的由来。当前 C: 剩余 17.65 GB（3.71%）。
