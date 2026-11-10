# 流式备份改造 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把备份频道改成「下载一个 → 上传到 Saved Messages → 删本地」的流水线，磁盘占用恒定，进度可从 Saved Messages 完全重建。

**Architecture:** 备份频道从普通下载流程中剥离，由独立驱动按消息 id 顺序走流水线。进度的事实来源是 Saved Messages 里每条备份消息的 caption（新增 `#c<chat id>` 标签用于按频道检索），本地只保留一份缓存。游标用连续水位线，保证任意时刻被 kill 都不漏文件。

**Tech Stack:** Python 3 / asyncio / pyrogram / pytest

**Spec:** `docs/superpowers/specs/2026-11-10-streaming-backup-design.md`

## Global Constraints

- `file_path_prefix` 必须以 `["chat_title", "media_datetime"]` 开头，否则备份跳过并 warning（现有行为，保留）。
- caption 格式：第一行 `<频道文件夹>/<月份>/<文件名>`，第二行 `#<频道文件夹> #<月份> #c<频道id>`。只在末尾追加 id 标签，前面部分一字不改。
- 频道**串行**执行；`max_backup_task`（默认 3）是单个频道流水线内同时在飞的文件数。本地磁盘峰值 = `max_backup_task` × `max_file_size_mb`。
- 本地文件只在上传调用成功返回 Message 之后删除。
- 不做单文件断点续传：残片一律删除重下。
- 备份频道的超限文件 = 永久跳过；普通下载频道维持现状（`FailedDownload` + 留在 `ids_to_retry`）。
- 不自动续跑；由 `POST api/backup/start` 触发。
- 「截止年月」(`backup_end_month`) 整条链路删除。
- 测试命令：`py.test tests/ -v`；风格检查 `make style_check`。

## Review Focus

以下输入类别 spec 隐含但未被任何任务的主干测试覆盖，按被真实用户踩到的概率排序。每条都已指派给拥有该代码的任务。

1. **Saved Messages 里 caption 被手工改过或根本不是本工具发的** —— 扫描时必须跳过解析不出来的消息，不能抛异常中断整个重建。（Task 2）
2. **文件名不以消息 id 开头** —— 旧文件、特殊命名。`message_id_of` 返回 `None` 时必须当作「无法归属」跳过，绝不能退化成 id `0` 污染水位线。（Task 2）
3. **频道消息 id 不连续** —— 中间有被删除的消息、纯文本消息、不符合媒体类型的消息。水位线必须能跨过这些空洞，否则游标永远卡在第一个空洞前。（Task 3）
4. **上传成功但本地删除失败** —— 文件被占用、只读目录。必须视为已备份（水位线照常推进、记进缓存），只记 warning，不能重传也不能卡住流水线。（Task 5）
5. **Saved Messages 搜索遇到 FloodWait 或结果极多** —— 重建必须分页、遇到 FloodWait 等待后续跑，不能半途返回一个残缺集合当成完整进度（残缺集合会导致水位线倒退并重传）。（Task 2）

---

## File Structure

**新建**
- `module/backup_cursor.py` —— 水位线计算与本地进度缓存。纯数据逻辑，不碰网络，便于单测。
- `tests/module/test_backup_cursor.py`

**重写**
- `module/saved_backup.py` —— caption 编解码、Saved Messages 扫描重建、上传、流水线驱动。删掉按月扫描本地目录的那套（`month_dirs` / `fingerprint` / `month_files` / `BackupState.months`）。
- `tests/module/test_saved_backup.py`

**不动**
- 老的 `saved_backup.json`：新代码不读、不写、不删，留在原地当历史记录。
  新的进度缓存用另一个文件名（`backup_progress.json`），避免格式冲突。

**修改**
- `media_downloader.py` —— 备份频道从 `download_all_chat` 排除；`start_backup` 改为驱动流水线；备份频道的超限永久跳过。
- `module/app.py` —— 删 `backup_end_month`；`backup_to_saved` 不再依赖它。
- `module/gui_config.py` —— `validate_backups` / `set_backups` 去掉 end_month。
- `module/controller.py` —— 去掉 `backup_end_month` 的读写与 `start_backup` 的前置校验。
- `module/static/gui/gui.js` —— 删「截止年月」输入框及其提交字段。

