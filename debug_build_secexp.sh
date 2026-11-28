#!/usr/bin/env bash
# msime（水杉输入法）Android 调试包构建脚本。
# 参考 xime 的 debug_build_secexp.sh：参数集中在文件开头，环境变量可覆盖，
# 脚本负责定位/准备工具链、生成资源目录、调用官方 build-apk.sh，最后把 APK 与 SHA-256 放到 out/。
# 支持：自定义应用名、自定义图标、可重复构建、自定义签名（keystore / PEM / secexp 确定性签名）。
# 注意：本脚本不传命令行参数，需要调整时只改下面的“构建参数”段或设置环境变量。
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_DIR"
WORKSPACE_DIR="$(dirname "$PROJECT_DIR")"

if (($#)); then
    echo "错误: 本脚本不使用命令行参数，请修改文件开头的“构建参数”配置区。" >&2
    exit 2
fi

# ============================================================
# 构建参数：需要调整时只修改本段。
# ============================================================
# 产品版本（full / pinyin / wubi / japanese / vietnamese / tibetan），对应 gradle-app 的 productFlavor。
MSIME_EDITION="${MSIME_EDITION:-full}"
# ABI 列表（空格或逗号分隔），默认 arm64-v8a；模拟器可加 x86_64。
BUILD_ABIS="${BUILD_ABIS:-arm64-v8a}"
# 1 = 打发布用的瘦包（按需下载词典/语音运行库，仅 full 与 pinyin 可用）；默认 1。
OMIT_ON_DEMAND="${MSIME_ANDROID_OMIT_ON_DEMAND:-1}"
# RPC 宿主进程：main = Python/MQTT 只在主进程（方案 A，默认）；ime = 只在 :ime 进程（v3 原型）。
RPC_HOST="${MSIME_RPC_HOST:-main}"
if [[ "$RPC_HOST" != main && "$RPC_HOST" != ime ]]; then
    echo "错误: MSIME_RPC_HOST 只支持 main / ime，当前为 $RPC_HOST" >&2
    exit 2
fi
# 产物目录。
OUT_DIR="${OUT_DIR:-$PROJECT_DIR/out}"
# 1 = 缺少 Rust 目标、vcpkg、NDK 时自动用仓库自带脚本补齐；0 = 只检查并报错。
PREPARE_ENV="${PREPARE_ENV:-1}"
# 1 = 额外生成离线释义（非瘦包随包资源，体积较大，默认不取）。
FETCH_OFFLINE_GLOSSES="${FETCH_OFFLINE_GLOSSES:-0}"
# 1 = 构建完成后用 adb 覆盖安装（需要连接的设备）。
INSTALL_APK="${INSTALL_APK:-0}"
# 并行编译任务数。本机内存较小时调低，避免 Rust/C++ 编译被 OOM 杀死。
CARGO_BUILD_JOBS="${CARGO_BUILD_JOBS:-4}"

# 应用显示名称（桌面名称）。留空保持仓库自带的“水杉输入法”。
APP_NAME="${APP_NAME:-}"
# 桌面图标路径（PNG / JPG / WebP / 矢量 XML）。留空保持仓库自带图标。
APP_ICON_PATH="${APP_ICON_PATH:-}"
# 应用包名（applicationId）。留空保持仓库自带的 app.msime.android。
APP_ID="${APP_ID:-}"
if [[ -n "$APP_ID" && ! "$APP_ID" =~ ^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+$ ]]; then
    echo "错误: APP_ID 不是合法的 Android 包名：$APP_ID" >&2
    exit 2
fi

# 可重复构建：1 = 固定构建时间、归一化 APK 内条目时间戳与顺序，并用确定性签名后重新签名。
REPRODUCIBLE="${REPRODUCIBLE:-0}"
# 可重复构建固定的构建时间（ISO-8601）。同时写入 RELEASE_DATE（取日期部分）。
BUILD_TIME_VALUE="${BUILD_TIME_VALUE:-2026-01-01T00:00:00Z}"

# 自定义签名（三选一；默认与 xime 一致，用 apk_sign.py + secexp=1 签名）：
#  1) keystore：SIGN_KEYSTORE + SIGN_KEY_ALIAS + SIGN_KEYSTORE_PASS [+ SIGN_KEY_PASS]
SIGN_KEYSTORE="${SIGN_KEYSTORE:-}"
SIGN_KEY_ALIAS="${SIGN_KEY_ALIAS:-}"
SIGN_KEYSTORE_PASS="${SIGN_KEYSTORE_PASS:-}"
SIGN_KEY_PASS="${SIGN_KEY_PASS:-${SIGN_KEYSTORE_PASS}}"
#  2) PEM 私钥（NIST256p）：SIGN_PEM=/path/key.pem
SIGN_PEM="${SIGN_PEM:-}"
#  3) secexp 确定性签名：SIGN_SECEXP=<整数或 Python 整数表达式，如 2**64>
SIGN_SECEXP="${SIGN_SECEXP:-}"
# 三者都未指定时默认 secexp=1；显式给了 keystore 或 PEM 就用对应的方式。
if [[ -z "$SIGN_KEYSTORE" && -z "$SIGN_PEM" && -z "$SIGN_SECEXP" ]]; then
    SIGN_SECEXP=1
fi
# 确定性签名的 minSdk（v3 签名块声明），与仓库 minSdk 一致。27 时只写 v2 签名块。
SIGN_MIN_SDK="${SIGN_MIN_SDK:-27}"
# ============================================================

export PATH="$HOME/.cargo/bin:$PATH"
export CARGO_BUILD_JOBS
export MSIME_EDITION
export MSIME_ANDROID_ABIS="$BUILD_ABIS"
export MSIME_ANDROID_OMIT_ON_DEMAND="$OMIT_ON_DEMAND"
export MSIME_RPC_HOST="$RPC_HOST"
# Gradle 对 Maven 限流（429/5xx）自带的失败重试太短，按仓库 CI 的配置放宽。
export GRADLE_OPTS="${GRADLE_OPTS:--Dorg.gradle.internal.repository.max.tentatives=6 -Dorg.gradle.internal.repository.initial.backoff=5000}"

log() { echo "[build] $*"; }
die() { echo "错误: $*" >&2; exit 1; }

if [[ "$REPRODUCIBLE" == 1 ]]; then
    # 固定构建时间，避免 BuildConfig.BUILD_TIME / RELEASE_DATE 把机器时钟写进产物。
    export MSIME_BUILD_TIME="$BUILD_TIME_VALUE"
    export MSIME_RELEASE_DATE="${BUILD_TIME_VALUE%%T*}"
    export SOURCE_DATE_EPOCH="$(date -u -d "$BUILD_TIME_VALUE" +%s)"
    export TZ=UTC
fi

# ============================================================
# 1) 定位 Android SDK
# ============================================================
find_android_sdk() {
    local candidate
    for candidate in \
        "${ANDROID_HOME:-}" \
        "${ANDROID_SDK_ROOT:-}" \
        "$WORKSPACE_DIR/.buildozer/android/platform/android-sdk" \
        "$WORKSPACE_DIR/sdk" \
        "$HOME/android-sdk" \
        "/opt/android-sdk"; do
        if [[ -n "$candidate" && -f "$candidate/platforms/android-36/android.jar" ]]; then
            (cd "$candidate" && pwd)
            return 0
        fi
    done
    local platform_jar
    platform_jar="$(find / -type f -path '*/platforms/android-36/android.jar' -print -quit 2>/dev/null || true)"
    [[ -n "$platform_jar" ]] || return 1
    (cd "$(dirname "$(dirname "$(dirname "$platform_jar")")")" && pwd)
}

ANDROID_SDK="$(find_android_sdk || true)"
[[ -n "$ANDROID_SDK" ]] || die "未找到 Android SDK（需要 platforms/android-36/android.jar），请设置 ANDROID_HOME 或 ANDROID_SDK_ROOT。"
export ANDROID_HOME="$ANDROID_SDK"
export ANDROID_SDK_ROOT="$ANDROID_SDK"
export ANDROID_USER_HOME="${ANDROID_USER_HOME:-$WORKSPACE_DIR/.android}"
mkdir -p "$ANDROID_USER_HOME"
log "ANDROID_HOME=$ANDROID_HOME"

# ============================================================
# 2) 工具链准备与检查
# ============================================================
# build-apk.sh 固定使用 build-tools/35.0.0 和 NDK 28.2.13676358。
BUILD_TOOLS_DIR="$ANDROID_HOME/build-tools/35.0.0"
NDK_DIR="$ANDROID_HOME/ndk/28.2.13676358"

install_sdk_packages() {
    local sdkmanager
    sdkmanager="$(find "$ANDROID_HOME" -maxdepth 4 -type f -name sdkmanager -print -quit 2>/dev/null || true)"
    [[ -n "$sdkmanager" ]] || die "未找到 sdkmanager，无法自动安装缺少的 SDK 组件；请手动安装 build-tools;35.0.0 与 ndk;28.2.13676358。"
    log "通过 sdkmanager 安装缺少的 SDK 组件..."
    yes | "$sdkmanager" --sdk_root="$ANDROID_HOME" --install 'build-tools;35.0.0' 'ndk;28.2.13676358' >/dev/null
}

if [[ ! -x "$BUILD_TOOLS_DIR/d8" || ! -f "$NDK_DIR/source.properties" ]]; then
    [[ "$PREPARE_ENV" == 1 ]] || die "缺少 build-tools 35.0.0 或 NDK 28.2.13676358（SDK: $ANDROID_HOME）。"
    install_sdk_packages
fi
[[ -x "$BUILD_TOOLS_DIR/d8" ]] || die "build-tools 35.0.0 安装不完整：$BUILD_TOOLS_DIR"
grep -qs '^Pkg.Revision = 28\.2\.13676358$' "$NDK_DIR/source.properties" || die "NDK 版本不是 28.2.13676358：$NDK_DIR"
export MSIME_ANDROID_NDK="$NDK_DIR"
export ANDROID_NDK_HOME="$NDK_DIR"
log "NDK=$NDK_DIR"

command -v cargo >/dev/null 2>&1 || die "未找到 cargo/rustup，请先安装 Rust 工具链（rust-toolchain.toml 固定 1.97.1）。"
command -v python3 >/dev/null 2>&1 || die "未找到 python3。"
command -v java >/dev/null 2>&1 || die "未找到 java（需要 JDK 17+）。"

# 仓库固定的 vcpkg（只用来装 nlohmann-json）。
if [[ ! -x "$PROJECT_DIR/target/tooling/vcpkg/vcpkg" ]]; then
    [[ "$PREPARE_ENV" == 1 ]] || die "缺少 vcpkg，请先运行 bash platforms/windows/bootstrap-vcpkg.sh。"
    log "准备固定提交的 vcpkg..."
    bash platforms/windows/bootstrap-vcpkg.sh
fi

# Rust Android 编译目标。
rustup_targets=()
for abi in $(tr ',' ' ' <<< "$BUILD_ABIS"); do
    case "$abi" in
        arm64-v8a) rustup_targets+=(aarch64-linux-android) ;;
        x86_64) rustup_targets+=(x86_64-linux-android) ;;
        *) die "不支持的 ABI: $abi（可选 arm64-v8a / x86_64）" ;;
    esac
