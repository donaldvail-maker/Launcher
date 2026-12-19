#!/bin/sh
# Installs the launcher on a Raspberry Pi (run with sudo). It does not touch any app.
# Also installs the nightly auto-update from GitHub releases (bandwagon-launcher-update; settings in /etc/bandwagon/launcher-update.conf).
# After this, apps go in /opt/apps/<name>/app.json (see docs/BANDWAGON-GUIDE.md).
# Safe to run again. On a Pi installed before the rename (sdrterm names) it moves everything to the bandwagon names and
# leaves symlinks at the old paths, so MeshHop's updater and old app manifests keep working.
set -e
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
HERE=$(cd "$(dirname "$0")" && pwd)

# ---- migrate from the old sdrterm names (no-op on a fresh Pi or one that is already migrated)
if id sdrterm >/dev/null 2>&1 && ! id bandwagon >/dev/null 2>&1; then
    MIG=1
    [ -f /etc/systemd/system/sdrterm-vnc.service ] && VNC_WAS=1
    echo "migrating the launcher from the sdrterm names to bandwagon..."
    systemctl stop sdrterm-launcher.service sdrterm-vnc.service 2>/dev/null || true
    systemctl disable sdrterm-launcher.service sdrterm-vnc.service 2>/dev/null || true
    rm -f /etc/systemd/system/sdrterm-launcher.service /etc/systemd/system/sdrterm-vnc.service
    pkill -u sdrterm 2>/dev/null && sleep 1 || true
    usermod -l bandwagon sdrterm
    getent group sdrterm >/dev/null && ! getent group bandwagon >/dev/null && groupmod -n bandwagon sdrterm
    [ -d /var/lib/sdrterm ] && [ ! -e /var/lib/bandwagon ] && mv /var/lib/sdrterm /var/lib/bandwagon
    usermod -d /var/lib/bandwagon bandwagon
    [ -d /etc/sdrterm ] && [ ! -e /etc/bandwagon ] && mv /etc/sdrterm /etc/bandwagon
    [ -d /opt/sdrterm-launcher ] && [ ! -e /opt/bandwagon-launcher ] && mv /opt/sdrterm-launcher /opt/bandwagon-launcher
    [ -d /opt/sdrterm-vnc ] && [ ! -e /opt/bandwagon-vnc ] && mv /opt/sdrterm-vnc /opt/bandwagon-vnc
    rm -f /etc/sudoers.d/sdrterm /etc/modules-load.d/sdrterm-vnc.conf
    # app ids and their data folders: meshterm -> meshhop, adsb -> wingspy
    for pair in meshterm:meshhop adsb:wingspy; do
        o=${pair%%:*}; n=${pair##*:}
        [ -d /var/lib/bandwagon/apps/$o ] && [ ! -e /var/lib/bandwagon/apps/$n ] && mv /var/lib/bandwagon/apps/$o /var/lib/bandwagon/apps/$n
        [ -e /var/lib/bandwagon/apps/$n ] && [ ! -e /var/lib/bandwagon/apps/$o ] && ln -s $n /var/lib/bandwagon/apps/$o
        [ -f /var/lib/bandwagon/logs/$o.log ] && [ ! -e /var/lib/bandwagon/logs/$n.log ] && mv /var/lib/bandwagon/logs/$o.log /var/lib/bandwagon/logs/$n.log
    done
    [ -f /var/lib/bandwagon/launcher.json ] && sed -i 's/"meshterm"/"meshhop"/; s/"adsb"/"wingspy"/' /var/lib/bandwagon/launcher.json
    # old paths keep working through symlinks (MeshHop's updater still asks for restarts there)
    ln -sfn /var/lib/bandwagon /var/lib/sdrterm
    ln -sfn /etc/bandwagon /etc/sdrterm
    ln -sfn /opt/bandwagon-launcher /opt/sdrterm-launcher
    [ -d /opt/bandwagon-vnc ] && ln -sfn /opt/bandwagon-vnc /opt/sdrterm-vnc
fi

apt-get install -y python3-pygame libegl1 libegl-mesa0 libgles2 libgl1-mesa-dri >/dev/null   # EGL/GLES: SDL kmsdrm needs them
id bandwagon >/dev/null 2>&1 || useradd --system --create-home --home-dir /var/lib/bandwagon --shell /usr/sbin/nologin bandwagon
for g in tty video input render audio plugdev dialout; do getent group $g >/dev/null && usermod -aG $g bandwagon; done
mkdir -p /opt/bandwagon-launcher /opt/apps /var/lib/bandwagon/logs
install -m 755 "$HERE/launcher.py" /opt/bandwagon-launcher/launcher.py
install -d /opt/bandwagon-launcher/icons
install -m 644 "$HERE"/icons/*.png /opt/bandwagon-launcher/icons/
# the menu's Reboot / Power off buttons: allow exactly these two commands, nothing else
printf 'bandwagon ALL=(root) NOPASSWD: /usr/bin/systemctl reboot, /usr/bin/systemctl poweroff\n' > /etc/sudoers.d/bandwagon
chmod 440 /etc/sudoers.d/bandwagon
visudo -cf /etc/sudoers.d/bandwagon >/dev/null || { rm -f /etc/sudoers.d/bandwagon; echo "sudoers check failed"; exit 1; }
install -m 644 "$HERE/bandwagon-launcher.service" /etc/systemd/system/bandwagon-launcher.service
chown -R bandwagon:bandwagon /var/lib/bandwagon
chmod 755 /var/lib/bandwagon      # apps run as other users and must be able to reach their data folder
# auto-update: once a night, the newest GitHub release (bandwagon-launcher-update --check to see, --rollback to go back)
install -d -m 755 /etc/bandwagon
install -m 755 "$HERE/bandwagon-launcher-update" /usr/local/sbin/bandwagon-launcher-update
[ -f /etc/bandwagon/launcher-update.conf ] || cat > /etc/bandwagon/launcher-update.conf <<UPDEOF
# Launcher auto-update (sudo bandwagon-launcher-update --check). enabled = no turns it off.
repo = donaldvail-maker/Launcher
enabled = yes
UPDEOF
cat > /etc/systemd/system/bandwagon-launcher-update.service <<UPDEOF
[Unit]
Description=Install the newest Launcher release from GitHub
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/bandwagon-launcher-update
Nice=10
UPDEOF
cat > /etc/systemd/system/bandwagon-launcher-update.timer <<UPDEOF
[Unit]
Description=Check for a Launcher update once a night

[Timer]
OnCalendar=*-*-* 03:15
RandomizedDelaySec=30min
Persistent=true

[Install]
WantedBy=timers.target
UPDEOF
systemctl daemon-reload
systemctl enable --now bandwagon-launcher-update.timer
systemctl enable bandwagon-launcher.service      # the unit's Alias= keeps `systemctl is-active sdrterm-launcher` (old MeshHop updater) working
[ "$MIG" = 1 ] && systemctl start bandwagon-launcher.service || true     # it was running before the move
[ "$VNC_WAS" = 1 ] && echo "Screen sharing was installed: run its installer from the private DevTools repo (screenshare/install.sh) once more to start it under the new name."
echo "Installed. Add apps to /opt/apps, then: sudo systemctl start bandwagon-launcher (or reboot)."
echo "Another service that owns the screen (e.g. 'meshhop') must be disabled: sudo systemctl disable --now meshhop"
