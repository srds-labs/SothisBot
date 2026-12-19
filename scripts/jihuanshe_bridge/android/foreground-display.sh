#!/system/bin/sh
# 仅控制主物理面板；120 秒内没有服务心跳就恢复显示和原充电常亮设置。
ROOT=/data/adb/sothis-jhs
STATE="$ROOT/foreground-display"
BB=/data/adb/magisk/busybox
umask 077
mkdir -p "$STATE" || exit 1
panel() { CLASSPATH="$ROOT/panel.jar" app_process /system/bin PanelPower "$1" >/dev/null 2>&1; }
stamp() { cut -d. -f1 /proc/uptime > "$STATE/lease.tmp" && mv -f "$STATE/lease.tmp" "$STATE/lease"; }
restore() {
    panel 2
    old=$(cat "$STATE/original-stay-on" 2>/dev/null)
    if [ "$(settings get global stay_on_while_plugged_in)" = 3 ]; then
        case "$old" in
            null) settings delete global stay_on_while_plugged_in >/dev/null;;
            ''|*[!0-9]*) ;;
            *) settings put global stay_on_while_plugged_in "$old";;
        esac
    fi
    rm -f "$STATE/active" "$STATE/original-stay-on"
}
case "$1" in
    start)
        [ -f "$ROOT/panel.jar" ] || exit 1
        stamp || exit 1
        "$BB" ash "$0" monitor >/dev/null 2>&1 &
        exit 0;;
    refresh) [ ! -f "$STATE/active" ] || stamp; exit $?;;
    stop) rm -f "$STATE/lease"; exit 0;;
    boot-restore)
        while [ "$(getprop sys.boot_completed)" != 1 ]; do sleep 5; done
        exec 9>"$STATE/lock"
        "$BB" flock -n 9 || exit 0
        [ ! -f "$STATE/original-stay-on" ] || restore
        exit 0;;
    monitor) ;;
    *) exit 2;;
esac
exec 9>"$STATE/lock"
"$BB" flock -n 9 || exit 0
# 必须是正常解锁后的前台小程序，不能用面板控制替代锁屏认证。
[ "$(am get-started-user-state 0)" = RUNNING_UNLOCKED ] || exit 1
dumpsys activity activities | grep 'topResumedActivity=' | grep -q 'com.tencent.mm/.*AppBrandUI' || exit 1
dumpsys power | grep -q 'mWakefulness=Awake' || exit 1
if [ ! -f "$STATE/original-stay-on" ]; then
    # Binder 不接受转交 /data/adb 内文件作为 stdout；先经管道读取并校验。
    original=$(settings get global stay_on_while_plugged_in)
    case "$original" in null) ;; ''|*[!0-9]*) exit 1;; esac
    printf '%s\n' "$original" > "$STATE/original-stay-on"
fi
trap 'restore' EXIT
trap 'exit 0' INT TERM
settings put global stay_on_while_plugged_in 3 || exit 1
panel 0 || exit 1
touch "$STATE/active"
while [ -f "$STATE/lease" ]; do
    saved=$(cat "$STATE/lease")
    case "$saved" in ''|*[!0-9]*) break;; esac
    now=$(cut -d. -f1 /proc/uptime)
    age=$((now - saved))
    [ "$age" -ge 0 ] && [ "$age" -lt 120 ] || break
    sleep 5
done