done
for target in "${rustup_targets[@]}"; do
    if ! rustup target list --installed 2>/dev/null | grep -qx "$target"; then
        [[ "$PREPARE_ENV" == 1 ]] || die "缺少 Rust 目标 $target，请先运行 bash scripts/rustup-install.sh $target。"
        log "安装 Rust 目标 $target ..."
        bash scripts/rustup-install.sh "$target"
    fi
done

# ============================================================
# 3) 应用名 / 图标覆盖（临时改动仓库资源，构建结束（含失败）自动还原）
# ============================================================
UI_BACKUP_DIR=""
UI_ADDED_FILES=()
MANIFEST_PATH="$PROJECT_DIR/platforms/android/AndroidManifest.xml"
STRINGS_PATH="$PROJECT_DIR/platforms/android/res/values/strings.xml"
EDITION_STRINGS_PATH="$PROJECT_DIR/platforms/android/editions/$MSIME_EDITION/res/values/strings.xml"
GRADLE_APP_PATH="$PROJECT_DIR/platforms/android/gradle-app/app/build.gradle.kts"
EDITIONS_JSON_PATH="$PROJECT_DIR/shared/contracts/editions.json"

git_dirty_for() {
    [[ -n "$(git -C "$PROJECT_DIR" status --porcelain -- "$@" 2>/dev/null)" ]]
}

