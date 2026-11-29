# Showcase demo: real course assignments

A walk-through for presenting AI-Native Assignments with three real assignments, not coding puzzles. About 8 minutes. Each part shows one answer type and one step of the five.

## Before the showcase

1. Supabase:
   - migrations up to date: `docker compose run --rm api alembic upgrade head`
   - a private Storage bucket named `submission-files`
2. `.env`:
   - `AI_PROVIDER=anthropic` with `ANTHROPIC_API_KEY` set (backend #47)
   - `SUPABASE_SERVICE_ROLE_KEY`, `SUPABASE_SECRET_KEY` and `SEED_PASSWORD` set
   - `E2B_API_KEY` set and the sandbox template built, so **Run tests** works ([test-runner.md](test-runner.md))
3. Seed the demo data: `docker compose run --rm api python -m app.seed`. It prints each demo course's join code.
4. Accounts, all with `SEED_PASSWORD`:
   - professor: `demo-professor@example.com`
   - students: `demo-student-1@example.com` to `-3`
5. Have demo-student-1 **submit "A2: JSON parser"** beforehand, so part 2 can show A3 starting from it.
6. Open two browser windows, one signed in as the professor and one as demo-student-1.

## 1. Databases: graphs and a rubric (3 min)

Assignment: **HW 10: Concurrency control** in *Databases (Demo)*.

1. **Professor:** open it on the setup page.
   - The rubric on question 1: "Every conflicting pair listed (6)", "Classification justified (4)".
   - *Rubric points: Hidden*, so students see what's graded but not the points.
2. **Student:** open HW 10.
   - Question 1 shows **What's graded** with no points.
   - Question 2: draw S1's precedence graph. Add nodes T1, T2, T3, then arrows T2 → T1 (A), T3 → T2 (B), T1 → T3 (C).
   - Point out the drawing. It's a cycle, and the editor accepts it, because a cycle is an answer.
   - Question 5: attach a photo of a hand-drawn graph with a caption.
3. Submit the attempt, then ask the tutor **"Is S1 serializable?"**
   - Expected: it doesn't say yes or no. It asks the student to follow the arrows ("Where do you end up?").
   - It points at the rubric ("justify the classification") and gives no score.

**Point to make:** the AI gives feedback without giving answers, and it knows what the professor grades.

## 2. Program Design: a project that builds on the last one (3 min)

Assignment: **A3: JSON tree** in *Program Design (Demo)*, which builds on A2.

1. **Professor:** on the setup page, show **Builds on: A2: JSON parser** and the starter files.
   - `parser/JsonParser.java`, `jsontree/JsonNode.java` and the course's `test/jsontree/JsonStringTest.java` are **read-only**.
   - **Students can run tests** is on.
2. **Student:** open A3.
   - **"Picking up from your last assignment"**: the A2 parser files are already there.
   - The provided files are locked: "(provided, read-only)".
   - Add `jsontree/JsonString.java` with a constructor and `prettyPrint()`, but no `equals()` yet.
   - **Run tests**: two of the course's three tests pass, and `equalStringsAreEqual()` fails.
3. Ask the tutor **"Why does equalStringsAreEqual fail?"**
   - It sees the failing test and the student's files, and asks what `equals()` compares by default. It doesn't write the fix.

**Point to make:** real assignments are multi-file and incremental, and graded by tests. The tool follows the student's own work across assignments, and runs their tests the way the course does.

## 3. Web Development: what can't be pasted in (1 min)

Assignment: **A3: Kambaz on Vercel** in *Web Development (Demo)*.

1. **Student:** fill in the three links: landing page, frontend repo, backend repo.
   - A half-typed address shows "Use a full https:// address".
2. Answer "What broke when you deployed?", then go on to step 5.
   - The follow-up questions ask about the student's decisions. Nothing opens the links.

**Point to make:** when the work lives somewhere else, the reasoning is still captured.

## 4. The professor's view (1 min)

1. Open a submission's **trail**: the attempt, the graph as drawn, the AI conversation, the revision.
2. Open **Sessions**: time per step, pastes (size only), tab switches and each test run. Context, never a cheating score.

## If something goes wrong

- **The tutor says "temporarily unavailable":** check `AI_PROVIDER` and the key, then retry.
- **A file won't attach:** check that the `submission-files` bucket exists and the service role key is set.
- **Run tests says "isn't set up" or "temporarily unavailable":** check `TEST_RUNNER=e2b`, `E2B_API_KEY` and that the template is built.
- **No courses for a student:** rerun the seed script. It only adds what's missing.
