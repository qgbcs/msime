import os
import sys
import traceback
import threading
import time
import json
import shutil
import tempfile
from pathlib import Path

MAX_LOG_BYTES = 100 * 1024
MAX_LOG_LINES = 1000

# msime 的默认请求 topic。xime 已占用 Huawei_Nexus6P_568810，
# 这里加 msime_ 前缀，避免同一台设备上两个应用互相收消息。
DEFAULT_REQUEST_TOPIC = "msime_Huawei_Nexus6P_568810"


try:
    from java import jclass
    RpcUiController = jclass("app.msime.android.rpc.RpcUiController")
except Exception:  # pragma: no cover - chaquopy/python-only test environments may not expose Java.
    RpcUiController = None


def load_rpc_config(config_path):
    defaults = {
        "http_enabled": False,
        "http_port": 1144,
        "http_host": "0.0.0.0",
        "http_key": "",
        "mqtt_enabled": True,
        "request_topic": DEFAULT_REQUEST_TOPIC,
    }
    try:
        with open(config_path, "r", encoding="utf-8") as config_file:
            values = json.load(config_file)
        if isinstance(values, dict):
            defaults.update(values)
    except (OSError, ValueError):
        pass
    if not defaults.get("request_topic"):
        defaults["request_topic"] = DEFAULT_REQUEST_TOPIC
    return defaults


def _ensure_multi_mqtt_path():
    submodule_root = os.path.join(os.path.dirname(__file__), "multi_mqtt")
    if submodule_root not in sys.path:
        sys.path.insert(0, submodule_root)


def get_rpc_config_path(files_dir=None):
    _ensure_multi_mqtt_path()
    import server_mqtt
    _configure_rpc_config_path(server_mqtt, files_dir)
    return os.fspath(server_mqtt.RPC_CONFIG_PATH)


