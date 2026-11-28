package app.msime.android;

import android.app.Application;
import android.content.pm.PackageInfo;
import android.os.Build;
import android.view.DisplayCutout;
import android.view.WindowInsets;

/**
 * minSdk 27（Android 8.1）的兼容垫片：集中放置只在 API 28 起可用的调用与回退。
 *
 * <p>仓库原本以 minSdk 28 构建，宿主里直接用了 API 28 才有的方法；qgb 自用版要能装到
 * Android 8.1（Nexus 6P），这些调用在 8.1 上会抛 NoSuchMethodError，所以统一在这里按
 * {@link Build.VERSION#SDK_INT} 分支。API 28 及以上的行为不变。
 */
public final class Compat {
    private Compat() {}

    /** 当前进程名。API 28 起用 {@code Application.getProcessName}，旧版读 /proc/self/cmdline。 */
    public static String processName() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) return Application.getProcessName();
        try (java.io.FileInputStream input = new java.io.FileInputStream("/proc/self/cmdline")) {
            byte[] buffer = new byte[256];
            int length = input.read(buffer);
            if (length > 0) {
                int end = 0;
                while (end < length && buffer[end] != 0) end++;
                return new String(buffer, 0, end, java.nio.charset.StandardCharsets.UTF_8);
            }
        } catch (java.io.IOException ignored) {
            // 读不到时返回空串：调用方都拿它和包名比较，空串按“不是主进程”处理。
        }
        return "";
    }

    /** 版本码。API 28 起用 {@code getLongVersionCode}，旧版用（已废弃的）versionCode。 */
    @SuppressWarnings("deprecation")
    public static long versionCode(PackageInfo info) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) return info.getLongVersionCode();
        return info.versionCode;
    }

    /** 刘海/挖孔的安全上边距；DisplayCutout 是 API 28 才有的，旧版为 0。 */
    public static int cutoutSafeInsetTop(WindowInsets insets) {
        if (insets == null || Build.VERSION.SDK_INT < Build.VERSION_CODES.P) return 0;
        DisplayCutout cutout = insets.getDisplayCutout();
        return cutout == null ? 0 : cutout.getSafeInsetTop();
    }
}
