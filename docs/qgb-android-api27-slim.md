# ms输入法 qgb 版（API 27 瘦包）说明

本文说明 qgb 自用版 Android APK 的适用范围、升级方式、已验证结果、功能代价与本次 minSdk 27 适配的技术改动。

## 结论

- **包名与签名均未变**：包名 `com.qgb.msime`，versionName `0.8.3`，versionCode `8003`，沿用 `secexp/apk_sign.py` 的默认签名。已安装的 qgb 旧版本可直接覆盖升级，不需要卸载。
- **minSdk 27**：可安装到 Android 8.1（API 27），已在 Nexus 6P（Android 8.1，arm64-v8a）实机验证。
- **仅 arm64-v8a**：包内只有 arm64-v8a 原生库，不支持 32 位设备和 x86 模拟器。

## 已验证结果

- 安装：`adb push` 到 `/data/local/tmp/` 后 `pm install -r` 返回 `Success`。
- 启动：引导页与首页正常显示，首页标题为「ms输入法」；`logcat -b crash` 为 0 行。
- 拼音输入：试用键盘点按 `shuishan`，候选栏出现「水杉 / 谁山 / 水杉输入法 / 水山塞 / 水杉避」，选择「水杉」正常上屏。
- 词库：拼音主词库随包内置，离线可用。

## 本版的代价（与完整版的功能差异）

- 无手写。
- 无 n-gram、无整句、无神经联想；联想质量弱于完整版。
- 无日文词典、无五笔。
- 语言包、离线释义、本地语音运行库改为按需下载（资源包），不随 APK 分发。
- 随包保留：拼音主词库、英文词库、其它词库、辅助码表、arm64-v8a 原生库。

## APK 构成

- 文件：`out-qgb/msime-android-qgb.apk`
- 大小：60,636,185 字节（约 57.8 MiB）
- SHA-256：`1eb3cefff1dd5d40a74e3a9c02d99752b9a9d8eb0168e3c932e29f80006e8dd8`
- 解压后合计：136,675,322 字节

主要条目（未压缩大小）：

| 条目 | 字节 |
| --- | ---: |
| `assets/dictionary/msime-pinyin.db` | 73,891,840 |
| `lib/arm64-v8a/libmsime_host_api.so` | 40,260,296 |
| `classes.dex` | 7,160,468 |
| `assets/dictionary/msime-english.db` | 4,485,120 |
| `resources.arsc` | 1,611,568 |
| `assets/dictionary/msime-others.db` | 1,323,008 |
| `lib/arm64-v8a/libc++_shared.so` | 1,253,544 |
| `lib/arm64-v8a/libmsime_android.so` | 920,232 |

## minSdk 28 → 27 的改动

### 构建与签名

- `platforms/android/AndroidManifest.xml`：`minSdkVersion="27"`。
- `platforms/android/gradle-app/app/build.gradle.kts`：`minSdkVersion = 27`，`defaultConfig.minSdk` 与原生校验任务都使用该值。
- `platforms/android/build-native.sh`：编译器后缀取 `min_sdk`（`aarch64-linux-android27-clang`）。
- RELR：`DT_ANDROID_RELR` 需要 API 28+ 的链接器，minSdk 27 时**不压 RELR**，相对重定位退回 RELA（库与 APK 各增大约 1.2 MB，加载行为不变）。
- `platforms/android/verify-native.sh`：仅 minSdk >= 28 时要求 `DT_ANDROID_RELR`；minSdk 27 时接受 RELA。
- `secexp/apk_sign.py`：minSdk >= 28 才写 v3 签名；minSdk 27 只写 v2 签名。

### Java 兼容

新增 `platforms/android/java/app/msime/android/Compat.java` 集中处理只在 API 28 起可用的调用：

- `processName()`：>= P 用 `Application.getProcessName()`，旧版读 `/proc/self/cmdline`。
- `versionCode(PackageInfo)`：>= P 用 `getLongVersionCode()`，旧版用 `versionCode`。
- `cutoutSafeInsetTop(WindowInsets)`：< P 或没有刘海时返回 0。

其余调用点按 SDK 分支或回退：

- `ViewCompat.setAccessibilityHeading` / `ViewCompat.setAccessibilityPaneTitle` 替代 API 28 的 View 方法。
- `ImageDecoder` 在 < P 回退到 `BitmapFactory`（候选图仍保留 2048 边、800 万像素的尺寸校验；贴纸按 `StickerPackModel.fit` 等比缩放且不放大）。
- `AnimatedImageDrawable.start()/stop()` 加 SDK 守卫（< P 不会创建该对象）。
- `View.setOutlineAmbientShadowColor` / `setOutlineSpotShadowColor` 仅在 >= P 调用。
- `StaticLayout.Builder.setUseLineSpacingFromFallbacks` 仅在 >= P 调用。
- `InputMethodService.requestShowSelf` 仅在 >= P 调用。
- `switchToNextInputMethod` 在 < P 时改用输入法选择器（`showInputMethodPicker`）。
- 地球键：< P 直接显示（8.1 没有系统导航栏输入法切换按钮）。
- 更新包签名校验：>= P 用 `GET_SIGNING_CERTIFICATES`，< P 用 `GET_SIGNATURES` 并比较证书集合。

### 资源

- `res/values/styles.xml`、`res/values/themes.xml` 里的 `android:textFontWeight`、`android:lineHeight`、`android:accessibilityHeading` 在 8.1 上会被系统忽略，标注 `tools:ignore="NewApi"`。

### 检查

- `./gradlew :app:lintFullRelease` 返回 0，无 NewApi 错误。

## 构建命令

```bash
cd /root/build_xime_home/msime
MSIME_EDITION=qgb MSIME_ANDROID_OMIT_ON_DEMAND=1 \
  OUT_DIR=/root/build_xime_home/msime/out-qgb ./debug_build_secexp.sh
```

## 词库来源

`assets/dictionary/msime-pinyin.db` 不在源码仓库，构建时按 `resources/desktop-dictionary.lock.json` 下载并校验：

- URL：`https://github.com/metasequoiaime/msime-dictionary/releases/download/dict-v2.1.2/msime-pinyin.db`
- SHA-256：`69a09c58978b402399c241a5553ca2beff1b8cb756e3ec635184178ccb1c140d`
- 大小：73,891,840 字节

流程：`debug_build_secexp.sh` 调 `cargo run -p msime-client-core --example install_resources` 下载到 `target/resources/<hash>/`，`build-apk.sh` 再复制到 `target/android/host-assets/dictionary/`，最终打包为 `assets/dictionary/msime-pinyin.db`。

## 已知限制

- 只有 v2 签名（minSdk 27 不写 v3），不影响安装与覆盖升级。
- 8.1 没有 `DisplayCutout` API，刘海安全区按 0 处理。
- 仅 arm64-v8a；不提供 x86_64。
- 语言包、离线释义、语音运行库需要联网下载后才能使用。

## 发布

- GitHub Release：`qgb-api27-20261128b`（release id `461464325`）
- 资产：`ms-android-com.qgb.msime-0.8.3-api27b.apk`（60,636,185 字节）
