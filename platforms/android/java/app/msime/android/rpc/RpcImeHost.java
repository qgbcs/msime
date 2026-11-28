package app.msime.android.rpc;

import android.content.Context;
import android.util.Log;
import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;
import java.io.File;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * v3 原型：host=ime 时，Python 与 MQTT 改由输入法进程启动。
 *
 * <p>由 {@code MSIMEInputService.onCreate()} 触发，在后台线程里启动 Chaquopy，绝不阻塞键盘首帧；
 * 失败只记日志并允许下次 onCreate 重试，按“边缘功能不得阻塞主流程”的约束处理。
 */
public final class RpcImeHost {
    private static final String TAG = "RpcImeHost";
    private static final AtomicBoolean STARTED = new AtomicBoolean(false);

    private RpcImeHost() {}

    public static void start(Context context) {
        if (!STARTED.compareAndSet(false, true)) return;
        Context app = context.getApplicationContext();
        Thread thread = new Thread(() -> {
            try {
                if (!Python.isStarted()) Python.start(new AndroidPlatform(app));
                File logFile = new File(app.getFilesDir(), "rpc/python_ime.log");
                File parent = logFile.getParentFile();
                if (parent != null && !parent.exists() && !parent.mkdirs())
                    Log.w(TAG, "cannot create rpc log directory: " + parent);
                Python.getInstance()
                    .getModule("app")
                    .callAttr("start", logFile.getAbsolutePath(), app.getFilesDir().getAbsolutePath());
                Log.i(TAG, "Python/MQTT RPC started in :ime");
            } catch (Throwable error) {
                STARTED.set(false);
                Log.e(TAG, "Python/MQTT RPC start failed in :ime", error);
            }
        }, "msime-rpc-python-ime");
        thread.setDaemon(true);
        thread.start();
    }
}
