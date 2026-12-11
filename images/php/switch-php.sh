#!/usr/bin/env bash
# switch-php — pick the PHP version per workspace (no root, no global state).
#
#   switch-php                  active version and where it comes from
#   switch-php list             installed versions
#   switch-php use 8.2          write .php-version at the repository root
#   switch-php use 8.2 --here   write .php-version in the current directory
#   export MULTICA_PHP_VERSION=8.2
#                               override for the current shell only
#
# `php` is a dispatcher that reads MULTICA_PHP_VERSION, then the nearest
# .php-version, then the image default, on every call. php8.2, php8.3, ...
# also work directly.
set -euo pipefail

die() { printf 'switch-php: %s\n' "$*" >&2; exit 1; }

installed() {
    local b
    for b in /usr/bin/php[0-9].[0-9]; do
        [ -x "$b" ] && printf '%s\n' "${b#/usr/bin/php}"
    done
}

source_of_version() {
    local d="$PWD"
    if [ -n "${MULTICA_PHP_VERSION:-}" ]; then echo "MULTICA_PHP_VERSION"; return; fi
    while :; do
        [ -f "$d/.php-version" ] && { echo "$d/.php-version"; return; }
        [ "$d" = / ] && break
        d="${d%/*}"; [ -n "$d" ] || d=/
    done
    echo "image default"
}

case "${1:-status}" in
    status)
        printf 'PHP %s (from %s)\n' \
            "$(php -r 'echo PHP_MAJOR_VERSION, ".", PHP_MINOR_VERSION;')" "$(source_of_version)"
        printf 'Installed: %s\n' "$(installed | tr '\n' ' ')"
        ;;
    list|ls)
        installed
        ;;
    use)
        ver="${2:-}"
        [[ "$ver" =~ ^[0-9]\.[0-9]$ ]] || die "usage: switch-php use <major.minor> [--here]"
        [ -x "/usr/bin/php$ver" ] || die "PHP $ver is not installed (installed: $(installed | tr '\n' ' '))"
        if [ "${3:-}" = --here ]; then
            target="$PWD/.php-version"
        else
            target="$(git rev-parse --show-toplevel 2>/dev/null || pwd)/.php-version"
        fi
        printf '%s\n' "$ver" > "$target"
        printf 'Wrote %s (%s)\n' "$target" "$ver"
        ;;
    -h|--help|help)
        sed -n '2,/^set -euo/p' "$0" | sed '$d; s/^# \{0,1\}//'
        ;;
    *)
        die "unknown command: $1 (see: switch-php --help)"
        ;;
esac
