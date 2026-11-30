#!/usr/bin/env bash
# Set up a DOR worker on an existing Ubuntu host (completion plan step 8a).
#
# Does on a running server what deploy/worker/cloud-init.yaml does on a new
# one. Run as root. Safe to run again: every step checks before it changes.
#
#   sudo bash deploy/worker/setup_existing_host.sh
#
# The coding agents and the checks run as the user `dor`, which gets no sudo
# and is not in the docker group: on a shared host those would give an agent
# root and every other service's data. Nothing here touches running
# containers, the firewall or other users. No keys are written: you fill in
# /etc/dor/worker.env yourself.
set -euo pipefail

REPO_URL="${DOR_REPO_URL:-https://github.com/smoeberg/kodegenerator.git}"
ROOT=/srv/dor
AGENT_USER=dor

say() { printf '\n== %s\n' "$*"; }
fail() { printf 'STOP: %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || fail "run as root (sudo)"

say "Packages"
missing=()
for pkg in git bubblewrap python3-venv nodejs npm; do
  dpkg -s "$pkg" >/dev/null 2>&1 || missing+=("$pkg")
done
if [ ${#missing[@]} -gt 0 ]; then
  apt-get update -q
  DEBIAN_FRONTEND=noninteractive apt-get install -y -q "${missing[@]}"
else
  echo "all present"
fi

say "Agent user '$AGENT_USER'"
install -d -o root -g root -m 0755 "$ROOT"
if ! id "$AGENT_USER" >/dev/null 2>&1; then
  useradd --system --create-home --home-dir "$ROOT/home" --shell /bin/bash "$AGENT_USER"
  echo "created"
fi
for group in sudo admin wheel docker lxd; do
  if id -nG "$AGENT_USER" | tr ' ' '\n' | grep -qx "$group"; then
    fail "$AGENT_USER is in group '$group'; an agent running as it could take over the host. Remove it: gpasswd -d $AGENT_USER $group"
  fi
done
if [ -e "/etc/sudoers.d/$AGENT_USER" ] || grep -rqs "^[^#]*\b$AGENT_USER\b" /etc/sudoers /etc/sudoers.d; then
  fail "$AGENT_USER has a sudoers entry; remove it before running agents as $AGENT_USER"
fi
echo "no sudo, not in docker"

say "Coding agents (Claude Code, Codex)"
for tool in claude codex; do
  command -v "$tool" >/dev/null 2>&1 || npm install -g --no-fund --no-audit \
    "$([ "$tool" = claude ] && echo @anthropic-ai/claude-code || echo @openai/codex)"
  printf '%s: %s\n' "$tool" "$("$tool" --version 2>/dev/null | head -1)"
done

say "Directories"
install -d -o "$AGENT_USER" -g "$AGENT_USER" -m 0750 \
  "$ROOT" "$ROOT/var" "$ROOT/var/agent-logs" "$ROOT/var/milestones" \
  "$ROOT/var/backup" "$ROOT/var/run-logs" "$ROOT/projects"
install -d -o root -g "$AGENT_USER" -m 0750 /etc/dor

say "Repository in $ROOT/kodegenerator"
as_agent() { runuser -u "$AGENT_USER" -- "$@"; }
if [ -d "$ROOT/kodegenerator/.git" ]; then
  as_agent git -C "$ROOT/kodegenerator" fetch -q origin
  as_agent git -C "$ROOT/kodegenerator" checkout -q main
  as_agent git -C "$ROOT/kodegenerator" merge -q --ff-only origin/main
else
  as_agent git clone -q "$REPO_URL" "$ROOT/kodegenerator"
fi
as_agent git -C "$ROOT/kodegenerator" log --oneline -1

say "Python environment in $ROOT/venv"
[ -x "$ROOT/venv/bin/python" ] || as_agent python3 -m venv "$ROOT/venv"
as_agent "$ROOT/venv/bin/pip" install -q --upgrade pip
as_agent "$ROOT/venv/bin/pip" install -q -r "$ROOT/kodegenerator/requirements.txt"
as_agent "$ROOT/venv/bin/python" --version

say "Settings file /etc/dor/worker.env"
install -o root -g "$AGENT_USER" -m 0640 \
  "$ROOT/kodegenerator/deploy/worker/worker.env.example" /etc/dor/worker.env.example
if [ ! -e /etc/dor/worker.env ]; then
  install -o "$AGENT_USER" -g "$AGENT_USER" -m 0600 /etc/dor/worker.env.example /etc/dor/worker.env
  echo "created from the example; fill in the keys yourself"
else
  chown "$AGENT_USER:$AGENT_USER" /etc/dor/worker.env
  chmod 0600 /etc/dor/worker.env
  echo "exists; left as it is"
fi

say "Bubblewrap as $AGENT_USER"
if as_agent bwrap --ro-bind / / --dev /dev --proc /proc --unshare-all true 2>/tmp/dor-bwrap.err; then
  echo "works"
else
  cat /tmp/dor-bwrap.err
  echo "Bubblewrap cannot create a sandbox for $AGENT_USER."
  echo "kernel.apparmor_restrict_unprivileged_userns = $(sysctl -n kernel.apparmor_restrict_unprivileged_userns 2>/dev/null || echo n/a)"
  echo "kernel.unprivileged_userns_clone = $(sysctl -n kernel.unprivileged_userns_clone 2>/dev/null || echo n/a)"
  echo "Checks will refuse to run (DOR_CHECK_SANDBOX=required). Send this output on."
fi
rm -f /tmp/dor-bwrap.err

say "Resources"
echo "CPUs: $(nproc)  available memory: $(free -h | awk '/^Mem:/ {print $7}')"
echo "Each check may use 2 GiB. On a shared host set DOR_MAX_PARALLEL_PACKAGES=1 in /etc/dor/worker.env."

say "Next"
cat <<NEXT
  sudo -iu $AGENT_USER
  set -a; . /etc/dor/worker.env; set +a
  cd $ROOT/kodegenerator && . $ROOT/venv/bin/activate
  DOR_CHECK_SANDBOX=required python -m pytest -q tests/execution/test_check_sandbox.py
  python -m execution.first_run check
NEXT
