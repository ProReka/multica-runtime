#!/bin/sh
# /usr/local/bin/php — run the PHP this directory asks for.
#
# Order: $MULTICA_PHP_VERSION, then the nearest .php-version walking up from
# $PWD, then the image default. Resolved per call, so concurrent tasks in other
# workspaces are unaffected and no shell hook is needed. composer and any
# `#!/usr/bin/env php` script go through here too.
prefix="${MULTICA_PHP_PREFIX:-/usr/bin/php}"
ver="${MULTICA_PHP_VERSION:-}"
if [ -z "$ver" ]; then
    d="$PWD"
    while :; do
        if [ -f "$d/.php-version" ]; then
            ver="$(tr -d ' \t\r\n' < "$d/.php-version" | cut -c1-16)"
            break
        fi
        [ "$d" = / ] || [ -z "$d" ] && break
        d="${d%/*}"
        [ -n "$d" ] || d=/
    done
fi
case "$ver" in
    [0-9].[0-9]) ;;
    [0-9].[0-9]*) ver="$(printf '%s' "$ver" | cut -d. -f1,2)" ;;
    *) ver="" ;;
esac
if [ -n "$ver" ] && [ -x "$prefix$ver" ]; then
    exec "$prefix$ver" "$@"
fi
[ -z "$ver" ] || echo "php: PHP $ver is not installed; using the default (see: switch-php list)" >&2
read -r ver < "${MULTICA_PHP_DEFAULT_FILE:-/etc/multica/php-default}"
exec "$prefix$ver" "$@"
