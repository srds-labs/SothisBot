#!/system/bin/sh
# Forced SSH command. Never eval the client's text or accept arbitrary paths.
export PATH=/system/bin:/system/xbin
unset LD_LIBRARY_PATH LD_PRELOAD
set -f
set -- $SSH_ORIGINAL_COMMAND
deny() { echo 'operation denied' >&2; exit 126; }
number() { case "$1" in ''|*[!0-9]*) deny;; esac; }
miniapp() {
    number "$1"
    name=$(tr '\000' '\n' < "/proc/$1/cmdline" | head -1)
    case "$name" in com.tencent.mm:appbrand*) number "${name#com.tencent.mm:appbrand}";; *) deny;; esac
}
case "$1:$#" in
    ping:1) echo ready;;
    boot-id:1) cat /proc/sys/kernel/random/boot_id;;
    version:1) dumpsys package com.tencent.mm;;
    keyguard:1) dumpsys window policy;;
    power-state:1) dumpsys power;;
    foreground-display:2)
        case "$2" in start|refresh|stop) /system/bin/sh /data/adb/sothis-jhs/foreground-display.sh "$2";; *) deny;; esac;;
    activities:1) dumpsys activity activities;;
    user-state:1) am get-started-user-state 0;;
    open-wechat:1) am start -W -n com.tencent.mm/.ui.LauncherUI;;
    dismiss-keyguard:1) wm dismiss-keyguard;;
    drawer:1) input swipe 650 320 650 1800 500;;
    screenshot:1) screencap -p;;
    ui-dump:1) uiautomator dump --compressed /data/local/tmp/sothis-jhs-ui.xml;;
    ui-read:1) cat /data/local/tmp/sothis-jhs-ui.xml;;
    ui-remove:1) rm -f /data/local/tmp/sothis-jhs-ui.xml;;
    key:2) case "$2" in 3|223|224) input keyevent "$2";; *) deny;; esac;;
    tap:3) number "$2"; number "$3"; [ "$2" -le 1264 ] && [ "$3" -le 2780 ] || deny; input tap "$2" "$3";;
    unfreeze:2) miniapp "$2"; cmd activity unfreeze --sticky "$2";;
    kill-miniapp:2) miniapp "$2"; kill "$2";;
    proc-cmdline:2) miniapp "$2"; cat "/proc/$2/cmdline";;
    proc-stat:2) miniapp "$2"; cat "/proc/$2/stat";;
    server-pid:1) pidof sothis-jhs-frida;;
    digest:2)
        case "$2" in
            /data/local/tmp/sothis-jhs-frida) sha256sum "$2";;
            /data/app/*/com.tencent.mm-*/lib/arm64/libwxa-runtime-binding.so)
                case "$2" in *..*) deny;; esac
                sha256sum "$2";;
            *) deny;;
        esac;;
    *) deny;;
esac
