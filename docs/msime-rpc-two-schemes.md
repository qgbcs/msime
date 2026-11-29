# msime MQTT/Python RPC：两种宿主方案对比与实施回顾

> 版本：2026-11-28 v1
> 范围：msime（水杉输入法）qgb 分支 / Android（Nexus 6P，Android 8.1，API 27，arm64-v8a）
> 设备：`192.168.1.111:5555`（包名 `com.qgb.msime`，0.8.3 / 8003）
> 参考实现：xime（`com.qgb.xime`，topic `Huawei_Nexus6P_568810`）

---

## 1. 目标与约束

1. 仿照 xime 的 Chaquopy + multi_mqtt，给 msime 加远程 RPC：Python 里可直接 `import RpcUiController` / `r = RpcUiController` 调用，功能等价即可（不要求 100% 一致）。
2. 启动默认 `server_mqtt`，HTTP 默认关闭。
3. topic 与 xime 隔离：xime 用 `Huawei_Nexus6P_568810`，msime 用 `msime_Huawei_Nexus6P_568810`。
4. 所有改动在远端 `root@192.168.1.11:1188` 的 `/root/build_xime_home/msime`；上游 `multi_mqtt` 目录不改。
5. 硬约束（用户确定）：
   - Python 只进主进程；`:ime` 绝不启 Python。
   - 键盘在 `:ime`（`MSIMEInputService`，manifest 声明 `android:process=":ime"`），跨进程用 ContentProvider。
   - 主进程新增 `MSIMEApplication` 并用 `isMainProcess()` 守卫。
   - 主进程不被键盘保活 → 需要 `specialUse` 前台服务 + `BOOT_COMPLETED`。
   - `:ime` 提供不导出、同 uid 的 `RpcImeProvider`；不可用时返回 `ime_not_active`，绝不拉起 `:ime`。

---

## 2. 两种方案

### 2.1 方案 A：主进程宿主（已实现、已上机）

```
com.qgb.msime（主进程）
  MSIMEApplication.onCreate()
    └─ if (!isMainProcess()) return;
       ├─ RpcUiController.initialize(this)
       ├─ startService(RpcForegroundService)   // specialUse, START_STICKY, 通知 id 20737
       └─ Thread#startPython()
            └─ Python.start(AndroidPlatform) + app.start(log, filesDir)
                 └─ MQTTServer.start(block=False)  // request topic msime_Huawei_Nexus6P_568810

com.qgb.msime:ime（键盘进程，无 Python）
  MSIMEInputService
    └─ rpcCall(method, arg, extra)
       type / pressKey / pick / pageDown / pageUp / reset / state / diagnostics / uiSnapshot
         ↑ ContentProvider（RpcImeProvider，exported=false，同 uid）
         └─ 主进程 RpcUiController.ime*()
```

要点：
- RPC 与输入法状态解耦：输入法被切走也不影响 MQTT RPC（实测）。
- Python/Chaquopy 崩溃不影响键盘打字。
- 代价：主进程常驻前台服务（用户可见通知「水杉远程控制」）。
- Android 8.1 上 `startForeground` 走 API < 34 分支；API 34+ 才传 `FOREGROUND_SERVICE_TYPE_SPECIAL_USE`。

### 2.2 方案 B：`:ime` 优先单宿主 + 交接（v3 设计，未实现）

```
:ime 达到 ready（brokers_online>=3 且已订阅 request topic）
  └─ abstract Unix socket \0msime_rpc_host_<uid> 推 {"ready":true,"brokers":N,"pid":P}
       └─ 主进程收到 → mqtt_net.stop() → STANDBY（不杀进程、不退 Python）
            └─ :ime 成为唯一 RPC 宿主；输入同进程直调，零 IPC

socket EOF（:ime 进程死亡）
  └─ 主进程 mqtt_server.start(block=False) 重新接管

主进程启动
  └─ 先尝试 connect 已存在的宿主；连不上就自己当 host
```

