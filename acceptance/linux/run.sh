#!/bin/sh
# The offline suite and the unpaid acceptance scripts on Linux, each in its own container.
#
#     acceptance/linux/run.sh [--platform linux/arm64|linux/amd64] [--suite-only]
#
# It tests the working tree as it is now. The containers get a read-only temporary folder with a
# bundle of HEAD and the v0.7.0 to v0.12.0 tags, the uncommitted changes and the untracked files
# that Git does not ignore. The repository folder is never mounted, so its ignored files and its captured
# sessions stay out.
# Needs Docker and a network. No Claude login is used and nothing is spent.
set -eu

platform= suite_only=
while [ $# -gt 0 ]; do
  case $1 in
    --platform) platform=$2; shift 2;;
    --suite-only) suite_only=1; shift;;
    *) echo "usage: $0 [--platform linux/arm64|linux/amd64] [--suite-only]" >&2; exit 2;;
  esac
done

here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../.." && pwd)
[ -n "$platform" ] || platform=linux/$(docker version --format '{{.Server.Arch}}')
arch=${platform#linux/}
image=wscontext-linux:$arch
work=$(mktemp -d "${TMPDIR:-/tmp}/wscontext-linux.XXXXXX")
suite=wscontext-linux-suite-$arch-$$
scripts=wscontext-linux-acceptance-$arch-$$
cleanup() { docker rm -f "$suite" "$scripts" >/dev/null 2>&1 || :; rm -rf "$work/src" "$work/build"; }
trap cleanup EXIT
trap 'exit 130' INT TERM
mkdir "$work/src" "$work/build" "$work/logs"

cd "$root"
# stage6.py runs the code of the v0.7.0 tag, stage7.py that of v0.8.0, stage8.py that of v0.9.0, stage9.py
# that of v0.10.0, stage13.py that of v0.11.0 and stage14.py that of v0.12.0
git bundle create --quiet "$work/src/repo.bundle" HEAD $(git symbolic-ref -q HEAD || :) v0.7.0 v0.8.0 v0.9.0 v0.10.0 v0.11.0 v0.12.0
# files are copied as they are on disk, so their line endings are the working tree's
git diff --name-only -z --no-renames --diff-filter=d HEAD > "$work/changed"
git diff --name-only -z --no-renames --diff-filter=D HEAD > "$work/src/deleted"
# secret-shaped names stay out even when .gitignore does not list them
git ls-files --others --exclude-standard -z -- . ':(exclude,glob)**/.env*' ':(exclude,glob)**/*.pem' \
  ':(exclude,glob)**/*.key' ':(exclude,glob)**/*credentials*' ':(exclude,glob)**/*.tfstate*' \
  ':(exclude,glob)**/*.tfvars' > "$work/untracked"
cat "$work/changed" "$work/untracked" > "$work/overlay"
if [ -s "$work/overlay" ]; then
  COPYFILE_DISABLE=1 tar --no-xattrs --null -T "$work/overlay" -cf "$work/src/overlay.tar"
fi
cp "$here/inside.sh" "$work/src/inside.sh"
chmod -R a+rX "$work"

echo "commit: $(git log -1 --format='%h %s')"
count() { tr -cd '\0' < "$1" | wc -c | tr -d ' '; }
if [ -s "$work/overlay" ] || [ -s "$work/src/deleted" ]; then
  echo "laid on top of it: $(count "$work/changed") changed tracked files, $(count "$work/src/deleted") deleted," \
    "$(count "$work/untracked") untracked"
  tr '\0' '\n' < "$work/untracked" | sed 's/^/  untracked: /'
else
  echo "laid on top of it: nothing"
fi

cp "$here/Dockerfile" "$root/pyproject.toml" "$root/uv.lock" "$work/build/"
echo "building $image"
docker build --platform "$platform" -t "$image" "$work/build" > "$work/logs/build.log" 2>&1 ||
  { tail -40 "$work/logs/build.log"; echo "FAIL: image build (log: $work/logs/build.log)"; exit 1; }

start() { # name, mode
  docker run --rm --init --platform "$platform" --name "$1" -v "$work/src:/mnt/src:ro" \
    "$image" sh /mnt/src/inside.sh "$2" > "$work/logs/$2.log" 2>&1
}
began=$(date +%s)
start "$suite" suite & suite_pid=$!
scripts_pid=
if [ -z "$suite_only" ]; then start "$scripts" acceptance & scripts_pid=$!; fi

failed=0
wait "$suite_pid" || failed=1
echo "===== suite ($platform) ====="; cat "$work/logs/suite.log"
if [ -n "$scripts_pid" ]; then
  wait "$scripts_pid" || failed=1
  echo "===== acceptance ($platform) ====="; cat "$work/logs/acceptance.log"
fi
echo "===== $platform: $([ $failed = 0 ] && echo GREEN || echo RED) in $(($(date +%s) - began))s, logs in $work/logs ====="
exit $failed
