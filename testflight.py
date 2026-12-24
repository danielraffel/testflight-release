#!/usr/bin/env python3
"""Build an iOS app, upload it to TestFlight and release it to testers, unattended.

Standard library only (Python 3.9+); signs the App Store Connect token with
the system `openssl`. Reads per-project settings from `.testflight.json` and
the API key from a private file. Never prints the key or the token.

    testflight.py check                     credentials, app and tester groups
    testflight.py release --notes FILE      archive, upload, then distribute
    testflight.py distribute --build 37     release an uploaded build to testers
    testflight.py status [--build 37]       where a build stands
    testflight.py api GET /v1/apps          a raw App Store Connect API call

See README.md beside this file for setup.
"""
import argparse
import base64
import json
import os
import plistlib
import re
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.appstoreconnect.apple.com"
CONFIG_NAME = ".testflight.json"

# Credential files, first match wins. Each is a `KEY=value` file readable only
# by its owner.
CREDENTIAL_FILES = [
    ("~/.config/asc/credentials.env", ("ASC_KEY_ID", "ASC_ISSUER_ID", "ASC_KEY_PATH")),
]


class Failure(Exception):
    """A problem the person running the tool can act on."""


def say(text):
    print(text, flush=True)


# ---------------------------------------------------------------- credentials

def _owner_only(path, what):
    mode = stat.S_IMODE(os.stat(path).st_mode)
    if mode & 0o077:
        raise Failure(f"{what} {path} is readable by others (mode {mode:o}). Run: chmod 600 '{path}'")


def _read_env_file(path):
    values = {}
    with open(path) as handle:
        for line in handle:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            values[key.replace("export ", "").strip()] = value.strip().strip('"').strip("'")
    return values


def load_credentials():
    """Returns (key id, issuer id, path to the .p8 key)."""
    names = ("ASC_KEY_ID", "ASC_ISSUER_ID", "ASC_KEY_PATH")
    found = None
    if all(os.environ.get(name) for name in names):
        found = tuple(os.environ[name] for name in names)
    else:
        candidates = list(CREDENTIAL_FILES)
        if os.environ.get("ASC_CREDENTIALS_FILE"):
            candidates.insert(0, (os.environ["ASC_CREDENTIALS_FILE"], names))
        for path, keys in candidates:
            path = os.path.expanduser(path)
            if not os.path.isfile(path):
                continue
            _owner_only(path, "Credentials file")
            values = _read_env_file(path)
            if all(values.get(key) for key in keys):
                found = tuple(values[key] for key in keys)
                break
    if not found:
        raise Failure(
            "No App Store Connect API key found. Create ~/.config/asc/credentials.env (chmod 600) with "
            "ASC_KEY_ID, ASC_ISSUER_ID and ASC_KEY_PATH. See README.md.")
    key_id, issuer, key_path = found
    key_path = os.path.expandvars(os.path.expanduser(key_path))
    if not os.path.isfile(key_path):
        raise Failure(f"The API key file {key_path} does not exist.")
    _owner_only(key_path, "API key file")
    return key_id, issuer, key_path


def _b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=")


def _der_to_raw(der):
    """An ECDSA signature from DER (what openssl writes) to the fixed r||s a JWT wants."""
    def read_int(offset):
        if der[offset] != 0x02:
            raise Failure("Unexpected signature format from openssl.")
        length = der[offset + 1]
        start = offset + 2
        return int.from_bytes(der[start:start + length], "big"), start + length

    offset = 2 if der[1] < 0x80 else 2 + (der[1] & 0x7F)
    r, offset = read_int(offset)
    s, _ = read_int(offset)
    return r.to_bytes(32, "big") + s.to_bytes(32, "big")


_token = {"value": None, "expires": 0}