---

### Task 1: caption 带频道 id 标签

**Files:**
- Modify: `module/saved_backup.py`（`caption_for`、新增 `parse_caption`）
- Test: `tests/module/test_saved_backup.py`

**Interfaces:**
- Produces:
  - `caption_for(folder: str, month_dir: str, name: str, chat_id) -> str`
  - `parse_caption(caption: str) -> Optional[Tuple[str, str, str]]` —— 返回 `(folder, month_dir, name)`，第一行不是三段路径则 `None`
  - `chat_tag(chat_id) -> str` —— `"#c<数字>"`，负数 id 去掉减号

- [ ] **Step 1: 写失败测试**

```python
def test_caption_carries_chat_id_tag():
    text = caption_for("频道A", "2026-09", "123 - a.mp4", -1001234567890)
    assert text.split("\n")[0] == "频道A/2026-09/123 - a.mp4"
    assert text.split("\n")[1] == "#频道A #2026_09 #c1001234567890"

def test_parse_caption_roundtrip():
    text = caption_for("频道A", "2026-09", "123 - a.mp4", 1)
    assert parse_caption(text) == ("频道A", "2026-09", "123 - a.mp4")

def test_parse_caption_rejects_foreign_messages():
    # Review Focus 1: 手工发的、被改过的、根本没有 caption 的
    assert parse_caption("") is None
    assert parse_caption("随手记一笔") is None
    assert parse_caption("只有两段/2026-09") is None
```

- [ ] **Step 2: 运行测试确认失败**

Run: `py.test tests/module/test_saved_backup.py -k "caption" -v`
Expected: FAIL（`parse_caption` 未定义 / `caption_for` 参数不匹配）

- [ ] **Step 3: 实现**

在 `module/saved_backup.py` 实现上面三个签名。`chat_tag` 用 `abs(int(chat_id))`，因为 `#c-100…` 里的减号会截断 hashtag。`parse_caption` 取第一行按 `/` 分割成恰好 3 段，否则 `None`。

- [ ] **Step 4: 运行测试确认通过**

Run: `py.test tests/module/test_saved_backup.py -k "caption" -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add module/saved_backup.py tests/module/test_saved_backup.py
git commit -m "feat(backup): tag captions with the chat id"
```

---

### Task 2: 从 Saved Messages 重建已备份 id 集合

**Files:**
- Modify: `module/saved_backup.py`
- Test: `tests/module/test_saved_backup.py`

**Interfaces:**
- Consumes: Task 1 的 `parse_caption`、`chat_tag`
- Produces:
  - `async def backed_up_ids(client, chat_id, folder: str) -> Set[int]` —— 按 `chat_tag(chat_id)` 搜 Saved Messages，解析出所有源消息 id

- [ ] **Step 1: 写失败测试**

用一个假 client，其 `search_messages(chat, query=...)` 是异步生成器，产出带 `caption` 的对象。

```python
async def test_backed_up_ids_reads_message_ids_from_captions():
    client = FakeClient([
        caption_for("频道A", "2026-09", "100 - a.mp4", 7),
        caption_for("频道A", "2026-09", "102 - b.mp4", 7),
    ])
    assert await backed_up_ids(client, 7, "频道A") == {100, 102}

async def test_backed_up_ids_skips_unparseable_and_idless(...):
    # Review Focus 1 + 2
    client = FakeClient([
        "随手记一笔",
        None,
        caption_for("频道A", "2026-09", "无id前缀.mp4", 7),
        caption_for("频道A", "2026-09", "100 - a.mp4", 7),
    ])
    assert await backed_up_ids(client, 7, "频道A") == {100}

async def test_backed_up_ids_waits_out_flood_wait(...):
    # Review Focus 5: 搜索中途 FloodWait 后必须续跑，返回完整集合
    client = FloodOnceClient([...两条...])
    assert await backed_up_ids(client, 7, "频道A") == {100, 102}
```

