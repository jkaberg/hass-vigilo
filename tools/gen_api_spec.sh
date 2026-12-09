#!/bin/sh
# Regenerate docs/API.md from dumps/base.apk. Usage: tools/gen_api_spec.sh [workdir]
set -eu
ROOT=$(cd "$(dirname "$0")/.." && pwd)
W=${1:-$(mktemp -d)}
unzip -q -o "$ROOT/dumps/base.apk" 'classes*.dex' -d "$W"
python3 -I "$ROOT/tools/dex_annotations.py" "$W/app.json" "Lparent/vigilo/no/" "$W"/classes*.dex >/dev/null
python3 -I "$ROOT/tools/gen_api_spec.py" "$W/app.json" > "$ROOT/docs/API.md"
echo "wrote docs/API.md"