设计约定：
- 单宿主优先，接受短暂双答；目标只有一个：MQTT RPC 始终可用。
- 优先级 `:ime` > 主进程；`:ime` ready 后主进程让出；`:ime` 失联时主进程接管。
- 新装、未启用键盘：`:ime` 不存在 → 主进程托管（仍需前台服务）。
- 启用键盘后：`:ime` 继承系统保活，进程重建时 `Application.onCreate` 自动重启 Python。
- 滞回：ready 连续确认 + 最短交接间隔 15s；可选 20~30s socket ping 防线程卡死。
- 不开状态文件、不做 1s 心跳。
- 能力桥 `RpcHost`（jclass）：设置、日志、统计 + `NativeClient` 的 JSON 方法。
- 能力被进程劈开，IPC 方向随宿主位置变化：宿主在主进程 → 输入走 IPC；宿主在 `:ime` → 账号刷新/资源包安装/更新/Home UI 走反向 IPC。
- 输入接口：主进程宿主时用 `RpcImeProvider`；`:ime` 宿主时同进程直调。
- 降级：键盘不可用返回 `ime_not_active`；判断优先用 `Settings.Secure.default_input_method`（`enabled_input_methods` 在 targetSdk>33 会抛异常——xime 实测）。
- MCP：`crates/mcp-server` 是 rmcp stdio 二进制，工具面不含输入驱动；要复用 Rust 能力应包装 `host-api` / `NativeClient`，不要包 MCP。
- 已识别风险：双答窗口同一 req_id 执行两次（imeType/imeKey 会打两遍字）；交接丢 Python 内存态；Chaquopy 17 × Gradle 9.5.1 / AGP 8.13.2 需实测；16KB page；APK 体积上升；abstract socket 名全局需带 uid 后缀；R8 已有 `-dontobfuscate` + `-keep class app.msime.android.**`，jclass 按名查找安全。

---

## 3. 历史回顾（时间线）

### 3.1 需求与架构
- 起点：「仿造 xime 的 chaquopy 和 multi_mqtt，同样加入 RPC 控制功能；启动时默认 server_mqtt；完成后在 .111:5555 安装验证；xime 已占用 `Huawei_Nexus6P_568810`，msime 需要换 topic」。
- 确定 msime topic：`msime_Huawei_Nexus6P_568810`。
- 确定进程架构：Python 只进主进程、`:ime` 不启 Python、ContentProvider 跨进程、`specialUse` 前台服务 + `BOOT_COMPLETED`、不可用时 `ime_not_active`。

### 3.2 代码落地（远端 `/root/build_xime_home/msime`）
新增：
- `platforms/android/java/app/msime/android/MSIMEApplication.java`（进程守卫 + 初始化 + startPython）
- `platforms/android/java/app/msime/android/RpcForegroundService.java`（specialUse，`START_STICKY`）
- `platforms/android/java/app/msime/android/RpcBootReceiver.java`（BOOT_COMPLETED）
- `platforms/android/java/app/msime/android/rpc/RpcUiController.java`（约 720 行，公开静态方法入口）
- `platforms/android/java/app/msime/android/rpc/RpcImeProvider.java`（不导出、同 uid）
- `platforms/android/python/app.py`（约 600 行：RPC 配置迁移、默认 topic、HTTP 开关、`build_info`、`mqtt_stats_report` 等）
- `platforms/android/python/multi_mqtt/`（从上游复制：`U.py`、`multi_mqtt.py`、`realtime_editor.py`、`rpc_config.py`、`rpc_executor.py`、`rpc_tcp.py`、`server_http.py`、`server_http_asgi.py`、`server_http_wsgi.py`、`server_mqtt.py`）

修改：
- `platforms/android/AndroidManifest.xml`：`android:name=".MSIMEApplication"`；`FOREGROUND_SERVICE_SPECIAL_USE`；三个新组件；`MSIMEInputService` 的 `android:process=":ime"`。
- `platforms/android/java/app/msime/android/core/MSIMEInputService.java`：`rpcActive`/`active()`/`rpcHandler()`/`rpcCall(...)` 与 `rpcSnapshot/rpcPick/rpcDiagnostics/rpcUiSnapshot`。
- `platforms/android/gradle-app/app/build.gradle.kts`：Chaquopy 17 插件、`version="3.13"`、`buildPython=/usr/bin/python3.13`、pip（paho-mqtt / ecdsa / requests）、`sourceSets` 指向 `platforms/android/python`。
- `platforms/android/gradle-app/build.gradle.kts` / `settings.gradle.kts`：插件版本与 `gradlePluginPortal()`。
- `platforms/android/gradle-app/app/proguard-rules.pro`：keep `com.chaquo.python.**`、`app.msime.android.rpc.**`。

