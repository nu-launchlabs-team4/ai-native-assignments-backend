# Showcase demo

A walk-through for presenting AI-Native Assignments on a laptop, about 10 minutes. It follows one assignment from the professor's PDF to the professor reading the student's reasoning, then shows the real course assignments the app handles.

## Before the showcase (the day before)

1. **Two repos side by side** on the demo laptop: `ai-native-assignments-backend` and `ai-native-assignments-frontend`.
2. **Settings.** The backend's `.env` comes from the team lead. Never commit or share it. The frontend's `.env.local` has `NEXT_PUBLIC_API_URL=http://localhost:8010`. In the backend's `.env`:
   - **AI:** `AI_PROVIDER=anthropic` and `ANTHROPIC_API_KEY` (backend #47). Replies take seconds. With your own Claude Code login instead, they take 20 to 60 seconds.
   - **Files:** leave `STORAGE_BACKEND` out. The start script then keeps uploaded PDFs and answer files on the laptop, so no Supabase buckets are needed.
   - **Run tests:** optional. Set `E2B_API_KEY` and build the template ([test-runner.md](test-runner.md)), or skip that step.
   - **Demo data:** `SUPABASE_SECRET_KEY` and `SEED_PASSWORD`.
3. **Database** on the latest migration. The team lead runs `.venv/bin/alembic upgrade head`. The start script refuses to start if it's behind.
4. **Demo data:** `.venv/bin/python -m app.seed`. It creates the demo professor, three demo students and the real course assignments, and prints each course's join code. Every account uses `SEED_PASSWORD`:
   - professor: `demo-professor@example.com`
   - students: `demo-student-1@example.com` to `-3`
5. **Start everything:** `scripts/start-local.sh --prod`. Open http://localhost:3010. Ctrl+C stops both apps. Logs are in `local-logs/`.
6. **Have ready:**
   - A real handout PDF on the desktop. Also upload it once the day before as a backup, since reading takes 30 to 60 seconds.
   - demo-student-1 has **submitted "A2: JSON parser"**, so A3 can start from it.
   - Two browser windows: the professor in a normal one, demo-student-1 in a private one.
   - A **phone hotspot.** The database, the logins and the AI are online, so the laptop needs internet.

## 1. From a PDF to an assignment (2 min, professor)

1. Open a course, choose **New assignment**, pick the handout PDF, then **Turn into questions**.
2. While "Reading your PDF…" runs, say what the AI is doing:
   - splitting the handout into questions in order;
   - choosing each question's answer type;
   - reading the due date and points;
   - rewriting the PDF's jumbled layout into clean sections.
3. Show the draft:
   - the title, the **Due date** and the **Points** are already filled in;
   - each question has its type (Code with its language, Written, Math, File or Links).
4. **Publish.**

**Point to make:** professors keep their own handouts. The AI does the busywork, and they review everything before students see it.

## 2. The student's workspace (2 min)

1. Open the assignment as the student:
   - the **Due / Points** card at the top ("In 3 days");
   - **Overview** open, with the other sections as rows;
   - questions formatted, with numbered steps and code boxes.
2. Hide the side panels (‹ and ›) to give the question the room.
3. **Ask the tutor about the question**, such as "Summarize Question 1":
   - before the attempt, it only explains what a question asks, and it can't see the student's work;
   - ask "Is my code right?" and it says feedback comes after **Submit attempt**.
4. Answer, choose a confidence, write the approach, then **Submit attempt**.

## 3. A tutor that won't give the answer (2 min)

1. Ask **"Is my code right?"** (or, in *Databases (Demo)* HW 10, **"Is S1 serializable?"**).
   - It names where to look ("In Question 2", "line 5").
   - It asks a guiding question and doesn't write the fix.
   - It points at what the professor grades, and never gives a score.
2. **Evaluate:** judge the feedback (correct, partly correct or incorrect) with a test case.
3. **Revise:** improve the answer, which can be compared with the original attempt, then **Submit revision**.

**Point to make:** the AI gives feedback without giving answers, and the student has to judge it before using it.

## 4. Real course assignments (2 min, pick one or two)

- **Databases, HW 10: Concurrency control.**
  - Draw the precedence graph: T2 → T1 (A), T3 → T2 (B), T1 → T3 (C). A cycle is accepted, because a cycle is an answer.
  - Attach a photo of a hand-drawn graph.
  - The rubric shows what's graded, without points.
- **Program Design, A3: JSON tree,** which builds on A2.
  - "Picking up from your last assignment": the A2 files are already there.
  - The course's files are read-only.
  - **Run tests** (with E2B): two of the course's three tests pass, and `equalStringsAreEqual()` fails.
- **Web Development, A3: Kambaz on Vercel.**
  - Links to the deployed app and the repos.
  - The follow-up questions ask about decisions, and nothing opens the links.

**Point to make:** real assignments are diagrams, multi-file projects and deployed apps, not just one code box.

## 5. Explain, then the professor's view (2 min)

1. **Student, step 5:** three follow-up questions written from the student's own work. Then the AI declaration, then **Submit**.
2. **Professor:**
   - **Submissions:** each student, with a review priority (routine, worth reviewing or needs a conversation).
   - **Reasoning summary:**
     - the priority and its specific reasons;
     - the main misconception;
     - what the student did with each AI suggestion;
     - how the interview answers fit the work.

     It never gives a score.
   - **Full trail:** the attempt, every tutor message, the evaluation, the revision before and after, and the interview.
   - **Work sessions:** time per step, and pastes (size only) and tab switches as context.

**Point to make:** the professor sees how the student reasoned, not only the final answer, and the AI points to where to look without judging honesty.

## If something goes wrong

- **The start script says why it didn't start:** a busy port, a missing `.env`, or the database being behind. Its logs are in `local-logs/`.
- **A PDF upload shows "Something went wrong (error 500)":**
  - make sure the frontend has the proxy timeout fix (frontend #97);
  - the draft may already exist, so check the course's list before trying again.
- **The tutor says "temporarily unavailable":** check `AI_PROVIDER` and its key, then try again.
- **Run tests says "isn't set up":** no E2B key. Skip that step.
- **A file won't attach:** leave `STORAGE_BACKEND` out of `.env` so the start script keeps files on the laptop, or set up the `submission-files` bucket and `SUPABASE_SERVICE_ROLE_KEY`.
- **A student has no courses:** run the seed again. It only adds what's missing.
