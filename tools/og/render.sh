#!/bin/sh
# Renders tools/og/og-image.html to static/og-image.png (1200x630) with
# headless Firefox, using a throwaway profile so a running Firefox is fine.
set -e
cd "$(dirname "$0")"
# The snap build of Firefox can only write a profile under ~/snap/firefox.
prof=$(mktemp -d "$HOME/snap/firefox/common/tetherle-og.XXXXXX")
firefox --headless --no-remote --profile "$prof" --window-size=1200,630 \
  --screenshot "$PWD/../../static/og-image.png" "file://$PWD/og-image.html"
rm -rf "$prof"
