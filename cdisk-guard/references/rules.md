# cdisk-guard 規則表

沿用 `windows-disk-cleanup` 技能的三檔分級，並補上通知與刪除動作規則。
改規則只需編輯本檔說明與 `cdiskctl.py` 內的規則常數／`config.json`，不需重新掃描。

## 一、A / B / C 三檔

| 檔 | 定義 | 可否勾選 |
|---|---|---|
| **A** | 暫存檔、快取、更新安裝包、崩潰傾印、縮圖快取、回收站內容。刪除後程式會自動重建 | ✅ 可，且為預設勾選 |
| **B** | 軟體資料、模型快取、自建目錄、個人下載、大型安裝檔。刪了可能要重新下載或重裝 | ✅ 可，但需自行判斷 |
| **C** | 系統元件、使用者設定檔總目錄、個人文件、憑證（`.ssh`、`.aws`、`.git-credentials` 等） | ❌ 鎖定，後端再次拒絕 |

### C 檔黑名單（節錄）
- 根目錄：`Windows`、`Program Files`、`Program Files (x86)`、`ProgramData`、
  `System Volume Information`、`Recovery`、`$WinREAgent`、`PerfLogs`、`Boot`、
  `Config.Msi`、`inetpub`、`MSOCache`、`$Windows.~WS`、`$Windows.~BT`、`Documents and Settings`
- 使用者總目錄：`Users` 本身、`Default`、`Public`、`All Users`、`Default User`、`desktop.ini`
- 使用者子目錄：`Desktop`、`Documents`、`Pictures`、`Videos`、`Music`、`Favorites`、
  `Contacts`、`Links`、`Searches`、`Saved Games`、`OneDrive`、`AppData` 總目錄、
  `.ssh`、`.workbuddy`、`.openclaw`、`.claude`、`.codex`、`.hermes`、`.aws`、`.gnupg`、`.kube`
- 快取類例外：`WindowsInstaller`、`PackageCache` 為 C 檔（刪了軟體無法卸載／修復）

### A 檔垃圾點
`Windows\Temp`、使用者 `AppData\Local\Temp`、`SoftwareDistribution\Download`、
`Prefetch`、Chrome／Edge `Default\Cache`、`INetCache`、`Explorer\thumbcache_*.db`、
`CrashDumps`、NVIDIA Downloader、迅雷更新包、`WER`、`Windows.old`、
`npm-cache`、`*-updater`、`@*-updater`、名稱含 `cache`／`update`／`logs`／`crash`／`gpu` 的 AppData 子目錄。

### 特別標記
- `$Recycle.Bin` 內容屬 A 檔，但**目錄本身不可刪**；後端以 `SHEmptyRecycleBinW` 清空。
- `...\Microsoft\Windows\Explorer` 只刪 `thumbcache_*.db`，保留目錄。
- 含 `tencent`／`kingsoft`／`wechat` 的 AppData 目錄歸 C 檔（含聊天記錄）。
- 使用者指定排除項（目前為 `npm-cache`）即使屬 A 檔也不預設勾選，見 `config.json`。

## 二、通知規則

以 `free / total * 100` 判斷，資料來源固定為 `GetDiskFreeSpaceExW`。

| 剩餘比例 | 規則 |
|---|---|
| `< 2%` | 觸發警示框（A. 去清理磁盤 / B. 人工處理）。每個 `cooldown_sec`（6h）最多一次，直到狀態改變 |
| `2% ~ 10%` | 寫入 `data/notice.md` 與日誌；`notify_on_warn_pct=false` 時不打擾使用者 |
| `>= 10%` | 僅寫日誌 |

週一例行分析：星期一一整天內，當 CPU 使用率 ≦ 25% 時執行一次 `scan` + `report`；
狀態檔記錄日期避免重複。分析完成後再套用上表決定是否通知。

## 三、刪除動作規則

| `delete_method` | 適用 | 做法 |
|---|---|---|
| `direct` | 一般 A 檔快取／暫存 | **逐檔 `os.unlink` ＋ `os.rmdir`**（`dg_common.rm_tree_direct`／`cdiskctl.rmtree_safe`），鎖定檔略過並記數。**禁用 `shutil.rmtree`**——它會整包進回收筒，見 §4.2 H25 |
| `thumbcache_only` | `...\Microsoft\Windows\Explorer` | 只刪 `thumbcache_*.db`，保留目錄 |
| `empty_recycle_bin` | `C:\$Recycle.Bin` | `shell32.SHEmptyRecycleBinW`，不碰目錄本身 |
| `denied` | 權限不足的系統快取 | 照常嘗試，失敗記入殘留，不中斷整批 |

