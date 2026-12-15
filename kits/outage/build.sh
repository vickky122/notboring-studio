#!/bin/bash
# kits/outage/scene.html is generated: the puzzle kit's head + overlay (shared look) + this kit's sets, extra ops and post.
cd "$(dirname "$0")" && cat ../puzzle/_head.html _sets.html ../puzzle/_overlay.html _ops.html _post.html > scene.html && echo "scene.html $(wc -l < scene.html) lines"
