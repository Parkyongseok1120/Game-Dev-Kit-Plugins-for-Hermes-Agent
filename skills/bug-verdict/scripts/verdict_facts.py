#!/usr/bin/env python3
"""verdict_facts.py: entry point of the bug-verdict skill. The code is the `devkit` package.

    python verdict_facts.py facts <target>     target: a task ID, a commit, a branch, or a range A..B
    python verdict_facts.py show <label> <file>[:from-to]   a file as it is in the judged commit, numbered
    python verdict_facts.py check <label>      label: the name `facts` printed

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

from devkit.verdict import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(prog=os.path.abspath(__file__)))
