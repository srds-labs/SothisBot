#!/system/bin/sh
# Late-start only; never block Android boot waiting for a network or first unlock.
if [ -f /data/adb/sothis-jhs/foreground-display.sh ]; then
    /data/adb/magisk/busybox ash /data/adb/sothis-jhs/foreground-display.sh boot-restore >/dev/null 2>&1 &
fi
[ ! -f /data/adb/sothis-jhs/disabled ] || exit 0
/data/adb/magisk/busybox ash /data/adb/sothis-jhs/supervise.sh >/dev/null 2>&1 &
