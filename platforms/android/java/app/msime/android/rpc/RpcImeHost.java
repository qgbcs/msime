package app.msime.android.rpc;

import android.content.Context;
import android.util.Log;
import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;
import java.io.File;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * v3 完整版：在指定进程里启动 Chaquopy + Python 宿主主循环。
 *
 * <p>角色（role）决定租约优先级：{@code ime} 是首选宿主，{@code main} 是看门狗兜底。
 * 究竟谁订阅 MQTT 由 app.py 的跨进程文件租约决定，这里只负责把 Python 拉起来；
 * 后台线程执行，绝不阻塞键盘首帧或 UI；失败只记日志并允许下次重试。
 */
public final class RpcImeHost {
    private static final String TAG = "RpcImeHost";
    private static final AtomicBoolean STARTED = new AtomicBoolean(false);

    private RpcImeHost() {}

    /** 兼容旧调用：等同于主进程角色。 */
    public static void start(Context context) {
        start(context, "main");
    }

    public static void start(Context context, String role) {
        final String processRole = "ime".equals(role) ? "ime" : "main";
        if (!STARTED.compareAndSet(false, true)) return;
        final Context app = context.getApplicationContext();
        Thread thread = new Thread(() -> {
            try {
                if (!Python.isStarted()) Python.start(new AndroidPlatform(app));
                File logFile = new File(app.getFilesDir(), "rpc/python_" + processRole + ".log");
                File parent = logFile.getParentFile();
                if (parent != null && !parent.exists() && !parent.mkdirs())
                    Log.w(TAG, "cannot create rpc log directory: " + parent);
                Python.getInstance()
                    .getModule("app")
                    .callAttr("start", logFile.getAbsolutePath(),
                              app.getFilesDir().getAbsolutePath(), processRole);
                // 宿主主循环只在配置关闭或异常时返回；放开闸门，让看门狗还能再次拉起。
                STARTED.set(false);
                Log.w(TAG, "Python RPC host loop returned, role=" + processRole);
            } catch (Throwable error) {
                STARTED.set(false);
                Log.e(TAG, "Python RPC host start failed, role=" + processRole, error);
            }
        }, "msime-rpc-python-" + processRole);
        thread.setDaemon(true);
        thread.start();
    }
}