### 3.3 构建与体积
- 首次构建 143MB（150,006,024 B）：默认 `MSIME_ANDROID_OMIT_ON_DEMAND=0`，把 `assets/dictionary/msime-wubi.db`（142,508,032 B）打进包。
- 瘦包构建（`MSIME_EDITION=qgb` + `OMIT_ON_DEMAND=1`）→ **73,165,967 B**，SHA256 `8899bd02fdf86a74c5566b5a70d62707e32e61ddae9362db19070ee2a10fbf47`；`msime-wubi.db` 已剔除、`msime-pinyin.db`（73,891,840 B）保留、Chaquopy 运行时在包内。
- 用户要求：把 `MSIME_ANDROID_OMIT_ON_DEMAND=1` 改成 `debug_build_secexp.sh` 的默认值。已改第 26 行为 `${MSIME_ANDROID_OMIT_ON_DEMAND:-1}`。
- 默认参数（不传任何环境变量，即 full 版 + 默认瘦包）重建实测：**98,351,650 B**，SHA256 `678871a78148ef49d56c1f539afbedeeb519526f321d0e0a094563a6427e385e`，`error:` 计数 0，`msime-wubi.db` 不存在。
- 体积差异说明：历史 60,636,185 B 的包是 qgb 瘦包且**当时还没有 Chaquopy**；现在 qgb 瘦包 73.17MB，多出的约 12.5MB 是 Python 运行时（`libpython3.13.so` 5,392,048 B + stdlib/pip 包）。

### 3.4 传输链路
- Space 文档地址 `huggingface1Q/q` 不可用（返回 “Preparing Space” HTML），实际 `SPACE_ID=huggingface1Q/a`、`SPACE_SUBDOMAIN=huggingface1q-a`，应使用 `https://huggingface1q-a.hf.space`。
- Space RPC 单连接下载仅约 51KB/s，150MB 需近 1 小时 → 放弃。
- GitHub 中转：`upgit.py` 单文件 >100MB 被拒（`File out/msime-android-qgb.apk is 143.06 MB; this exceeds GitHub's file size limit of 100.00 MB`）；`split -b 75M` 分卷后自写 `/tmp/push_parts.py` 推 `msime-relay` 分支到 `eightobox/xime-relay-test`；国内用 `https://ghfast.top/<raw_url>` 下载；SHA256 校验一致。

### 3.5 安装与 RPC 打通
- `adb install -r` 成功；launcher alias `.MainActivityClassic` 用 `am start -n` 会报 Activity does not exist，改用 `monkey -p com.qgb.msime -c android.intent.category.LAUNCHER 1`。
- 初测 RPC 全部超时：客户端缺 key、broker 数不足。用户给出可用参数后立即打通：
  ```python
  client_mqtt.rpc(code, t='msime_Huawei_Nexus6P_568810', o=30, k=2**222, mb=6)
  ```
- RPC 命名空间暴露两种入口：Python 风格 `build_info()`、`mqtt_stats_report()`，以及 Java 类 `RpcUiController.*`。
- 实测通过：`build_info()` / `RpcUiController.buildInfo(False)`；`imeType('nihao')` → 候选「你好/你号/你好像…」；同一请求内 `imeType('nihao')` + `imePick(0)` 后，`uiautomator` 读到短信输入框 `compose_message_text` 文本为「你好」（上屏成功）；`imePageDown` page 0→1、`imePageUp` 回 0；`imeKey('a')` → `editing_text=nihaoa`；`imeReset` → `editing_text=''`；`imeDiagnostics` / `imeUiSnapshot` 正常。
- 无会话时统一返回 `{"ok":false,"error":"ime_not_active"}`，且不会拉起 `:ime`。

---

## 4. 方案 A 实测指标（2026-11-28 22:00–22:08）