### 強制前置條件
1. 剔除 C 檔、鎖定路徑、父子重疊子項（`nested_in`）、設定排除項。
2. 任一路徑不在 `C:\` 允許範圍內、或為磁碟根、或為使用者設定檔總目錄 → 整批拒絕。
3. 寫 manifest → 小項 ZIP 備份 → 每批最多 10 項 → 逐項複核 → 空間對比 → 寫紀錄。
4. 網頁 modal 必須顯示加粗警示並逐項列完整路徑，且使用者需再按一次確認。

## 四、數值口徑

- 遍歷時跳過 reparse point（`st_file_attributes & 0x400`），避免 junction 自引用重複計算。
- 六個維度由**同一次遍歷**聚合，不再出現「178.4 GB vs 137.8 GB」兩套數字。
- `nested_in` 標記讓「帳面選取量」與「實際可釋放量」分開顯示。
- 刪除前後的剩餘空間使用同一函式取值；「觀測淨增」與「目標帳面值」並列，
  差值可能來自其他程式寫入，不冒充精確成果。

### 4.1 按資料實體計量，不按路徑（v1.3.1 起強制）

程式的預設假設「一個路徑＝一份資料」在 Windows 上不成立，兩類情況會高估可釋放量：

1. **硬連結**：同一份資料被多個路徑引用（Rust `target/`、Python `venv`、npm／pnpm store、
   `WinSxS`→`System32`、`robocopy /create` 備份）。按路徑加會算兩次以上。
2. **稀疏／壓縮檔**：`st_size` 是邏輯大小，WSL 的 `ext4.vhdx`、虛擬機磁碟、NTFS 壓縮檔的
   實體佔用可能遠小於它。

**必須知道的 Windows 陷阱**：`DirEntry.stat()` 的 `st_ino` 與 `st_nlink` **恆為 0**
（資料來自 `FindFirstFile` 的 `WIN32_FIND_DATA`，沒有這兩欄，CPython 填空值）。
因此「`e.stat().st_nlink > 1` 就是硬連結」這個判斷**永遠不成立**，會讓人誤以為本機沒有硬連結。
要拿真值只能用 `os.stat()`（`CreateFile` → `GetFileInformationByHandle`），代價是每檔一次開啟。

規則：

- 掃描階段對 **≥200 MB** 的候選項抽樣 160 檔；抽到 `nlink > 1` 或稀疏才做全量精算
  （`measure.py`），全程受 `measure.budget_sec`（預設 60 s）約束。
- 精算結果寫進 `scan['measure']`；項目帶 `measure` 欄位時，`bytes` 必須是 **`releasable`**
  （真的刪掉能還給系統的量），帳面值保留在 `nominal_bytes`。
- **連結落在目標之外的 inode 不計入可釋放**：`nlink` 大於在該路徑內的出現次數時，刪掉本地
  這一份不會釋放資料塊（npm `_npx` 指向 `_cacache` 就是這種）。此量記為 `partial`。
- `releasable == 0` 的項目**取消預設勾選**並在說明標明「刪了不釋放」，避免白做一輪。
- 實體佔用一律用 `GetFileInformationByHandleEx(FileStandardInfo).AllocationSize`，
  **不要用 `GetCompressedFileSizeW`**（它只反映壓縮後大小，簇鬆弛完全看不到，見 §4.2 H6）。
  只對 ≥64 MB 的單檔查，避免全盤逐檔開句柄拖慢掃描。
- 頁面以 `*` 標記被校正過的項目，滑過可看帳面值與差異來源；口徑說明寫在頁尾，不佔首屏。

### 4.2 環境假設清單

程式對作業系統做了一批**隱含假設**。假設不成立時多數不會報錯，只會讓數字變好看——
這是最難發現的一類 bug。凡要改動「大小計算／目錄遍歷／刪除執行／跨進程互動」，
先在下表找相關假設，確認它在你面對的場景仍成立。

可機器驗證的條目已寫成斷言：`python scripts/selftest_assumptions.py`（發版前必跑）。

#### A. 空間計量（直接影響「可釋放」數字）

| # | 程式相信什麼 | 何時失效 | 後果 | 怎麼驗 |
|---|---|---|---|---|
| **H1** | 一個路徑＝一份資料 | 硬連結：cargo `target/`、Python `venv`、pnpm store、`WinSxS`→`System32` | 同份資料算多次，高估 | `selftest_assumptions` H1 |
| **H2** | `st_size`＝實體佔用 | 稀疏檔（WSL `ext4.vhdx`、VM 磁碟）、NTFS 壓縮 | 高估 | 同上 H2（256 MB 稀疏檔實體 0） |
| **H3** | `DirEntry.stat()` 與 `os.stat()` 等價 | **Windows 永遠**（`FindFirstFile` 無 ino/nlink，CPython 填 0） | 硬連結全漏檢，得「本機沒硬連結」的假結論 | 同上 H3 |
| **H4** | 刪掉本地這個連結就釋放資料塊 | `nlink` > 該 inode 在目標內出現次數 | 刪一輪回收 0，白做 | 同上 H1／`partial` 欄位 |
| **H6** | `GetCompressedFileSizeW` 給的是分配大小 | **未壓縮的普通檔**：它只回邏輯大小，簇鬆弛看不到。實測 4200 B 檔案實佔 8192 B，它仍回 4200 | 小檔目錄低估；「實際佔用」其實沒量到 | 同上 H6（須用 `GetFileInformationByHandleEx(FileStandardInfo)`） |
| **H10** | 「零填充」檔案不佔空間 | 單獨 `fsutil file createnew` **仍佔滿簇**；只有再標 `sparse` 才不佔 | 用錯樣本測空間，測試假通過 | 同上 H10 |

#### B. 遍歷與刪除

| # | 程式相信什麼 | 何時失效 | 後果 | 怎麼驗 |
|---|---|---|---|---|
| **H5** | 刪檔就釋放空間 | 第三方檔案篩選器（本機 `360Box64.sys`／`360FsFlt.sys`）把刪除導向回收站 | 空間沒釋放卻以為清了 | H5 只做偵測；實證要在**兩顆碟**各刪 5 MB 比對 |
| **H7** | `'C:'` 可當根目錄 | **永遠**（`'C:'` 隨當前工作目錄解析） | 掃錯目錄、白算 | 同上 H7 |
| **H8** | 一次 `scandir` 能看全 | 權限不足（`System Volume Information`）、reparse point 自引用 | 低估；junction 迴圈 | 看 `denied` 計數；跳 `attributes & 0x400` |
| **H9** | `os.unlink` 是直接刪除 | 改用 `shutil.rmtree` 時**不成立**（見 H25）；第三方篩選器語義隨碟而異 | 空間不釋放，卻以為清了 | 同上 H9（唯一檔名 ＋ `SHQueryRecycleBinW`，等 2.5 s） |
| **H11** | 清回收站會清全部 | `Clear-RecycleBin`／`SHEmptyRecycleBinW` 只動**當前 SID**；不帶碟根時可能清整機 | 誤刪他人資料 | 同上 H11（本機兩個 SID 各有內容） |
| **H12** | 刪除後剩餘空間立即增加 | 篩選器延遲、其他行程同時寫入 | `observed_gain_mb=0` 被誤判為失敗 | 由 H9 覆蓋：同函式取前後值，差值異常先查回收站 |
| **H25** | 用 `shutil.rmtree` 刪目錄＝真刪除 | **本機永遠不成立**：它走 `os.open`＋`dir_fd` 的句柄相對刪除（`SetFileInformationByHandle`），被 360 篩選器導向回收筒；稀疏檔進去還會**實體化**（0 位元組變邏輯大小） | 刪完磁碟反而更滿 | 同上 H25（AST 靜態掃描，全庫禁用；實測：`os.unlink` 真刪、`shutil.rmtree` 進回收筒、自寫逐檔刪真刪） |

#### C. 介面、自動化、發版（非計量，但同樣靜默出錯）

| # | 程式相信什麼 | 何時失效 | 後果 | 怎麼驗 |
|---|---|---|---|---|
| **H13** | zip 與 repo 同內容可直接比對 | Windows 打包成 CRLF、repo 存 LF | 幾十個檔整批假 FAIL | 同上 H13 |
| **H14** | `PostMessage` 合成訊息能測互動 | 涉及 `WH_MOUSE_LL` 等全局鉤子 | 合成全綠、真人全掛 | 人手：用 `mouse_event`／`SendInput` |
| **H15** | `GetCursorPos` 能定位點擊 | DPI 縮放、按下放開間跨列 | 「選了沒反應」 | 人手：用訊息自帶 `lParam` |
| **H16** | 程式座標＝物理像素 | 125%／150% 縮放下 DPI-unaware 程序 | 量到 ×0.8 的假尺寸 | 腳本先 `SetProcessDpiAwareness`；視窗邊界用 `DWMWA_EXTENDED_FRAME_BOUNDS` |
| **H17** | `--window-size` 可指定任意寬 | headless 瀏覽器有最小寬（本機 481 CSS px） | 裁切被當成內容溢出 | 人手：iframe 造真視口量 `scrollWidth` |
| **H18** | `Start-Process` 起的行程能常駐 | 工具端沙箱，呼叫結束即回收 | 監控／桌寵無聲消失 | 人手：只有 OS 工作排程或手動 `.cmd` 能常駐 |
| **H19** | `re.sub` 替換字串是字面量 | 含 `\` 或 `\1` | 路徑反斜線被吃掉，頁面 JS 全掛 | 同上 H19（改用 `lambda m:`） |
| **H20** | 合成 `.click()` 等價真實點擊 | 處理綁在 `onchange`、重繪令舊引用失效 | 測不出勾選 | 人手：`cb.checked=!cb.checked; cb.onchange()` |
| **H21** | `origin/main` 是遠端真實狀態 | 未 fetch（快取可能是舊的） | 誤判「已最新」 | 人手：`git ls-remote origin refs/heads/main` |
| **H22** | 檔案時間戳能證明版本 | **永遠** | 發版比對造假 | 人手：逐檔 sha256 |
| **H23** | `TrackPopupMenu` 支援 owner-draw | 本機只送 `WM_INITMENUPOPUP`，不送 `DRAWITEM` | 選單無法自繪 | 人手：自繪 `Layered` 視窗 |
| **H24** | `SetCapture` 能收視窗外滑鼠 | 只管同執行緒 | 拖不動、放開遺失 | 人手：`WH_MOUSE_LL` ＋ `GetAsyncKeyState` 兜底 |
| **H29** | 刪除後空間一定回收 | 三種情況：篩選器導向回收筒（H25）、快照保存舊塊（H27）、其他行程同時寫入（H12）。**且「回收多少」必須用簇口徑量**，不能用邏輯值算 | `observed_gain_mb=0` 被誤判為刪除失敗，或反過來誤判為「有東西扣著」 | 由 H9／H12／H27 覆蓋；差值異常先查回收筒，再查快照，最後才假設外部扣留 |
| **H26** | `SHQueryRecycleBinW` 的 `i64Size` 是物理佔用 | **永遠**——它讀 `$I` 記的 `st_size`，稀疏檔照報 512 MB | 用它推「能釋放多少」會嚴重高估 | 同上 H2／H6：要物理值必須逐檔 `AllocationSize` |
| **H27** | `vssadmin list shadowstorage` 的 Used／Allocated 是快照**實際佔用的叢集** | **永遠**——它是 VSS 內部記帳值（差異塊的邏輯大小＋容器容量），不等於簇。**2026-11-30 實測**：刪掉報 4.60 GB 的快照，`fsutil volume diskfree` 的 free **零變化**（17.66→17.65 GB，少的 0.01 是同時新建還原點的開銷） | 拿它當「被扣住多少 GB」去解釋磁碟缺口，會憑空發明一個不存在的缺口（本次虛構了 4.4 GB） | 同上 H27：**刪快照前後各跑一次 `fsutil volume diskfree C:`**，看 free 差；不要看 vssadmin 的 used 變化 |
| **H28** | 「清掉 A、磁碟只多 B」⇒ 差額被某機制扣住 | 兩個數**口徑不同**時必然出現假差額。本次 A 是 `SHQueryRecycleBinW` 的邏輯大小（見 H26），B 是 `fsutil` 的簇增量；5.68 GB 邏輯 ≈ 1.02 GB 簇，本來就**沒有缺口** | 誤判 VSS 為真兇，多花一輪調查，並把錯結論寫進文件 | 人工：相減前逐一標口徑（邏輯／簇／記帳），**不同口徑不得相減**；先用口徑解釋完差額，再假設外部扣留機制 |
| **H30** | `MessageBoxW` 彈出就能看見 | **有全螢幕／其他 topmost 視窗時不一定**：只給 `MB_YESNO` 的對話框非 topmost，會被 WorkBuddy／Edge 壓在 z-order 後段。2026-12-02 實測：連點「結束程式」三次，三個確認框都存在、visible/enabled，但全被壓住 → Boss 只看到「沒反應」 | 點了沒反應、重複點叠多層框；事件簿只記 `menu_open`，看不出框其實開了 | 人手：`EnumWindows` 找 `#32770 / DiskGuard` 對話框並看 z-order；修法 `MB_TOPMOST | MB_SETFOREGROUND` ＋ 防重入 flag |
| **H31** | `WM_EXIT`（`WM_APP+7`）送給桌寵顯示窗就會結束 | **永不生效**：顯示窗是 `Layered`，`wndproc` 的 `WM_EXIT` 分支不認它；要送**主訊息窗**（標題 `DiskGuard`、136×38、WS_EX_NOACTIVATE 那顆） | 遙控結束「成功了」但進程還活著，誤判為結束功能壞掉 | 人手：`EnumWindows` 按 PID 列出所有視窗，對有標題的 `DiskGuardPetClass` 送 `WM_CLOSE`；事件簿應出現 `exit` |

