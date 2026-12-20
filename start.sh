#!/usr/bin/env bash
set -euo pipefail

XB_TESTBOX="${XB_SANDBOX:-${XB_SANDBOX_OLD:-}}"

if [ -z "$XB_TESTBOX" ]; then
  if [ "${GITHUB_EVENT_NAME:-}" = workflow_dispatch ]; then
    echo "::error::No sandbox_id given. Start the sandbox with: box sandbox warmup"
    exit 1
  fi
  echo "::notice::No sandbox_id given: this run only checks that the sandbox workflow is set up."
  exit 0
fi

if [[ "${RUNNER_NAME:-}" != xenoci-* ]]; then
  echo "::warning::This job is not on a XenoBox runner (runs-on: xenoci-macos). The sandbox is not started."
  exit 0
fi

for need in ACTIONS_ID_TOKEN_REQUEST_URL ACTIONS_ID_TOKEN_REQUEST_TOKEN; do
  [ -n "${!need:-}" ] || { echo "::error::The job needs 'permissions: id-token: write' so the sandbox can sign in to XenoBox."; exit 1; }
done

box_home=/tmp/.testbox
api="${XB_API:-https://api.xenobox.dev}"
mkdir -p "$box_home"
chmod 700 "$box_home"
umask 077
printf '%s' "$XB_TESTBOX" > "$box_home/testbox_id"
printf '%s' "${api%/}" > "$box_home/api_url"
printf '%s' "$GITHUB_WORKSPACE" > "$box_home/working_directory"
printf '%s' "$GITHUB_RUN_ID" > "$box_home/adopted_run_id"
printf '%s' "$ACTIONS_ID_TOKEN_REQUEST_URL" > "$box_home/oidc_url"
printf '%s' "$ACTIONS_ID_TOKEN_REQUEST_TOKEN" > "$box_home/oidc_request_token"
cp "$XB_HERE/agent.py" "$box_home/agent.py"

python3 "$box_home/agent.py" hello

key="$(cat "$box_home/ssh_public_key")"
if [ -n "$key" ]; then
  mkdir -p "$HOME/.ssh"
  chmod 700 "$HOME/.ssh"
  touch "$HOME/.ssh/authorized_keys"
  chmod 600 "$HOME/.ssh/authorized_keys"
  grep -qxF "$key" "$HOME/.ssh/authorized_keys" || printf '%s\n' "$key" >> "$HOME/.ssh/authorized_keys"
fi

if ! (exec 3<>/dev/tcp/127.0.0.1/22) 2>/dev/null; then
  if [ "$(uname -s)" = Darwin ]; then
    sudo -n systemsetup -setremotelogin on >/dev/null 2>&1 || sudo -n launchctl load -w /System/Library/LaunchDaemons/ssh.plist >/dev/null 2>&1 || true
  else
    sudo -n systemctl start ssh >/dev/null 2>&1 || true
  fi
fi

command -v rsync >/dev/null || echo "::warning::rsync is not installed on this runner; box file sync may fail."

nohup python3 "$box_home/agent.py" serve </dev/null >"$box_home/serve.log" 2>&1 &
echo $! > "$box_home/serve_pid"
disown || true
echo "XenoBox sandbox $XB_TESTBOX is hydrating. Add your setup steps next, then end the job with xenobox-dev/run-sandbox@v1."
