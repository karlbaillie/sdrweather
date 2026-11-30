#!/usr/bin/env bash
# Install the collector on a Raspberry Pi (or any Debian/Ubuntu box) with an
# SDRplay RSP attached. Idempotent: safe to re-run.
#
#   sudo bash scripts/install-pi.sh
#
# What it does:
#   1. Debian packages: SoapySDR, rtl_433, build tools, python venv
#   2. SDRplay API 3.15 (vendor download, extracted, placed + systemd service)
#   3. Blacklists the in-kernel Mirics DVB driver that steals the device
#   4. Builds the SoapySDRPlay3 module from source
#   5. Creates /opt/sdrweather venv, installs this repo, enables the service
set -euo pipefail

REPO=$(cd "$(dirname "$0")/.." && pwd)
VENV=/opt/sdrweather
STATE=/var/lib/sdrweather
API_VER=3.15.2
API_URL="https://www.sdrplay.com/software/SDRplay_RSP_API-Linux-${API_VER}.run"
MODULE=/usr/lib/$(dpkg-architecture -qDEB_HOST_MULTIARCH)/SoapySDR/modules0.8/libsdrPlaySupport.so

[ "$(id -u)" = 0 ] || { echo "run me with sudo"; exit 1; }

say() { printf '\n\033[1m== %s\033[0m\n' "$*"; }

say "1/6 Debian packages"
apt-get update -q
apt-get install -y -q soapysdr-tools libsoapysdr-dev rtl-433 \
    build-essential cmake git libusb-1.0-0 python3-venv python3-numpy

say "2/6 SDRplay API ${API_VER}"
if [ ! -x /opt/sdrplay_api/sdrplay_apiService ]; then
    tmp=$(mktemp -d)
    trap 'rm -rf "$tmp"' EXIT
    curl -fsSL -o "$tmp/api.run" "$API_URL"
    # the bundled installer is interactive (its 'more' eats piped answers), so
    # extract it and place the same files it would have placed
    env -u DISPLAY sh "$tmp/api.run" --noexec --nochown --target "$tmp/api"
    install -d -m755 /opt/sdrplay_api /usr/local/include /usr/local/lib
    install -m755 "$tmp/api/amd64/sdrplay_apiService" /opt/sdrplay_api/ 2>/dev/null \
      || install -m755 "$tmp/api/arm64/sdrplay_apiService" /opt/sdrplay_api/
    LIB=$(ls "$tmp/api"/*/libsdrplay_api.so.* | head -1)
    install -m644 "$LIB" /usr/local/lib/
    ln -sf "/usr/local/lib/$(basename "$LIB")" /usr/local/lib/libsdrplay_api.so.3
    ln -sf /usr/local/lib/libsdrplay_api.so.3 /usr/local/lib/libsdrplay_api.so
    install -m644 "$tmp/api/inc/"sdrplay_api*.h /usr/local/include/
    install -m644 "$tmp/api/sdrplay_license.txt" /usr/local/share/

    # vendor-wide rule so clones with other product IDs also get access
    cat > /etc/udev/rules.d/66-sdrplay.rules <<'EOF'
SUBSYSTEM=="usb",ENV{DEVTYPE}=="usb_device",ATTRS{idVendor}=="1df7",MODE:="0666"
EOF

    cat > /etc/systemd/system/sdrplay.service <<'EOF'
[Unit]
Description=SDRplay API Service
After=network.target

[Service]
Type=simple
Restart=on-failure
RestartSec=1
User=root
ExecStart=/opt/sdrplay_api/sdrplay_apiService

[Install]
WantedBy=multi-user.target
EOF
    ldconfig
else
    echo "already installed"
fi

say "3/6 keep the kernel's Mirics driver off the radio"
# the RSP1 is a Mirics MSi2500 board; if the in-kernel DVB driver binds it the
# SDRplay daemon fails with libusb BUSY (-6) and no device is ever found
printf 'blacklist msi2500\nblacklist msi001\n' > /etc/modprobe.d/blacklist-msi2500.conf
modprobe -r msi2500 2>/dev/null || true
modprobe -r msi001 2>/dev/null || true

say "4/6 SoapySDRPlay3 module"
if [ ! -f "$MODULE" ]; then
    rm -rf /tmp/SoapySDRPlay3
    git clone --depth 1 https://github.com/pothosware/SoapySDRPlay3 /tmp/SoapySDRPlay3
    cmake -S /tmp/SoapySDRPlay3 -B /tmp/SoapySDRPlay3/build -DCMAKE_BUILD_TYPE=Release
    cmake --build /tmp/SoapySDRPlay3/build -j"$(nproc)"
    cmake --install /tmp/SoapySDRPlay3/build
    # SoapySDR searches both dirs; a second copy is a "duplicate entry" error
    mv /usr/local/lib/SoapySDR/modules0.8/libsdrPlaySupport.so "$MODULE"
    rm -rf /usr/local/lib/SoapySDR
    ldconfig
else
    echo "already built"
fi

systemctl enable --now sdrplay
systemctl restart sdrplay
udevadm control --reload-rules
udevadm trigger

say "5/6 python venv + package"
# --system-site-packages so the venv can see apt's SoapySDR bindings
[ -d "$VENV" ] || python3 -m venv --system-site-packages "$VENV"
"$VENV/bin/pip" install -q --upgrade pip
"$VENV/bin/pip" install -q paho-mqtt
"$VENV/bin/pip" install -q "$REPO"

say "6/6 service"
id sdrweather >/dev/null 2>&1 || useradd --system --no-create-home \
    --shell /usr/sbin/nologin sdrweather
usermod -aG plugdev sdrweather
install -d -o sdrweather -g sdrweather "$STATE"
install -m644 "$REPO/packaging/sdrweather-collector.service" \
    /etc/systemd/system/sdrweather-collector.service
systemctl daemon-reload
systemctl enable --now sdrweather-collector
sleep 3

say "check"
SoapySDRUtil --probe="driver=sdrplay" 2>&1 | grep -E "hardware|Sample rates" || true
systemctl --no-pager --lines=5 status sdrweather-collector || true
echo
echo "Now try:  $VENV/bin/sdrweather-collector --once"
echo "Then set the MQTT broker in /etc/systemd/system/sdrweather-collector.service"
echo "and: systemctl daemon-reload && systemctl restart sdrweather-collector"
