package app.msime.android;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.Service;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.IBinder;
import android.util.Log;
import app.msime.android.rpc.RpcImeHost;
import app.msime.android.rpc.RpcUiController;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * 让 MQTT/HTTP RPC 随时可响应。
 *
 * <p>host=main（方案 A）时它就是 Python 宿主的保活；host=ime（v3）时它作为看门狗：
 * 常驻一个 Python 待命者，由 {@code files/rpc/host.lock} 的 flock 裁决宿主身份，
 * :ime 进程退出后下一次巡检即接管，从而做到“键盘进程被回收后 RPC 仍能快速恢复”。
 *
 * <p>类型用 specialUse：dataSync 在 Android 15 起不允许从 BOOT_COMPLETED 拉起，而本服务的目的
 * 就是开机后也能响应远端请求。通知渠道用最低优先级，不在状态栏打扰用户。
 */
public final class RpcForegroundService extends Service {
    private static final String CHANNEL_ID = "msime_rpc";
    private static final int NOTIFICATION_ID = 0x5101;
    private static final AtomicBoolean WATCHDOG = new AtomicBoolean(false);

    @Override public void onCreate() {
        super.onCreate();
        NotificationManager manager = getSystemService(NotificationManager.class);
        if (manager != null && Build.VERSION.SDK_INT >= 26) {
            NotificationChannel channel = new NotificationChannel(
                CHANNEL_ID, "远程控制", NotificationManager.IMPORTANCE_MIN);
            channel.setDescription("保持 MQTT 远程控制通道在线");
            manager.createNotificationChannel(channel);
        }
        Notification.Builder builder = Build.VERSION.SDK_INT >= 26
            ? new Notification.Builder(this, CHANNEL_ID)
            : new Notification.Builder(this);
        Notification notification = builder
            .setSmallIcon(getApplicationInfo().icon)
            .setContentTitle("水杉远程控制")
            .setContentText("MQTT 通道运行中")
            .setOngoing(true)
            .build();
        if (Build.VERSION.SDK_INT >= 34) {
            startForeground(NOTIFICATION_ID, notification,
                ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE);
        } else {
            startForeground(NOTIFICATION_ID, notification);
        }
        try {
            if (RpcUiController.isImeHostMode(this)) startWatchdog();
        } catch (Throwable error) {
            Log.w("RpcForegroundService", "watchdog init failed", error);
        }
    }

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        return START_STICKY;
    }

    @Override public IBinder onBind(Intent intent) {
        return null;
    }

    /** 常驻兜底：main 进程始终保留一个 Python 等待者（由 flock 裁决谁真正订阅），
     *  :ime 注销/崩溃时能在下一次巡检内接管，不必等心跳过期。
     */
    private void startWatchdog() {
        if (!WATCHDOG.compareAndSet(false, true)) return;
        Thread thread = new Thread(() -> {
            try {
                Thread.sleep(3000L);
                while (true) {
                    try {
                        // Python 内部用 flock 裁决宿主：拿不到锁就是待命，拿到锁立即接管。
                        // RpcImeHost 自身去重，已在运行时为无操作。
                        RpcImeHost.start(this, "main");
                    } catch (Throwable error) {
                        Log.w("RpcForegroundService", "watchdog tick failed", error);
                    }
                    Thread.sleep(3000L);
                }
            } catch (InterruptedException ignored) {
                // 服务销毁时退出。
            }
        }, "msime-rpc-watchdog");
        thread.setDaemon(true);
        thread.start();
    }
}
