#!/system/bin/sh
# Dedicated forced SSH command. Does not start or use any injected runtime.
export PATH=/system/bin:/system/xbin
unset LD_LIBRARY_PATH LD_PRELOAD
set -f
set -- $SSH_ORIGINAL_COMMAND
deny() { echo 'operation denied' >&2; exit 126; }
number() { case "$1" in ''|*[!0-9]*) deny;; esac; }
point() { number "$1"; number "$2"; [ "$1" -lt 1264 ] && [ "$2" -lt 2780 ] || deny; }
case "$1:$#" in
    screenshot:1) screencap -p;;
    activities:1) dumpsys activity activities;;
    back:1) input -d 0 keyevent 4;;
    enter:1) input -d 0 keyevent 66;;
    digit:2)
        case "$2" in [0-9]) input -d 0 text "$2";; *) deny;; esac;;
    tap:3) point "$2" "$3"; input -d 0 tap "$2" "$3";;
    swipe:6)
        point "$2" "$3"; point "$4" "$5"; number "$6"
        [ "$6" -ge 300 ] && [ "$6" -le 1500 ] || deny
        input -d 0 swipe "$2" "$3" "$4" "$5" "$6";;
    *) deny;;
esac
