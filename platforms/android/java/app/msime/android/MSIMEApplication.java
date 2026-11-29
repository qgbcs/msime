package app.msime.android;

import android.app.Application;
import android.content.Intent;
import android.os.Build;
import android.util.Log;
import app.msime.android.rpc.RpcUiController;
import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.nio.charset.StandardCharsets;

/**
 * 应用入口，Python/MQTT 的宿主由清单 meta-data {@code msime.rpc.host} 决定。
 *
 * <p>main（默认，方案 A）：Python/ChaquoPy 与 MQTT RPC 只在主进程启动；键盘在 {@code :ime} 进程，
 * 那个进程由输入法服务自己拉起，绝不因为 RPC 而加载 Python。{@link #isMainProcess()} 是这条边界的
 * 唯一守卫。主进程不被键盘保活，所以这里同时拉起一个 specialUse 前台服务，保证“任意时刻都能收到
 * MQTT 请求”；失败只记日志，不影响输入法本身。
 *
 * <p>ime（v3 完整版，方案 B）：Python/MQTT 的首选宿主是 {@code :ime}（见 RpcImeHost）；主进程不启动
 * Python，但会拉起一个只做巡检的前台服务：发现 :ime 宿主失联时由看门狗把 Python 拉起来接管，
 * 保证 RPC 不断线。
 */
public final class MSIMEApplication extends Application {
    private static final String TAG = "MSIMEApplication";

    @Override public void onCreate() {
        super.onCreate();
        boolean imeHost = false;
        try {
            imeHost = RpcUiController.isImeHostMode(this);
        } catch (Throwable error) {
            Log.w(TAG, "rpc host meta-data read failed", error);
        }
        if (imeHost) {
            // v3 完整版：Python/MQTT 的首选宿主是 :ime；主进程只跑看门狗前台服务，
            // 发现 :ime 宿主失联才由看门狗把 Python 拉起来接管，保证 RPC 不断线。
            try {
                RpcUiController.initialize(this);
            } catch (Throwable error) {
                Log.w(TAG, "RPC controller init failed", error);
            }
            if (!isMainProcess()) return;
            try {
                Intent service = new Intent(this, RpcForegroundService.class);
                if (Build.VERSION.SDK_INT >= 26) startForegroundService(service);
                else startService(service);
            } catch (Throwable error) {
                Log.w(TAG, "watchdog service start failed", error);
            }
            return;
        }
        if (!isMainProcess()) return;
        try {
            RpcUiController.initialize(this);
        } catch (Throwable error) {
            Log.w(TAG, "RPC controller init failed", error);
        }
        try {
            Intent service = new Intent(this, RpcForegroundService.class);
            if (Build.VERSION.SDK_INT >= 26) startForegroundService(service);
            else startService(service);
        } catch (Throwable error) {
            Log.w(TAG, "foreground service start failed", error);
        }
        Thread python = new Thread(this::startPython, "msime-rpc-python");
        python.setDaemon(true);
        python.start();
    }

    private void startPython() {
        try {
            if (!Python.isStarted()) Python.start(new AndroidPlatform(this));
            File logFile = new File(getFilesDir(), "rpc/python.log");
            File parent = logFile.getParentFile();
            if (parent != null && !parent.exists() && !parent.mkdirs()) {
                Log.w(TAG, "cannot create rpc log directory: " + parent);
            }
            Python.getInstance()
                .getModule("app")
                .callAttr("start", logFile.getAbsolutePath(), getFilesDir().getAbsolutePath());
        } catch (Throwable error) {
            Log.e(TAG, "Python/MQTT RPC start failed", error);
        }
    }

    /** 主进程的判断不能依赖 ActivityManager（:ime 也是本应用进程）；读内核给出的命令行最稳。 */
    private boolean isMainProcess() {
        if (Build.VERSION.SDK_INT >= 28) {
            try {
                String name = getProcessName();
                if (name != null) return getPackageName().equals(name);
            } catch (Throwable ignored) {
                // 继续走 /proc 兜底。
            }
        }
        try (FileInputStream input = new FileInputStream("/proc/self/cmdline")) {
            ByteArrayOutputStream buffer = new ByteArrayOutputStream();
            byte[] chunk = new byte[256];
            int read;
            while ((read = input.read(chunk)) > 0) buffer.write(chunk, 0, read);
            String raw = new String(buffer.toByteArray(), StandardCharsets.UTF_8);
            int end = raw.indexOf('\0');
            String name = (end >= 0 ? raw.substring(0, end) : raw).trim();
            return getPackageName().equals(name);
        } catch (Throwable error) {
            return false;
        }
    }
}
