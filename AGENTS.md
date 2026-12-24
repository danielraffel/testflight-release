# Releasing TestFlight builds with testflight.py

`testflight.py` archives an iOS app, uploads it to TestFlight and releases it
to testers. Read `README.md` for setup and every config key.

## Rules

- Releasing a build sends it to real testers. Do it when the person asked for
  a build, not as a side effect of finishing a change. Report the build number
  and the state Apple returned.
- Never ask the person to paste the API key, and never print it or put it on a
  command line. It lives in `~/.config/asc/` in files only the owner can read.
  If it is missing, tell them to follow "Set up once per Mac" in `README.md`.
- First time in a project: if there is no `.testflight.json`, create one from
  `config.example.json` (it holds no secrets), then run `testflight.py check`
  and show the person which tester groups will receive builds.
- Write the tester notes for testers: what changed and what to try, in plain
  words. Pass them with `--notes FILE`.
- Do not edit the project while `release` runs; it archives the working tree
  as it is. Archiving and Apple's processing each take minutes, so run it in
  the background.

## Usual flow

```sh
python3 testflight.py check
python3 testflight.py release --notes notes.txt
python3 testflight.py status
```

If `release` stops after the upload because Apple was still processing the
build, finish with `python3 testflight.py distribute --build N --notes notes.txt`.