- [ ] **Step 2: 运行测试确认失败**

Run: `py.test tests/module/test_saved_backup.py -k "backed_up_ids" -v`
Expected: FAIL with "backed_up_ids is not defined"

- [ ] **Step 3: 实现 `backed_up_ids`**

搜索 `chat_tag(chat_id)`，逐条 `parse_caption`；解析为 `None` 或 `message_id_of(name)` 为 `None` 的跳过。`folder` 参数只用于校验 caption 第一段相符（防止同一个 id 标签下混入别的目录）。FloodWait 复用现有的 `_retry_flood_wait` 包装，不能吞掉异常后 `return` 残缺集合。

- [ ] **Step 4: 运行测试确认通过**

Run: `py.test tests/module/test_saved_backup.py -k "backed_up_ids" -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add module/saved_backup.py tests/module/test_saved_backup.py
git commit -m "feat(backup): rebuild the backed-up id set from Saved Messages"
```

---

### Task 3: 水位线与本地进度缓存

**Files:**
- Create: `module/backup_cursor.py`
- Test: `tests/module/test_backup_cursor.py`

**Interfaces:**
- Produces:
  - `watermark(done: Set[int], candidates: List[int]) -> int` —— `candidates` 是频道里按升序排列的、本次应处理的消息 id；返回「从头起连续全部 done 的最后一个 id」，一个都没有则 `0`
  - `class BackupProgress` —— 本地缓存
    - `__init__(self, path: str)`
    - `.cursor(chat_key: str) -> int` / `.set_cursor(chat_key: str, value: int)`
    - `.skipped(chat_key: str) -> Set[int]` / `.add_skipped(chat_key: str, message_id: int)`
    - `.sent(chat_key: str) -> Set[int]` / `.add_sent(chat_key: str, message_id: int)` —— 刚上传完的缓存，挡 Telegram 搜索索引延迟
    - 每次写入立刻落盘（`.tmp` + `os.replace`），读不到或损坏时当空

- [ ] **Step 1: 写失败测试**

```python
def test_watermark_stops_before_the_first_gap():
    assert watermark({100, 101, 103}, [100, 101, 102, 103]) == 101

def test_watermark_crosses_ids_absent_from_candidates():
    # Review Focus 3: 102 被频道删了，不在 candidates 里，不该卡住水位线
    assert watermark({100, 101, 103}, [100, 101, 103]) == 103

def test_watermark_is_zero_when_nothing_done():
    assert watermark(set(), [100, 101]) == 0

def test_watermark_counts_permanently_skipped_ids_as_done():
    # 101 超过 500MB 被永久跳过；它永远不会出现在 Saved Messages 里，
    # 若不算 done，游标会永远卡在 100
    assert watermark({100, 101, 102}, [100, 101, 102]) == 102

def test_progress_survives_reload(tmp_path):
    p = BackupProgress(str(tmp_path / "s.json"))
    p.set_cursor("7", 101); p.add_skipped("7", 105); p.add_sent("7", 103)
    again = BackupProgress(str(tmp_path / "s.json"))
    assert (again.cursor("7"), again.skipped("7"), again.sent("7")) == (101, {105}, {103})

def test_progress_treats_corrupt_file_as_empty(tmp_path):
    (tmp_path / "s.json").write_text("{ not json")
    assert BackupProgress(str(tmp_path / "s.json")).cursor("7") == 0
```

- [ ] **Step 2: 运行测试确认失败**

Run: `py.test tests/module/test_backup_cursor.py -v`
Expected: FAIL with "No module named 'module.backup_cursor'"

- [ ] **Step 3: 实现 `module/backup_cursor.py`**

`watermark` 按 `candidates` 升序扫描，遇到第一个不在 `done` 里的就停，返回上一个；注意是在 `candidates` 的序列上判断连续，不是在整数区间上——频道里被删掉的 id 本就不会出现在 `candidates` 里，不能算空洞。

- [ ] **Step 4: 运行测试确认通过**

Run: `py.test tests/module/test_backup_cursor.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add module/backup_cursor.py tests/module/test_backup_cursor.py
git commit -m "feat(backup): watermark cursor and durable progress cache"
```

