#!/usr/bin/env bash
set -euo pipefail

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
cd -- "$root"

export TEMP_CONNECT_VERSION=${1:-1.0.0}
if [[ ! $TEMP_CONNECT_VERSION =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    printf 'Usage: %s [major.minor.patch]\n' "$0" >&2
    exit 2
fi
if [[ $(uname -m) != x86_64 ]]; then
    printf 'Build on x86_64 Linux. The .deb and .rpm outputs are architecture independent.\n' >&2
    exit 2
fi

dist="$root/dist"
tools="$dist/.tools"
mkdir -p -- "$tools"

download() {
    local url=$1 checksum=$2 destination=$3
    if [[ -f $destination ]] && printf '%s  %s\n' "$checksum" "$destination" | sha256sum --status -c -; then
        return
    fi
    curl --fail --location --silent --show-error --retry 2 -o "$destination" "$url"
    printf '%s  %s\n' "$checksum" "$destination" | sha256sum -c -
}

download 'https://github.com/goreleaser/nfpm/releases/download/v2.49.0/nfpm_2.49.0_Linux_x86_64.tar.gz' \
    '2afaa5ffb5e3493402e31e7c67a5a1fb42133e3f66fc315ca0051934125561c7' "$tools/nfpm.tar.gz"
download 'https://github.com/AppImage/appimagetool/releases/download/1.9.1/appimagetool-x86_64.AppImage' \
    'ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0' "$tools/appimagetool"
download 'https://github.com/AppImage/type2-runtime/releases/download/20251108/runtime-x86_64' \
    '2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d' "$tools/runtime-x86_64"
download 'https://github.com/AppImage/type2-runtime/releases/download/20251108/runtime-aarch64' \
    '00cbdfcf917cc6c0ff6d3347d59e0ca1f7f45a6df1a428a0d6d8a78664d87444' "$tools/runtime-aarch64"
tar -xzf "$tools/nfpm.tar.gz" -C "$tools" nfpm
chmod +x -- "$tools/appimagetool" "$tools/nfpm"

deb="temp-connect_${TEMP_CONNECT_VERSION}-1_all.deb"
rpm="temp-connect-${TEMP_CONNECT_VERSION}-1.noarch.rpm"
images=()

"$tools/nfpm" package --config packaging/nfpm.yaml --packager deb --target "$dist/$deb"
"$tools/nfpm" package --config packaging/nfpm.yaml --packager rpm --target "$dist/$rpm"

build_dir=$(mktemp -d)
trap 'rm -rf -- "$build_dir"' EXIT
appdir="$build_dir/TempConnect.AppDir"
mkdir -p -- "$appdir/usr/bin"
install -m 0755 -- temp-connect-gui.py "$appdir/usr/bin/temp-connect"
install -m 0755 -- packaging/AppRun "$appdir/AppRun"
install -m 0644 -- packaging/local.tempconnect.Shares.desktop "$appdir/local.tempconnect.Shares.desktop"
install -m 0644 -- packaging/local.tempconnect.Shares.svg "$appdir/local.tempconnect.Shares.svg"
install -m 0644 -- packaging/local.tempconnect.Shares.svg "$appdir/.DirIcon"

for architecture in x86_64 aarch64; do
    image="Temp-Connect-${TEMP_CONNECT_VERSION}-${architecture}.AppImage"
    ARCH="$architecture" VERSION="$TEMP_CONNECT_VERSION" APPIMAGE_EXTRACT_AND_RUN=1 \
        "$tools/appimagetool" --runtime-file "$tools/runtime-$architecture" "$appdir" "$dist/$image"
    images+=("$image")
done
install -m 0755 -- temp-connect-install.sh "$dist/temp-connect-install.sh"

(
    cd -- "$dist"
    sha256sum "$deb" "$rpm" "${images[@]}" temp-connect-install.sh > SHA256SUMS
)