restore_ui_overlay() {
    [[ -n "$UI_BACKUP_DIR" ]] || return 0
    local rel
    while IFS= read -r -d '' rel; do
        cp -p "$UI_BACKUP_DIR/$rel" "$PROJECT_DIR/$rel"
    done < <(cd "$UI_BACKUP_DIR" && find . -type f -print0)
    local added
    for added in ${UI_ADDED_FILES[@]+"${UI_ADDED_FILES[@]}"}; do rm -f "$added"; done
    rm -rf "$UI_BACKUP_DIR"
    UI_BACKUP_DIR=""
    UI_ADDED_FILES=()
}

trap restore_ui_overlay EXIT INT TERM

apply_ui_overlay() {
    [[ -n "$APP_NAME" || -n "$APP_ICON_PATH" || -n "$APP_ID" ]] || return 0
    local files=("$MANIFEST_PATH" "$STRINGS_PATH")
    if [[ -f "$EDITION_STRINGS_PATH" ]]; then files+=("$EDITION_STRINGS_PATH"); fi
    if [[ -n "$APP_ID" ]]; then files+=("$GRADLE_APP_PATH" "$EDITIONS_JSON_PATH"); fi
    if git_dirty_for "${files[@]#$PROJECT_DIR/}"; then
        die "应用名/图标覆盖需要改动的仓库文件已有未提交修改，先清理工作区再构建。"
    fi

    UI_BACKUP_DIR="$(mktemp -d)"
    local f rel
    for f in "${files[@]}"; do
        rel="${f#$PROJECT_DIR/}"
        mkdir -p "$UI_BACKUP_DIR/$(dirname "$rel")"
        cp -p "$f" "$UI_BACKUP_DIR/$rel"
    done

    if [[ -n "$APP_NAME" ]]; then
        local target
        local name_targets=("$STRINGS_PATH")
        if [[ -f "$EDITION_STRINGS_PATH" ]]; then name_targets+=("$EDITION_STRINGS_PATH"); fi
        for target in "${name_targets[@]}"; do
            [[ -f "$target" ]] || continue
            grep -q 'name="app_name"' "$target" || continue
            python3 - "$target" "$APP_NAME" <<'PY'
import re, sys
from xml.sax.saxutils import escape
path, name = sys.argv[1], sys.argv[2]
text = open(path, encoding="utf-8").read()
new, count = re.subn(r'(<string name="app_name">)[^<]*(</string>)',
                     lambda m: m.group(1) + escape(name) + m.group(2), text, count=1)
if count == 0:
    sys.exit(f"未在 {path} 找到 app_name 字符串")
open(path, "w", encoding="utf-8").write(new)
PY
        done
        log "应用名：$APP_NAME"
    fi

    if [[ -n "$APP_ICON_PATH" ]]; then
        [[ -f "$APP_ICON_PATH" ]] || die "图标文件不存在：$APP_ICON_PATH"
        local ext icon_dir icon_name
        ext="$(tr '[:upper:]' '[:lower:]' <<< "${APP_ICON_PATH##*.}")"
        icon_name="app_icon_custom"
        case "$ext" in
            xml) icon_dir="$PROJECT_DIR/platforms/android/res/drawable" ;;
                 png|jpg|jpeg|webp) icon_dir="$PROJECT_DIR/platforms/android/res/drawable-xxhdpi" ;;
                 *) die "不支持的图标格式: $ext（可用 png/jpg/webp/xml）" ;;
        esac
        mkdir -p "$icon_dir"
        local icon_file="$icon_dir/$icon_name.$ext"
        cp -f "$APP_ICON_PATH" "$icon_file"
        UI_ADDED_FILES+=("$icon_file")
        # 所有 activity-alias / application 的图标改指向自定义图标。
        python3 - "$MANIFEST_PATH" "$icon_name" <<'PY'
