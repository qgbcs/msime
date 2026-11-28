package app.msime.android;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.Service;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.IBinder;

/**
 * 只负责让主进程活着，MQTT/HTTP RPC 才能随时响应。
 *
 * <p>类型用 specialUse：dataSync 在 Android 15 起不允许从 BOOT_COMPLETED 拉起，而本服务的目的
 * 就是开机后也能响应远端请求。通知渠道用最低优先级，不在状态栏打扰用户。
 */
public final class RpcForegroundService extends Service {
    private static final String CHANNEL_ID = "msime_rpc";
    private static final int NOTIFICATION_ID = 0x5101;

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
    }

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        return START_STICKY;
    }

    @Override public IBinder onBind(Intent intent) {
        return null;
    }
}
