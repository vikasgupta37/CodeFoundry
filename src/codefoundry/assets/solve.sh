#!/bin/sh
set -eu
cd /repo
test "$(git rev-parse HEAD)" = "$(cat /snapshot/base_commit)"
status=$(git status --porcelain=v1 --untracked-files=all)
test -z "$status"
git apply --check /solution/solution.patch
git apply /solution/solution.patch
