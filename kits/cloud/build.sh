#!/bin/bash
# kits/cloud/scene.html is generated: puzzle head + overlay (shared look), the outage kit's sets/helpers/ops/post, plus this kit's sets/*.html (one file per set, built in parallel).
cd "$(dirname "$0")" && cat ../puzzle/_head.html ../outage/_sets.html sets/*.html ../puzzle/_overlay.html ../outage/_ops.html ../outage/_post.html > scene.html && echo "scene.html $(wc -l < scene.html) lines"
