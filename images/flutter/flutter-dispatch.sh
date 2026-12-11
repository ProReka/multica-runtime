#!/bin/sh
# /usr/local/bin/flutter and /usr/local/bin/dart — run the SDK this directory
# asks for.
#
# Order: $MULTICA_FLUTTER_VERSION, then the nearest directory (walking up from
# $PWD) holding .fvm/flutter_sdk, .flutter-version or .fvmrc, then the image
# default. A version resolves to a prebaked /opt/flutter-<ver> first, then to
# the FVM cache. Resolved per call, so concurrent tasks are unaffected.
tool="${0##*/}"
prefix="${MULTICA_FLUTTER_PREFIX:-/opt/flutter}"
cache="${FVM_CACHE_PATH:-$HOME/fvm}/versions"
ver="${MULTICA_FLUTTER_VERSION:-}"
sdk=""
from="MULTICA_FLUTTER_VERSION"

if [ -z "$ver" ]; then
    d="$PWD"
    while :; do
        if [ -x "$d/.fvm/flutter_sdk/bin/$tool" ]; then
            sdk="$d/.fvm/flutter_sdk"
            break
        elif [ -f "$d/.flutter-version" ]; then
            ver="$(tr -d ' \t\r\n' < "$d/.flutter-version" | cut -c1-32)"
            from="$d/.flutter-version"
            break
        elif [ -f "$d/.fvmrc" ]; then
            ver="$(jq -r '.flutter // .flutterSdkVersion // empty' "$d/.fvmrc" 2>/dev/null | cut -c1-32)"
            from="$d/.fvmrc"
            break
        fi
        [ "$d" = / ] || [ -z "$d" ] && break
        d="${d%/*}"
        [ -n "$d" ] || d=/
    done
fi

case "$ver" in
    ''|.*|*[!0-9A-Za-z.+_-]*) ver="" ;;
esac
if [ -z "$sdk" ] && [ -n "$ver" ]; then
    if [ -x "$prefix-$ver/bin/$tool" ]; then
        sdk="$prefix-$ver"
    elif [ -x "$cache/$ver/bin/$tool" ]; then
        sdk="$cache/$ver"
    else
        echo "$tool: Flutter $ver (from $from) is not installed; using the default. Run: switch-flutter use $ver" >&2
    fi
fi
[ -n "$sdk" ] || sdk="$prefix"

FLUTTER_ROOT="$(cd "$sdk" && pwd -P)"
export FLUTTER_ROOT
exec "$FLUTTER_ROOT/bin/$tool" "$@"
