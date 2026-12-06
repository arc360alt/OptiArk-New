#!/bin/bash
# build-all.sh — export every pack (any folder with a pack.toml) to a Modrinth
# .mrpack in ./out/ so they can all be test-launched.
#
# Usage: ./build-all.sh            # build every pack
#        ./build-all.sh sodium nvidium   # build only these packs

set -uo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
OUT="$ROOT/out"

RED='\033[0;31m'; GREEN='\033[0;32m'; BOLD='\033[1m'; NC='\033[0m'

PACKWIZ="$(command -v packwiz || true)"
[[ -z "$PACKWIZ" && -x "$HOME/go/bin/packwiz" ]] && PACKWIZ="$HOME/go/bin/packwiz"
if [[ -z "$PACKWIZ" ]]; then
  echo "ERROR: packwiz not found (checked PATH and ~/go/bin)."
  exit 1
fi

if [[ $# -gt 0 ]]; then
  PACKS=("$@")
else
  mapfile -t PACKS < <(find "$ROOT" -mindepth 2 -maxdepth 2 -name pack.toml -printf '%h\n' \
                       | xargs -n1 basename | sort)
fi

mkdir -p "$OUT"
BUILT=(); FAILED=()

for PACK in "${PACKS[@]}"; do
  DIR="$ROOT/$PACK"
  if [[ ! -f "$DIR/pack.toml" ]]; then
    echo -e "${RED}[FAIL]${NC}  $PACK — no pack.toml"
    FAILED+=("$PACK"); continue
  fi

  NAME=$(grep -oP '(?<=^name = ")[^"]+' "$DIR/pack.toml")
  VERSION=$(grep -oP '(?<=^version = ")[^"]+' "$DIR/pack.toml")
  MC=$(grep -oP '(?<=^minecraft = ")[^"]+' "$DIR/pack.toml")
  FILE="$OUT/${NAME}-${VERSION}+mc${MC}.mrpack"

  echo -e "${BOLD}═══ $PACK → $(basename "$FILE") ═══${NC}"
  if (cd "$DIR" && "$PACKWIZ" refresh && "$PACKWIZ" modrinth export -y -o "$FILE"); then
    echo -e "${GREEN}[OK]${NC}    $FILE"
    BUILT+=("$FILE")
  else
    echo -e "${RED}[FAIL]${NC}  $PACK"
    FAILED+=("$PACK")
  fi
done

echo -e "\n${BOLD}Built ${#BUILT[@]}/${#PACKS[@]} pack(s) into $OUT${NC}"
for f in "${BUILT[@]}"; do echo -e "  ${GREEN}✔${NC} $(basename "$f")"; done
for p in "${FAILED[@]}"; do echo -e "  ${RED}✘${NC} $p"; done
[[ ${#FAILED[@]} -eq 0 ]]
