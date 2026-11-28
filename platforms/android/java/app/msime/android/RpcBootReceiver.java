package app.msime.android;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.os.Build;
import android.util.Log;
import app.msime.android.rpc.RpcUiController;

/** 开机后把主进程的 RPC 前台服务拉起来，让 MQTT 通道不必等用户打开应用。 */
public final class RpcBootReceiver extends BroadcastReceiver {
    private static final String TAG = "RpcBootReceiver";

    @Override public void onReceive(Context context, Intent intent) {
        if (intent == null || !Intent.ACTION_BOOT_COMPLETED.equals(intent.getAction())) return;
        // v3 原型：host=ime 时 MQTT 归 :ime，主进程不再需要开机拉起前台服务。
        if (RpcUiController.isImeHostMode(context)) return;
        try {
            Intent service = new Intent(context, RpcForegroundService.class);
            if (Build.VERSION.SDK_INT >= 26) context.startForegroundService(service);
            else context.startService(service);
        } catch (Throwable error) {
            Log.w(TAG, "boot start failed", error);
        }
    }
}