import re, sys
path, name = sys.argv[1], sys.argv[2]
text = open(path, encoding="utf-8").read()
new, count = re.subn(r'@drawable/app_icon_[a-z0-9_]+', f'@drawable/{name}', text)
if count == 0:
    sys.exit(f"未在 {path} 找到 @drawable/app_icon_* 引用")
open(path, "w", encoding="utf-8").write(new)
PY
        log "图标：$APP_ICON_PATH -> @drawable/$icon_name"
    fi

    if [[ -n "$APP_ID" ]]; then
        python3 - "$EDITIONS_JSON_PATH" "$APP_ID" <<'PY'
import sys
path, app_id = sys.argv[1], sys.argv[2]
text = open(path, encoding="utf-8").read()
new = text.replace("app.msime.android", app_id)
if new == text:
    sys.exit(f"未在 {path} 找到 app.msime.android")
open(path, "w", encoding="utf-8").write(new)
PY
        python3 - "$GRADLE_APP_PATH" "$APP_ID" <<'PY'
import re, sys
path, app_id = sys.argv[1], sys.argv[2]
text = open(path, encoding="utf-8").read()
patterns = (r'(val baseApplicationId = )"app\.msime\.android"',
            r'(applicationId = )"app\.msime\.android"')
new, count = text, 0
for pattern in patterns:
    new, hits = re.subn(pattern, lambda m: m.group(1) + f'"{app_id}"', new)
    count += hits
