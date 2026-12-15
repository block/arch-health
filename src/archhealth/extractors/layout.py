"""Where a file sits in the containment tree, by directory convention: repo → service → module →
package → file.

Service is the repo's top-level directory; files at the top of the repo are in the `(root)`
service. Module is the directory above `src/`, which is a Gradle project or a Maven module root;
a file under a top-level `src/` is in a module named `src`, whose service is also `src`. A file
is a test when it sits under a source set whose name contains `test`, such as `src/test/` or
`src/integrationTest/`. The node ids themselves are in `archhealth.ids`.
"""

from __future__ import annotations

import re

from archhealth.ids import ROOT_SERVICE

_TEST_SOURCE_SET = re.compile(r"/src/[^/]*[Tt]est[^/]*/")


def service_of(path: str) -> str:
    head, sep, _ = path.partition("/")
    return head if sep else ROOT_SERVICE


def service_of_dir(directory: str) -> str:
    return directory.split("/", 1)[0] or ROOT_SERVICE


def module_of(path: str) -> str:
    """The module directory of a file or build-file directory."""
    if path.startswith("src/"):
        return service_of(path)
    head, sep, _ = path.partition("/src/")
    if sep:
        return head
    return service_of(path)


def is_test_path(path: str) -> bool:
    return bool(_TEST_SOURCE_SET.search("/" + path))
