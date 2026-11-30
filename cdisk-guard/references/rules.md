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
| **H25** | 刪除後空間一定回收 | `shutil.rmtree` 走相對句柄刪除被篩選器導向回收筒 | 刪了不釋放、回收筒爆炸 | 靜態掃描：全庫禁 `shutil.rmtree`（AST 檢查） |
| **H26** | `SHQueryRecycleBinW` 的 `i64Size` 是物理佔用 | **永遠**——它讀 `$I` 記的 `st_size`，稀疏檔照報 512 MB | 用它推「能釋放多少」會嚴重高估 | 同上 H2／H6：要物理值必須逐檔 `AllocationSize` |
| **H27** | 刪掉的資料塊立刻回到可用空間 | 存在**卷影複製快照**（差分、持久、不自動釋放）時，塊被快照扣住 | 清 5.45 GB 只回 1.02 GB，且查不到新寫入 | 同上 H27：`vssadmin list shadows /for=C:` ＋ `list shadowstorage` |

**維護約定**

1. 新增或修改「大小計算／遍歷／刪除／跨進程互動」邏輯前，先掃一遍上表。
2. 發現**新的**隱含假設就加一條，編號續用；不要重排既有編號（程式註解會引用）。
3. 能機器驗的**不要只寫文件**，補進 `selftest_assumptions.py`；不能機器驗的寫清「人工怎麼做」。
4. 自測腳本自身**不得製造超過 50 個檔案**——會觸發沙箱批量刪除審批，讓自測變成風險確認。
   且只清自己本輪建立的目錄，不清工作樹（可能夾帶他人殘留）。
5. **報「可釋放多少」之前，先問兩個問題**：①這份資料有沒有第二個路徑（硬連結／`nlink` 大於目標內出現次數）？②有沒有快照或備份扣著（`vssadmin`）？兩個都排除，數字才敢寫。
