#!/bin/sh
# Runs inside a container that run.sh started: inside.sh suite|acceptance
set -eu
mode=$1
git -c init.defaultBranch=master clone -q /mnt/src/repo.bundle "$HOME/wscontext"
cd "$HOME/wscontext"
if [ -s /mnt/src/deleted ]; then xargs -0 rm -f < /mnt/src/deleted; fi
if [ -f /mnt/src/overlay.tar ]; then tar -xf /mnt/src/overlay.tar; fi
echo "$(uname -m), $(git --version), $(uv --version), Claude Code $(claude --version)"
uv sync --frozen --quiet

if [ "$mode" = suite ]; then
  began=$(date +%s); rc=0
  .venv/bin/pytest -rs -q || rc=$?
  echo "suite: exit $rc in $(($(date +%s) - began))s"
  exit $rc
fi

claude plugin marketplace add "$HOME/wscontext"
claude plugin install wscontext@wscontext
data=$HOME/.claude/plugins/data/wscontext-wscontext
# the first command builds the plugin's environment; a hook would only start the build
began=$(date +%s)
bin/ctx --plugin-root "$PWD" --plugin-data "$data" --help >/dev/null 2>&1 || :
[ -x "$data/venv/bin/ctx" ] || { echo "FAIL: the plugin environment was not built"; exit 1; }
echo "plugin environment built in $(($(date +%s) - began))s"

# the scripts are independent, each in its own temporary folder, and mostly wait: run them side by side
logs=$(mktemp -d)
all="stage1 stage2 stage3 stage4_sync stage5 stage6 stage7 stage8 stage14 graph_rust import_past"
run_script() {
  began=$(date +%s); rc=0
  name=$1
  # the list of private names is ignored by Git, so it never reaches the container
  if [ "$name" = stage5 ]; then
    set -- --skip "no_private_names=the list of private names stays on the operator's machine"
  else
    set --
  fi
  .venv/bin/python "acceptance/$name.py" --no-claude "$@" > "$logs/$name.log" 2>&1 || rc=$?
  echo "--- $name.py: exit $rc in $(($(date +%s) - began))s" >> "$logs/$name.log"
  return $rc
}
for script in $all; do
  run_script "$script" &
  eval "pid_$script=$!"
done
failed=
for script in $all; do
  eval "wait \$pid_$script" || failed="$failed $script"
  echo "--- $script.py --no-claude"
  cat "$logs/$script.log"
done
# its commit notices have a time budget that a loaded machine can miss: it runs after the others
run_script stage9 || failed="$failed stage9"
echo "--- stage9.py --no-claude"
cat "$logs/stage9.log"
# it runs on its own too: one of its scenarios needs a commit notice within its time budget
run_script stage13 || failed="$failed stage13"
echo "--- stage13.py --no-claude"
cat "$logs/stage13.log"
echo "acceptance scripts failed:${failed:- none}"
[ -z "$failed" ]