**維護約定**

1. 新增或修改「大小計算／遍歷／刪除／跨進程互動」邏輯前，先掃一遍上表。
2. 發現**新的**隱含假設就加一條，編號續用；不要重排既有編號（程式註解會引用）。
3. 能機器驗的**不要只寫文件**，補進 `selftest_assumptions.py`；不能機器驗的寫清「人工怎麼做」。
4. 自測腳本自身**不得製造超過 50 個檔案**——會觸發沙箱批量刪除審批，讓自測變成風險確認。
   且只清自己本輪建立的目錄，不清工作樹（可能夾帶他人殘留）。
5. **報任何量測數（GB／MB／%）之前，先過「口徑五問」**（2026-11-30 因 VSS 誤判而立，見 §4.3）：
   ① 這個數字是什麼口徑——**邏輯大小／叢集佔用／VSS 記帳／Working Set／Private Commit**？
   ② 我要拿它跟哪個數相減？兩者**同口徑**嗎？（不同口徑相減必生假差額）
   ③ 這份資料有沒有**第二個路徑**？（硬連結：`nlink` > 目標內出現次數）
   ④ 差額能不能**先用口徑本身解釋完**？（例如邏輯 5.68 GB ≈ 簇 1.02 GB，本身就不是缺口）
   ⑤ 前四問都排除後，才去假設**外部扣留機制**（快照、備份、篩選器）——而且要用簇口徑去證，不能用記帳值。