---

### Task 4: 删除「截止年月」整条链路

**Files:**
- Modify: `module/app.py:318-321, 681-686`（`backup_end_month` 属性与加载）
- Modify: `module/gui_config.py:250-273, 306-315`（`validate_backups` / `set_backups`）
- Modify: `module/controller.py:617-618`（`current_chats` 的 `backup_end_month`）
- Modify: `module/static/gui/gui.js`（`backupEnd` 相关：行 88/90/96/403-404/478/517）
- Test: `tests/module/test_gui_config.py`、`tests/module/test_controller.py`、`tests/module/test_app.py`

**Interfaces:**
- Produces: `validate_backups(raw) -> Dict[str, bool]`（值从 `(bool, str)` 变成 `bool`）；`set_backups(chats, backups: Dict[str, bool], usernames) -> None`

- [ ] **Step 1: 写失败测试**

```python
def test_validate_backups_returns_plain_flags():
    assert validate_backups({"7": {"enabled": True}}) == {"7": True}

def test_backup_enabled_without_end_month_is_accepted():
    # 旧代码在这里抛 "打开备份的频道请填写截止年月"
    assert validate_backups({"7": {"enabled": True}}) == {"7": True}

def test_set_backups_removes_a_stale_end_month(...):
    chats = [{"chat_id": "7", "backup_to_saved": True, "backup_end_month": "2026-09"}]
    set_backups(chats, {"7": True}, {})
    assert "backup_end_month" not in chats[0]

def test_chat_config_has_no_end_month_attribute():
    assert not hasattr(ChatDownloadConfig(), "backup_end_month")
```

- [ ] **Step 2: 运行测试确认失败**

Run: `py.test tests/module/test_gui_config.py tests/module/test_app.py -k backup -v`
Expected: FAIL

- [ ] **Step 3: 实现**

把 `backup_end_month` 从 `ChatDownloadConfig`、config 加载、`validate_backups`、`set_backups`、`current_chats`、GUI 行模板与提交 payload 中全部移除。`backup_to_saved` 不再 `and chat_config.backup_end_month is not None`。`set_backups` 仍要主动删掉遗留的 `backup_end_month` 键，让老配置文件自动清理。

- [ ] **Step 4: 运行全部测试确认通过**

Run: `py.test tests/ -v`
Expected: PASS（已有的 end_month 相关测试需要一并删除或改写）

- [ ] **Step 5: 提交**

```bash
git add module/app.py module/gui_config.py module/controller.py module/static/gui/gui.js tests/
git commit -m "feat(backup): drop backup_end_month; size limit is the only filter"
```

---

### Task 5: 单文件流水线一步

**Files:**
- Modify: `module/saved_backup.py`
- Test: `tests/module/test_saved_backup.py`

**Interfaces:**
- Consumes: Task 1 `caption_for`
- Produces:
  - `async def backup_one(client, message, folder: str, month_dir: str, file_path: str, temp_path: str, progress_cb=None) -> bool` —— 上传成功返回 `True`，随后删除 `file_path`；上传失败返回 `False` 且同样删除残片

- [ ] **Step 1: 写失败测试**

```python
async def test_backup_one_deletes_the_local_file_after_a_successful_upload(tmp_path):
    f = tmp_path / "100 - a.mp4"; f.write_bytes(b"x")
    assert await backup_one(FakeClient(), msg, "频道A", "2026-09", str(f), "") is True
    assert not f.exists()

async def test_backup_one_deletes_the_remnant_when_the_upload_fails(tmp_path):
    f = tmp_path / "100 - a.mp4"; f.write_bytes(b"x")
    assert await backup_one(RaisingClient(), msg, "频道A", "2026-09", str(f), "") is False
    assert not f.exists()

async def test_backup_one_reports_success_even_if_the_delete_fails(tmp_path, monkeypatch):
    # Review Focus 4: 删不掉也算已备份，否则会重传
    monkeypatch.setattr(os, "remove", raises_oserror)
    assert await backup_one(FakeClient(), msg, "频道A", "2026-09", str(f), "") is True
```

