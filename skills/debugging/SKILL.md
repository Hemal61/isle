---
name: debugging
description: Use when something fails: an error, a failing test, or wrong output.
---
1. Reproduce it first: run the failing command or test and read the full error.
2. Find the exact line: read the file around the traceback location.
3. Form one hypothesis, make the smallest change that tests it, and re-run.
4. If the fix doesn't work, undo it before trying the next idea. Don't stack guesses.
5. When fixed, run the wider test suite to check nothing else broke.
6. Explain the root cause in one or two sentences.