def token():
    if _token["value"] and time.time() < _token["expires"] - 60:
        return _token["value"]
    key_id, issuer, key_path = load_credentials()
    now = int(time.time())
    header = _b64url(json.dumps({"alg": "ES256", "kid": key_id, "typ": "JWT"}).encode())
    claims = _b64url(json.dumps({"iss": issuer, "iat": now, "exp": now + 900, "aud": "appstoreconnect-v1"}).encode())
    signing_input = header + b"." + claims
    signed = subprocess.run(["openssl", "dgst", "-sha256", "-sign", key_path],
                            input=signing_input, capture_output=True)
    if signed.returncode != 0:
        raise Failure("openssl could not sign with the API key file. Is it the .p8 downloaded from App Store Connect?")
    _token["value"] = (signing_input + b"." + _b64url(_der_to_raw(signed.stdout))).decode()
    _token["expires"] = now + 900
    return _token["value"]


# ------------------------------------------------------------------------ API

def call(method, path, body=None, allow=()):
    """One API call. Returns (status, parsed body). Statuses in `allow` are returned, not raised."""
    if not path.startswith("/"):
        raise Failure(f"API paths start with /v1/ (got '{path}').")
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(API + path, data=data, method=method, headers={
        "Authorization": "Bearer " + token(), "Content-Type": "application/json"})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                text = response.read().decode()
                return response.status, (json.loads(text) if text else {})
        except urllib.error.HTTPError as error:
            text = error.read().decode()
            try:
                parsed = json.loads(text)
            except ValueError:
                parsed = {"raw": text[:800]}
            if error.code in allow:
                return error.code, parsed
            if error.code in (429, 500, 502, 503, 504) and attempt < 3:
                time.sleep(5 * (attempt + 1))
                continue
            details = "; ".join(e.get("detail") or e.get("title", "") for e in parsed.get("errors", [])) or text[:400]
            raise Failure(f"App Store Connect said {error.code} to {method} {path.split('?')[0]}: {details}")
        except urllib.error.URLError as error:
            if attempt < 3:
                time.sleep(5 * (attempt + 1))
                continue
            raise Failure(f"Could not reach App Store Connect: {error.reason}")


def query(path, **params):
    return call("GET", path + "?" + urllib.parse.urlencode(params, safe="[],"))[1]


# --------------------------------------------------------------------- config

def load_config(start):
    directory = os.path.abspath(start)
    while True:
        candidate = os.path.join(directory, CONFIG_NAME)
        if os.path.isfile(candidate):
            with open(candidate) as handle:
                config = json.load(handle)
            config["_root"] = directory
            return config
        parent = os.path.dirname(directory)
        if parent == directory:
            raise Failure(f"No {CONFIG_NAME} found here or above. Copy config.example.json and fill it in.")
        directory = parent


def app_id(config):
    if config.get("app_id"):
        return str(config["app_id"])
    bundle = config.get("bundle_id")
    if not bundle:
        raise Failure(f"{CONFIG_NAME} needs app_id or bundle_id.")
    apps = query("/v1/apps", **{"filter[bundleId]": bundle, "fields[apps]": "bundleId,name"})["data"]
    exact = [app for app in apps if app["attributes"]["bundleId"] == bundle]
    if not exact:
        raise Failure(f"No app with bundle id {bundle} is visible to this API key.")
    config["app_id"] = exact[0]["id"]
    return config["app_id"]


def groups(config):
    """All tester groups of the app: [{id, name, internal, all_builds}]."""
    data = query("/v1/betaGroups", **{"filter[app]": app_id(config), "limit": 200,
                                      "fields[betaGroups]": "name,isInternalGroup,hasAccessToAllBuilds"})["data"]
    return [{"id": g["id"], "name": g["attributes"]["name"], "internal": g["attributes"]["isInternalGroup"],
             "all_builds": bool(g["attributes"].get("hasAccessToAllBuilds"))} for g in data]


def wanted_groups(config):
    everything = groups(config)
    wanted = config.get("groups")
    if wanted is None:
        return [g for g in everything if not g["all_builds"]]
    chosen = []
    for entry in wanted:
        match = [g for g in everything if entry in (g["id"], g["name"])]
        if not match:
            names = ", ".join(g["name"] for g in everything) or "none"
            raise Failure(f"No tester group '{entry}'. This app has: {names}.")
        chosen.append(match[0])
    return chosen