### 4.1 包与运行时

| 指标 | 实测值 |
|---|---|
| base.apk | 73,165,967 B（arm64-v8a） |
| 版本 | 0.8.3 / 8003 / minSdk 27 / targetSdk 36 |
| 首次安装 / 最近更新 | 17:56:42 / 21:41:15 |
| 词典 | `msime-pinyin.db` 73,891,840 B；无 `msime-wubi.db` |
| Python | Chaquopy 17 / CPython 3.13；`libpython3.13.so` 5,392,048 B |
| MQTT | `mqtt_net.clients` = 14 个 broker 客户端；订阅 topic 仅 `msime_Huawei_Nexus6P_568810` |

### 4.2 进程（空闲、回桌面后）

| 指标 | 主进程 `com.qgb.msime` | `com.qgb.msime:ime` |
|---|---|---|
| oom_score_adj | 200（前台服务） | 200（键盘隐藏）/ 100（键盘弹出） |
| curProcState | 4（FOREGROUND_SERVICE） | 7（隐藏）/ 3（弹出） |
| treatLikeActivity | false | true |
| lastPss（ProcessRecord） | 129MB | 65MB |
| meminfo TOTAL PSS | 80.8MB（峰值采样 133MB） | 45.4MB（峰值 87.9MB） |
| RSS | 128–137MB | 93–115MB |
| CPU（60s 差分，HZ=100） | +358 ticks ≈ 单核 6.0% | +183 ticks ≈ 单核 3.1% |
| 保活 | `RpcForegroundService`，isForeground=true，`START_STICKY`，通知 id 20737「水杉远程控制」 | system_server 绑定 `MSIMEInputService`（BIND_IMPORTANT） |

`:ime` 桌面态得到的 adj=200 / curProcState=7 / treatLikeActivity=true 与 xime 实测数字一致。

### 4.3 可用性场景矩阵

| 场景 | 进程 | RPC | `ime.*` |
|---|---|---|---|
| 亮屏 + msime 为默认输入法 | 双进程存活 | ok，130–280ms | 全部接口 ok |
| 息屏 Dozing 60s | 双进程存活 | ok，465–791ms | ok |
| 切走默认输入法（Gboard） | 主进程存活；`:ime` 降为 adj=901 / state=15（cached） | ok（不受影响） | `ime_not_active` |
| 回桌面 | 主 200/4；`:ime` 200/7 | ok（单次 1.36s） | ok |
| `am kill com.qgb.msime` | 双进程均存活（前台服务保护） | ok | ok |
| `am force-stop com.qgb.msime` | 双进程全灭，`stopped=true`，默认输入法被系统切到 Gboard | 10s 超时失败 | — |
| force-stop 后 `monkey` 拉起 | **8.39s 后 RPC 就绪**；`:ime` 不再自动起 | ok | 需重设默认输入法 |

补充：本轮 6 组探测出现 3 次 30s 超时（2 次在 force-stop 期间；1 次为正常态单发超时，前后请求均 ok，伴随 `server_from` 从 codenow.cn 切到 test.mosquitto.org）。

---

## 5. 方案 B 的预期指标（按实测数据推断，未构建验证）

| 指标 | 推断值 | 依据 |
|---|---|---|
| 键盘启用后 `:ime` 优先级 | adj=100/state=3（显示）或 200/7（隐藏） | 方案 A 实测 `:ime` 同值 |
| `:ime` 内存 | 预计 110–150MB PSS | 键盘+词典实测 45–88MB + Python/MQTT 实测 81–133MB（现分处两进程） |
| 主进程（STANDBY） | 可停前台服务与通知；进程可被回收 | 设计目标 |
| 进程重建到 RPC ready | 约 8s 量级 | 方案 A 冷启动实测 8.39s |
| APK 体积 | 不变（73,165,967 B） | 代码/依赖相同 |

---

## 6. 优缺点对比

