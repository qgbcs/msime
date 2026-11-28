package app.msime.android.rpc;

import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.net.Uri;
import android.os.Bundle;
import android.provider.Settings;
import android.util.Log;
import app.msime.android.BuildConfig;
import app.msime.android.NativeClient;
import app.msime.android.HostDeepLink;
import app.msime.android.MSIMEInputService;
import app.msime.android.home.HostStore;
import com.chaquo.python.Python;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Iterator;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import org.json.JSONArray;
import org.json.JSONObject;

/**
 * 主进程里的 RPC 控制面，方法名与 xime 的 RpcUiController 对齐。
 *
 * <p>Python 里写 {@code RpcUiController = jclass("app.msime.android.rpc.RpcUiController")}
 * 就能直接调用这里。差异只在实现：xime 的输入桥是同进程对象，msime 的键盘在 {@code :ime}，
 * 这里统一走 {@link RpcImeProvider}，键盘未运行时返回 {@code ime_not_active}，绝不反向拉起进程。
 *
 * <p>除输入外，设置/日志/统计/构建信息都在主进程本地完成。Rime 专有的方案与用户词典接口在
 * msime 没有对应物，明确返回 {@code not_supported_in_msime}，不假装成功。
 */
public final class RpcUiController {
    private static final String TAG = "RpcUiController";
    private static final int MAX_LOG_CHARS = 100 * 1024;
    private static final int MAX_LOG_LINES = 1000;
    private static final int MAX_IME_UI_TRACE_EVENTS = 300;
    private static final String PREFS = "rpc_ui_settings";
    private static final String SUPPORT_INTENT_KEY = "settings.support_intent";
    private static final String SUPPORT_INTENT_PREF_KEY = "support_intent";
    private static final String MEMORY_LOG_KEY = "log.memory";
    private static final String DEFAULT_SUPPORT_INTENT =
        "{\"action\":\"android.intent.action.VIEW\",\"data\":\"https://www.msime.app\","
            + "\"title\":\"问题反馈\",\"subtitle\":\"打开水杉输入法设置页\"}";

    private static final Map<String, String> STATE = new ConcurrentHashMap<>();
    private static final Map<String, String> UI_OVERRIDES = new ConcurrentHashMap<>();
    private static final ArrayDeque<JSONObject> TRACE = new ArrayDeque<>();
    private static final Object TRACE_LOCK = new Object();
    private static final Object STATE_LOCK = new Object();
    private static volatile Context context;
    /** v3 原型：清单 meta-data 声明 Python/MQTT 的宿主进程；true = 本进程就是 :ime 宿主。 */
    private static volatile Boolean imeHostMode;

    private RpcUiController() {}

    public static void initialize(Context appContext) {
        context = appContext.getApplicationContext();
        SharedPreferences preferences = preferences();
        String supportIntent = preferences.getString(SUPPORT_INTENT_PREF_KEY, null);
        synchronized (STATE_LOCK) {
            STATE.putIfAbsent(MEMORY_LOG_KEY, "");
            if (supportIntent != null) STATE.put(SUPPORT_INTENT_KEY, supportIntent);
        }
    }

    private static Context context() {
        Context current = context;
        return current != null ? current : null;
    }

    /**
     * v3 原型：RPC 宿主进程。清单 meta-data {@code msime.rpc.host} 为 ime 时，Python/MQTT 只在
     * {@code :ime} 进程启动，输入调用同进程直调；main（默认）保持方案 A。
     */
    public static boolean isImeHostMode(Context current) {
        Boolean cached = imeHostMode;
        if (cached != null) return cached;
        boolean value = false;
        try {
            Context app = current == null ? null : current.getApplicationContext();
            if (app != null) {
                android.content.pm.ApplicationInfo info = app.getPackageManager()
                    .getApplicationInfo(app.getPackageName(),
                        android.content.pm.PackageManager.GET_META_DATA);
                android.os.Bundle data = info == null ? null : info.metaData;
                String host = data == null ? null : data.getString("msime.rpc.host");
                value = host != null && "ime".equalsIgnoreCase(host.trim());
            }
        } catch (Throwable error) {
            Log.w(TAG, "rpc host meta-data read failed", error);
        }
        imeHostMode = value;
        return value;
    }

