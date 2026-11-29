# Running students' tests

Students can press **Run tests** on a Java or Python code project. Their saved project, including the course's read-only test files, runs in a sandbox. They see each test pass or fail, with the compiler and test output.

The professor turns this on per assignment with **Students can run tests** (`test_runs_enabled`, off by default).

## The decision (backend #56)

Students' code runs in a **hosted E2B sandbox**, never in the API process.

| Option | Why not, or why |
|---|---|
| **E2B (chosen)** | A fresh micro-VM for each run, with internet off. It works on any host, so it doesn't wait on the staging decision (#37). The free Hobby tier covers the showcase: 10 sandboxes at once and 1 started per second. |
| Our own Docker runner | Full control, but the host has to allow Docker, and we'd own isolation, patching and abuse handling. |
| Judge0 | Cheap, but multi-file Java with JUnit means zipping the JUnit jar into every request, under size limits. |

The runner sits behind `get_runner()` in `app/test_runs/runner.py`, like `get_llm()`, so changing the decision later touches one file.

## How a run works

1. `POST /submissions/{id}/test-runs` with `{"question_id": ...}`. The frontend saves the answer first. Students only, while the submission is in progress, rate limited by `RATE_LIMIT_TEST_RUN`.
2. The service takes the saved project (the revision if there is one) and puts the read-only starter files back exactly as provided.
3. `E2BRunner` starts a sandbox from the template with `allow_internet_access=False` and writes the files to `/home/user/project`. It runs one command with a `TEST_RUN_TIMEOUT_SECONDS` (60 s) limit, then kills the sandbox.
   - **Java:** `javac` compiles every `.java` file with JUnit on the class path. JUnit's console launcher then runs every test class with `-Xmx512m`.
   - **Python:** `python3 -m pytest`.
4. Both write a JUnit XML report. `app/test_runs/report.py` reads it, and treats it as untrusted: it's size-capped and a report with a DTD is refused. No report means the code didn't compile.
5. The run is saved in `test_runs`. It's also added to the trail as a `test_run` event (when, the step, and how many passed), so the professor sees the student's test runs as context, never as a score.
6. The tutor's context includes each question's latest run and its failing tests, with the instruction to help the student work out why a test fails without writing the fix.

`GET /submissions/{id}/test-runs` lists the runs, newest first, for the student or the course's professor.

## Setup

1. Create a team account at e2b.dev and an API key. The key is a secret: put it in `.env` and the host's settings, never in the repo.
2. Set `TEST_RUNNER=e2b` and `E2B_API_KEY`. `E2B_TEMPLATE` defaults to `ai-native-test-runner`.
3. Build the template once, and again whenever `app/test_runs/sandbox_template.py` changes:

   ```bash
   docker compose run --rm api python -m app.test_runs.sandbox_template
   ```

   It's Ubuntu 24.04 with Java 21 and Python 3 with pytest. It downloads the JUnit 5 console launcher from Maven Central and checks it against a fixed SHA-256.
4. Run migration 0010.

Without a key, **Run tests** answers 503 "Running tests isn't set up: set E2B_API_KEY". For offline work, `TEST_RUNNER=fake` passes one test per test file. The test suite uses it.

## Limits and what's next

- A run is limited to 60 s, a 512 MB JVM heap, 1 GB of sandbox memory and 2 vCPUs. Up to 20,000 characters of output and 500 tests are kept.
- A student can forge their own results, since their code runs where the report is written. Results are context, never a score, so this only misleads the student.
- Not yet built: hidden tests that only the professor sees, more languages, and the professor's view of each run in the trail. That view is frontend #12; the API already returns everything it needs.
