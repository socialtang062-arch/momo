#!/bin/bash
# Convert every page of a PDF into high-resolution PNG images.
#
#   ./pdf2png.sh <pdf> <outDir> [scale]
#
# scale is a pixel multiplier over PDF points (4.2 => ~302 DPI).

set -euo pipefail
cd "$(dirname "$0")"

PDF="${1:?usage: pdf2png.sh <pdf> <outDir> [scale]}"
OUTDIR="${2:?usage: pdf2png.sh <pdf> <outDir> [scale]}"
SCALE="${3:-4.2}"

BIN=./pdf2png
if [ ! -x "$BIN" ]; then
  echo "building $BIN..."
  swiftc -O pdf2png.swift -o pdf2png
fi

PREFIX="$(basename "$PDF" .pdf | tr ' /' '__')"

"$BIN" "$PDF" "$OUTDIR" "$SCALE" 1 999999 "$PREFIX"
