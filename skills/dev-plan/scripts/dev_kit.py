#!/usr/bin/env python3
"""dev_kit.py: entry point of the dev-plan skill. The code is the `devkit` package.

    python dev_kit.py plan new <task ID or title>
    python dev_kit.py plan check <label|file>
    python dev_kit.py plan use <label|file>
    python dev_kit.py map [overview | focus <path> | module | cycles | hotspots]
    python dev_kit.py impact <symbol|file>

Any other `python -m devkit` command works too. `devkit` is looked for next to this file (an installed skill carries
a copy), then in the folders above it (the kit's source tree, or a Hermes home whose plugins/dev-kit holds it), then
in $DEVKIT_PATH.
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
    sys.exit(main())
