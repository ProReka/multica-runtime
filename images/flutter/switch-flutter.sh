#!/usr/bin/env bash
# switch-flutter — pick the Flutter version per workspace (no root, no global state).
#
#   switch-flutter              active version and where it comes from
#   switch-flutter list         prebaked versions and the FVM cache
#   switch-flutter use 3.41.9   write .flutter-version at the repository root;
#                               a version that is not prebaked is installed
#                               into the FVM cache first (network, ~1.5 GB)
#   switch-flutter use 3.41.9 --here
#                               write .flutter-version in the current directory
#   export MULTICA_FLUTTER_VERSION=3.41.9
#                               override for the current shell only
#
# `flutter` and `dart` are dispatchers that read, per call:
# MULTICA_FLUTTER_VERSION > .fvm/flutter_sdk > .flutter-version > .fvmrc >
# image default.
set -euo pipefail

PREFIX="${MULTICA_FLUTTER_PREFIX:-/opt/flutter}"
CACHE="${FVM_CACHE_PATH:-$HOME/fvm}/versions"

die() { printf 'switch-flutter: %s\n' "$*" >&2; exit 1; }

list() {
    local d
    for d in "$PREFIX"-*/; do
        [ -x "${d}bin/flutter" ] && printf '%s  prebaked\n' "$(basename "$d" | sed 's/^flutter-//')"
    done
    for d in "$CACHE"/*/; do
        [ -x "${d}bin/flutter" ] && printf '%s  fvm cache\n' "$(basename "$d")"
    done
    return 0
}

case "${1:-status}" in
    status)
        printf '%s\n' "$(flutter --version 2>/dev/null | head -n1)"
        printf 'Default: %s\n' "$(readlink -f "$PREFIX")"
        list
        ;;
    list|ls)
        list
        ;;
    use)
        ver="${2:-}"
        [[ "$ver" =~ ^[0-9]+\.[0-9]+\.[0-9]+([.+-][0-9A-Za-z.+-]+)?$ ]] \
            || die "usage: switch-flutter use <x.y.z> [--here]"
        if [ ! -x "$PREFIX-$ver/bin/flutter" ] && [ ! -x "$CACHE/$ver/bin/flutter" ]; then
            command -v fvm >/dev/null || die "Flutter $ver is not prebaked and fvm is missing"
            printf 'Installing Flutter %s into the FVM cache...\n' "$ver" >&2
            fvm install "$ver" >&2
        fi
        if [ "${3:-}" = --here ]; then
            target="$PWD/.flutter-version"
        else
            target="$(git rev-parse --show-toplevel 2>/dev/null || pwd)/.flutter-version"
        fi
        printf '%s\n' "$ver" > "$target"
        printf 'Wrote %s (%s)\n' "$target" "$ver"
        ;;
    -h|--help|help)
        sed -n '2,/^set -euo/p' "$0" | sed '$d; s/^# \{0,1\}//'
        ;;
    *)
        die "unknown command: $1 (see: switch-flutter --help)"
        ;;
esac
