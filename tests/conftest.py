"""Two tiny repositories: a server built with Gradle that depends on a library monorepo built with Bazel."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from archhealth.gitsource import RepoSpec

LIBRARY = {
    "common/BUILD": 'java_library(name = "lib", tags = ["maven_coordinates=com.example:common"])\n',
    "protos/BUILD": 'java_export(name = "p", maven_coordinates = "com.example:payments-protos:%s" % VERSION)\n',
    "maven_install.json": '{"artifacts": {"com.example.server.ledger:api": {}, "com.google.guava:guava": {}}}\n',
    "bridge/BUILD": 'java_library(name = "b", deps = ["@maven//:com_example_server_ledger_api", "@maven//:x_y"])\n',
    "common/src/main/java/com/example/common/Money.java": (
        "package com.example.common;\n\npublic class Money {\n  public static class Currency {}\n}\n"
    ),
    "common/src/main/java/com/example/common/Strings.java": "package com.example.common;\n\npublic final class Strings {}\n",
    "protos/src/main/proto/acme/payments/payment.proto": (
        'syntax = "proto2";\npackage acme.payments;\noption java_package = "com.example.protos.payments";\n'
        'import "acme/payments/amount.proto";\nmessage Payment { optional Amount amount = 1; }\n'
        "service PaymentService { rpc Get(Payment) returns (Payment); }\n"
    ),
    "protos/src/main/proto/acme/payments/amount.proto": (
        'syntax = "proto2";\npackage acme.payments;\noption java_package = "com.example.protos.payments";\n'
        "message Amount { optional int64 cents = 1; }\n"
    ),
}

SERVER = {
    "gradle/libs.versions.toml": (
        '[libraries]\nacmeCommon = { module = "com.example:common", version = "1" }\n'
        'paymentsProtos = { module = "com.example:payments-protos", version = "1" }\n'
    ),
    "ledger/gradle.properties": "GROUP=com.example.server.ledger\n",
    "ledger/service/build.gradle.kts": (
        'dependencies {\n  implementation(libs.acmeCommon)\n  implementation(project(":ledger:api"))\n}\n'
    ),
    "ledger/api/build.gradle.kts": (
        'plugins {\n  id("acme.library.published")\n}\n'
        "dependencies {\n  implementation(libs.paymentsProtos)\n}\n"
    ),
    "ledger/api/src/main/kotlin/com/example/server/ledger/api/LedgerApi.kt": (
        "package com.example.server.ledger.api\n\nimport com.example.protos.payments.Payment\n\n"
        "interface LedgerApi { fun post(payment: Payment) }\n"
    ),
    "ledger/service/src/main/kotlin/com/example/server/ledger/Ledger.kt": (
        "package com.example.server.ledger\n\nimport com.example.common.Money.Currency\n"
        "import com.example.server.ledger.api.LedgerApi\n\n"
        "class Ledger(val api: LedgerApi) { fun book(): Entry = Entry(Currency()) }\n"
    ),
    "ledger/service/src/main/kotlin/com/example/server/ledger/Entry.kt": (
        "package com.example.server.ledger\n\nclass Entry(val currency: Any) { fun owner(): Ledger? = null }\n"
        "fun formatEntry(entry: Entry) = entry.toString()\n"
    ),
    "ledger/service/src/main/java/com/example/server/ledger/Report.java": (
        "package com.example.server.ledger;\n\nimport com.example.common.*;\n\n"
        "class Report { Strings s; String text() { return EntryKt.formatEntry(null); } }\n"
    ),
    # Same package as ledger/service, but no build dependency on it.
    "ledger/legacy/build.gradle.kts": "dependencies {}\n",
    "ledger/legacy/src/main/kotlin/com/example/server/ledger/Old.kt": (
        "package com.example.server.ledger\n\nclass Old { fun entry(): Entry? = null; fun f() = formatEntry(null) }\n"
    ),
    "ledger/service/src/test/kotlin/com/example/server/ledger/LedgerTest.kt": (
        "package com.example.server.ledger\n\nclass LedgerTest { val ledger: Ledger? = null }\n"
    ),
}


def make_repo(root: Path, files: dict[str, str]) -> Path:
    root.mkdir(parents=True)
    git(root, "init", "-q", "-b", "main")
    write(root, files)
    commit(root, "initial (#1)")
    return root


def write(root: Path, files: dict[str, str]) -> None:
    for path, text in files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)


def commit(root: Path, message: str) -> str:
    git(root, "add", "-A")
    git(root, "-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-q", "-m", message)
    return git(root, "rev-parse", "HEAD").strip()


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout


@pytest.fixture
def repos(tmp_path) -> list[RepoSpec]:
    library = make_repo(tmp_path / "java", LIBRARY)
    server = make_repo(tmp_path / "server", SERVER)
    return [RepoSpec("acme/server", server), RepoSpec("acme/lib", library)]