| 维度 | 方案 A（主进程宿主，已实现） | 方案 B（`:ime` 优先单宿主，v3） |
|---|---|---|
| RPC 可用性 | 主进程存活即可用，与输入法状态无关（实测切走 IME 仍 ok） | `:ime` ready 时由键盘进程承载；`:ime` 失联回落主进程 |
| 保活强度 | 前台服务 adj=200/state=4；实测息屏 60s、`am kill` 均存活 | 当前输入法进程由 system_server 绑定：adj=100/state=3（显示）、200/7 + treatLikeActivity（隐藏），与 xime 数字一致 |
| 常驻通知 | 有（id 20737） | 有 `:ime` 时可停掉 |
| 输入延迟 | 跨进程 Provider（IPC 一次） | 宿主在 `:ime` 时零 IPC |
| 崩溃隔离 | Python 崩溃不影响键盘 | Python 与键盘同进程，崩溃/卡顿直接影响打字 |
| 内存分布 | 主进程 81–133MB；`:ime` 45–88MB | 集中在 `:ime`，预计 110–150MB |
| 实现复杂度 | 低：单宿主、无交接状态机 | 高：ready 判定、socket 交接、滞回、双向 IPC、双答去重 |
| 交接风险 | 无 | 双答窗口同一 req_id 执行两次；交接丢 Python 内存态，进行中命令可能中断 |
| 恢复时间 | force-stop 后 8.39s（手动拉起）；`START_STICKY` 支持系统重启服务 | `:ime` 重建同样需 Python 初始化 + broker 连接；系统在打字时重建会带来首键延迟风险 |
| 新装/未启用键盘 | 主进程托管（前台服务） | 同样需要主进程托管 → 两套模式并存 |
| force-stop | 全灭（Android 语义），且默认输入法被切走 | 全灭，且 `:ime` 不存在，同 A |

---

## 7. 未验证项

1. 真实重启后的 `BOOT_COMPLETED` 恢复：本轮未做（重启会丢失无线 adb 连接）。
2. 方案 B 的 Chaquopy-in-`:ime` 已在 v3 最小原型实测可用（见 §10）；abstract Unix socket 交接、`mqtt_net.stop()` → `start()` 重建、双答去重仍未实现。
3. `Settings.Secure.enabled_input_methods` 在 targetSdk>33 抛异常为 xime 实测结论；msime（targetSdk 36）当前用服务 active 标记，未单独验证该 API。
4. 方案 A 在系统内存压力下的 LMK 行为（未构造压力场景）。

---

## 8. 复测方法（保证两方案指标可比）

```bash
# 包体积
adb shell ls -l /data/app/com.qgb.msime-*/base.apk

# 进程与内存
adb shell "ps -A -o PID,PPID,RSS,NAME | grep -i msime"
adb shell "dumpsys meminfo com.qgb.msime | grep 'TOTAL '"
adb shell "dumpsys meminfo com.qgb.msime:ime | grep 'TOTAL '"

# 优先级 / procState / treatLikeActivity
adb shell "dumpsys activity processes | grep -E 'ProcessRecord\{.*:com.qgb.msime' -A18 | grep -E 'ProcessRecord|oom:|curProcState=|lastPss=|treatLikeActivity='"

# 前台服务与通知
adb shell "dumpsys activity services com.qgb.msime | grep -E 'isForeground|foregroundId'"
adb shell "dumpsys notification --noredact | grep -E 'pkg=com.qgb.msime'"

# CPU（/proc/<pid>/stat 第 14/15 字段，HZ=100）
adb shell "cat /proc/<pid>/stat | cut -d' ' -f14,15"

# 输入法状态
adb shell "dumpsys input_method | grep -E 'mCurMethodId|mBoundToMethod|mInputShown|mServedView'"

# 场景
adb shell "input keyevent 223"          # 息屏；224 唤醒
adb shell "ime set com.google.android.inputmethod.latin/com.android.inputmethod.latin.LatinIME"
adb shell "am kill com.qgb.msime"
adb shell "am force-stop com.qgb.msime"
adb shell "monkey -p com.qgb.msime -c android.intent.category.LAUNCHER 1"
```

```python
# RPC
import sys; sys.path.insert(0, r'c:\test\github\multi_mqtt')
from client import client_mqtt
client_mqtt.rpc("r=RpcUiController.buildInfo(False)",
                t='msime_Huawei_Nexus6P_568810', o=30, k=2**222, mb=6)
```

