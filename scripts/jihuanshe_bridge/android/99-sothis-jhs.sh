#!/system/bin/sh
# Late-start only; never block Android boot waiting for a network or first unlock.
[ ! -f /data/adb/sothis-jhs/disabled ] || exit 0
/data/adb/magisk/busybox ash /data/adb/sothis-jhs/supervise.sh >/dev/null 2>&1 &