- [ ] **Step 2: 运行测试确认失败**

Run: `py.test tests/module/test_saved_backup.py -k backup_one -v`
Expected: FAIL with "backup_one is not defined"

- [ ] **Step 3: 实现 `backup_one`**

复用现有的 `upload()`（含 `_retry_flood_wait` 与视频/文档分流）。成功的判据是 `upload()` 正常返回，不二次读回。删除包在 `try/except OSError` 里，失败只 `logger.warning`，不改变返回值。月份目录删空后一并 `os.rmdir`，同样吞 `OSError`。

- [ ] **Step 4: 运行测试确认通过**

Run: `py.test tests/module/test_saved_backup.py -k backup_one -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add module/saved_backup.py tests/module/test_saved_backup.py
git commit -m "feat(backup): upload one file then delete it locally"
```

---

### Task 6: 频道流水线驱动

**Files:**
- Modify: `module/saved_backup.py`（`SavedBackup` 重写）
- Test: `tests/module/test_saved_backup.py`

**Interfaces:**
- Consumes: Task 2 `backed_up_ids`、Task 3 `watermark` / `BackupProgress`、Task 5 `backup_one`
- Produces:
  - `SavedBackup.__init__(self, app, state_path: str, download_one: Callable)` —— `download_one(client, message) -> Optional[str]`，由 `media_downloader` 注入，返回本地文件路径或 `None`（跳过/失败）
  - `async def sync_chat(self, client, chat_id, chat_config) -> None`
  - `async def run(self, client) -> None` —— 串行遍历所有 `backup_to_saved` 频道
  - `.status() -> Dict` / `.upload_status() -> Dict`（保持现有返回形状）

- [ ] **Step 1: 写失败测试**

```python
async def test_sync_chat_processes_one_file_at_a_time_and_advances_the_watermark():
    # 三条消息 100/101/102 全成功
    await backup.sync_chat(client, 7, cfg)
    assert progress.cursor("7") == 102
    assert local_dir_is_empty()

async def test_sync_chat_holds_the_watermark_behind_a_failure():
    # 101 上传失败，102 成功 → 水位线停在 100，101 留待下次
    await backup.sync_chat(client, 7, cfg)
    assert progress.cursor("7") == 100

async def test_sync_chat_skips_ids_already_in_saved_messages():
    # backed_up_ids 返回 {100}，100 不应被重新下载
    assert 100 not in downloaded_ids

async def test_sync_chat_never_exceeds_max_backup_task_files_on_disk():
    # app.max_backup_task = 2 → 任意时刻本地文件数 <= 2
    assert max_observed_local_files <= 2

async def test_sync_chat_resumes_from_the_cached_cursor_without_searching():
    # 缓存里有 cursor → 不调用 search_messages
    assert client.search_calls == 0
```

- [ ] **Step 2: 运行测试确认失败**

Run: `py.test tests/module/test_saved_backup.py -k sync_chat -v`
Expected: FAIL

- [ ] **Step 3: 实现 `sync_chat` / `run`**

`sync_chat` 流程：取缓存游标，没有就 `backed_up_ids` 重建；用 `get_chat_history_v2(reverse=True, offset_id=cursor)` 顺序取消息；done 集合 = `backed_up_ids` ∪ `progress.sent`（挡 Telegram 搜索索引延迟）
∪ `progress.skipped`（永久跳过的 id 永远不会出现在 Saved Messages 里，
不并进去游标会永远卡在第一个超限文件前）；用 `asyncio.Semaphore(app.max_backup_task)` 限制在飞数量，每个槽位内串行执行「download_one → backup_one」，完成后 `add_sent`，再用 `watermark` 重算并 `set_cursor`。`run` 逐个频道串行调用，并保留现有的 `file_path_prefix` 前置检查与 warning。

- [ ] **Step 4: 运行测试确认通过**

Run: `py.test tests/module/test_saved_backup.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add module/saved_backup.py tests/module/test_saved_backup.py
git commit -m "feat(backup): drive each chat as a download-upload-delete pipeline"
```

---