if count < 2:
    sys.exit(f"未在 {path} 找到足够的 applicationId 字面量（{count}）——namespace 必须保持 app.msime.android")
open(path, "w", encoding="utf-8").write(new)
PY
        log "包名：$APP_ID"
    fi
}

apply_ui_overlay

# ============================================================
# 4) 生成随包资源目录（install_resources 按锁文件下载并校验）
# ============================================================
if [[ "$FETCH_OFFLINE_GLOSSES" == 1 && "$OMIT_ON_DEMAND" != 1 ]]; then
    log "生成离线释义..."
    python3 scripts/fetch_offline_glosses.py
fi

log "生成随包资源目录 target/resources ..."
mkdir -p "$PROJECT_DIR/target/resources"
RESOURCE_DIR="$(cargo run --quiet -p msime-client-core --example install_resources -- "$PROJECT_DIR/target/resources")"
[[ -n "$RESOURCE_DIR" && -d "$RESOURCE_DIR" ]] || die "install_resources 未返回有效目录。"
log "RESOURCE_DIR=$RESOURCE_DIR"

# ============================================================
# 5) 构建 APK（原生库 + Gradle 宿主 + 签名）
# ============================================================
log "开始构建版本 $MSIME_EDITION（ABI: $BUILD_ABIS, omit_on_demand=$OMIT_ON_DEMAND）..."
bash platforms/android/build-apk.sh "$RESOURCE_DIR"

APK_NAME="$(python3 platforms/android/scripts/edition_android.py field --edition "$MSIME_EDITION" apk_name)"
APK_PATH="$PROJECT_DIR/target/android/$APK_NAME.apk"
[[ -f "$APK_PATH" ]] || die "构建结束但未找到 APK：$APK_PATH"