---

## 9. 结论（基于实测）

- 方案 A 已完整实现并在真机验证：APK 73.17MB，主进程（前台服务）与 `:ime`（系统绑定）各自达标；RPC 与输入法状态解耦；force-stop 是唯一全灭场景（Android 语义，无法规避）。
- 方案 B 的收益集中在键盘启用后的保活强度（系统绑定、可免通知）与零 IPC 输入；代价是交接状态机、双答重复执行、交接丢内存态，以及 Python 与键盘同进程带来的稳定性/内存集中问题。
- 两方案 APK 体积相同，差异只在运行时进程结构与可用性边界；方案 B 的所有收益在“键盘已启用”前提下才成立，新装/未启用键盘时仍回归方案 A 的主进程托管模式。

---

## 10. v3 最小原型 A/B 实测（2026-11-28，Nexus 6P / API 27）

A 包 = `3bd661a`（host=main：Python + 前台服务在主进程）；B 包 = `60ea8ed`（host=ime：Python/MQTT 在 `:ime`，未实现 abstract socket 交接/滞回/双宿主）。同设备、同 topic、同客户端参数（`o=30, k=2**222, mb=6`）。

| 指标 | A（main 宿主） | B（:ime 宿主） |
|---|---|---|
| APK 字节 / sha256 前缀 | 73,165,967 / `8899bd02` | 73,166,943 / `f0e1affc` |
| force-stop 后冷启动 → RPC ready | 4.41 s（monkey 拉起主界面） | 8.26 s（`ime set` 触发系统绑定 `:ime`） |
| 只开键盘、不打开主界面 | **RPC 不可用**：`:ime` 起来但主进程/Python 不启动，8.7 s 超时 | **可用**：`:ime` 就是宿主 |
| imeState n=20 | 20/20 ok | 18/20 ok（2 次无回包，broker 侧） |
| imeState 服务端延迟 | p50 551 ms / p95 1024 ms（mosquitto） | mosquitto p50 497 / p95 1146；codenow p50 147 / p95 251 |
| imeKey('a') n=20 | 20/20 ok；p50 644 / p95 1327 ms | 20/20 ok；mosquitto p50 687 / p95 1350；codenow p50 223 / p95 504 |
| PSS（键盘弹出） | 主 135,311 K + `:ime` 66,039 K = 201,350 K | 主 96,607 K + `:ime` 98,631 K = 195,238 K |
| PSS（键盘隐藏） | 主进程常驻（FGS），`:ime` 常驻 | 主 95,897 K、`:ime` 90,143 K；主进程被杀后 `:ime` 51,790 K |
| `am kill-all` 压力 | 两进程均存活（FGS + 系统绑定） | 两进程均存活（系统绑定 IME + 前台 Activity） |
| 切走默认输入法 | 传输不断，UI 操作返回 `ime_not_active`，切回 0.4 s 恢复 | 同左（`:ime` 不被杀） |
| 双答（gather_window=1 s，10 请求） | 0 条额外回包（1 次超时） | 0 条额外回包 |
| 主进程前台服务 | 有 `RpcForegroundService` | 无（设计如此） |

实测结论：

- **延迟差异不成立**：同 broker 下 A/B 的 `latency_ms` 落在同一分布，波动主要来自 test.mosquitto.org（p95 可达 1.3 s）。B 的 RPC 输入少一次跨进程 IPC，但被 MQTT 往返淹没。
- **内存总量几乎相同**：B 少约 6 MB（约 3%），只是把 Python 的内存从主进程搬到 `:ime`。
- **B 的真实收益是可用性边界**：键盘在任意应用里被拉起即可提供 RPC，无需用户先打开 msime 主界面；A 在“只开键盘”场景完全不可用。
- **B 的代价是冷启动**：`:ime` 的 `MSIMEInputService.onCreate` 结束后才启动 Python（日志显示 onCreate → `RpcImeHost.start` 约 4.8 s），首答约 8.3 s；A 是应用启动即起线程，4.4 s。
- B 本题为最小原型，没有 abstract socket 交接、ready 门限、15 s 滞回、双宿主去重；双答为 0 是“单宿主”的结果，不代表完整 v3。