6. **拿數字比門檻之前，先回讀指標原文寫的是哪個計數器**（2026-11-30 因 P3 誤判而立，見 M11）：
   NFR 寫「Working Set ≤20 MB」，就不能拿 `PrivateMemorySize64`（Private Commit）去比。
   **Working Set 會被系統 trim 而低估，Private Commit 含 pagefile 而高估**，兩者是不同的量。
   同理，任何「已達標／未達標」的結論，都要附上「用哪個 API／哪個欄位量的」。

---

### 4.3 誤判案例簿（防復發）

本專案最貴的成本不是寫錯程式，而是**把錯的結論寫進文件、再據此做決策**。
下表只記「已經發生過的誤判」，每條都要能回答「日後憑什麼不再犯」。

| # | 誤判（曾寫進文件／口頭結論） | 當時的錯誤依據 | 真相 | 防復發 |
|---|---|---|---|---|
| **M1** | 清 `_npx` 可回收 0.74 GB | 按路徑累加目錄大小 | 幾乎全是 `_cacache` 的硬連結，實釋 **0.12 GB** | H1／H4：刪前先按 `(st_dev, st_ino)` 去重；`partial` 欄位 |
| **M2** | 「本機沒有硬連結」（量 WinSxS 得 0 個） | `DirEntry.stat().st_nlink` | Windows 的 `DirEntry` 沒有 ino/nlink，CPython 填空值 0；改用 `os.stat()` 得 **62,740 個多連結／1.46 GB** | H3：斷言強制用 `os.stat()` |
| **M3** | `GetCompressedFileSizeW` = 實際分配大小 | API 名字像 | 它回**壓縮後大小**；未壓縮普通檔直接等於邏輯大小。實測 4,200 B 檔實佔 8,192 B，它仍回 4,200 | H6：改用 `GetFileInformationByHandleEx(FileStandardInfo).AllocationSize` |
| **M4** | 「小檔一律按 4 KB 向上取整」 | 簇大小推理 | NTFS 對 <約 700 B 的檔採 resident attribute，**一簇都不分配** | H6 斷言同時驗「跨簇放大」與「極小檔不佔簇」兩面 |
| **M5** | 「`os.unlink` 刪完 C: 直刪、沒進回收筒」 | 等 1.2 s ＋ 比對 `$Recycle.Bin` 檔名 | 回收筒寫入有延遲，等 1.2 s 會漏檢。改用 `SHQueryRecycleBinW` 取項目數才看清 | H9：唯一檔名 ＋ `SHQueryRecycleBinW` ＋ 等 2.5 s |
| **M6** | 「自寫逐檔刪除多餘，`shutil.rmtree` 一樣」 | 兩者都是刪目錄 | `shutil.rmtree` 走 `dir_fd` 相對句柄（`SetFileInformationByHandle`），被 360 篩選器**導向回收筒**；`os.unlink` 走 `DeleteFileW` 才放行 | H25：AST 靜態掃描，全庫禁用；統一 `dg_common.rm_tree_direct` |
| **M7** | 「稀疏檔進回收筒會實體化」 | 觀察到刪後磁碟變少 | **從未證實**。變少是因為刪除本身沒釋放，不是實體化 | 已在 HANDOFF 標註「未證實」；未證實的因果不得寫成規則 |
| **M8** | **「清回收桶 5.68 GB 只回 1.02 GB，差額 4.4 GB 被 VSS 快照扣住」** | 用 `SHQueryRecycleBinW` 的**邏輯大小**減 `fsutil` 的**簇增量**，再拿 `vssadmin` 的**記帳值** 4.56 GB 去「對上」差額 | **沒有缺口**。5.68 GB 是 `$I` 記的邏輯大小（H26 自己早寫過），實際簇約 1.02 GB，**完全釋放了**。2026-11-30 20:14 刪掉該快照，free 零變化，證明 vssadmin 的 used 不是簇 | H27／H28：口徑不得混用；差額先用口徑解釋完，再假設外部機制 |
| **M9** | 自測腳本造 1,000 個 1 B 檔來驗簇鬆弛 | 樣本越多越準 | 觸發沙箱批量刪除審批，讓一次自測變成一次風險確認，被當場拒絕 | 維護約定 4：自測不得造 >50 檔、只清本輪目錄 |
| **M10** | 「手機版被撐寬」（headless 截圖 430 px） | `--window-size=430` 的截圖右邊被切 | 瀏覽器有最小寬 481 CSS px，430 是**裁切**不是溢出 | H17：改 iframe 造真 430 px 視口量 `scrollWidth` |
| **M11** | **「常駐記憶體 30–49 MB，未達 ≤20 MB 的 NFR」** | 拿 `Get-Process` 的 `PrivateMemorySize64`（Private Commit）去比 N1 定義的 **Working Set** 門檻。更糟的是 6.43 曾量到 8 MB，卻判為「舊行程被 trim 的**瞬時值**」而排除——**方向反了**：被 trim 後的 7–8 MB 才是穩定態（連採 5 次不變），43–51 MB 才是啟動後未 trim 的峰值 | 按 N1 口徑 Working Set 實測 **7.1 MB**，**早就達標**（甚至低於目標下限 8 MB）。那 30 MB 是提交配額，其中約 27 MB 在 pagefile、不佔實體 RAM；Working Set − Private 僅 3.3 MB | 量測前先看 NFR 原文寫的是哪個計數器；**低值先假設是穩定態、高值先假設是峰值**，連採數次再判；須同時記 Private Commit 供對照 |

**共同模式（兩類）**：

1. **API 回的值不是它名字說的**（M2／M3／M4／M5）：`DirEntry.stat().st_nlink` 恆 0、`GetCompressedFileSizeW` 回壓縮後大小、小檔不佔簇、回收筒寫入有延遲。
2. **兩把尺混用**（M8／M11）：邏輯值減簇值、Private Commit 比 Working Set 門檻。**兩邊數字都對，錯的是把它們放在一起。**

日後遇到任何「量測結果」，先問三句：**這個數字是被量出來的，還是被算出來／猜出來的？誰規定的口徑？我要拿它跟誰比、同口徑嗎？**
