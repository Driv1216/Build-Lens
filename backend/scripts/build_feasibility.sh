#!/bin/sh
# Exercise fixed native feasibility probes on the local Apple Silicon host.
set -eu

if [ "$(uname -s)" != Darwin ] || [ "$(uname -m)" != arm64 ]; then
    printf '%s\n' 'BuildLens feasibility requires an Apple Silicon Mac.' >&2
    exit 2
fi

case "${1:-}" in
    host) [ "$#" -eq 2 ] ;;
    boot) [ "$#" -eq 5 ] ;;
    supervisor|supervisor-reject|runtime|runtime-reject|boundary|dependencies) [ "$#" -eq 7 ] ;;
    *) printf '%s\n' 'Usage: build_feasibility.sh host SCRATCH_PARENT' \
        '       build_feasibility.sh boot KERNEL KERNEL_SHA256 INITRAMFS INITRAMFS_SHA256' \
        '       build_feasibility.sh supervisor KERNEL KERNEL_SHA256 FIXTURE FIXTURE_SHA256 MODULES MODULES_SHA256' \
        '       build_feasibility.sh supervisor-reject KERNEL KERNEL_SHA256 FIXTURE FIXTURE_SHA256 MODULES MODULES_SHA256' >&2
        exit 2 ;;
esac

script_dir=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
source_dir="$script_dir/../runner/macos"
probe_dir=$(mktemp -d "${TMPDIR:-/tmp}/buildlens-feasibility.XXXXXX")
trap 'rm -rf -- "$probe_dir"' EXIT

/usr/bin/swiftc -parse-as-library -module-cache-path "$probe_dir/cache" \
    "$source_dir/Feasibility.swift" -o "$probe_dir/probe"
/usr/bin/codesign --force --sign - --entitlements "$source_dir/Feasibility.entitlements" \
    "$probe_dir/probe"
"$probe_dir/probe" "$@"
