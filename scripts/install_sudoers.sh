#!/usr/bin/env bash
# Allow ONE read-only command to run as root without a password, for ONE user:
#     dmidecode -t memory
# The assistant itself never runs as root. Review the generated rule before installing.
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
  echo "Run with sudo:  sudo $0 [username]" >&2
  exit 1
fi

TARGET_USER="${1:-${SUDO_USER:-}}"
if [[ -z "$TARGET_USER" || ! "$TARGET_USER" =~ ^[a-z_][a-z0-9_-]*$ ]]; then
  echo "Usage: sudo $0 <username>   (a valid Linux username is required)" >&2
  exit 1
fi
id "$TARGET_USER" >/dev/null 2>&1 || { echo "No such user: $TARGET_USER" >&2; exit 1; }

# Same search order as hwassist/executor.py (SYSTEM_DIRS) so the paths match exactly.
DMI="$(PATH=/usr/sbin:/usr/bin:/sbin:/bin type -P dmidecode || true)"
if [[ -z "$DMI" ]]; then
  echo "dmidecode is not installed. Install it first, e.g.:  sudo apt install dmidecode" >&2
  exit 1
fi

DEST=/etc/sudoers.d/hwassist
TMP="$(mktemp)"
trap 'rm -f "$TMP"' EXIT
cat >"$TMP" <<RULE
# Installed by hwassist/scripts/install_sudoers.sh
# Permits exactly this command with exactly these arguments, nothing else.
$TARGET_USER ALL=(root) NOPASSWD: $DMI -t memory
RULE
chmod 0440 "$TMP"

visudo -cf "$TMP" >/dev/null   # refuse to install a rule that does not parse
install -m 0440 -o root -g root "$TMP" "$DEST"
echo "Installed $DEST:"
cat "$DEST"
echo "Remove it any time with:  sudo rm $DEST"
