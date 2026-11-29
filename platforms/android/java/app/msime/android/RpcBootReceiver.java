package app.msime.android;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.os.Build;
import android.util.Log;

/** 开机后把主进程的 RPC 前台服务拉起来，让 MQTT 通道不必等用户打开应用。 */
public final class RpcBootReceiver extends BroadcastReceiver {
    private static final String TAG = "RpcBootReceiver";

    @Override public void onReceive(Context context, Intent intent) {
        if (intent == null || !Intent.ACTION_BOOT_COMPLETED.equals(intent.getAction())) return;
        // host=ime 时这个前台服务是看门狗：:ime 没起来/被回收时由它拉起 Python 接管。
        try {
            Intent service = new Intent(context, RpcForegroundService.class);
            if (Build.VERSION.SDK_INT >= 26) context.startForegroundService(service);
            else context.startService(service);
        } catch (Throwable error) {
            Log.w(TAG, "boot start failed", error);
        }
    }
}
