#!/bin/bash
# kits/puzzle/scene.html is generated: shared head/helpers + sets + 2D overlay + post/runner contract. Edit the _*.html parts.
cd "$(dirname "$0")" && cat _head.html _sets.html _overlay.html _post.html > scene.html && echo "scene.html $(wc -l < scene.html) lines"