def _configure_rpc_config_path(server_mqtt, files_dir, requested_path=None):
    if not files_dir:
        if requested_path is not None:
            raise ValueError("保存 RPC 配置路径需要应用私有目录")
        return

    files_path = Path(files_dir)
    path_state = files_path / "rpc_config_path.txt"
    previous_path = Path(server_mqtt.RPC_CONFIG_PATH)
    if requested_path is not None:
        path_value = str(requested_path).strip()
        if not path_value:
            raise ValueError("RPC 配置路径不能为空")
        config_path = Path(path_value)
    elif path_state.is_file():
        path_value = path_state.read_text(encoding="utf-8").strip()
        if not path_value:
            raise ValueError(f"RPC 配置路径记录为空: {path_state}")
        config_path = Path(path_value)
    else:
        config_path = files_path / "rpc.json"

    if not config_path.is_absolute():
        raise ValueError("RPC 配置路径必须是绝对路径")
    config_path = Path(os.path.abspath(os.fspath(config_path)))
    if config_path == path_state:
        raise ValueError("RPC 配置文件不能与路径记录文件相同")
    if config_path.exists() and not config_path.is_file():
        raise ValueError(f"RPC 配置路径不是文件: {config_path}")

    config_path.parent.mkdir(parents=True, exist_ok=True)
    with server_mqtt._RPC_CONFIG_LOCK:
        if (
            config_path != previous_path
            and not config_path.exists()
            and previous_path.is_file()
        ):
            shutil.copy2(previous_path, config_path)

        fd, temp_path = tempfile.mkstemp(
            prefix=".rpc-config-path.", suffix=".tmp", dir=files_path
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as path_file:
                path_file.write(os.fspath(config_path))
                path_file.write("\n")
                path_file.flush()
                os.fsync(path_file.fileno())
            os.replace(temp_path, path_state)
        except Exception:
            try:
                os.unlink(temp_path)
            except FileNotFoundError:
                pass
            raise

        server_mqtt.RPC_CONFIG_PATH = config_path


def _ensure_default_request_topic():
    """rpc.json 里没有 request_topic 时写入 msime 专用 topic，避免与 xime 抢消息。"""
    import server_mqtt
    stored = server_mqtt._read_rpc_config_document()
    if not stored.get("request_topic"):
        server_mqtt._write_rpc_config_updates({"request_topic": DEFAULT_REQUEST_TOPIC})


def get_rpc_settings(files_dir=None):
    _ensure_multi_mqtt_path()
    import server_mqtt
    _configure_rpc_config_path(server_mqtt, files_dir)

    stored = server_mqtt._read_rpc_config_document()
    try:
        effective = server_mqtt.rpc_config_get()
    except ValueError:
        fallback_stored = dict(stored)
        if not fallback_stored.get("request_topic"):
            fallback_stored.pop("request_topic", None)
        if not fallback_stored.get("pub_key"):
            fallback_stored.pop("pub_key", None)
        effective = server_mqtt._json_rpc_config(
            server_mqtt._normalize_rpc_config(fallback_stored)
        )
    server = globals().get("mqtt_server")
    runtime_pub_key = getattr(
        getattr(server, "mqtt_net", None), "server_public_key_bytes", None
    )
    if isinstance(runtime_pub_key, bytes):
        runtime_pub_key = runtime_pub_key.decode("utf-8", errors="replace")
    if not isinstance(runtime_pub_key, str) or not runtime_pub_key:
        runtime_pub_key = effective["pub_key"] or ""
    settings = {
        "http_enabled": False,
        "http_port": 1144,
        "http_host": "0.0.0.0",
        "http_key": "",
        "mqtt_enabled": bool(stored.get("mqtt_enabled", True)),
        "request_topic": effective["request_topic"],
        "mqtt_reply_topic": getattr(
            server, "reply_topic", server_mqtt.DEFAULT_REPLY_TOPIC
        ),
        "pub_key": runtime_pub_key,
    }
    settings.update({
        key: stored[key]
        for key in (
            "http_enabled",
            "http_port",
            "http_host",
            "http_key",
            "mqtt_reply_topic",
        )
        if key in stored
    })
    settings["request_topic"] = (
        stored.get("request_topic") or effective["request_topic"]
    )
    settings["pub_key"] = (
        (stored.get("pub_key") or "")
        if "pub_key" in stored
        else runtime_pub_key
    )
    return json.dumps(settings, ensure_ascii=False)


def save_rpc_settings(settings_json, files_dir=None, config_path=None):
    settings = json.loads(settings_json)
    if not isinstance(settings, dict):
        raise TypeError("RPC 设置必须是 JSON object")
    port = settings.get("http_port", 1144)
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError("HTTP 端口必须在 1 到 65535 之间")

    _ensure_multi_mqtt_path()
    import server_mqtt
    _configure_rpc_config_path(server_mqtt, files_dir, config_path)

    mqtt_updates = {}
    if settings.get("request_topic"):
        mqtt_updates["request_topic"] = settings["request_topic"]
    if "pub_key" in settings:
        pub_key = settings["pub_key"]
        if pub_key is not None and not isinstance(pub_key, str):
            raise ValueError("MQTT 公钥必须是字符串或 null")
        mqtt_updates["pub_key"] = (
            pub_key.strip() if pub_key is not None else None
        )
    if mqtt_updates:
        server_mqtt._write_rpc_config_updates(mqtt_updates)

    path = os.fspath(server_mqtt.RPC_CONFIG_PATH)
    with server_mqtt._RPC_CONFIG_LOCK:
        stored = server_mqtt._read_rpc_config_document()
        for key in (
            "http_enabled",
            "http_port",
            "http_host",
            "http_key",
            "mqtt_enabled",
            "mqtt_reply_topic",
        ):
            if key in settings:
                stored[key] = settings[key]

        parent = os.path.dirname(path) or "."
        fd, temp_path = tempfile.mkstemp(
            prefix=".rpc-settings.", suffix=".json", dir=parent
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as config_file:
                json.dump(stored, config_file, ensure_ascii=False, indent=2)
                config_file.write("\n")
                config_file.flush()
                os.fsync(config_file.fileno())
            os.replace(temp_path, path)
        except Exception:
            try:
                os.unlink(temp_path)
            except FileNotFoundError:
                pass
            raise

    # 保存即生效：HTTP 开关/端口/地址改动后即时启停，不必重启应用。
    if any(
        key in settings
        for key in ("http_enabled", "http_port", "http_host", "http_key")
    ):
        apply_http_rpc()
    return True


class LimitedLogFile:
    def __init__(self, path, max_bytes=MAX_LOG_BYTES):
        self.path = path
        self.max_bytes = max_bytes
        self.lock = threading.Lock()
        self.file = open(path, "a+b", buffering=0)

    def write(self, value):
        data = value.encode("utf-8") if isinstance(value, str) else value
        with self.lock:
            self.file.seek(0, 2)
            if self.file.tell() + len(data) > self.max_bytes:
                keep = self.max_bytes // 2
                self.file.seek(-min(keep, self.file.tell()), 2)
                tail = self.file.read()
                self.file.seek(0)
                self.file.truncate()
                self.file.write(tail)
            self.file.seek(0, 2)
            self.file.write(data)

    def flush(self):
        with self.lock:
            self.file.flush()


class Tee:
    def __init__(self, stream, sinks):
        self.stream = stream
        if sinks is None:
            self.sinks = []
        elif isinstance(sinks, (list, tuple)):
            self.sinks = [sink for sink in sinks if sink is not None]
        else:
            self.sinks = [sinks]

    def write(self, value):
        self.stream.write(value)
        for sink in self.sinks:
            sink.write(value)
            sink.flush()

    def flush(self):
        self.stream.flush()
        for sink in self.sinks:
            sink.flush()


class MemoryLogProxy:
    def __init__(self):
        self.buffer = []

    def write(self, value):
        if not value:
            return
        text = value if isinstance(value, str) else value.decode("utf-8", errors="replace")
        if RpcUiController is not None:
            try:
                RpcUiController.appendLog(text)
            except Exception:
                pass
        self.buffer.append(text)
        total_chars = sum(len(part) for part in self.buffer)
        if total_chars > MAX_LOG_BYTES:
            trimmed = ''.join(self.buffer)
            trimmed = trimmed[-MAX_LOG_BYTES:]
            self.buffer = trimmed.splitlines(keepends=True)
        if len(self.buffer) > MAX_LOG_LINES:
            self.buffer = self.buffer[-MAX_LOG_LINES:]

    def flush(self):
        pass


# ── HTTP RPC 运行时启停：保存配置或 RPC 调用即时生效，不必重启应用 ──
_HTTP_LOCK = threading.RLock()


def _http_bound_state(server):
    """从运行中的服务对象读实际绑定 (host, port, key)，用于判断配置是否已生效。"""
    config = getattr(server, "rpc_config", None) or {}
    address = getattr(server, "server_address", None) or ("", 0)
    return str(address[0]), int(address[1]), str(config.get("key", "")).strip("/")


def _stop_http_server(delay=0.0):
    """停掉当前 HTTP RPC 服务；delay>0 时延后执行，先把正在返回的响应发完。"""
    server = globals().get("http_server")
    if server is None:
        return False
    globals()["http_server"] = None

    def _close():
        try:
            server.shutdown()
            server.server_close()
            import server_http
            server_http._rpc_servers.discard(server)
        except Exception:
            traceback.print_exc()

    if delay and delay > 0:
        threading.Timer(delay, _close).start()
    else:
        _close()
    return True


def apply_http_rpc(delay=0.0):
    """按当前 rpc.json 即时启停 HTTP RPC；失败只返回错误，不影响 MQTT 主流程。"""
    with _HTTP_LOCK:
        import server_http
        import server_mqtt
        config = load_rpc_config(server_mqtt.RPC_CONFIG_PATH)
        enabled = bool(config.get("http_enabled", False))
        host = str(config.get("http_host") or "0.0.0.0")
        port = int(config.get("http_port") or 1144)
        key = str(config.get("http_key") or "").strip("/")
        running = globals().get("http_server")
        if not enabled:
            return {"ok": True, "enabled": False,
                    "stopped": _stop_http_server(delay)}
        if running is not None and _http_bound_state(running) == (host, port, key):
            return {"ok": True, "enabled": True, "changed": False,
                    "host": host, "port": port, "key": key}
        if running is not None:
            _stop_http_server()
        try:
            server = server_http.start_rpc_server(
                port=port, ip=host, key=key, globals=globals(), locals=locals()
            )
        except Exception as error:
            globals()["http_server"] = None
            message = f"{type(error).__name__}: {error}"
            print(f"[app.py] HTTP RPC 启动失败: {message}")
            return {"ok": False, "enabled": True, "error": message,
                    "host": host, "port": port}
        globals()["http_server"] = server
        print(f"[app.py] HTTP RPC 已启动 http://{host}:{port}/{key}")
        return {"ok": True, "enabled": True, "changed": True,
                "host": host, "port": port, "key": key}


def set_http_rpc(enabled=None, host=None, port=None, key=None):
    """RPC：改 http_* 并立即生效，无需重启。例：set_http_rpc(enabled=True, port=1144)。"""
    payload = {}
    if enabled is not None:
        payload["http_enabled"] = bool(enabled)
    if host is not None:
        payload["http_host"] = str(host)
    if port is not None:
        payload["http_port"] = int(port)
    if key is not None:
        payload["http_key"] = str(key)
    if payload:
        save_rpc_settings(json.dumps(payload), None)
    # 从 HTTP 通道关闭时先让本次响应写完，再真正停服
    return apply_http_rpc(delay=0.8)


# ── v3 完整版：单宿主租约 + 心跳 + 看门狗接管 ─────────────────────────────
# 任意时刻只有一个进程订阅 MQTT，从结构上杜绝双答；:ime 是首选宿主，主进程看门狗是兜底。
_RPC_MIN_BROKERS = 3          # ready 门限：在线 broker 数
_RPC_READY_TIMEOUT = 25.0     # 等 broker 的上限；超时降级为“已就绪”
_RPC_HEARTBEAT = 5.0          # host.pid 心跳周期
_RPC_STALE_MS = 20000         # 心跳超过该值视为宿主失联
_RPC_IME_STABLE = 15.0        # 主进程观察到 :ime 申请接管的稳定窗口（滞回）
_RPC_MAIN_GRACE = 10.0        # 主进程启动后先给 :ime 的宽限期
_RPC_OVERLAP_MIN_BROKERS = 1  # 重叠交接：:ime 至少连上 1 个 broker 才通知主进程停机
_RPC_OVERLAP_TIMEOUT = 8.0    # 重叠交接：等首个 broker 的上限
_RPC_HANDOFF_WAIT = 45.0      # 主进程等 :ime 就绪的上限，超时撤销交接


def _rpc_state_dir(files_dir):
    root = Path(files_dir) / "rpc" if files_dir else Path.cwd() / "rpc"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _rpc_write_state(path, pid, role):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("%d %s %d" % (pid, role, int(time.time() * 1000)), encoding="utf-8")
    os.replace(tmp, path)


def _rpc_read_state(path):
    try:
        parts = path.read_text(encoding="utf-8").split()
        if len(parts) >= 3:
            return int(parts[0]), parts[1], int(parts[2])
    except Exception:
        pass
    return None


def _rpc_pid_alive(pid):
    try:
        return pid > 0 and os.path.exists("/proc/%d" % pid)
    except Exception:
        return False


def _rpc_state_live(state, stale_ms=_RPC_STALE_MS):
    if not state:
        return False
    _pid, _role, ts = state
    # Android 应用沙箱下 /proc/<其它进程> 不可见（同 uid 也不行），
    # 只能用心跳时间判断存活：宿主每 5s 原子重写一次，超过 stale 视为失联。
    return (time.time() * 1000 - ts) < stale_ms


class _RpcHostLock:
    """跨进程单宿主租约：flock（进程退出自动释放），无 fcntl 时退回 pid 文件。"""

    def __init__(self, path):
        self.path = path
        self.fd = None
        self.fallback_pid = path.with_name(path.name + ".pid")
        try:
            import fcntl
            self.fcntl = fcntl
        except Exception:
            self.fcntl = None

    def try_acquire(self):
        if self.fd is not None:
            return True
        if self.fcntl is not None:
            try:
                fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
            except OSError:
                return False
            try:
                self.fcntl.flock(fd, self.fcntl.LOCK_EX | self.fcntl.LOCK_NB)
            except OSError:
                os.close(fd)
                return False
            self.fd = fd
            return True
        # 无 fcntl：O_EXCL pid 文件 + /proc 存活判断
        for _ in range(2):
            try:
                os.close(os.open(self.fallback_pid, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
                self.fallback_pid.write_text(str(os.getpid()), encoding="utf-8")
                self.fd = os.open(self.fallback_pid, os.O_RDONLY)
                return True
            except FileExistsError:
                try:
                    pid = int(self.fallback_pid.read_text(encoding="utf-8").strip() or 0)
                except Exception:
                    pid = 0
                if _rpc_pid_alive(pid) and pid != os.getpid():
                    return False
                try:
                    self.fallback_pid.unlink()
                except OSError:
                    return False
        return False

    def release(self):
        if self.fd is None:
            return
        if self.fcntl is not None:
            try:
                self.fcntl.flock(self.fd, self.fcntl.LOCK_UN)
            except OSError:
                pass
        try:
            os.close(self.fd)
        except OSError:
            pass
        self.fd = None
        if self.fcntl is None:
            try:
                self.fallback_pid.unlink()
            except OSError:
                pass


def _rpc_start_mqtt(config):
    import server_mqtt
    mqtt_config = server_mqtt.load_rpc_config()
    reply_topic = str(config.get("mqtt_reply_topic") or server_mqtt.DEFAULT_REPLY_TOPIC)
    request_topic = str(config.get("request_topic") or DEFAULT_REQUEST_TOPIC)
    server = server_mqtt.MQTTServer(
        server_public_key_bytes=mqtt_config["pub_key"],
        request_topic=request_topic,
        reply_topic=reply_topic,
        globals=globals(),
    )
    server.start(block=False)
    return server


def _rpc_stop_mqtt(server):
    try:
        server.mqtt_net.stop()
    except Exception:
        traceback.print_exc()


def _rpc_host_loop(config, files_dir, role):
    """单宿主主循环；后台线程执行，异常只记日志，绝不影响输入法。"""
    global mqtt_server, gms
    state_dir = _rpc_state_dir(files_dir)
    pid = os.getpid()
    host_file = state_dir / "host.pid"
    ime_file = state_dir / "ime_wait.pid"
    handoff_file = state_dir / "handoff.pid"
    ready_file = state_dir / "ime_ready.pid"
    lock = _RpcHostLock(state_dir / "host.lock")
    server = None
    beat_stop = None
    ime_seen = 0.0
    started_at = time.time()

    def start_beat():
        stop = threading.Event()

        def _beat():
            while not stop.is_set():
                try:
                    _rpc_write_state(host_file, pid, role)
                except Exception:
                    traceback.print_exc()
                stop.wait(_RPC_HEARTBEAT)

        thread = threading.Thread(target=_beat, name="rpc-host-heartbeat", daemon=True)
        thread.start()
        return stop

    while True:
        if server is None:
            other = _rpc_read_state(host_file)
            overlap = False
            if other and other[0] != pid and _rpc_state_live(other):
                if role == "ime":
                    _rpc_write_state(ime_file, pid, role)
                    # 主进程已授权重叠交接：先订阅，主进程随后停机，期间 RPC 不中断。
                    flag = _rpc_read_state(handoff_file)
                    overlap = bool(flag) and _rpc_state_live(flag)
                    if not overlap:
                        time.sleep(2.0)
                        continue
                # 主进程看门狗：flock 是进程存活的权威信号——能立刻拿到锁说明原宿主
                # 进程已死（fd 随进程退出自动关闭），不必等心跳过期，立即接管。
                elif not lock.try_acquire():
                    time.sleep(2.0)
                    continue
            # 记录存在但失联（或已用 flock 确认原宿主死亡）= 故障接管，跳过宽限期。
            takeover = bool(other) and other[0] != pid
            if role == "main" and not takeover and time.time() - started_at < _RPC_MAIN_GRACE:
                time.sleep(1.0)
                continue
            if not overlap and not lock.try_acquire():
                if role == "ime":
                    _rpc_write_state(ime_file, pid, role)
                time.sleep(1.0)
                continue
            beat_stop = start_beat()
            try:
                server = _rpc_start_mqtt(config)
            except Exception:
                traceback.print_exc()
                beat_stop.set()
                beat_stop = None
                if not overlap:
                    lock.release()
                try:
                    host_file.unlink()
                except OSError:
                    pass
                server = None
                time.sleep(5.0)
                continue
            mqtt_server = server
            gms = server
            if overlap:
                # 重叠交接：先确认 :ime 自己已经订阅上 broker，再通知主进程停机。
                try:
                    first = server.mqtt_net.wait_connected(
                        _RPC_OVERLAP_MIN_BROKERS, _RPC_OVERLAP_TIMEOUT)
                except Exception:
                    first = 0
                    traceback.print_exc()
                if first < _RPC_OVERLAP_MIN_BROKERS:
                    # 一个 broker 都没连上：放弃重叠，回到待命，让主进程继续服务。
                    print("[rpc-host] overlap aborted (no broker)", flush=True)
                    beat_stop.set()
                    beat_stop = None
                    _rpc_stop_mqtt(server)
                    server = None
                    mqtt_server = None
                    gms = None
                    time.sleep(2.0)
                    continue
                _rpc_write_state(ready_file, pid, role)
                try:
                    handoff_file.unlink()
                except OSError:
                    pass
                print("[rpc-host] overlap ready, notify main to stop", flush=True)
            try:
                online = server.mqtt_net.wait_connected(_RPC_MIN_BROKERS, _RPC_READY_TIMEOUT)
            except Exception:
                online = 0
                traceback.print_exc()
            if online < _RPC_MIN_BROKERS:
                print("[rpc-host] ready with %d/%d brokers (degraded)" % (online, _RPC_MIN_BROKERS))
            if role == "ime" and not overlap:
                try:
                    ime_file.unlink()
                except OSError:
                    pass
            print("[rpc-host] hosting pid=%d role=%s brokers=%d overlap=%s"
                  % (pid, role, online, overlap), flush=True)
            continue
        if role == "main":
            waiting = _rpc_read_state(ime_file)
            if waiting and waiting[0] != pid and _rpc_state_live(waiting):
                if ime_seen == 0.0:
                    ime_seen = time.time()
                elif time.time() - ime_seen >= _RPC_IME_STABLE:
                    # 重叠交接：先释放租约让 :ime 订阅，主进程继续服务到 :ime 就绪。
                    print("[rpc-host] handoff start, cede lease to ime pid=%d" % waiting[0], flush=True)
                    lock.release()
                    try:
                        host_file.unlink()
                    except OSError:
                        pass
                    _rpc_write_state(handoff_file, pid, role)
                    ready = None
                    deadline = time.time() + _RPC_HANDOFF_WAIT
                    while time.time() < deadline:
                        r2 = _rpc_read_state(ready_file)
                        if r2 and r2[0] != pid and _rpc_state_live(r2):
                            ready = r2
                            break
                        # :ime 申请心跳中断（进程已死）= 立即撤销，不再空等。
                        if not _rpc_state_live(_rpc_read_state(ime_file)):
                            break
                        _rpc_write_state(handoff_file, pid, role)
                        time.sleep(1.0)
                    if beat_stop is not None:
                        beat_stop.set()
                        beat_stop = None
                    _rpc_stop_mqtt(server)
                    server = None
                    mqtt_server = None
                    gms = None
                    for path in (ready_file, handoff_file):
                        try:
                            path.unlink()
                        except OSError:
                            pass
                    if ready is None:
                        # :ime 没在时限内就绪：撤销交接，主进程重新接管。
                        print("[rpc-host] handoff aborted, main resumes", flush=True)
                        if lock.try_acquire():
                            beat_stop = start_beat()
                    else:
                        print("[rpc-host] handoff done, main standby", flush=True)
                    ime_seen = 0.0
                    started_at = time.time()
                    time.sleep(1.0)
                    continue
            else:
                ime_seen = 0.0
        if role == "ime" and lock.fd is None:
            # 重叠交接后补上正式租约；ready/handoff 标记由主进程消费后清理。
            lock.try_acquire()
        time.sleep(_RPC_HEARTBEAT)


def start(log_path, files_dir=None, role="main"):
    global mqtt_server, http_server, gms
    memory_sink = MemoryLogProxy()
    file_sink = None
    if log_path:
        os.makedirs(os.path.dirname(log_path) or ".", exist_ok=True)
        file_sink = LimitedLogFile(log_path)

    sinks = [memory_sink]
    if file_sink is not None:
        sinks.append(file_sink)

    sys.stdout = Tee(sys.__stdout__, sinks)
    sys.stderr = Tee(sys.__stderr__, sinks)
    print("Chaquopy started")
    try:
        _ensure_multi_mqtt_path()
        # Import after stdout/stderr redirection so logging.basicConfig in the
        # MQTT and HTTP modules writes into the same log shown by the settings UI.
        import logging
        import server_http
        import server_mqtt
        _configure_rpc_config_path(server_mqtt, files_dir)
        logging.basicConfig(
            level=logging.INFO,
            format='%(asctime)s - %(levelname)s - %(message)s',
            force=True,
        )
        _ensure_default_request_topic()
        config = load_rpc_config(server_mqtt.RPC_CONFIG_PATH)
        mqtt_server = None
        gms = None
        if config.get('http_enabled', False):
            http_server = server_http.start_rpc_server(
                port=int(config.get('http_port', 1144)),
                ip=str(config.get('http_host', '0.0.0.0')),
                key=str(config.get('http_key', '')),
                globals=globals(),
                locals=locals(),
            )
        else:
            http_server = None

        if not config.get("mqtt_enabled", True):
            print(f"[app.py] {config} loaded, mqtt disabled")
            return True
        print(f"[app.py] {config} loaded, host={role} (mqtt armed by host lease)")
        _rpc_host_loop(config, files_dir, role)
        return True
    except Exception:
        traceback.print_exc()
        return False


def _py_fmt_ms(ms):
    """epoch 毫秒 -> 本地时间 'YYYY-MM-DD HH:MM:SS.mmm'；空值返回 None。"""
    if not ms:
        return None
    import time
    sec, milli = divmod(int(ms), 1000)
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(sec)) + ".%03d" % milli


def _py_file_stats(path, max_bytes=16 * 1024 * 1024):
    """单文件的大小/时间/sha256；超过 max_bytes 时退化为元信息 hash。"""
    import hashlib
    try:
        st = os.stat(path)
        if st.st_size > max_bytes:
            meta = "%s|%d|%d" % (path, st.st_size, int(st.st_mtime))
            return {"bytes": st.st_size,
                    "time": _py_fmt_ms(int(st.st_mtime * 1000)),
                    "sha256": "meta:" + hashlib.sha256(meta.encode()).hexdigest()}
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return {"bytes": st.st_size,
                "time": _py_fmt_ms(int(st.st_mtime * 1000)),
                "sha256": h.hexdigest()}
    except OSError:
        return {"error": "unreadable"}


def _py_builtin_summary():
    """汇总 APK 内置 Python 模块：读 assets/chaquopy/app.imy 里的 pyc。"""
    import io
    import zipfile
    import hashlib
    from java import jclass
    src = str(jclass("com.chaquo.python.Python")
              .getPlatform().getApplication().getApplicationInfo().sourceDir)
    with zipfile.ZipFile(src) as apk:
        data = apk.read("assets/chaquopy/app.imy")
    modules = []
    with zipfile.ZipFile(io.BytesIO(data)) as imy:
        for item in imy.infolist():
            if item.is_dir() or not item.filename.endswith(".pyc"):
                continue
            modules.append({"name": item.filename[:-4].replace("/", "."),
                            "bytes": item.file_size,
                            "crc32": "%08x" % item.CRC})
    modules.sort(key=lambda m: m["name"])
    try:
        apk_mtime = int(os.path.getmtime(src) * 1000)
    except OSError:
        apk_mtime = None
    return {"count": len(modules), "bytes": len(data),
            "time": _py_fmt_ms(apk_mtime),
            "sha256": hashlib.sha256(data).hexdigest(),
            "modules": modules}


def build_extra(site_packages=False):
    """供 Java RpcUiController.buildInfo() 合并的 Python 侧信息。

    默认只含内置 py 模块汇总；任何异常只写入返回值，绝不抛出。
    """
    pymod = {}
    try:
        pymod["builtin"] = _py_builtin_summary()
    except Exception:
        pymod["builtin"] = {"error": traceback.format_exc(limit=2)}
    try:
        return json.dumps({"python": pymod}, ensure_ascii=False)
    except Exception:
        return "{}"


# ── RPC 便捷入口：build_info ─────────────────────────────────────────────
_ALIAS_SITE_PACKAGES = ("site_packages", "site", "pip", "sp")
_ALIAS_GIT_SUBMODULES = ("git_submodules", "git", "submodules", "gs")


def _rpc_truthy(value):
    if isinstance(value, str):
        return value.strip().lower() not in ("", "0", "false", "no", "off", "none", "null")
    return bool(value)


def build_info(*args, **kw):
    """RPC：构建信息。build_info(pip=1, git=1) == build_info(1, 1)。"""
    if len(args) > 2:
        return json.dumps({"error": "build_info accepts at most 2 positional args"},
                          ensure_ascii=False)
    try:
        _ensure_multi_mqtt_path()
        from multi_mqtt import get_duplicated_kargs
        if args:
            if any(k in kw for k in _ALIAS_SITE_PACKAGES):
                raise ValueError("site_packages specified twice")
            kw["site_packages"] = args[0]
        if len(args) > 1:
            if any(k in kw for k in _ALIAS_GIT_SUBMODULES):
                raise ValueError("git_submodules specified twice")
            kw["git_submodules"] = args[1]
        site_packages = _rpc_truthy(
            get_duplicated_kargs(kw, *_ALIAS_SITE_PACKAGES, default=False))
        git_submodules = _rpc_truthy(
            get_duplicated_kargs(kw, *_ALIAS_GIT_SUBMODULES, default=False))
        if kw:
            raise ValueError("unknown args: " + ", ".join(sorted(kw)))
        if RpcUiController is None:
            raise RuntimeError("RpcUiController unavailable")
        return RpcUiController.buildInfo(site_packages, git_submodules)
    except Exception:
        return json.dumps({"error": traceback.format_exc(limit=3)}, ensure_ascii=False)


def mqtt_stats_report():
    """设置页按钮入口：执行 gms.mqtt_net.stats.get_report() 并把报告打印进运行日志。"""
    server = globals().get("gms")
    if server is None:
        print("[app.py] MQTT 未启动，暂无连接质量统计")
        return False
    print(gms.mqtt_net.stats.get_report())
    return True
