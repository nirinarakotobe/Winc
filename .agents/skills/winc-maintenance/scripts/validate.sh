#!/bin/bash
# Called by maintain.py after checking the candidate history.
set -euo pipefail
[[ $(uname -s) == Darwin ]]
unset CARGO_TARGET_DIR
target="$(rustc -vV | awk '/^host: / {print $2}')"
case "$target" in
  aarch64-apple-darwin|x86_64-apple-darwin) ;;
  *) echo "Unsupported target" >&2; exit 1 ;;
esac
cargo test --locked -p winc-config -p winc-theme -p winc-layout -p winc-app
cargo xtask test --all
app="target/$target/release/bundle/winc.app"
if [[ -e "$app" || -L "$app" ]]; then
  echo "An app bundle already exists. Rebuild in a fresh clone to preserve it." >&2
  exit 1
fi
cargo xtask app --target "$target"
test -x "$app/Contents/MacOS/winc"
codesign --verify --deep --strict "$app"
echo "$PWD/$app"
