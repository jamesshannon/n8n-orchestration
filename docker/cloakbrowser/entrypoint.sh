#!/bin/bash
# Clean up stale locks from previous container runs. Chrome profile locks
# persist in the /data volume; X11 locks persist in /tmp on `docker restart`
# (which reuses the container's writable layer instead of recreating it).
rm -f /data/SingletonLock /data/SingletonCookie /data/SingletonSocket
rm -f /tmp/.X99-lock
rm -rf /tmp/.X11-unix

# Start Xvfb (virtual display) — base image normally does this,
# but we override the entrypoint so we handle it here.
Xvfb :99 -screen 0 1920x1080x24 -nolisten tcp &
export DISPLAY=:99

# Wait for Xvfb to be ready before starting x11vnc.
for i in $(seq 1 10); do
    [ -e /tmp/.X11-unix/X99 ] && break
    sleep 0.5
done

# Start x11vnc (password required for macOS VNC client compatibility)
x11vnc -display :99 -forever -shared -passwd password -rfbport 5900 &

# Start openbox window manager (enables resize/move/maximize via VNC)
openbox &


# Start cloakserve (CDP on port 9222) as the main process.
#
# Stealth flags (appended after cloakserve's defaults, so they override):
#   --fingerprint       Fixed seed for consistent identity across restarts.
#                       Without this, cloakserve generates a random seed per
#                       launch — every container restart looks like a new device.
#   --fingerprint-timezone/locale  Must match the IP's actual location.
#                       Set at the C++ binary level (not CDP emulation, which
#                       is detectable by reCAPTCHA and other anti-bot systems).
#   --user-data-dir     Full Chrome profile persistence (cookies, IndexedDB,
#                       cache, service workers). Mounted as a Docker volume.
cloakserve \
    --fingerprint="${CLOAKBROWSER_FINGERPRINT_SEED:-48291}" \
    --fingerprint-timezone="${CLOAKBROWSER_TIMEZONE:-America/Los_Angeles}" \
    --fingerprint-locale="${CLOAKBROWSER_LOCALE:-en-US}" \
    --start-maximized \
    --user-data-dir=/data \
    "$@" &
CLOAKSERVE_PID=$!

# Wait for CDP to be ready, then open a blank page so the browser
# window is visible via VNC immediately (useful for login/testing).
for i in $(seq 1 20); do
    if curl -s http://localhost:9222/json/version > /dev/null 2>&1; then
        curl -s "http://localhost:9222/json/new?about:blank" > /dev/null 2>&1
        break
    fi
    sleep 0.5
done

# Forward SIGTERM/SIGINT to cloakserve for clean Chrome shutdown.
# Without this, backgrounded cloakserve doesn't receive the signal
# and Chrome exits uncleanly (stale locks, "didn't shut down properly").
trap "kill $CLOAKSERVE_PID; wait $CLOAKSERVE_PID" SIGTERM SIGINT

# Wait for cloakserve (main process)
wait $CLOAKSERVE_PID
