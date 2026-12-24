#!/bin/sh
# Installs or updates the Ratrun server:
#   curl -fsSL https://raw.githubusercontent.com/ngentil/ratrun.dev/main/get.sh | sudo sh
set -eu
main() {
    [ "$(id -u)" = 0 ] || { echo "Run it with sudo: curl -fsSL https://raw.githubusercontent.com/ngentil/ratrun.dev/main/get.sh | sudo sh"; exit 1; }
    dir=$(mktemp -d)
    trap 'rm -rf "$dir"' EXIT
    echo "Getting Ratrun..."
    curl -fsSL "https://codeload.github.com/ngentil/ratrun.dev/tar.gz/${RATRUN_REF:-refs/heads/main}" -o "$dir/r.tgz"
    mkdir "$dir/r" && tar -xzf "$dir/r.tgz" -C "$dir/r" --strip-components=1
    echo "Installing. This can take a minute..."
    sh "$dir/r/install.sh" server </dev/null
}
main        # last line, so a download that's cut off does nothing
