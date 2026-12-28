#!/usr/bin/env bash
# Compile the GraphFin administrator handbook (XeLaTeX + ctex).
set -euo pipefail
cd "$(dirname "$0")"
xelatex -interaction=nonstopmode main.tex >/dev/null
xelatex -interaction=nonstopmode main.tex >/dev/null
echo "built: $(pwd)/main.pdf"
