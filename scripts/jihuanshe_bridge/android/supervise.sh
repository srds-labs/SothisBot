#!/data/adb/magisk/busybox ash
# Magisk late_start supervisor. Each child keeps its own PID and bounded log.
ROOT=/data/adb/sothis-jhs
export PATH=/system/bin:/system/xbin
export LD_LIBRARY_PATH="$ROOT/runtime/lib"
unset LD_PRELOAD
umask 077
exec 9>"$ROOT/supervisor.lock"
/data/adb/magisk/busybox flock -n 9 || exit 0
echo $$ > "$ROOT/supervisor.pid"
sshd_pid= tunnel_pid= frida_pid=
cleanup() {
    for pid in "$sshd_pid" "$tunnel_pid" "$frida_pid"; do
        [ -n "$pid" ] || continue
        parent=$(awk '/^PPid:/ {print $2}' "/proc/$pid/status" 2>/dev/null)
        [ "$parent" != "$$" ] || kill "$pid" 2>/dev/null
    done
}
trap 'cleanup; exit 0' INT TERM EXIT
while [ ! -f "$ROOT/disabled" ]; do
    if [ ! -d /data/data/com.termux/files/usr/var/empty ]; then
        if ! /system/bin/sh "$ROOT/prepare-runtime.sh" 9>&-; then
            sleep 5
            continue
        fi
    fi
    if [ -z "$sshd_pid" ] || ! kill -0 "$sshd_pid" 2>/dev/null; then
        "$ROOT/runtime/bin/sshd" -D -e -f "$ROOT/sshd_config" 9>&- >"$ROOT/sshd.log" 2>&1 &
        sshd_pid=$!
    fi
    if [ -z "$frida_pid" ] || ! kill -0 "$frida_pid" 2>/dev/null; then
        digest=$(sha256sum /data/local/tmp/sothis-jhs-frida 2>/dev/null)
        case "$digest" in
            fa64b9207bcabe84d67b00d570d5bd7c01b8f27860263c294b7635ca5c1b8b09\ *)
                # Frida uses the system libraries, independently of the SSH bundle.
                env -u LD_LIBRARY_PATH /data/local/tmp/sothis-jhs-frida -l 127.0.0.1:27042 -P 9>&- >"$ROOT/frida.log" 2>&1 &
                frida_pid=$!;;
        esac
    fi
    if [ -z "$tunnel_pid" ] || ! kill -0 "$tunnel_pid" 2>/dev/null; then
        "$ROOT/runtime/bin/ssh" -NT -F "$ROOT/ssh_config" jhs-server 9>&- >"$ROOT/tunnel.log" 2>&1 &
        tunnel_pid=$!
        echo "$tunnel_pid" > "$ROOT/tunnel.pid"
    fi
    sleep 5
done