### Task 7: 接入下载侧

**Files:**
- Modify: `media_downloader.py:800-812`（`download_all_chat` 排除备份频道）
- Modify: `media_downloader.py:570-582`（备份频道的超限永久跳过）
- Modify: `media_downloader.py:849-919`（`_get_saved_backup` / `start_backup` / `phase` / `_all_chats_finished`）
- Test: `tests/test_media_downloader.py`

**Interfaces:**
- Consumes: Task 6 的 `SavedBackup`
- Produces: `async def _download_for_backup(client, message) -> Optional[str]` —— 注入给 `SavedBackup` 的 `download_one`；内部调用现有 `download_media`，成功返回文件路径，`SkipDownload`/`FailedDownload` 返回 `None`

- [ ] **Step 1: 写失败测试**

```python
async def test_download_all_chat_skips_chats_with_backup_on():
    # 两个频道，一个 backup_to_saved=True → 只有另一个进 download_chat_task
    assert driven_chats == [normal_chat_id]

def test_oversize_is_a_permanent_skip_for_backup_chats():
    assert download_media(...) == (DownloadStatus.SkipDownload, None)

def test_oversize_still_retries_for_normal_chats():
    assert download_media(...) == (DownloadStatus.FailedDownload, None)

async def test_start_backup_clears_leftover_temp_files(tmp_path):
    # 上次中断留下的残片在流水线开始前被删掉
    assert not leftover.exists()
```

- [ ] **Step 2: 运行测试确认失败**

Run: `py.test tests/test_media_downloader.py -k "backup or oversize" -v`
Expected: FAIL

- [ ] **Step 3: 实现**

`download_all_chat` 跳过 `value.backup_to_saved` 的频道。`download_media` 里的超限分支按 `chat_config.backup_to_saved` 分流：备份频道返回 `SkipDownload` 并 `_count_skip(..., "oversize", ...)` 后由调用方写进 `progress.add_skipped`；普通频道保持 `FailedDownload`。`start_backup` 先清 `temp_save_path` 下的残片，再 `SavedBackup.run`。`_backup_only` / `phase()` / `_all_chats_finished()` 相应简化：备份频道不再参与 `_all_chats_finished` 的判定。

- [ ] **Step 4: 运行全部测试与风格检查**

Run: `py.test tests/ -v && make style_check`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add media_downloader.py tests/test_media_downloader.py
git commit -m "feat(backup): run backup chats on their own pipeline"
```

---

### Task 8: GUI 状态与收尾

**Files:**
- Modify: `module/static/gui/gui.js`（`renderBackup`、uploading 标签页文案）
- Modify: `module/controller.py:237-264`（`status()` 里的 backup 字段）
- Test: `tests/module/test_controller.py`、`tests/test_gui_bootstrap.py`

**Interfaces:**
- Consumes: Task 6 的 `.status()` / `.upload_status()`
- Produces: `status()["backup"]` 形如 `{chat_key: {"cursor": int, "done": int, "skipped": int, "current": str}}`

- [ ] **Step 1: 写失败测试**

```python
def test_status_reports_backup_progress_per_chat():
    assert controller.status()["backup"]["7"] == {
        "cursor": 102, "done": 3, "skipped": 1, "current": "正在上传 103 - c.mp4"
    }

def test_status_has_no_end_month_field():
    assert "backup_end_month" not in controller.current_chats()[0]
```

- [ ] **Step 2: 运行测试确认失败**

Run: `py.test tests/module/test_controller.py -k backup -v`
Expected: FAIL

- [ ] **Step 3: 实现**

`status()` 透传新的 backup 字段；`gui.js` 的 `renderBackup` 从展示「已同步月份列表」改为展示「已备份 N 个 / 跳过 M 个 / 当前文件」；重建进度时 uploading 标签页显示「正在检查收藏夹里已有的文件…」（文案已存在，保留）。

- [ ] **Step 4: 运行全部测试与风格检查**

Run: `py.test tests/ -v && make style_check`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add module/controller.py module/static/gui/gui.js tests/
git commit -m "feat(backup): show pipeline progress in the GUI"
```
