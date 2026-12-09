#!/usr/bin/env bash
set -euo pipefail

version=1.1.1
base_url="https://github.com/ShafranovKirill/temp-connect/releases/download/v$version"
system_path=/usr/sbin:/usr/bin:/sbin:/bin

fail() {
    printf 'TEMP Connect: %s\n' "$*" >&2
    exit 1
}

if [[ ${1:-} == --help && $# == 1 ]]; then
    printf 'Использование: %s [--appimage]\nУстанавливает TEMP Connect и открывает окно подключения X и Z.\n' "${0##*/}"
    exit 0
fi
if [[ $# -ne 0 && ! ( $# -eq 1 && $1 == --appimage ) ]]; then
    fail 'Используй --help.'
fi
[[ $(uname -s) == Linux ]] || fail 'Этот установщик предназначен для Linux.'
if ((EUID == 0)) && [[ -n ${SUDO_USER:-} ]]; then
    fail 'Запусти скрипт от своего пользователя. Он сам запросит права для установки.'
fi
if [[ -z ${DISPLAY:-} && -z ${WAYLAND_DISPLAY:-} ]]; then
    fail 'Запусти скрипт в терминале графического сеанса Linux.'
fi

format=appimage
if [[ ${1:-} != --appimage ]]; then
    if manager=$(PATH="$system_path" command -v apt-get); then
        format=deb
    elif manager=$(PATH="$system_path" command -v dnf); then
        format=rpm
    fi
fi

case "$format" in
    deb) asset="temp-connect_${version}-1_all.deb" ;;
    rpm) asset="temp-connect-${version}-1.noarch.rpm" ;;
    appimage)
        case $(uname -m) in
            x86_64|amd64) arch=x86_64 ;;
            aarch64|arm64) arch=aarch64 ;;
            *) fail 'AppImage доступен для x86-64 и ARM64.' ;;
        esac
        asset="Temp-Connect-${version}-${arch}.AppImage"
        ;;
esac

scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
chmod 755 -- "$scratch"

download() {
    local url=$1 target=$2
    if command -v curl >/dev/null; then
        curl --fail --location --silent --show-error --retry 2 -o "$target" "$url"
    elif command -v python3 >/dev/null; then
        python3 -c 'from pathlib import Path; import sys; from urllib.request import urlopen
with urlopen(sys.argv[1], timeout=30) as response:
    Path(sys.argv[2]).write_bytes(response.read())' "$url" "$target"
    else
        fail 'Для загрузки нужен curl или Python 3.'
    fi
}

source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
if [[ -f $source_dir/SHA256SUMS && -f $source_dir/$asset ]]; then
    printf 'Использую пакет рядом с установщиком: %s\n' "$asset"
    cp -- "$source_dir/SHA256SUMS" "$source_dir/$asset" "$scratch/"
else
    printf 'Загрузка %s…\n' "$asset"
    download "$base_url/SHA256SUMS" "$scratch/SHA256SUMS"
    download "$base_url/$asset" "$scratch/$asset"
fi
expected=$(awk -v name="$asset" '$2 == name { print $1 }' "$scratch/SHA256SUMS")
[[ $expected =~ ^[[:xdigit:]]{64}$ ]] || fail 'В релизе отсутствует контрольная сумма пакета.'
(cd "$scratch" && printf '%s  %s\n' "$expected" "$asset" | sha256sum --status -c -) || fail 'Контрольная сумма пакета не совпала.'

if [[ $format == appimage ]]; then
    directory="${XDG_DATA_HOME:-$HOME/.local/share}/temp-connect"
    mkdir -p -- "$directory"
    install -m 755 -- "$scratch/$asset" "$directory/$asset"
    "$directory/$asset" --appimage-extract-and-run --connect-default
else
    admin=()
    if ((EUID != 0)); then
        if [[ -t 0 ]]; then
            helper=$(PATH="$system_path" command -v sudo) || fail 'Установка требует sudo.'
            admin=("$helper" --)
        else
            helper=$(PATH="$system_path" command -v pkexec) || fail 'Установка требует системных прав. Запусти скрипт из терминала.'
            admin=("$helper")
        fi
    fi
    chmod 644 -- "$scratch/$asset"
    "${admin[@]}" "$manager" install -y "$scratch/$asset"
    /usr/bin/temp-connect --connect-default
fi