# --------------------------------------------------------------------- builds

def find_build(config, number):
    builds = query("/v1/builds", **{"filter[app]": app_id(config), "filter[version]": str(number),
                                    "sort": "-uploadedDate", "limit": 1,
                                    "fields[builds]": "version,processingState,uploadedDate,usesNonExemptEncryption,expired"})["data"]
    return builds[0] if builds else None


def latest_build_number(config):
    builds = query("/v1/builds", **{"filter[app]": app_id(config), "sort": "-uploadedDate", "limit": 50,
                                    "fields[builds]": "version"})["data"]
    numbers = [int(b["attributes"]["version"]) for b in builds if b["attributes"]["version"].isdigit()]
    return max(numbers) if numbers else 0


def wait_until_processed(config, number, timeout):
    deadline = time.time() + timeout
    said = None
    while True:
        build = find_build(config, number)
        state = build["attributes"]["processingState"] if build else "not listed yet"
        if state != said:
            say(f"  build {number}: {state}")
            said = state
        if state == "VALID":
            return build
        if state in ("FAILED", "INVALID"):
            raise Failure(f"Apple rejected build {number} while processing it ({state}). See the email from App Store Connect.")
        if time.time() > deadline:
            raise Failure(f"Build {number} was still '{state}' after {timeout // 60} minutes. Run 'distribute --build {number}' later.")
        time.sleep(30)


def beta_states(build_id):
    detail = call("GET", f"/v1/builds/{build_id}/buildBetaDetail")[1]["data"]["attributes"]
    return detail.get("internalBuildState"), detail.get("externalBuildState")


def set_notes(config, build_id, notes):
    locale = config.get("locale", "en-US")
    existing = call("GET", f"/v1/builds/{build_id}/betaBuildLocalizations")[1]["data"]
    match = [item for item in existing if item["attributes"]["locale"] == locale]
    if match:
        call("PATCH", f"/v1/betaBuildLocalizations/{match[0]['id']}", {"data": {
            "type": "betaBuildLocalizations", "id": match[0]["id"], "attributes": {"whatsNew": notes}}})
    else:
        call("POST", "/v1/betaBuildLocalizations", {"data": {
            "type": "betaBuildLocalizations", "attributes": {"locale": locale, "whatsNew": notes},
            "relationships": {"build": {"data": {"type": "builds", "id": build_id}}}}})


def distribute(config, number, notes, timeout):
    say(f"Waiting for Apple to process build {number}")
    build = wait_until_processed(config, number, timeout)
    build_id = build["id"]

    if build["attributes"].get("usesNonExemptEncryption") is None and "uses_non_exempt_encryption" in config:
        call("PATCH", f"/v1/builds/{build_id}", {"data": {"type": "builds", "id": build_id, "attributes": {
            "usesNonExemptEncryption": bool(config["uses_non_exempt_encryption"])}}})
        say("  answered the export compliance question")

    if notes:
        set_notes(config, build_id, notes)
        say("  tester notes set")

    chosen = wanted_groups(config)
    external = False
    for group in chosen:
        if group["all_builds"]:
            say(f"  {group['name']}: gets every build automatically")
            continue
        call("POST", f"/v1/betaGroups/{group['id']}/relationships/builds",
             {"data": [{"type": "builds", "id": build_id}]})
        external = external or not group["internal"]
        say(f"  {group['name']}: build added")

    if external and config.get("submit_for_beta_review", True):
        status, reply = call("POST", "/v1/betaAppReviewSubmissions", {"data": {
            "type": "betaAppReviewSubmissions",
            "relationships": {"build": {"data": {"type": "builds", "id": build_id}}}}}, allow=(409, 422))
        if status == 201:
            say("  submitted for beta review")
        else:
            reason = "; ".join(e.get("detail", "") for e in reply.get("errors", []))
            say(f"  beta review not submitted: {reason}")

    time.sleep(10)
    internal_state, external_state = beta_states(build_id)
    say(f"Build {number}: internal testers {internal_state}, external testers {external_state}")
    return internal_state, external_state


# ---------------------------------------------------------------------- Xcode