    private static SharedPreferences preferences() {
        Context current = context();
        if (current == null) return null;
        return current.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    private static String error(String message) {
        return "{\"ok\":false,\"error\":" + JSONObject.quote(String.valueOf(message)) + "}";
    }

    private static String ok() {
        return "{\"ok\":true}";
    }

    // ── 通用状态与日志 ────────────────────────────────────────────────

    public static void setState(String key, String value) {
        if (key == null || key.trim().isEmpty())
            throw new IllegalArgumentException("UI state key must not be blank");
        synchronized (STATE_LOCK) {
            STATE.put(key, value);
        }
    }

    public static String getState(String key) {
        synchronized (STATE_LOCK) {
            return STATE.get(key);
        }
    }

    public static void removeState(String key) {
        synchronized (STATE_LOCK) {
            STATE.remove(key);
        }
    }

    public static void clearState() {
        synchronized (STATE_LOCK) {
            STATE.clear();
            STATE.put(MEMORY_LOG_KEY, "");
        }
    }

    public static void appendLog(String message) {
        if (message == null || message.trim().isEmpty()) return;
        synchronized (STATE_LOCK) {
            String previous = STATE.containsKey(MEMORY_LOG_KEY) ? STATE.get(MEMORY_LOG_KEY) : "";
            String combined = previous + message;
            String[] lines = combined.split("\n", -1);
            StringBuilder builder = new StringBuilder();
            int start = Math.max(0, lines.length - MAX_LOG_LINES);
            for (int index = start; index < lines.length; index++) {
                if (index > start) builder.append('\n');
                builder.append(lines[index]);
            }
            String bounded = builder.toString();
            if (bounded.length() > MAX_LOG_CHARS)
                bounded = bounded.substring(bounded.length() - MAX_LOG_CHARS);
            STATE.put(MEMORY_LOG_KEY, bounded);
        }
    }

    public static void clearLog() {
        synchronized (STATE_LOCK) {
            STATE.put(MEMORY_LOG_KEY, "");
        }
    }

    public static void recordImeUiEvent(String event, JSONObject state) {
        if (event == null) return;
        try {
            JSONObject entry = state == null ? new JSONObject() : new JSONObject(state.toString());
            entry.put("event", event)
                .put("timestamp_ms", System.currentTimeMillis())
                .put("elapsed_realtime_ms", android.os.SystemClock.elapsedRealtime());
            synchronized (TRACE_LOCK) {
                while (TRACE.size() >= MAX_IME_UI_TRACE_EVENTS) TRACE.removeFirst();
                TRACE.addLast(entry);
            }
        } catch (Throwable error) {
            Log.w(TAG, "recordImeUiEvent failed", error);
        }
    }

    public static String imeUiTrace(boolean clear) {
        try {
            synchronized (TRACE_LOCK) {
                JSONArray events = new JSONArray();
                for (JSONObject entry : TRACE) events.put(new JSONObject(entry.toString()));
                if (clear) TRACE.clear();
                return new JSONObject()
                    .put("ok", true)
                    .put("capacity", MAX_IME_UI_TRACE_EVENTS)
                    .put("count", events.length())
                    .put("events", events)
                    .toString();
            }
        } catch (Throwable error) {
            return error("ime_trace_failed:" + error);
        }
    }

    public static String imeUiTrace() {
        return imeUiTrace(false);
    }

    public static String imeUiDiagnostics() {
        try {
            JSONObject snapshot = new JSONObject(imeUiSnapshot());
            JSONObject trace = new JSONObject(imeUiTrace(false));
            JSONArray events = trace.optJSONArray("events");
            JSONArray recent = new JSONArray();
            if (events != null) {
                for (int index = Math.max(0, events.length() - 50); index < events.length(); index++)
                    recent.put(events.opt(index));
            }
            return new JSONObject()
                .put("ok", snapshot.optBoolean("ok", false))
                .put("snapshot", snapshot)
                .put("trace", new JSONObject()
                    .put("capacity", trace.optInt("capacity"))
                    .put("count", trace.optInt("count"))
                    .put("recent_events", recent))
                .toString();
        } catch (Throwable error) {
            return error("ime_diagnostics_failed:" + error);
        }
    }

    /** xime 是同进程挂桥；msime 的桥是 ContentProvider，这两个入口只保留调用契约。 */
    public static void attachIme(Object bridge) { }

    public static void detachIme(Object bridge) { }

    // ── 构建信息 ──────────────────────────────────────────────────────

    public static String buildInfo(boolean sitePackages, boolean gitSubmodules) {
        JSONObject info = new JSONObject();
        try {
            info.put("ok", true)
                .put("version_name", BuildConfig.VERSION_NAME)
                .put("version_code", BuildConfig.VERSION_CODE)
                .put("release_date", BuildConfig.RELEASE_DATE)
                .put("build_time", BuildConfig.BUILD_TIME)
                .put("edition", BuildConfig.EDITION)
                .put("distribution", BuildConfig.DISTRIBUTION)
                .put("package", context() == null ? "" : context().getPackageName())
                .put("runtime", "chaquopy");
        } catch (Throwable error) {
            try {
                info.put("base_error", String.valueOf(error));
            } catch (Throwable ignored) {
                // 连错误字段都写不进时只返回已经有的内容。
            }
        }
        try {
            if (Python.isStarted()) {
                String extra = Python.getInstance()
                    .getModule("app")
                    .callAttr("build_extra", sitePackages)
                    .toString();
                JSONObject parsed = new JSONObject(extra);
                Iterator<String> keys = parsed.keys();
                while (keys.hasNext()) {
                    String key = keys.next();
                    info.put(key, parsed.get(key));
                }
            }
        } catch (Throwable error) {
            try {
                info.put("python_error", error.getMessage() == null ? error.getClass().getSimpleName() : error.getMessage());
            } catch (Throwable ignored) {
            }
        }
        return info.toString();
    }

    public static String buildInfo(boolean sitePackages) {
        return buildInfo(sitePackages, false);
    }

    // ── 快捷入口 Intent ───────────────────────────────────────────────

    public static String supportIntentDisplay(String configJson) {
        try {
            JSONObject config = new JSONObject(configJson == null ? DEFAULT_SUPPORT_INTENT : configJson);
            String title = optional(config, "title");
            String subtitle = optional(config, "subtitle");
            if (subtitle == null) subtitle = optional(config, "data");
            if (subtitle == null) subtitle = optional(config, "action");
            return new JSONObject()
                .put("title", title == null ? "快捷入口" : title)
                .put("subtitle", subtitle == null ? "" : subtitle)
                .toString();
        } catch (Throwable error) {
            return error("invalid_intent_config:" + error.getMessage());
        }
    }

    public static String setSupportIntent(String configJson) {
        try {
            JSONObject config = new JSONObject(configJson);
            if (optional(config, "action") == null && optional(config, "component") == null)
                return error("intent_action_or_component_required");
            SharedPreferences preferences = preferences();
            if (preferences == null) return error("controller_not_initialized");
            if (!preferences.edit().putString(SUPPORT_INTENT_PREF_KEY, config.toString()).commit())
                return error("support_intent_save_failed");
            synchronized (STATE_LOCK) {
                STATE.put(SUPPORT_INTENT_KEY, config.toString());
            }
            return "{\"ok\":true,\"saved\":true}";
        } catch (Throwable error) {
            return error("invalid_intent_config:" + error.getMessage());
        }
    }

    public static String clearSupportIntent() {
        SharedPreferences preferences = preferences();
        if (preferences == null) return error("controller_not_initialized");
        if (!preferences.edit().remove(SUPPORT_INTENT_PREF_KEY).commit())
            return error("support_intent_clear_failed");
        synchronized (STATE_LOCK) {
            STATE.remove(SUPPORT_INTENT_KEY);
        }
        return "{\"ok\":true,\"saved\":true}";
    }

    public static String launchSupportIntent() {
        String saved;
        synchronized (STATE_LOCK) {
            saved = STATE.get(SUPPORT_INTENT_KEY);
        }
        return startIntent(saved == null ? DEFAULT_SUPPORT_INTENT : saved);
    }

    public static String startIntent(String configJson) {
        Context current = context();
        if (current == null) return error("controller_not_initialized");
        try {
            JSONObject config = new JSONObject(configJson);
            String action = optional(config, "action");
            String component = optional(config, "component");
            if (action == null && component == null) return error("intent_action_or_component_required");
            Intent intent = action == null ? new Intent() : new Intent(action);
            String data = optional(config, "data");
            String type = optional(config, "type");
            if (data != null) {
                if (type != null) intent.setDataAndType(Uri.parse(data), type);
                else intent.setData(Uri.parse(data));
            } else if (type != null) {
                intent.setType(type);
            }
            String pkg = optional(config, "package");
            if (pkg != null) intent.setPackage(pkg);
            if (component != null) {
                ComponentName name = ComponentName.unflattenFromString(component);
                if (name == null) return error("invalid_intent_component");
                intent.setComponent(name);
            }
            JSONArray categories = config.optJSONArray("categories");
            if (categories != null) {
                for (int index = 0; index < categories.length(); index++)
                    intent.addCategory(categories.optString(index));
            }
            if (config.has("flags") && !config.isNull("flags")) {
                Object raw = config.opt("flags");
                if (!(raw instanceof Number)) return error("invalid_intent_flags");
                intent.addFlags(((Number) raw).intValue());
            }
            JSONObject extras = config.optJSONObject("extras");
            if (extras != null) {
                Iterator<String> keys = extras.keys();
                while (keys.hasNext()) {
                    String key = keys.next();
                    Object value = extras.opt(key);
                    if (value instanceof String) intent.putExtra(key, (String) value);
                    else if (value instanceof Boolean) intent.putExtra(key, (Boolean) value);
                    else if (value instanceof Integer) intent.putExtra(key, (Integer) value);
                    else if (value instanceof Long) intent.putExtra(key, (Long) value);
                    else if (value instanceof Double) intent.putExtra(key, (Double) value);
                }
            }
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            current.startActivity(intent);
            return new JSONObject().put("ok", true).put("action", intent.getAction()).toString();
        } catch (Throwable error) {
            return error("invalid_intent_config:" + error.getMessage());
        }
    }

    private static String optional(JSONObject config, String key) {
        if (!config.has(key) || config.isNull(key)) return null;
        String value = config.optString(key, "");
        return value.isEmpty() ? null : value;
    }

    // ── UI 覆盖：msime 没有 xime 的那些槽位，但接口仍可保存/查询 ─────

    public static String uiSet(String target, String prop, String value) {
        if (target == null || prop == null) return error("unknown_target");
        UI_OVERRIDES.put(target + "#" + prop, value == null ? "" : value);
        try {
            return new JSONObject().put("ok", true).put("target", target).put("prop", prop)
                .put("value", value).put("effective", false).toString();
        } catch (Throwable error) {
            return error("ui_set_failed:" + error);
        }
    }

    public static String uiClear(String target, String prop) {
        UI_OVERRIDES.remove(target + "#" + prop);
        try {
            return new JSONObject().put("ok", true).put("target", target).put("prop", prop).toString();
        } catch (Throwable error) {
            return error("ui_clear_failed:" + error);
        }
    }

    public static String uiClearTarget(String target) {
        UI_OVERRIDES.keySet().removeIf(key -> key.startsWith(target + "#"));
        try {
            return new JSONObject().put("ok", true).put("target", target).toString();
        } catch (Throwable error) {
            return error("ui_clear_failed:" + error);
        }
    }

    public static String uiClearAll() {
        UI_OVERRIDES.clear();
        return ok();
    }

    public static String uiList() {
        try {
            JSONObject targets = new JSONObject();
            for (Map.Entry<String, String> entry : UI_OVERRIDES.entrySet()) {
                String key = entry.getKey();
                int index = key.lastIndexOf('#');
                if (index <= 0) continue;
                String target = key.substring(0, index);
                String prop = key.substring(index + 1);
                JSONObject node = targets.optJSONObject(target);
                if (node == null) {
                    node = new JSONObject();
                    targets.put(target, node);
                }
                node.put(prop, entry.getValue());
            }
            return new JSONObject().put("ok", true).put("targets", targets).toString();
        } catch (Throwable error) {
            return error("ui_list_failed:" + error);
        }
    }

    // ── 反馈：msime 走应用内设置页，不复制 xime 的本地聊天 ────────────

    public static String openFeedback() {
        Context current = context();
        if (current == null) return error("controller_not_initialized");
        try {
            Intent intent = HostDeepLink.tab(current, HostDeepLink.TAB_SETTINGS);
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            current.startActivity(intent);
            return ok();
        } catch (Throwable error) {
            return error("open_feedback_failed:" + error.getMessage());
        }
    }

    public static String feedbackPush(String text, String sender) {
        return error("not_supported_in_msime");
    }

    public static String feedbackSignalNow() {
        return error("not_supported_in_msime");
    }

    public static String feedbackSignalStatus() {
        return error("not_supported_in_msime");
    }

    public static String feedbackMessages() {
        return error("not_supported_in_msime");
    }

    // ── 设置条目 / 方案 ────────────────────────────────────────────────

    public static void setSettingItemVisible(String itemId, boolean visible) {
        SharedPreferences preferences = preferences();
        if (preferences == null) throw new IllegalStateException("controller_not_initialized");
        preferences.edit().putBoolean("item." + itemId, visible).apply();
        setState("settings.item." + itemId + ".visible", Boolean.toString(visible));
    }

    public static boolean isSettingItemVisible(String itemId) {
        SharedPreferences preferences = preferences();
        if (preferences == null) throw new IllegalStateException("controller_not_initialized");
        return preferences.getBoolean("item." + itemId, true);
    }

    public static String listSchemas() {
        Context current = context();
        if (current == null) return error("controller_not_initialized");
        try {
            String active = currentScheme(current);
            List<String> ids = editionSchemes();
            JSONArray schemas = new JSONArray();
            for (String id : ids) {
                schemas.put(new JSONObject()
                    .put("id", id)
                    .put("name", id)
                    .put("enabled", true)
                    .put("current", id.equals(active)));
            }
            return new JSONObject()
                .put("current", active)
                .put("enabled", new JSONArray(ids))
                .put("schemas", schemas)
                .toString();
        } catch (Throwable error) {
            return error("list_schemas_failed:" + error.getMessage());
        }
    }

    public static String setOnlySchema(String schemaId) {
        Context current = context();
        if (current == null) return error("controller_not_initialized");
        if (schemaId == null || !editionSchemes().contains(schemaId))
            return error("schema_not_found:" + schemaId);
        try {
            JSONObject updated = HostStore.putPreference(current, "scheme", schemaId);
            if (updated == null) return error("schema_save_failed");
            return new JSONObject()
                .put("ok", true)
                .put("id", schemaId)
                .put("name", schemaId)
                .put("switched", false)
                .put("requires_deploy", false)
                .toString();
        } catch (Throwable error) {
            return error("set_schema_failed:" + error.getMessage());
        }
    }

    private static List<String> editionSchemes() {
        List<String> ids = new ArrayList<>();
        String raw = BuildConfig.EDITION_INPUT_SCHEMES;
        if (raw != null && !raw.isEmpty()) {
            for (String part : raw.split(",")) {
                String trimmed = part.trim();
                if (!trimmed.isEmpty()) ids.add(trimmed);
            }
        }
        if (ids.isEmpty()) ids.add(BuildConfig.EDITION_DEFAULT_SCHEME);
        return ids;
    }

    private static String currentScheme(Context current) {
        try {
            JSONObject snapshot = HostStore.loadPreferences(current);
            if (snapshot != null) {
                JSONObject settings = snapshot.optJSONObject("preferences");
                if (settings != null) {
                    String scheme = settings.optString("scheme", "");
                    if (!scheme.isEmpty()) return scheme;
                }
            }
        } catch (Throwable error) {
            Log.w(TAG, "read scheme failed", error);
        }
        return BuildConfig.EDITION_DEFAULT_SCHEME;
    }

    public static String listUserDicts() {
        return error("not_supported_in_msime");
    }

    public static String readUserDict(String dictName) {
        return error("not_supported_in_msime");
    }

    public static String readAllUserDicts() {
        return error("not_supported_in_msime");
    }

    public static String importUserDict(String dictName, String backupPath) {
        return error("not_supported_in_msime");
    }

    // ── 设置 / 统计 / 原生能力（给 Python bridge 用） ─────────────────

    public static String preferencesSnapshot() {
        Context current = context();
        if (current == null) return error("controller_not_initialized");
        JSONObject snapshot = HostStore.loadPreferences(current);
        if (snapshot == null) return error("preferences_unavailable");
        try {
            return new JSONObject().put("ok", true).put("snapshot", snapshot).toString();
        } catch (Throwable error) {
            return error("preferences_read_failed:" + error);
        }
    }

    public static String savePreferences(String snapshotJson) {
        Context current = context();
        if (current == null) return error("controller_not_initialized");
        try {
            JSONObject snapshot = new JSONObject(snapshotJson);
            JSONObject saved = HostStore.savePreferences(current, snapshot);
            if (saved == null) return error("preferences_save_failed");
            return new JSONObject().put("ok", true).put("snapshot", saved).toString();
        } catch (Throwable error) {
            return error("preferences_save_failed:" + error.getMessage());
        }
    }

    public static String statistics(String actionJson) {
        Context current = context();
        if (current == null) return error("controller_not_initialized");
        try {
            JSONObject action = actionJson == null || actionJson.trim().isEmpty()
                ? new JSONObject().put("operation", "summary")
                : new JSONObject(actionJson);
            JSONObject value = HostStore.statisticsAction(current, action);
            if (value == null) return error("statistics_unavailable");
            return new JSONObject().put("ok", true).put("value", value).toString();
        } catch (Throwable error) {
            return error("statistics_failed:" + error.getMessage());
        }
    }

    /** 只暴露输入法自身用到的只读/管理入口，参数一律是从 Python 传来的 JSON 字符串。 */
    public static String nativeCall(String method, String argument) {
        try {
            if (method == null) return error("unknown_native_method");
            switch (method) {
                case "defaultPreferences":
                    return NativeClient.defaultPreferences();
                case "themeCatalog":
                    return NativeClient.themeCatalog();
                case "typingStatistics":
                    return NativeClient.typingStatistics(argument);
                case "dictionary":
                    return NativeClient.dictionary(argument);
                case "commonPhrases":
                    return NativeClient.commonPhrases(argument);
                case "plugins":
                    return NativeClient.plugins(argument);
                case "dictionaryCollections":
                    return NativeClient.dictionaryCollections(argument);
                default:
                    return error("unknown_native_method:" + method);
            }
        } catch (Throwable error) {
            return error("native_call_failed:" + error);
        }
    }

    // ── 输入/候选直达（跨进程）────────────────────────────────────────

    public static String imeType(String code) {
        return imeCall("type", code == null ? "" : code, null);
    }

    public static String imeKey(String letter) {
        if (letter == null || letter.isEmpty()) return error("empty_letter");
        return imeCall("pressKey", letter, null);
    }

    public static String imePick(int index) {
        return imeCall("pick", Integer.toString(index), null);
    }

    public static String imePick(int index, String expectedCandidate) {
        return imeCall("pick", Integer.toString(index), expectedCandidate);
    }

    public static String imePageDown() {
        return imeCall("pageDown", null, null);
    }

    public static String imePageUp() {
        return imeCall("pageUp", null, null);
    }

    public static String imeReset() {
        return imeCall("reset", null, null);
    }

    public static String imeState() {
        return imeCall("state", null, null);
    }

    public static String imeDiagnostics() {
        return imeCall("diagnostics", null, null);
    }

    public static String imeUiSnapshot() {
        return imeCall("uiSnapshot", null, null);
    }

    private static String imeCall(String method, String arg, String arg2) {
        Context current = context();
        if (current == null) return error("controller_not_initialized");
        // v3 原型：Python 就在 :ime 里时同进程直调；主进程仍走 ContentProvider（provider 也在 :ime）。
        if (MSIMEInputService.active() != null) {
            try {
                String value = MSIMEInputService.rpcCallAnyThread(method, arg, arg2);
                return value == null ? error("ime_no_result") : value;
            } catch (Throwable error) {
                return error("ime_call_failed:" + error);
            }
        }
        // 关键约束：键盘进程没起来或当前不是本输入法时直接降级，不触发 ContentProvider
        // 实例化，否则 call() 会把 :ime 反向拉起。
        if (!isImeSelected(current)) return error("ime_not_active");
        if (!isImeProcessRunning(current)) return error("ime_not_active");
        try {
            Bundle extras = new Bundle();
            if (arg2 != null) extras.putString("arg2", arg2);
            Bundle result = current.getContentResolver().call(
                Uri.parse("content://" + current.getPackageName() + RpcImeProvider.AUTHORITY_SUFFIX),
                method, arg, extras);
            String value = result == null ? null : result.getString("result");
            return value == null ? error("ime_no_result") : value;
        } catch (Throwable error) {
            return error("ime_call_failed:" + error);
        }
    }

    private static boolean isImeSelected(Context current) {
        try {
            String selected = Settings.Secure.getString(
                current.getContentResolver(), Settings.Secure.DEFAULT_INPUT_METHOD);
            return selected != null && selected.startsWith(current.getPackageName() + "/");
        } catch (Throwable error) {
            return false;
        }
    }

    public static boolean isImeProcessRunning(Context current) {
        try {
            android.app.ActivityManager manager =
                (android.app.ActivityManager) current.getSystemService(Context.ACTIVITY_SERVICE);
            if (manager == null) return false;
            String target = current.getPackageName() + ":ime";
            for (android.app.ActivityManager.RunningAppProcessInfo process
                    : manager.getRunningAppProcesses()) {
                if (process != null && target.equals(process.processName)) return true;
            }
        } catch (Throwable error) {
            Log.w(TAG, "ime process probe failed", error);
        }
        return false;
    }
}
