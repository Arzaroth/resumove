#!/usr/bin/env python
# -*- coding: utf-8 -*-
#

from __future__ import annotations

SSH = """#!/bin/sh
if [ -e "$SPOOL/SSH_DOWN" ]; then
  echo "ssh: connect to host $1 port 22: Connection refused" >&2; exit 255
fi
[ -n "$SSH_SLEEPS" ] && sleep 1
for last; do :; done
exec sh -c "$last"
"""
SEND = """#!/bin/sh
[ -n "$FAIL_SEND_CODE" ] && { echo "no code for you"; exit 4; }
[ -n "$SEND_STALLS" ] && { sleep 30; exit 0; }
for last; do :; done
cp "$last" "$SPOOL/7-fake-code"
echo "Wormhole code is: 7-fake-code"
[ -n "$SEND_WAITS" ] && sleep 30
exit ${SEND_EXIT:-0}
"""
RECEIVE = """#!/bin/sh
[ -e "$SPOOL/FAIL_RECEIVE" ] && { echo "receive broke"; exit 2; }
while [ $# -gt 1 ]; do [ "$1" = -o ] && dest=$2; shift; done
if [ -e "$SPOOL/CORRUPT" ]; then echo corrupt > "$dest"; else cp "$SPOOL/$1" "$dest"; fi
"""
PEER = (
    '#!/bin/sh\nmode=$1; shift\n[ "$mode" = send ] && exec "$0-send" "$@"\nexec "$0-receive" "$@"\n'
)
WT = """#!/bin/sh
root=$2; shift 3
create=""; base=""
while [ $# -gt 0 ]; do
  case $1 in --create) create=1;; --base) base=$2; shift;; --no-cd|--yes) ;; *) branch=$1;; esac
  shift
done
path="$(dirname "$root")/$(basename "$root").worktrees/$branch"
if [ -n "$create" ]; then git -C "$root" worktree add -q -b "$branch" "$path" "$base"
else git -C "$root" worktree add -q "$path" "$branch"; fi
"""
