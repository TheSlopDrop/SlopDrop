"""One-time setup: a small root-owned helper that this user may run without a password. It can only add/remove
slopDrop's own second WiFi interface and open/close its own ports, and it checks every argument."""
import os
import subprocess

HELPER = "/usr/local/libexec/slopdrop-helper"
SUDOERS = "/etc/sudoers.d/slopdrop"
MARK = "# slopdrop-helper 1:"      # raise the number only when the helper itself must change

SCRIPT = r'''#!/bin/bash -p
# slopdrop-helper 1: BASE VIF MAC PORTS FIREWALL
PATH=/usr/sbin:/usr/bin:/sbin:/bin
die() { echo "FAIL $1"; exit 1; }
BASE=$1 VIF=$2 MAC=$3 PORTS=$4 FW=$5
[[ $BASE =~ ^[A-Za-z0-9_.]{1,15}$ ]] || die "bad adapter name"
[[ $VIF == - || $VIF =~ ^wfs[0-9a-f]{4}$ ]] || die "bad interface name"
[[ $MAC == - || $MAC =~ ^([0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}$ ]] || die "bad address"
[[ $PORTS == - || $PORTS =~ ^47[0-9]{3}(,47[0-9]{3})*$ ]] || die "bad port"
[[ $FW =~ ^(ufw|firewalld|iptables|none)$ ]] || die "bad firewall"
IF=$BASE; [[ $VIF != - ]] && IF=$VIF
[[ $PORTS == - ]] && PORTS=
ZONE=
fw() {   # $1 = open | close
  for p in ${PORTS//,/ }; do
    case "$FW $1" in
      "ufw open") ufw allow in on "$IF" to any port "$p" proto tcp ;;
      "ufw close") ufw delete allow in on "$IF" to any port "$p" proto tcp ;;
      "iptables open") iptables -I INPUT -i "$IF" -p tcp --dport "$p" -j ACCEPT ;;
      "iptables close") iptables -D INPUT -i "$IF" -p tcp --dport "$p" -j ACCEPT ;;
      "firewalld open") [[ $ZONE ]] && firewall-cmd --zone="$ZONE" --add-port="$p/tcp" ;;
      "firewalld close") [[ $ZONE ]] && firewall-cmd --zone="$ZONE" --remove-port="$p/tcp" ;;
    esac >/dev/null 2>&1
  done
}
cleanup() {
  fw close
  [[ $VIF != - ]] && { nmcli device disconnect "$VIF"; iw dev "$VIF" del; } >/dev/null 2>&1
}
trap cleanup EXIT
trap 'exit 0' HUP INT TERM
if [[ $VIF != - ]]; then
  iw dev "$BASE" interface add "$VIF" type managed >/dev/null 2>&1 || die "the WiFi driver refused to create a second interface"
  ip link set dev "$VIF" address "$MAC" >/dev/null 2>&1 || die "could not give the second interface its own hardware address"
fi
[[ $FW != firewalld ]] && fw open
echo READY
while read -r cmd; do
  if [[ $cmd == fw && $FW == firewalld ]]; then
    ZONE=$(firewall-cmd --get-zone-of-interface="$IF" 2>/dev/null || firewall-cmd --get-default-zone)
    fw open
  fi
done
'''


def installed():
    """Is the current helper in place and allowed without a password?"""
    try:
        with open(HELPER) as f:
            # compare the helper's protocol number, not its text: app updates then never ask for the password again
            if MARK not in f.read(200):
                return False
        return subprocess.run(["sudo", "-n", "-l", HELPER], capture_output=True).returncode == 0
    except OSError:
        return False


def command(base, vif, mac, ports, firewall):
    return ["sudo", "-n", HELPER, base, vif or "-", mac or "-", ",".join(map(str, ports)) or "-", firewall or "none"]


def install_script(uid=None):
    """Run once as root. The sudoers line is checked by visudo before it is put in place."""
    uid = os.getuid() if uid is None else uid
    return (f"set -e\nmkdir -p /usr/local/libexec\ncat > {HELPER} <<'SLOPEOF'\n{SCRIPT}SLOPEOF\n"
            f"chown root:root {HELPER}\nchmod 755 {HELPER}\nt=$(mktemp)\n"
            f"echo '#{uid} ALL=(root) NOPASSWD: {HELPER}' > \"$t\"\nvisudo -cf \"$t\" >/dev/null\n"
            f"install -m 440 \"$t\" {SUDOERS}\nrm -f \"$t\"\n")
