package app.msime.android.rpc;

import android.content.ContentProvider;
import android.content.ContentValues;
import android.database.Cursor;
import android.net.Uri;
import android.os.Bundle;
import app.msime.android.MSIMEInputService;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import org.json.JSONObject;

/**
 * 主进程与 {@code :ime} 唯一允许的跨进程通道。
 *
 * <p>不导出、无权限、同 uid：只有本应用的主进程能调用。每次调用都投递到输入法服务的主线程，
 * 复用真实按键管线（{@code type/command/select}），不在 Binder 线程碰 View。
 *
 * <p>键盘进程没起来时这里根本不会被实例化——主进程调用前会先检查进程与默认输入法，所以本
 * Provider 不会被 RPC 反向拉起。
 */
public final class RpcImeProvider extends ContentProvider {
    public static final String AUTHORITY_SUFFIX = ".rpc-ime";
    private static final long CALL_TIMEOUT_SECONDS = 5;

    @Override public boolean onCreate() {
        return true;
    }

    @Override public Bundle call(String method, String arg, Bundle extras) {
        Bundle output = new Bundle();
        MSIMEInputService service = MSIMEInputService.active();
        if (service == null) {
            output.putString("result", error("ime_not_active"));
            return output;
        }
        String extra = extras == null ? null : extras.getString("arg2");
        CountDownLatch latch = new CountDownLatch(1);
        String[] holder = new String[1];
        boolean posted = service.rpcHandler().post(() -> {
            try {
                holder[0] = service.rpcCall(method == null ? "status" : method, arg, extra);
            } catch (Throwable failure) {
                holder[0] = error("ime_call_failed:" + failure);
            } finally {
                latch.countDown();
            }
        });
        if (!posted) {
            output.putString("result", error("ime_busy"));
            return output;
        }
        try {
            if (!latch.await(CALL_TIMEOUT_SECONDS, TimeUnit.SECONDS)) {
                output.putString("result", error("ime_timeout"));
                return output;
            }
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            output.putString("result", error("ime_interrupted"));
            return output;
        }
        output.putString("result", holder[0] == null ? error("ime_no_result") : holder[0]);
        return output;
    }

    private static String error(String message) {
        return "{\"ok\":false,\"error\":" + JSONObject.quote(String.valueOf(message)) + "}";
    }

    @Override public Cursor query(Uri uri, String[] projection, String selection,
                                  String[] selectionArgs, String sortOrder) {
        return null;
    }

    @Override public String getType(Uri uri) {
        return null;
    }

    @Override public Uri insert(Uri uri, ContentValues values) {
        throw new UnsupportedOperationException("rpc provider is call-only");
    }

    @Override public int delete(Uri uri, String selection, String[] selectionArgs) {
        throw new UnsupportedOperationException("rpc provider is call-only");
    }

    @Override public int update(Uri uri, ContentValues values, String selection,
                                String[] selectionArgs) {
        throw new UnsupportedOperationException("rpc provider is call-only");
    }
}
