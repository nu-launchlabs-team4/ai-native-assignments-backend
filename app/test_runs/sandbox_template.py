"""Build the E2B sandbox template that students' tests run in. Run it once per change:

    E2B_API_KEY=... python -m app.test_runs.sandbox_template

It has Java 21 with the JUnit 5 console launcher (checked against Maven Central's
SHA-256), and Python 3 with pytest. Runs start from it with internet access off.
"""

from e2b import Template, default_build_logger

from app.core.config import get_settings
from app.test_runs.runner import JUNIT_JAR

JUNIT_VERSION = "1.11.4"
JUNIT_URL = (
    "https://repo1.maven.org/maven2/org/junit/platform/junit-platform-console-standalone/"
    f"{JUNIT_VERSION}/junit-platform-console-standalone-{JUNIT_VERSION}.jar"
)
JUNIT_SHA256 = "b016ef6b1c3454d6d7c2c88ce081dabf289699686af6622d6e4e2e1b54b4a2fc"
# Enough for a JVM capped at 512 MB (runner.COMMANDS) plus the compiler.
CPU_COUNT = 2
MEMORY_MB = 1024

template = (
    Template()
    .from_ubuntu_image("24.04")
    .apt_install(
        ["openjdk-21-jdk-headless", "python3", "python3-pytest", "curl", "ca-certificates"],
        no_install_recommends=True,
    )
    .run_cmd(
        f"mkdir -p /opt/junit && curl -fsSL -o {JUNIT_JAR} {JUNIT_URL}"
        f" && echo '{JUNIT_SHA256}  {JUNIT_JAR}' | sha256sum -c -",
        user="root",
    )
)


def main() -> None:
    settings = get_settings()
    Template.build(
        template,
        settings.e2b_template,
        cpu_count=CPU_COUNT,
        memory_mb=MEMORY_MB,
        on_build_logs=default_build_logger(),
        api_key=settings.e2b_api_key,
    )


if __name__ == "__main__":
    main()