# 还原应用名/图标临时改动，避免污染仓库。
restore_ui_overlay

# ============================================================
# 6) 可重复构建 / 自定义签名
# ============================================================
ZIPALIGN_BIN="$BUILD_TOOLS_DIR/zipalign"
APKSIGNER_BIN="$BUILD_TOOLS_DIR/apksigner"

normalize_apk() {
    local src="$1" dst="$2"
    python3 - "$src" "$dst" <<'PY'
import sys, zipfile
src, dst = sys.argv[1], sys.argv[2]
with zipfile.ZipFile(src) as zin:
    infos = sorted(zin.infolist(), key=lambda i: i.filename)
    with zipfile.ZipFile(dst, "w") as zout:
        for info in infos:
            name = info.filename
            if name.startswith("META-INF/") and (
                name == "META-INF/MANIFEST.MF"
                or name.endswith((".SF", ".RSA", ".DSA", ".EC"))
            ):
                # 重建后的包必须重新签名，旧签名块与摘要一并丢掉。
                continue
            data = zin.read(name)
            new_info = zipfile.ZipInfo(name)
            new_info.compress_type = info.compress_type
            new_info.date_time = (1980, 1, 1, 0, 0, 0)
            new_info.extra = b""
            new_info.comment = b""
            new_info.create_system = 3
            new_info.external_attr = info.external_attr
            new_info.internal_attr = info.internal_attr
            zout.writestr(new_info, data)
PY
}

sign_apk() {
    local apk="$1"
    if [[ -n "$SIGN_SECEXP" || -n "$SIGN_PEM" ]]; then
        local args=(--min-sdk "$SIGN_MIN_SDK" --sdk "$ANDROID_HOME")
        if [[ -n "$SIGN_SECEXP" ]]; then
            args+=(--mode secexp --secexp "$SIGN_SECEXP")
        else
            args+=(--mode pem --pem "$SIGN_PEM")
        fi
        if [[ "$REPRODUCIBLE" == 1 ]]; then args+=(--build-time "$BUILD_TIME_VALUE"); fi
        XIME_SIGN_VENV="${XIME_SIGN_VENV:-/root/.cache/xime-sign-venv}" \
            python3 "$PROJECT_DIR/secexp/apk_sign.py" "$apk" "${args[@]}"
        local signed="${apk%.apk}-signed.apk"
        [[ -f "$signed" ]] || die "确定性签名后未找到产物：$signed"
        mv -f "$signed" "$apk"
    elif [[ -n "$SIGN_KEYSTORE" ]]; then
        [[ -f "$SIGN_KEYSTORE" ]] || die "签名 keystore 不存在：$SIGN_KEYSTORE"
        [[ -n "$SIGN_KEY_ALIAS" ]] || die "SIGN_KEYSTORE 需要同时设置 SIGN_KEY_ALIAS。"
        "$APKSIGNER_BIN" sign --ks "$SIGN_KEYSTORE" --ks-key-alias "$SIGN_KEY_ALIAS" \
            --ks-pass "pass:$SIGN_KEYSTORE_PASS" --key-pass "pass:$SIGN_KEY_PASS" \
            --min-sdk-version "$SIGN_MIN_SDK" --out "$apk.re-signed" "$apk"
        mv -f "$apk.re-signed" "$apk"
    else
        # 可重复构建但未指定签名：用仓库开发密钥（RSA，apksigner 输出字节稳定）。
        local dev_keystore
        dev_keystore="$(bash platforms/android/scripts/dev-keystore.sh)"
        "$APKSIGNER_BIN" sign --ks "$dev_keystore" --ks-key-alias androiddebugkey \
            --ks-pass pass:android --key-pass pass:android \
            --min-sdk-version "$SIGN_MIN_SDK" --out "$apk.re-signed" "$apk"
        mv -f "$apk.re-signed" "$apk"
    fi
    "$APKSIGNER_BIN" verify --print-certs "$apk" >/dev/null
}

