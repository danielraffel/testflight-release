# testflight-release

One command to archive an iOS app, upload it to TestFlight, and release it to
testers: tester notes, tester groups and the beta review submission included.
It needs no human at the keyboard once it is set up.

`testflight.py` is a single file with no dependencies beyond Python 3.9+, Xcode
and the `openssl` that ships with macOS.

## Set up once per Mac

1. **Create an App Store Connect API key.** In App Store Connect open Users and
   Access > Integrations > App Store Connect API, create a key with the
   **App Manager** role, and download the `.p8` file (it can be downloaded once).
   Note the Key ID and the Issuer ID shown on that page.
2. **Store it in private files.**

   ```sh
   mkdir -p ~/.config/asc && chmod 700 ~/.config/asc
   mv ~/Downloads/AuthKey_XXXXXXXXXX.p8 ~/.config/asc/ && chmod 600 ~/.config/asc/AuthKey_XXXXXXXXXX.p8
   cat > ~/.config/asc/credentials.env <<'ENV'
   ASC_KEY_ID=XXXXXXXXXX
   ASC_ISSUER_ID=00000000-0000-0000-0000-000000000000
   ASC_KEY_PATH=~/.config/asc/AuthKey_XXXXXXXXXX.p8
   ENV
   chmod 600 ~/.config/asc/credentials.env
   ```

   The tool refuses files that other users can read. It also accepts the three
   values as environment variables, or another file named by
   `ASC_CREDENTIALS_FILE`. Keep a backup of both files in a password manager;
   the files are what the tool reads.
3. **Signing.** By default Xcode signs and uploads with the Apple account signed
   in to Xcode on that Mac (Xcode > Settings > Accounts). On a Mac with no Xcode
   login, set `"xcode_auth": "api-key"` in the project config and xcodebuild
   uses the API key instead.

## Set up once per app

Copy `config.example.json` to `.testflight.json` at the top of the app's
repository and fill it in. It holds no secrets and can be committed.

| Key | Meaning |
|---|---|
| `bundle_id` or `app_id` | Which app. The bundle id is looked up through the API. |
| `scheme` | The Xcode scheme to archive. |
| `project` / `workspace` | Only needed when there is more than one in the folder. |
| `team_id` | Apple developer team, for signing. |
| `build_number` | `"project"` writes the new number into the Xcode project (`CURRENT_PROJECT_VERSION`); `"override"` passes it to the build and leaves the project alone. |
| `groups` | Tester groups to release to, by name or id. Left out: every group that does not already get all builds. |
| `submit_for_beta_review` | Submit for beta review when an external group is included (default true). |
| `uses_non_exempt_encryption` | Answers the export compliance question when the app's Info.plist does not. |
| `xcode_auth` | `"xcode-account"` (default) or `"api-key"`. |
| `configuration`, `destination`, `derived_data`, `locale`, `export_options` | Optional overrides. |

Then check it:

```sh
testflight.py check
```

It prints the app, its tester groups and which of them will receive builds.

## Release a build

```sh
testflight.py release --notes notes.txt      # archive, upload, release to testers
testflight.py release --dry-run              # say what would happen
testflight.py distribute --build 37 --notes notes.txt   # an already uploaded build
testflight.py status                         # where the latest build stands
testflight.py api GET /v1/apps               # any App Store Connect API call
```

`release` uses the next build number after the highest one uploaded, waits for
Apple to finish processing (usually a few minutes), sets the "What to Test"
text, adds the build to the groups and submits it for beta review. It ends by
printing the state Apple reports for internal and external testers.

Run it from the app's repository, or pass `-C path/to/repo`.

## Keeping the key in a password manager

The tool reads plain files so it can run with nobody at the keyboard. Keep the
master copy in a password manager and write the files from it once per Mac.
With 1Password's CLI, for example:

```sh
umask 077
op document get "AuthKey_XXXXXXXXXX.p8" --vault "My Vault" > ~/.config/asc/AuthKey_XXXXXXXXXX.p8
op document get "asc-credentials.env" --vault "My Vault" > ~/.config/asc/credentials.env
```

Do not call the password manager from the release itself: a release that waits
for someone to unlock a vault is not unattended.

## For coding agents

`AGENTS.md` in this repository tells a coding agent (Claude Code, Codex and
others) how to set an app up and release builds with this tool. Copy it, or
point your agent at it.

## Notes

- An internal group set to receive all builds gets each one automatically and
  cannot be assigned through the API; the tool says so and moves on.
- The first build of a new version waits for Apple's beta review before
  external testers see it. Later builds of the same version are usually
  approved at once.
- If the wait for processing times out, run `distribute --build N` later.
- The marketing version (`MARKETING_VERSION`) is not changed by this tool.

## License

MIT. See `LICENSE`.

## Alternatives and trade-offs

This isn't the only way to automate iOS releases. A few established alternatives are worth considering, depending on your workflow.

| Option | What it offers | Considerations |
|---|---|---|
| [Xcode / `xcodebuild`](https://developer.apple.com/documentation/xcode) | Apple's native tools for building, signing and uploading apps. | Available on any Mac with Xcode, but the full distribution workflow requires additional scripting. |
| [Fastlane](https://fastlane.tools/) | Mature automation for building, signing and distributing iOS apps, including TestFlight. | Highly extensible, but introduces Ruby and a larger toolchain. |
| [Xcode Cloud](https://developer.apple.com/xcode-cloud/) | Apple's hosted CI/CD service, integrated with Xcode and App Store Connect. | Avoids maintaining your own build infrastructure, but uses Apple's CI environment and workflow model. |
| CI/CD platforms | Services such as [GitHub Actions](https://github.com/features/actions), [Bitrise](https://bitrise.io/) and [Codemagic](https://codemagic.io/) automate builds and distribution. | Useful for team workflows and remote builds, but require CI configuration and credential management. |
| `testflight.py` | A single-file Python tool for archiving, uploading and distributing builds. | Intentionally narrow: runs locally on a Mac with Xcode and requires no additional dependencies. |

The right choice depends on the project. For complex pipelines, multiple platforms or team-wide build infrastructure, an established CI/CD solution may be a better fit.

`testflight.py` is aimed at a simpler use case: when you already have a Mac and an Xcode project, and want one command to handle the entire TestFlight release process without introducing another framework or service.
