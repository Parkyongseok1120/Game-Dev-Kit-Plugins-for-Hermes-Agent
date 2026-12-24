#!/usr/bin/env python3
"""review_facts.py: entry point of the code-review skill. The code is the `devkit` package.

    python review_facts.py new [<folder or file>]        the review skeleton (default: the whole repository)
    python review_facts.py refs <symbol | folder>        every reference to a name, or what uses a folder from outside
    python review_facts.py state <variable> [file]       who reads and who writes one variable
    python review_facts.py check <review file>           re-check every quote, confidence and negative claim
    (add --repo <path> when not run inside the repository)

`devkit` is looked for next to this file (an installed skill carries a copy), then in the folders above it
(the kit's source tree, or a Hermes home whose plugins/dev-kit holds it), then in $DEVKIT_PATH.
"""
import os
import sys


def _find_devkit():
    here = os.path.dirname(os.path.abspath(__file__))
    tried = []
    env = os.environ.get("DEVKIT_PATH")
    if env:
        tried.append(env)
    tried.append(here)
    up = here
    for _ in range(5):
        up = os.path.dirname(up)
        tried += [up, os.path.join(up, "plugins", "dev-kit"), os.path.join(up, "hermes_plugin", "dev-kit")]
    for folder in tried:
        if os.path.isfile(os.path.join(folder, "devkit", "__init__.py")):
            return folder
    return None


_root = _find_devkit()
if _root is None:
    print("오류: devkit 패키지를 찾지 못했다. 이 파일 옆에 devkit 폴더를 두거나 DEVKIT_PATH로 알려 준다.\n"
          "error: found no devkit package. Put the devkit folder next to this file or name it with DEVKIT_PATH.")
    sys.exit(2)
sys.path.insert(0, _root)

from devkit.__main__ import main  # noqa: E402

if __name__ == "__main__":
    words = sys.argv[1:]
    if words and words[0] in ("new", "check"):
        words = ["review"] + words
    elif not words:
        words = ["review", "new"]
    sys.exit(main(words))
