#!/usr/bin/env bash
# flutter/dart dispatcher: env > .fvm/flutter_sdk > .flutter-version > .fvmrc >
# default; prebaked SDK before FVM cache. No Flutter or Docker needed.
set -eu
cd "$(dirname "$0")/.."
root="$(mktemp -d)"
trap 'rm -rf "$root"' EXIT
sdk() {
    mkdir -p "$1/bin"
    for t in flutter dart; do
        printf '#!/bin/sh\necho %s %s "$FLUTTER_ROOT" "$@"\n' "$t" "$2" > "$1/bin/$t"
        chmod +x "$1/bin/$t"
    done
}
sdk "$root/opt/flutter-3.47.9" 3.47.9
sdk "$root/opt/flutter-3.41.9" 3.41.9
sdk "$root/home/fvm/versions/3.35.0" 3.35.0
sdk "$root/proj/.fvm/versions/3.24.0" 3.24.0
ln -s "$root/opt/flutter-3.47.9" "$root/opt/flutter"
mkdir -p "$root/bin" "$root/proj/sub" "$root/plain"
cp images/flutter/flutter-dispatch.sh "$root/bin/flutter"
ln -s flutter "$root/bin/dart"
export MULTICA_FLUTTER_PREFIX="$root/opt/flutter" HOME="$root/home"
unset FVM_CACHE_PATH MULTICA_FLUTTER_VERSION
run() { (cd "$1" && shift && "$@" 2>/dev/null) | cut -d' ' -f1-3; }

[ "$(run "$root/plain" "$root/bin/flutter")" = "flutter 3.47.9 $root/opt/flutter-3.47.9" ]
printf '3.41.9\n' > "$root/proj/.flutter-version"
[ "$(run "$root/proj/sub" "$root/bin/flutter")" = "flutter 3.41.9 $root/opt/flutter-3.41.9" ]
[ "$(run "$root/proj/sub" "$root/bin/dart")" = "dart 3.41.9 $root/opt/flutter-3.41.9" ]
rm "$root/proj/.flutter-version"
printf '{"flutter": "3.35.0"}\n' > "$root/proj/.fvmrc"
[ "$(run "$root/proj" "$root/bin/flutter")" = "flutter 3.35.0 $root/home/fvm/versions/3.35.0" ]
ln -s "$root/proj/.fvm/versions/3.24.0" "$root/proj/.fvm/flutter_sdk"
[ "$(run "$root/proj/sub" "$root/bin/flutter")" = "flutter 3.24.0 $root/proj/.fvm/versions/3.24.0" ]
[ "$(cd "$root/proj" && MULTICA_FLUTTER_VERSION=3.41.9 "$root/bin/flutter" | cut -d' ' -f2)" = 3.41.9 ]
rm "$root/proj/.fvm/flutter_sdk" "$root/proj/.fvmrc"
printf '9.9.9\n' > "$root/proj/.flutter-version"
[ "$(run "$root/proj" "$root/bin/flutter")" = "flutter 3.47.9 $root/opt/flutter-3.47.9" ]
printf '../../x\n' > "$root/proj/.flutter-version"
[ "$(run "$root/proj" "$root/bin/flutter")" = "flutter 3.47.9 $root/opt/flutter-3.47.9" ]
[ "$(cd "$root/plain" && "$root/bin/flutter" a 'b c' | cut -d' ' -f4-)" = "a b c" ]

printf 'flutter dispatch checks passed.\n'