def run(command, log_path):
    """Runs a long command with its output in a log file; shows the tail if it fails."""
    with open(log_path, "w") as log:
        result = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT)
    if result.returncode != 0:
        with open(log_path, errors="replace") as log:
            lines = log.read().splitlines()
        errors = [line for line in lines if "error:" in line][-15:] or lines[-25:]
        raise Failure("\n".join(errors + [f"(full log: {log_path})"]))


def xcode_auth(config):
    """Arguments that let xcodebuild sign and upload with the API key instead of an Xcode login."""
    if config.get("xcode_auth", "xcode-account") != "api-key":
        return []
    key_id, issuer, key_path = load_credentials()
    return ["-authenticationKeyPath", key_path, "-authenticationKeyID", key_id,
            "-authenticationKeyIssuerID", issuer]


def set_build_number_in_project(config, number):
    """Rewrites CURRENT_PROJECT_VERSION in the Xcode project so the number is recorded in the repo."""
    project = config.get("project")
    if not project:
        found = [name for name in os.listdir(config["_root"]) if name.endswith(".xcodeproj")]
        if len(found) != 1:
            raise Failure("Set \"project\" in the config: could not tell which .xcodeproj to update.")
        project = found[0]
    path = os.path.join(config["_root"], project, "project.pbxproj")
    with open(path) as handle:
        text = handle.read()
    changed, count = re.subn(r"CURRENT_PROJECT_VERSION = [^;]+;", f"CURRENT_PROJECT_VERSION = {number};", text)
    if count == 0:
        raise Failure(f"{path} has no CURRENT_PROJECT_VERSION to update.")
    with open(path, "w") as handle:
        handle.write(changed)


def build_and_upload(config, number, work):
    root = config["_root"]
    scheme = config.get("scheme")
    if not scheme:
        raise Failure(f"{CONFIG_NAME} needs \"scheme\".")
    container = []
    if config.get("workspace"):
        container = ["-workspace", os.path.join(root, config["workspace"])]
    elif config.get("project"):
        container = ["-project", os.path.join(root, config["project"])]

    if config.get("build_number", "project") == "project":
        set_build_number_in_project(config, number)
        override = []
    else:
        override = [f"CURRENT_PROJECT_VERSION={number}"]

    archive = os.path.join(work, f"{scheme}-{number}.xcarchive")
    derived = os.path.join(root, config.get("derived_data", ".build-testflight"))
    say(f"Archiving {scheme} build {number}")
    previous = os.getcwd()
    os.chdir(root)
    try:
        run(["xcodebuild", *container, "-scheme", scheme, "-configuration", config.get("configuration", "Release"),
             "-destination", config.get("destination", "generic/platform=iOS"), "-derivedDataPath", derived,
             "-archivePath", archive, "-allowProvisioningUpdates", *xcode_auth(config), *override, "archive"],
            os.path.join(work, f"archive-{number}.log"))

        options = {"method": "app-store-connect", "destination": "upload", "signingStyle": "automatic",
                   "uploadSymbols": True, "manageAppVersionAndBuildNumber": False}
        if config.get("team_id"):
            options["teamID"] = config["team_id"]
        options.update(config.get("export_options", {}))
        options_path = os.path.join(work, "ExportOptions.plist")
        with open(options_path, "wb") as handle:
            plistlib.dump(options, handle)

        say("Uploading to App Store Connect")
        run(["xcodebuild", "-exportArchive", "-archivePath", archive, "-exportOptionsPlist", options_path,
             "-exportPath", os.path.join(work, f"export-{number}"), "-allowProvisioningUpdates", *xcode_auth(config)],
            os.path.join(work, f"upload-{number}.log"))
    finally:
        os.chdir(previous)
    say("Upload succeeded")


# ------------------------------------------------------------------- commands

def read_notes(args):
    if getattr(args, "notes", None):
        with open(args.notes) as handle:
            return handle.read().strip()
    if getattr(args, "notes_text", None):
        return args.notes_text.strip()
    return None