prepare_apk_for_apk_sign() {
    local apk="$1"
    local normalized="${apk%.apk}-normalized.apk"
    local aligned="${apk%.apk}-aligned.apk"
    normalize_apk "$apk" "$normalized"
    "$ZIPALIGN_BIN" -f -p 4 "$normalized" "$aligned"
    "$ZIPALIGN_BIN" -c -p 4 "$aligned" >/dev/null
    rm -f "$normalized" "$apk"
    mv -f "$aligned" "$apk"
}

if [[ "$REPRODUCIBLE" == 1 ]]; then
    log "可重复构建：固定 BUILD_TIME=$BUILD_TIME_VALUE，归一化 ZIP 并重新签名..."
    prepare_apk_for_apk_sign "$APK_PATH"
    sign_apk "$APK_PATH"
elif [[ -n "$SIGN_SECEXP" || -n "$SIGN_PEM" ]]; then
    # apk_sign.py 只接受未签名的包：先剥离 build-apk.sh 的开发签名，顺带固定对齐与条目时间戳。
    log "使用 apk_sign.py 重新签名（先剥离构建期签名）..."
    prepare_apk_for_apk_sign "$APK_PATH"
    sign_apk "$APK_PATH"
elif [[ -n "$SIGN_KEYSTORE" ]]; then
    log "使用自定义 keystore 重新签名..."
    sign_apk "$APK_PATH"
fi

# ============================================================
# 7) 导出产物与摘要
# ============================================================
mkdir -p "$OUT_DIR"
OUT_APK="$OUT_DIR/$APK_NAME.apk"
cp -f "$APK_PATH" "$OUT_APK"

APK_BYTES="$(wc -c < "$OUT_APK" | tr -d '[:space:]')"
APK_SHA256="$(sha256sum "$OUT_APK" | awk '{print $1}')"

echo
echo "EDITION=$MSIME_EDITION"
echo "ABIS=$BUILD_ABIS"
echo "APP_NAME=${APP_NAME:-<默认>}"
echo "APP_ID=${APP_ID:-<默认>}"
echo "APP_ICON=${APP_ICON_PATH:-<默认>}"
echo "REPRODUCIBLE=$REPRODUCIBLE"
echo "SIGN_KEYSTORE=${SIGN_KEYSTORE:-<默认>}"
echo "SIGN_SECEXP=${SIGN_SECEXP:-<无>}"
echo "APK=$OUT_APK"
echo "APK_BYTES=$APK_BYTES"
echo "APK_SHA256=$APK_SHA256"

AAPT_BIN="$(find "$ANDROID_HOME/build-tools" -maxdepth 2 -type f -name aapt -print 2>/dev/null | sort -V | tail -n 1)"
if [[ -n "$AAPT_BIN" ]]; then
    "$AAPT_BIN" dump badging "$OUT_APK" 2>/dev/null | sed -n "s/^package: name=\(.*\) versionCode=\(.*\) versionName=\(.*\)$/PACKAGE=\1 VERSION_CODE=\2 VERSION_NAME=\3/p" | head -n 1
    "$AAPT_BIN" dump badging "$OUT_APK" 2>/dev/null | sed -n "s/^application-label:'\(.*\)'$/APP_LABEL=\1/p" | head -n 1
    "$AAPT_BIN" dump badging "$OUT_APK" 2>/dev/null | sed -n "s/^application: .* icon='\([^']*\)'.*/ICON_RES=\1/p" | head -n 1
fi

if [[ "$INSTALL_APK" == 1 ]]; then
    ADB_BIN="$ANDROID_HOME/platform-tools/adb"
    if [[ -x "$ADB_BIN" ]]; then
        "$ADB_BIN" install -r "$OUT_APK"
    else
        echo "警告: 未找到 adb，跳过安装。" >&2
    fi
fi
