import os
import sys
import traceback
import threading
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


def start(log_path, files_dir=None):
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
        mqtt_config = server_mqtt.load_rpc_config()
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

        if config.get("mqtt_enabled", True):
            reply_topic = str(
                config.get("mqtt_reply_topic") or server_mqtt.DEFAULT_REPLY_TOPIC
            )
            request_topic = str(
                config.get("request_topic") or DEFAULT_REQUEST_TOPIC
            )
            mqtt_server = server_mqtt.MQTTServer(
                server_public_key_bytes=mqtt_config["pub_key"],
                request_topic=request_topic,
                reply_topic=reply_topic,
                globals=globals(),
            )
            gms = mqtt_server  # 设置页统计按钮使用此 MQTT 服务实例
            mqtt_server.start(block=False)

        print(f"[app.py] {config} loaded, HTTP={http_server} MQTT={mqtt_server} ")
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
