#!/usr/bin/env bash
# php dispatcher: MULTICA_PHP_VERSION > nearest .php-version > image default.
# No PHP or Docker needed; fake php8.x binaries echo their version.
set -eu
cd "$(dirname "$0")/.."
root="$(mktemp -d)"
trap 'rm -rf "$root"' EXIT
for v in 8.2 8.4; do
    printf '#!/bin/sh\necho %s "$@"\n' "$v" > "$root/php$v"
    chmod +x "$root/php$v"
done
echo 8.4 > "$root/default"
export MULTICA_PHP_PREFIX="$root/php" MULTICA_PHP_DEFAULT_FILE="$root/default"
dispatch="$PWD/images/php/php-dispatch.sh"
mkdir -p "$root/repo/sub" "$root/plain"

[ "$(cd "$root/plain" && sh "$dispatch" -v)" = "8.4 -v" ]
printf '8.2\n' > "$root/repo/.php-version"
[ "$(cd "$root/repo/sub" && sh "$dispatch" -v)" = "8.2 -v" ]
printf '8.2.30\r\n' > "$root/repo/.php-version"
[ "$(cd "$root/repo/sub" && sh "$dispatch" a b)" = "8.2 a b" ]
[ "$(cd "$root/repo" && MULTICA_PHP_VERSION=8.4 sh "$dispatch")" = "8.4" ]
printf '7.4\n' > "$root/repo/.php-version"
[ "$(cd "$root/repo" && sh "$dispatch" 2>/dev/null)" = "8.4" ]
printf 'garbage; rm -rf /\n' > "$root/repo/.php-version"
[ "$(cd "$root/repo" && sh "$dispatch" 2>/dev/null)" = "8.4" ]

printf 'php dispatch checks passed.\n'
