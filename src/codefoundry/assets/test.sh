#!/bin/sh
set -eu
cd /repo
exec python /tests/verify.py
