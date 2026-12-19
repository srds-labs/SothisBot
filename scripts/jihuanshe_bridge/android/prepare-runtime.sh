#!/system/bin/sh
# Android removes unregistered app directories at boot. Recreate only our empty
# compatibility paths, after package startup, without touching installed apps.
export PATH=/system/bin:/system/xbin
unset LD_LIBRARY_PATH LD_PRELOAD
[ "$(getprop sys.boot_completed)" = 1 ] || exit 1
if cmd package path com.termux 2>/dev/null | grep -q '^package:'; then
    echo 'existing Termux installation requires a separate configuration' >&2
    exit 1
fi
umask 077
BASE=/data/data/com.termux
mkdir -p "$BASE/files/usr/var/empty" "$BASE/files/usr/bin" "$BASE/files/home" || exit 1
if [ -e "$BASE/files/usr/bin/bash" ] || [ -L "$BASE/files/usr/bin/bash" ]; then
    [ "$(readlink "$BASE/files/usr/bin/bash")" = /system/bin/sh ] || exit 1
else
    ln -s /system/bin/sh "$BASE/files/usr/bin/bash" || exit 1
fi
chmod 700 "$BASE" "$BASE/files" "$BASE/files/home"
chmod 755 "$BASE/files/usr" "$BASE/files/usr/var" "$BASE/files/usr/var/empty" "$BASE/files/usr/bin"
# Termux's package selects the pre-authentication user from this directory UID.
# Its parent stays root-only; no other application receives directory access.
chown 9999:9999 "$BASE/files/usr" || exit 1