def command_check(args):
    config = load_config(args.directory)
    key_id, _, key_path = load_credentials()
    say("API key: found, files are private")
    identifier = app_id(config)
    app = call("GET", f"/v1/apps/{identifier}?fields[apps]=name,bundleId")[1]["data"]["attributes"]
    say(f"App: {app['name']} ({app['bundleId']}), id {identifier}")
    say(f"Latest uploaded build number: {latest_build_number(config)}")
    chosen = {g["id"] for g in wanted_groups(config)}
    for group in groups(config):
        kind = "internal" if group["internal"] else "external"
        how = "gets every build automatically" if group["all_builds"] else ("will receive builds" if group["id"] in chosen else "not selected")
        say(f"Group: {group['name']} ({kind}) - {how}")
    say(f"Xcode signing and upload: {'the API key' if config.get('xcode_auth') == 'api-key' else 'the account signed in to Xcode on this Mac'}")
    say("Ready.")


def command_release(args):
    config = load_config(args.directory)
    notes = read_notes(args)
    number = args.build or latest_build_number(config) + 1
    if find_build(config, number):
        raise Failure(f"Build {number} is already on App Store Connect. Use a higher --build, or 'distribute --build {number}'.")
    work = args.work or tempfile.mkdtemp(prefix="testflight-")
    os.makedirs(work, exist_ok=True)
    if args.dry_run:
        say(f"Would archive scheme {config.get('scheme')} as build {number}, upload it, then release it to: "
            + ", ".join(g["name"] for g in wanted_groups(config)))
        return
    build_and_upload(config, number, work)
    distribute(config, number, notes, args.timeout)


def command_distribute(args):
    config = load_config(args.directory)
    distribute(config, args.build, read_notes(args), args.timeout)


def command_status(args):
    config = load_config(args.directory)
    number = args.build or latest_build_number(config)
    build = find_build(config, number)
    if not build:
        raise Failure(f"No build {number} on App Store Connect.")
    internal_state, external_state = beta_states(build["id"])
    attributes = build["attributes"]
    say(f"Build {number}: {attributes['processingState']}, uploaded {attributes['uploadedDate']}")
    say(f"  internal testers: {internal_state}")
    say(f"  external testers: {external_state}")


def command_api(args):
    body = None
    if args.body:
        with open(args.body) as handle:
            body = json.load(handle)
    status, reply = call(args.method.upper(), args.path, body, allow=range(400, 600))
    say(str(status))
    say(json.dumps(reply, indent=2))


def main():
    parser = argparse.ArgumentParser(description="Build, upload and release an iOS app to TestFlight testers.")
    parser.add_argument("-C", "--directory", default=".", help="project directory (where .testflight.json is)")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("check", help="verify credentials, the app and its tester groups").set_defaults(run=command_check)

    def notes_options(sub):
        sub.add_argument("--notes", help="file with the 'What to Test' text for testers")
        sub.add_argument("--notes-text", help="the 'What to Test' text itself")
        sub.add_argument("--timeout", type=int, default=1800, help="seconds to wait for Apple to process the build")

    release = commands.add_parser("release", help="archive, upload, then release to testers")
    release.add_argument("--build", type=int, help="build number (default: latest uploaded + 1)")
    release.add_argument("--work", help="directory for the archive and logs (default: a new temporary one)")
    release.add_argument("--dry-run", action="store_true", help="say what would happen, build nothing")
    notes_options(release)
    release.set_defaults(run=command_release)

    dist = commands.add_parser("distribute", help="release an already uploaded build to testers")
    dist.add_argument("--build", type=int, required=True)
    notes_options(dist)
    dist.set_defaults(run=command_distribute)

    status = commands.add_parser("status", help="where a build stands")
    status.add_argument("--build", type=int)
    status.set_defaults(run=command_status)

    api = commands.add_parser("api", help="a raw App Store Connect API call")
    api.add_argument("method")
    api.add_argument("path")
    api.add_argument("body", nargs="?", help="JSON file to send")
    api.set_defaults(run=command_api)

    args = parser.parse_args()
    try:
        args.run(args)
    except Failure as failure:
        print(f"testflight: {failure}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
