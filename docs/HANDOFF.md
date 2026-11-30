# DiskGuard 开发交接

> 更新日期：2026-11-30
>
> 当前正式版本：v1.3.0
>
> 开发分支：`main`
>
> 下一版本：v1.4.0（开发中，尚未发布）

## 1. 当前状态

- GitHub 仓库：<https://github.com/Wahero/DiskGuard>
- v1.3.0 已发布，tag 与 Release 均为 `v1.3.0`。
- v1.4.0 的开发改动已经提交并推送到 `main`。
- `cdisk-guard/VERSION` 仍为 `1.3.0`；没有创建 v1.4.0 tag 或 Release。
- 本次提交只包含项目文件；根目录 3 个未跟踪 PNG 未纳入提交。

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

- CLI 自测：18／18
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
- **本机存在 VSS 快照，删除文件后空间可能不立即回收**：2026-11-30 清掉回收筒里 5.68 GB 测试项，磁盘只增加 1.02 GB，差额 4.4 GB 被 16:09 建立的差分快照扣住（`vssadmin list shadowstorage /for=C:` 显示 Used 4.56 GB）。报「可释放」前必须先查快照。
- **`SHQueryRecycleBinW` 的 `i64Size` 是逻辑大小**（读 `$I` 记的 `st_size`），不能用来推算物理释放量。
- 根目录以下文件是既有未跟踪 PNG，提交时应继续排除：
  - `1795924684351.png`
  - `1795924684351 (1).png`
  - `1795924684385.png`

## 7. 下一步

1. 用户检查 v1.4.0 开发版。
2. 确认发布后更新 `cdisk-guard/VERSION` 为 `1.4.0`。
3. 将 `CHANGELOG.md` 的“未发布”改为正式发布日期。
4. 再跑一次完整回归。
5. 提交发布文档，创建 annotated tag `v1.4.0` 并推送。
6. 使用 `git archive` 生成不含 `cdisk-guard/data/` 的干净 ZIP，计算 SHA256。
7. 使用 `gh release create` 发布并验证 Release 为 Latest。

**待用户决定**

- 是否删除 2026-11-30 16:09 的 VSS 快照（可回收 4.56 GB，代价是失去该还原点）。系统级操作，需明确授权。
