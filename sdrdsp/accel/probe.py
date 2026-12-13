"""Print what Vulkan offers as JSON (run in a child process by accel.probe()).

A child process keeps a hanging or crashing GPU driver away from the
receiver: the parent gives it a deadline and treats any failure as "no GPU".
"""

import json
import sys


def main() -> int:
    from . import vulkan

    res = {"library": None, "devices": [], "selected": None, "error": None}
    try:
        res["library"] = str(vulkan.library_path() or "")
        res["devices"] = vulkan.list_devices()
        ctx = vulkan.Context()
        res["selected"] = ctx.info
        ctx.close()
    except vulkan.VulkanError as e:
        res["error"] = str(e)
    json.dump(res, sys.stdout)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