---

## 11. v3 完整版（方案 B 落地）设计与实测（2026-11-29，Nexus 6P / API 27）

构建：`MSIME_EDITION=qgb MSIME_RPC_HOST=ime MSIME_ANDROID_OMIT_ON_DEMAND=1 ./debug_build_secexp.sh`；
APK `com.qgb.msime` 0.8.3（8003），73,173,503 B，sha256 `d3e808ec…`。

### 11.1 结构

- **单宿主租约** `files/rpc/host.lock`：`flock(LOCK_EX|LOCK_NB)`，进程退出时内核自动释放，作为“谁是唯一宿主”的权威信号。
- **心跳** `files/rpc/host.pid`：宿主每 5 s 原子重写 `"<pid> <role> <epoch_ms>"`；超过 20 s 未刷新视为失联。
  Android 应用沙箱内 `/proc/<其它进程 pid>` 不可见（同 uid 也不行，实测 `os.path.exists('/proc/11857')` 返回 False），
  因此存活判断只能靠心跳新鲜度，不能读 `/proc`。
- **:ime 首选**：`MSIMEInputService.onCreate()` 最开头启动 Python（role=ime）；若主进程正持有租约，
  写 `files/rpc/ime_wait.pid` 申请接管，主进程连续 15 s 见到它才交接。
- **主进程看门狗**：`RpcForegroundService`（specialUse + BOOT_COMPLETED）在主机进程常驻一个 Python 待命者
  （role=main，每 3 s 由 Java 巡检拉起）；它每 2 s 尝试抢锁，抢到即订阅 MQTT。
- **ready 门限**：`wait_connected(3, 25)`，25 s 未满 3 个 broker 则降级继续服务（日志 `ready with N/3 brokers (degraded)`）。
- **重叠交接**（消除交接空窗）：主进程决定交接后先释放租约并写 `handoff.pid`，自己继续服务；
  :ime 看到授权后先订阅，至少连上 1 个 broker（8 s 上限）后写 `ime_ready.pid`；
  主进程看到 `ime_ready.pid` 才停机（`multi_mqtt` 关闭 6 个连接需 ~7 s）。
- **故障接管**：宿主进程崩溃 → flock 随进程退出释放 → 对端下一次抢锁即接管，不必等心跳过期。
- **构建开关**：`MSIME_RPC_HOST=ime` 为 B（本版）；`=main` 回退到 A（Python 全程在主进程）。

### 11.2 实测数据

| 场景 | 结果 |
|---|---|
| 重启 → `boot_completed` | 136.8 s（设备开机耗时） |
| 重启后 RPC ready | boot_completed 后 1.25 s（:ime 3119 为首答宿主；main 5878 同时存活） |
| `:ime` 宿主崩溃（定向 `os._exit(9)`） | main 接管 **0.81 s**，全程中断 0.81 s |
| 开键盘 main→:ime 重叠交接 | `host.pid` 切到 `:ime` 用时 21.7 s（含 15 s 滞回 + :ime 冷启动）；轮询期间最大中断 0.2 s（另一轮 2.17 s） |
| 稳定期双答（gather_window=1 s） | `_extra_responses` = 0 |
| 旧版（无重叠交接，sha `16ce3c93…`） | 交接中断 8–10 s（`multi_mqtt.stop()` ~7 s + :ime 建连） |
| `:ime` 进程内 Python 冷启动 | 首次订阅约 5–6 s；broker 数量多时为 `1/3 (degraded)`，客户端仍可正常收发 |

### 11.3 已知边界

- 重叠交接窗口（主进程停机 ~7 s）内同一请求可能被执行两次；本次实测稳定期额外回包为 0。
- 主进程持有 specialUse 前台服务通知（渠道 IMPORTANCE_MIN），为 RPC 不中断的代价；
  `MSIME_RPC_HOST=ime` 下该服务只做看门狗与待命 Python，不直接持有 MQTT（可重叠期除外）。
- 定向杀进程的方法：RPC 里用 `r=__import__('os')._exit(9) if ':ime' in open('/proc/self/cmdline').read() else 'skip'`，
  避免在重叠期误杀正在服务的主进程。
